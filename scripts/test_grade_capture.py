"""Resume both sibling pairs with real private journals and a simulated provider."""
from argparse import Namespace
from contextlib import closing
from copy import deepcopy
import json
import os
from pathlib import Path
import signal
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from infra import test_branch_grade as branch
import test_check_native_ledger as fixtures
from test_grade_flow import CLI


class CaptureRecovery(unittest.TestCase):
    inspected = False
    secrets = (bytes(range(32)), bytes(range(32, 64)))

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.args = Namespace(root=self.root, live_disposable=CLI, scanner=CLI, worker=CLI, grader=CLI,
                              worker_sha256="cd"*32, scanner_sha256="ab"*32,
                              resume_capture=None, interrupt_capture=not self.inspected,
                              interrupt_inspection=self.inspected, interrupt_grade=False)
        self.empty = dict(machine=[], disk=[], point=[], network=[])
        self.inventory = self.empty
        self.commands = []
        self.env = dict(VIRTAX_API="lab")
        for guard in (patch.object(branch.live, "inventory", side_effect=lambda env: self.inventory),
                      patch.object(branch.live, "cli_env", return_value=self.env),
                      patch.object(branch.live, "execute", side_effect=self.grade),
                      patch.object(branch.branch_capture, "subprocess", Namespace(run=self.driver))):
            guard.start()
            self.addCleanup(guard.stop)
        previous = os.umask(0o022)
        try:
            result = branch.run(self.args, self.secrets)
        finally:
            os.umask(previous)
        self.assertEqual(result["arm"], "positive")
        self.job = next(self.root.glob("branch-*"))
        self.args.resume_capture = self.job.name
        for path in (self.root/"native.lock", self.job/"positive/report.json", self.job/"positive/driver.log"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def driver(self, command, *, cwd, input, stdout, **kwargs):
        flag = command[1]
        self.commands.append(flag)
        tamper = cwd.name == "negative"
        self.assertEqual(input, self.secrets[int(tamper)])
        with patch.object(fixtures, "TOKEN", ("2" if tamper else "1")*32):
            rows = fixtures.branch_inspection(tamper, input)
            self.assertEqual("inspection" in flag, self.inspected)
            if flag.startswith("--interrupt-"):
                prefix = rows[:69 if self.inspected else 56]
                fixtures.write_fixture(cwd, prefix)
                points = branch.details(prefix, "point_ready")
                self.inventory = dict(machine=sorted(r["machine"] for r in branch.details(prefix, "running")),
                                      disk=sorted(r["disk"] for r in branch.details(prefix, "disk_ready")),
                                      point=sorted(r["point"] for r in points), network=[])
                return Namespace(returncode=-signal.SIGKILL)
            if getattr(self, "refuse", False):
                # Native::open took the fence but guest admission wrote no events.
                self.advance_fence(cwd)
                return Namespace(returncode=1)
            if getattr(self, "mismatch", False):
                branch.details(rows, "file_check")[1]["files"]["right"]["bytes_read"] += 1
            start = 70 if self.inspected else 57
            fixtures.write_fixture(cwd, rows, restart=start, again=start if getattr(self, "retry", False) else None)
        self.inventory = self.empty
        stdout.write(branch.live._encode(dict(schema="tomo.files.v2", inventory_empty=True,
                                              rounds=branch.details(rows, "file_check"))))
        return Namespace(returncode=0)

    def grade(self, root, lock, env, command, payload, *, work):
        self.commands.append(command[1])
        rows = fixtures.grade_inspection(json.loads(payload)["handoff_sha256"], branch.SEED)
        fixtures.write_fixture(work, rows)
        report = work/"report.json"
        report.touch(mode=0o600)
        report.write_bytes(branch.live._encode(dict(schema="tomo.grade.v2", inventory_empty=True,
                                                   trials=branch.details(rows, "grade_trial"))))

    def advance_fence(self, path):
        with closing(sqlite3.connect(path/"native.sqlite")) as db:
            db.execute("UPDATE runs SET generation=generation+1")
            db.commit()

    def check(self):
        args = deepcopy(self.args)
        args.check_only = True
        args.interrupt_inspection = args.interrupt_capture = False
        return branch.run(args, self.secrets)

    def test_refused_admission_then_retry_on_each_fork(self):
        count = 69 if self.inspected else 56
        for name in ("positive", "negative"):
            path = self.job/name
            prefix = (path/"lab.jsonl").read_bytes()
            inventory = deepcopy(self.inventory)
            self.refuse = True
            with self.assertRaisesRegex(RuntimeError, "inspection resume failed"):
                branch.run(self.args, self.secrets)
            self.refuse = False
            before = list(self.commands)
            for _ in range(2):
                self.assertEqual(self.check(), dict(schema="tomo.capture-check.v1", arm=name,
                                 events=count, generation=2, next_generation=3, inventory_reads=2,
                                 challenge_replies_verified=8, published=False))
            self.assertEqual(self.commands, before)
            self.assertEqual(self.inventory, inventory)
            self.assertEqual((path/"lab.jsonl").read_bytes(), prefix)
            self.assertEqual((path/"report.json").read_bytes(), b"")
            self.assertFalse((self.job/"request.json").exists())
            self.assertFalse((self.job/"bundle.json").exists())
            self.retry = True
            if name == "negative":
                self.args.interrupt_inspection = self.args.interrupt_capture = False
            bundle = branch.run(self.args, self.secrets)
        for name in ("positive", "negative"):
            self.assertEqual(bundle[name][count]["writer_generation"], 3)
        self.assertEqual(branch.replay(bundle, CLI), bundle["summary"])
        self.args.recover = self.job.name
        self.assertEqual(branch.recover(self.args, self.secrets), bundle)

    def test_stale_completed_writer_cannot_grade(self):
        self.advance_fence(self.job/"positive")
        self.assertEqual(self.check()["next_generation"], 3)
        # Simulate a driver returning internally consistent generation-2 evidence.
        with self.assertRaisesRegex(RuntimeError, "unexpected writer generation"):
            branch.run(self.args, self.secrets)
        self.assertFalse((self.job/"request.json").exists())
        self.assertFalse((self.job/"negative").exists())

    def test_preflight_refuses_fence_drift(self):
        def changed(env):
            self.advance_fence(self.job/"positive")
            return self.inventory

        with patch.object(branch.live, "inventory", side_effect=changed):
            with self.assertRaisesRegex(RuntimeError, "capture changed"):
                self.check()
        self.assertEqual(len(self.commands), 1)
        self.assertFalse((self.job/"positive"/"resume.log").exists())

    def test_double_resume_and_replay(self):
        result = branch.run(self.args, self.secrets)
        self.assertEqual(result["arm"], "negative")
        self.assertFalse((self.job/"request.json").exists())
        self.args.interrupt_capture = self.args.interrupt_inspection = False
        bundle = branch.run(self.args, self.secrets)
        self.assertEqual(bundle["schema"], branch.INSPECTED if self.inspected else branch.RESUMED)
        stage = "inspection" if self.inspected else "branch"
        self.assertEqual(self.commands, [f"--interrupt-{stage}-grade", f"--resume-{stage}-grade",
                                         f"--interrupt-{stage}-tamper", f"--resume-{stage}-tamper",
                                         "--live-seeded-grade"])
        self.assertEqual(branch.replay(bundle, CLI), bundle["summary"])
        self.args.recover = self.job.name
        self.assertEqual(branch.recover(self.args, self.secrets), bundle)
        with self.assertRaisesRegex(RuntimeError, "already reserved"):
            branch.run(self.args, self.secrets)
        for name in ("positive", "negative"):
            self.assertEqual(bundle[name][69 if self.inspected else 56]["writer_generation"], 2)
            changed = deepcopy(bundle)
            changed[name][69 if self.inspected else 56]["writer_generation"] = 3
            with self.assertRaisesRegex(RuntimeError, "identity mismatch"):
                branch.replay(changed, CLI)

    def test_report_changed_during_inventory(self):
        report = self.job/"positive/report.json"

        def changed(env):
            report.write_bytes(b"changed")
            return self.inventory

        with patch.object(branch.live, "inventory", side_effect=changed):
            with self.assertRaisesRegex(RuntimeError, "report changed"):
                branch.run(self.args, self.secrets)
        self.assertEqual(len(self.commands), 1)
        self.assertEqual(report.read_bytes(), b"changed")

    def test_missing_report_cannot_be_recreated(self):
        report = self.job/"positive/report.json"
        prior = report.stat()
        report.unlink()
        with self.assertRaises(FileNotFoundError):
            branch.branch_capture.private_open(report, "ab", prior_report=prior)
        self.assertFalse(report.exists())

    def test_lock_must_be_private_and_unlinked_elsewhere(self):
        path = self.root/"native.lock"
        path.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, "invalid private file"):
            branch.branch_capture.private_open(path, "a")
        path.chmod(0o600)
        os.link(path, self.root/"alias")
        with self.assertRaisesRegex(RuntimeError, "invalid private file"):
            branch.branch_capture.private_open(path, "a")

    def test_wrong_challenge_or_endpoint_never_continues(self):
        with self.assertRaisesRegex(RuntimeError, "wrong capture"):
            branch.run(self.args, self.secrets[::-1])
        self.env["VIRTAX_API"] = "other"
        with self.assertRaisesRegex(RuntimeError, "wrong capture"):
            branch.run(self.args, self.secrets)
        self.assertEqual(len(self.commands), 1)

    def test_inventory_drift_and_partial_points_block_dispatch(self):
        expected = self.inventory
        with patch.object(branch.live, "inventory", side_effect=[expected, self.empty]):
            with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
                branch.run(self.args, self.secrets)
        self.inventory = dict(expected, point=expected["point"][:-1])
        with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
            branch.run(self.args, self.secrets)
        self.assertEqual(len(self.commands), 1)


class InspectionRecovery(CaptureRecovery):
    inspected = True

    def test_missing_copy_blocks_reinspection(self):
        self.inventory["disk"].pop()
        with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
            branch.run(self.args, self.secrets)
        self.assertEqual(self.commands, ["--interrupt-inspection-grade"])

    def test_disagreement_blocks_grade(self):
        self.mismatch = True
        with self.assertRaisesRegex(ValueError, "ledger verification failed"):
            branch.run(self.args, self.secrets)
        self.assertEqual(self.commands, ["--interrupt-inspection-grade", "--resume-inspection-grade"])
        self.assertFalse((self.job/"request.json").exists())
        self.assertFalse((self.job/"bundle.json").exists())
