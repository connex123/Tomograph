"""Exercise a closed private ledger through public checkpoint replay."""
from copy import deepcopy
import hashlib
from pathlib import Path
import tempfile
import unittest

import checkpoint_review as cp
from test_check_native_ledger import checkpoint_proof, write_fixture

TOMO = Path(__file__).resolve().parents[1]/"target/debug/tomo"
PIN = "cd"*32
SECRET = bytes(range(32))


class CheckpointReview(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        work = Path(private.name)
        rows = checkpoint_proof()
        for row in rows:
            if row["action"] == "query":
                d = row["details"]
                r = d["response"]
                if r["sum"] is not None:
                    r["digest"] = hashlib.sha256(b"tomograph/worker/v1" + SECRET +
                        bytes.fromhex(d["nonce"]) + r["sum"].to_bytes(8, "big")).hexdigest()
        write_fixture(work, rows)
        doc = cp.reconstruct(rows, 10, False, {})
        (work/"transcript.json").write_bytes(cp.canonical(doc))
        self.bundle = cp.evidence(work, 10, PIN)

    def test_replay_requires_challenge_and_pin(self):
        self.assertNotIn(b"private-", cp.canonical(self.bundle))
        result = cp.verify(self.bundle, SECRET, PIN, TOMO)
        self.assertEqual((result["bound_workers"], result["challenge_replies"]), (4, 8))
        for secret, pin in ((SECRET[::-1], PIN), (SECRET, "ab"*32)):
            with self.assertRaises(ValueError):
                cp.verify(self.bundle, secret, pin, TOMO)

    def test_rejects_unflushed_or_reordered_checkpoint(self):
        for key, value in (("generation", True), ("capture", 11),
                           ("ack", dict(self.bundle["ack"], flushed=False)),
                           ("cold_final", dict(self.bundle["cold_final"], nonce="0"*64)),
                           ("bindings", self.bundle["bindings"][::-1])):
            with self.subTest(field=key), self.assertRaises(ValueError):
                cp.verify(dict(self.bundle, **{key: value}), SECRET, PIN, TOMO)
        for i in range(4):
            changed = deepcopy(self.bundle)
            changed["bindings"][i]["session"] = changed["bindings"][i-1]["session"]
            with self.assertRaises(ValueError):
                cp.verify(changed, SECRET, PIN, TOMO)
