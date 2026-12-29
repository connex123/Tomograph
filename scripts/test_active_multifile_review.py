"""Reconcile a surviving driver from its original private journals without redispatch."""
import fcntl
import json
import unittest
from unittest.mock import patch

import review_multifile as op
import test_multifile_live_review as live


class LostReply(Exception):
    pass


class ActiveRecovery(unittest.TestCase):
    def setUp(self):
        lab = self.lab = live.LivePair()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        self.args = (lab.out, lab.root, lab.binary, lab.scanner, lab.plan)
        for mock in (patch.object(op.e1_scale, "check_endpoint"),
                     patch.object(op.repo.live, "cli_env", return_value=dict(VIRTAX_API="lab", VIRTAX_API_KEY="mock"))):
            mock.start()
            self.addCleanup(mock.stop)

    def interrupt(self, target, resume=None):
        def reserved(phase, marker, job):
            self.assertEqual(phase, job.name)
            self.assertFalse((job/"native.sqlite").exists())
            self.marker, self.job = marker, job

        def lost_reply(*args, **kwargs):
            self.assertEqual(kwargs["work"], self.job)
            self.lab.dispatch(*args, **kwargs)
            if self.job.name == target:
                raise LostReply

        with patch.object(op.repo.live, "execute", lost_reply), self.assertRaises(LostReply):
            op.capture(*self.args, reserved=reserved, resume=resume)
        return dict(reservation=self.marker, prefix=op.active_prefix(self.job, target))

    def reconcile(self, proof, inventories=None):
        with patch.object(op.repo.live, "execute", side_effect=AssertionError("duplicate VM dispatch")), \
                patch.object(op.repo.live, "inventory", return_value={}, side_effect=inventories):
            return op.reconcile(*self.args, **proof)

    def reject(self, proof, inventories=None):
        def snapshot():
            return {p.name: p.read_bytes() for p in self.lab.out.iterdir()}

        before = snapshot()
        with self.assertRaises((ValueError, RuntimeError, BlockingIOError)):
            self.reconcile(proof, inventories)
        self.assertEqual(before, snapshot())

    def test_four_lost_replies_each_closed_once(self):
        head = None
        old = None
        for phase in ("complete-inspected", "complete-graded", "partials-inspected", "partials-graded"):
            proof = self.interrupt(phase, head)
            if old:
                self.reject(old)
                self.reject(dict(proof, prefix=old["prefix"]))
            head = self.reconcile(proof)
            self.assertRegex(head, r"^[a-f0-9]{64}$")
            self.reject(proof)
            old = proof
        with patch.object(op.repo.live, "execute", self.lab.dispatch):
            result = op.capture(*self.args, resume=head)
        self.assertEqual(self.lab.calls, ["--inspect-ledger-complete", "--grade-ledger-complete",
                                        "--inspect-ledger-partials", "--grade-ledger-partials"])
        self.assertEqual(result, op.replay(self.lab.out, result["sha256"]))

    def test_both_receipts_required(self):
        proof = self.interrupt("complete-inspected")
        for key in ("reservation", "prefix"):
            with self.subTest(key=key):
                self.reject({**proof, key: "0"*64})
        self.reconcile(proof)

    def test_surviving_driver_holds_lab_lock(self):
        proof = self.interrupt("complete-graded")
        with (self.lab.root/"native.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.reject(proof)
        self.reconcile(proof)

    def test_inventory_must_stay_empty(self):
        proof = self.interrupt("complete-inspected")
        busy = {"machines": ["unreconciled"]}
        self.reject(proof, [busy, busy])
        self.reject(proof, [{}, busy])
        self.reconcile(proof)

    def test_active_prefix_alone_cannot_close_an_incomplete_journal(self):
        proof = self.interrupt("complete-inspected")
        log = self.job/"lab.jsonl"
        log.write_bytes(b"".join(log.read_bytes().splitlines(keepends=True)[:51]))
        self.reject(proof)

    def test_valid_grade_cannot_close_a_changed_request(self):
        proof = self.interrupt("complete-graded")
        path = self.job/"request.json"
        request = json.loads(path.read_bytes())
        request["left"], request["right"] = request["right"], request["left"]
        path.chmod(0o600)
        path.write_bytes(op.repo.compact(request))
        self.reject(proof)


if __name__ == "__main__":
    unittest.main()
