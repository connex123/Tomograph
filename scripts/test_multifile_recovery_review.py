"""Interrupt the ledger operator while preserving real private fixture journals."""
import json
import shutil
import unittest
from unittest.mock import patch

import review_multifile as op
import test_multifile_live_review as live


class Interrupted(Exception):
    pass


class Recovery(unittest.TestCase):
    def setUp(self):
        self.lab = live.LivePair()
        self.addCleanup(self.lab.doCleanups)
        self.lab.setUp()
        self.checkpoints = []

    def capture(self, resume=None, *, checkpoint=None, dispatch=None):
        lab = self.lab
        with patch.object(op.e1_scale, "check_endpoint"), patch.object(op.repo.live, "cli_env",
                return_value=dict(VIRTAX_API="lab", VIRTAX_API_KEY="mock")), \
                patch.object(op.repo.live, "execute", dispatch or lab.dispatch):
            return op.capture(lab.out, lab.root, lab.binary, lab.scanner, lab.plan,
                              resume=resume, checkpoint=checkpoint)

    def interrupt(self, phase):
        def stop(name, pin):
            self.checkpoints.append((name, pin))
            if name == phase:
                raise Interrupted

        previous = self.checkpoints[-1][1] if self.checkpoints else None
        with self.assertRaises(Interrupted):
            self.capture(previous, checkpoint=stop)
        return self.checkpoints[-1][1]

    def reject(self, pin):
        prior = self.lab.calls.copy()
        with self.assertRaises((ValueError, RuntimeError)):
            self.capture(pin)
        self.assertEqual(self.lab.calls, prior)
        self.assertFalse((self.lab.out/"done.json").exists())

    def test_restart_at_every_boundary_dispatches_each_job_once(self):
        phases = ["complete-inspected", "complete-graded", "partials-inspected", "partials-graded"]
        jobs = ["--inspect-ledger-complete", "--grade-ledger-complete",
                "--inspect-ledger-partials", "--grade-ledger-partials"]
        for index, phase in enumerate(phases, 1):
            pin = self.interrupt(phase)
            self.assertRegex(pin, r"^[0-9a-f]{64}$")
            self.assertEqual(self.lab.calls, jobs[:index])
            self.assertEqual([name for name, _ in self.checkpoints], phases[:index])
            self.assertFalse((self.lab.out/"done.json").exists())
        self.assertEqual(len(set(pin for _, pin in self.checkpoints)), len(phases))
        result = self.capture(pin)
        self.assertEqual(self.lab.calls, jobs)
        self.assertTrue((self.lab.out/"done.json").is_file())
        self.assertEqual(op.replay(self.lab.out, result["sha256"]), result)

        with self.assertRaises(RuntimeError):
            self.capture(pin)
        self.assertEqual(self.lab.calls, jobs)

    def test_copied_run_cannot_authorize_a_second_grade(self):
        pin = self.interrupt("complete-inspected")
        self.lab.out = shutil.copytree(self.lab.out, self.lab.root/"copy")
        self.reject(pin)

    def test_changed_private_report_blocks_grade_despite_intact_checkpoint(self):
        pin = self.interrupt("complete-inspected")
        report, = self.lab.root.glob("repo-fork-*/complete-inspected/report.json")
        report.chmod(0o600)
        report.write_bytes(b"{}")
        self.reject(pin)

    def test_earlier_valid_pin_cannot_authorize_next_job(self):
        stale = self.interrupt("complete-inspected")
        current = self.interrupt("partials-inspected")
        self.reject(stale)
        self.reject("0"*64)
        self.capture(current)
        self.assertEqual(self.lab.calls.count("--grade-ledger-partials"), 1)

    def test_agreeing_scanners_with_substituted_manifest_cannot_dispatch_grade(self):
        pin = self.interrupt("complete-inspected")
        path = self.lab.out/"complete-inspected.json"
        checkpoint = json.loads(path.read_bytes())
        scans = op.repo.branch.details(checkpoint["rows"], "file_check")
        self.assertEqual(len(scans), 2)
        for scan in scans:
            scan["files"]["right"]["files"] = op.case.manifest("writer_only")["files"]
        path.chmod(0o600)
        path.write_bytes(op.archive.canonical(checkpoint))
        self.reject(pin)

    def test_stale_handoff_cannot_be_reused_for_partial_repairs(self):
        pin = self.interrupt("partials-inspected")
        path = self.lab.out/"partials-inspected.json"
        partials = json.loads(path.read_bytes())
        complete = json.loads((self.lab.out/"complete-inspected.json").read_bytes())
        partials["request"] = complete["request"]
        path.chmod(0o600)
        path.write_bytes(op.archive.canonical(partials))
        self.reject(pin)

    def test_real_process_death_and_transcript_integrity(self):
        import multifile_drill as drill
        lab = self.lab

        def dispatch(root, lock, env, command, payload=None, *, work):
            # Each fork inherits an empty in-memory log. Allocate distinct fixture tokens.
            phases = [m+"-"+stage for m, stage in op.PHASES]
            lab.calls = [None]*phases.index(work.name)
            lab.dispatch(root, lock, env, command, payload, work=work)

        with patch.object(op.e1_scale, "check_endpoint"), patch.object(op.repo.live, "cli_env",
                return_value=dict(VIRTAX_API="lab", VIRTAX_API_KEY="mock")), \
                patch.object(op.repo.live, "execute", dispatch):
            report = drill.drill(lab.out, root=lab.root, binary=lab.binary, scanner=lab.scanner, pin=lab.plan)
        self.assertEqual(len(report["phases"]), 4)
        path = lab.out/"drill.json"
        trace = json.loads(path.read_bytes())
        trace["cuts"].reverse()
        path.chmod(0o600)
        path.write_bytes(op.archive.canonical(trace))
        with self.assertRaisesRegex(RuntimeError, "transcript"):
            drill.verify(lab.out, op.digest(trace))

    def uncertain_dispatch(self, phase, job):
        pin = self.interrupt(phase)
        prior = self.lab.calls.copy()

        def lost_reply(*args, **kwargs):
            self.lab.dispatch(*args, **kwargs)
            raise Interrupted

        with self.assertRaises(Interrupted):
            self.capture(pin, dispatch=lost_reply)
        self.assertEqual(self.lab.calls, prior + [job])
        self.reject(pin)

    def test_uncertain_grade_is_never_reissued_even_with_complete_private_journal(self):
        self.uncertain_dispatch("complete-inspected", "--grade-ledger-complete")

    def test_uncertain_inspection_is_never_reissued(self):
        self.uncertain_dispatch("complete-graded", "--inspect-ledger-partials")


if __name__ == "__main__":
    unittest.main()
