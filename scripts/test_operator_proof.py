"""Offline operator proof tests with the real ledger, projection and oracle checks."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import operator_proof as op
    from .test_check_native_ledger import proof, write_fixture
else:
    import operator_proof as op
    from test_check_native_ledger import proof, write_fixture

SECRET = bytes(range(32))


def evidence(reset):
    rows = proof(reset, probe=reset, cold_final=True)

    def digest(nonce, total):
        return hashlib.sha256(b"tomograph/worker/v1" + SECRET + bytes.fromhex(nonce)
                              + total.to_bytes(8, "big")).hexdigest()

    for row in rows:
        details = row["details"]
        if row["action"] == "query" and details["response"]["sum"] is not None:
            details["response"]["digest"] = digest(details["nonce"], details["response"]["sum"])
        if row["action"] == "reset_a":
            details["before"]["digest"] = digest(details["probe"], 56)
    answers = [digest("1"*64, 55), digest("2"*64, 55), digest("2"*64, 56)]
    doc = op.review_proof.reconstruct(rows, 10, reset, {"expected": answers})
    return rows, doc


class OperatorProof(unittest.TestCase):
    def start_patch(self, patcher):
        value = patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.worker = self.work / "worker"
        self.worker.write_bytes(b"binary" * 32)
        self.pin = hashlib.sha256(self.worker.read_bytes()).hexdigest()
        self.start_patch(patch.object(op.run_review, "WORKER", self.pin))
        self.start_patch(patch.object(op.secrets, "token_bytes", return_value=SECRET))
        self.env = dict(PATH="/trusted", VIRTAX_API="http://192.0.2.1:7400", VIRTAX_API_KEY="private-key")
        self.inventory = self.start_patch(patch.object(op.subprocess, "check_output", side_effect=self.vx))
        self.driver = self.start_patch(patch.object(op.subprocess, "run", side_effect=self.run_driver))

    def vx(self, argv, **kwargs):
        self.assertEqual(argv, ["vx", argv[1], "list", "--json"])
        self.assertEqual(kwargs["env"]["VIRTAX_API"], "192.0.2.1")
        self.assertEqual(kwargs["env"]["PATH"], "/trusted")
        return json.dumps({argv[1]+"s": []}).encode()

    def run_driver(self, argv, **kwargs):
        self.assertEqual(argv, ["live", "--review-reset-control" if self.reset else "--review-proof",
                                "10", self.worker, self.pin])
        self.assertEqual(kwargs["input"], SECRET)
        self.assertEqual(kwargs["pass_fds"], (11,))
        self.assertTrue(kwargs["check"])
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        self.assertEqual(kwargs["env"]["VIRTAX_API"], "http://192.0.2.1:7400")
        write_fixture(self.work, self.rows)
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(self.doc).encode())

    def execute(self, reset=False, forge=False):
        self.reset = reset
        self.rows, self.doc = evidence(reset)
        if forge:
            self.doc["expected"][2] = "b"*64
        return op.execute(self.work, "live", self.worker, 10, reset, 11, self.env)

    def test_positive(self):
        result = self.execute()
        self.assertEqual(result, op.replay(self.work, 10, False))
        self.assertEqual(self.inventory.call_count, 8)
        self.assertEqual(self.driver.call_count, 1)
        self.assertEqual(result["transcript_sha256"], hashlib.sha256(json.dumps(self.doc).encode()).hexdigest())
        for value in ("private-", SECRET.hex(), str(self.work)):
            self.assertNotIn(value, json.dumps(result))
        for path in self.work.iterdir():
            raw = path.read_bytes()
            self.assertNotIn(SECRET, raw)
            self.assertNotIn(SECRET.hex().encode(), raw)
        with self.assertRaises(ValueError):
            op.replay(self.work, 10, True)
        (self.work/"after-machine.json").write_text('{"machines":[{"id":"private"}]}')
        with self.assertRaises(ValueError):
            op.replay(self.work, 10, False)

    def test_reset_and_unobserved_digest(self):
        self.assertEqual(self.execute(True), op.replay(self.work, 10, True))
        self.doc["expected"][2] = "b"*64
        (self.work/"transcript.json").write_text(json.dumps(self.doc))
        with self.assertRaises(ValueError):
            op.replay(self.work, 10, True)

    def test_bad_live_answer_cannot_replay(self):
        with self.assertRaises(ValueError):
            self.execute(True, forge=True)
        with self.assertRaises(ValueError):
            op.replay(self.work, 10, True)

    def test_worker_changed(self):
        self.assertEqual(op.validate_worker(self.worker), self.worker)
        self.worker.write_bytes(b"changed"*32)
        with self.assertRaises(ValueError):
            self.execute()
        self.driver.assert_not_called()
        self.inventory.assert_not_called()

    def test_duplicate_inventory_key(self):
        self.inventory.side_effect = None
        self.inventory.return_value = b'{"machines":[1],"machines":[]}'
        with self.assertRaises(ValueError):
            self.execute()
        self.driver.assert_not_called()

    def test_after_failure_still_checks_inventory(self):
        self.driver.side_effect = subprocess.CalledProcessError(1, ["private-key"])
        with self.assertRaisesRegex(ValueError, "^operator proof failed$"):
            self.execute()
        self.assertEqual(self.inventory.call_count, 8)
        self.assertFalse((self.work/"review.sha256").exists())
