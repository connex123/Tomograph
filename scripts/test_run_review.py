"""Review-only checks that cannot be recovered from a public recording."""
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if __package__:
    from . import run_review as runner
else:
    import run_review as runner


class LiveReview(unittest.TestCase):
    def test_challenge_binds_unobserved_answer_and_prior_probe(self):
        secret = bytes([1])*32
        nonces = [bytes([b])*32 for b in (2, 3, 4)]

        def digest(i, total):
            return hashlib.sha256(b"tomograph/worker/v1" + secret + nonces[i]
                                  + total.to_bytes(8, "big")).hexdigest()

        answers = [digest(0, 55), digest(1, 55), digest(1, 56)]
        cold = {"status": "empty"}
        doc = dict(n=10, nonces=[q.hex() for q in nonces[:2]], expected=answers,
                   observations=[{}, {}, {}, dict(response=cold)])
        rows = [dict(action="reset_a", details=dict(probe=nonces[2].hex(),
                                                    before=dict(digest=digest(2, 56)))),
                dict(action="cold_final", details=dict(nonce=nonces[1].hex(), response=cold))]
        runner.oracle(doc, rows, secret, True)
        with self.assertRaises(ValueError):
            runner.oracle(doc, rows, bytes(32), True)
        with self.assertRaises(ValueError):
            runner.oracle(doc, rows[:-1], secret, True)
        for i in range(3):
            with self.assertRaises(ValueError):
                runner.oracle(dict(doc, expected=answers[:i] + ["0"*64] + answers[i+1:]),
                              rows, secret, True)
        rows[0]["details"]["before"]["digest"] = answers[2]
        with self.assertRaises(ValueError):
            runner.oracle(doc, rows, secret, True)

    def test_unreviewed_worker_stops_before_inventory(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner, "trial") as trial:
            worker = Path(tmp) / "worker"
            worker.write_bytes(b"unreviewed worker")
            with self.assertRaisesRegex(ValueError, "worker digest mismatch"):
                runner.run(Path(tmp), Path("live"), worker, 673)
            trial.assert_not_called()

    def test_foreign_inventory_prevents_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", VIRTAX_API="http://host:7400"), \
                patch.object(runner.subprocess, "check_output", return_value=b'{"machines":[{}]}'), \
                patch.object(runner.subprocess, "run") as launch:
            with self.assertRaises(ValueError):
                runner.trial(Path(tmp), "live", "worker", 10, False, 0)
            launch.assert_not_called()
