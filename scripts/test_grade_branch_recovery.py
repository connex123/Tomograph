"""Recover only publication from completed, reviewer-challenged branch jobs."""
from argparse import Namespace
import fcntl
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from infra import test_branch_grade as branch
import test_check_native_ledger as fixtures
from test_grade_flow import CLI, record


class BranchRecovery(unittest.TestCase):
    challenges = (bytes(range(32)), bytes(range(32, 64)))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.lock = root/"native.lock"
        self.lock.touch(mode=0o600)
        self.job = root/"branch-abcdefgh"
        self.job.mkdir(mode=0o700)
        self.args = Namespace(root=root, recover=self.job.name, grader=CLI,
                              worker_sha256="cd"*32, scanner_sha256="ab"*32)
        self.output = self.job/"bundle.json"
        self.request = self.job/"request.json"
        arms = []
        for i, name in enumerate(("positive", "negative")):
            with patch.object(fixtures, "TOKEN", str(i+1)*32):
                rows = fixtures.branch_inspection(bool(i), secret=self.challenges[i])
                record(self.job/name, rows, dict(schema="tomo.files.v2", inventory_empty=True,
                                                rounds=branch.details(rows, "file_check")))
            arms.append(branch.collect(self.job/name, self.challenges[i]))
        handoff, _ = branch.admit(*arms, CLI)
        request = branch.bench.request(handoff, branch.SEED)
        branch.live.publish(self.job, "request.json", branch.bench.compact(request))
        rows = fixtures.grade_inspection(request["handoff_sha256"], branch.SEED)
        record(self.job/"grade", rows, dict(schema="tomo.grade.v2", inventory_empty=True,
                                           trials=branch.details(rows, "grade_trial")))
        for method in ("cli_env", "execute", "inventory"):
            guard = patch.object(branch.live, method, side_effect=AssertionError("offline recovery"))
            guard.start()
            self.addCleanup(guard.stop)

    def refused(self, challenges=None, **changes):
        args = Namespace(**dict(vars(self.args), **changes))
        with self.assertRaises((RuntimeError, ValueError, OSError)):
            branch.recover(args, self.challenges if challenges is None else challenges)
        self.assertFalse(self.output.exists())

    def test_publish_once_then_replay(self):
        bundle = branch.recover(self.args, self.challenges)
        self.assertEqual(branch.replay(bundle, CLI), bundle["summary"])
        self.assertEqual(self.output.read_bytes(), branch.live._encode(bundle))
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o400)
        before = self.output.stat()
        self.assertEqual(branch.recover(self.args, self.challenges), bundle)
        after = self.output.stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))

    def test_existing_publication_cannot_bypass_revalidation(self):
        bundle = branch.recover(self.args, self.challenges)
        with self.assertRaises((RuntimeError, ValueError)):
            branch.recover(self.args, self.challenges[::-1])
        (self.job/"grade"/"lab.jsonl").write_bytes(b"")
        with self.assertRaises((RuntimeError, ValueError)):
            branch.recover(self.args, self.challenges)
        self.assertEqual(self.output.read_bytes(), branch.live._encode(bundle))

    def test_conflict_preserves_original(self):
        branch.live.publish(self.job, "bundle.json", b"{}")
        with self.assertRaises(ValueError):
            branch.recover(self.args, self.challenges)
        self.assertEqual(self.output.read_bytes(), b"{}")

    def test_wrong_challenges_and_pins(self):
        self.refused(self.challenges[::-1])
        self.refused((self.challenges[0], bytes(32)))
        self.refused(worker_sha256="ef"*32)
        self.refused(scanner_sha256="ef"*32)

    def test_request_must_exist_be_read_only_and_match_exact_bytes(self):
        self.request.chmod(0o600)
        self.refused()
        self.request.write_bytes(self.request.read_bytes() + b"\n")
        self.request.chmod(0o400)
        self.refused()
        self.request.unlink()
        self.refused()
        self.assertFalse(self.request.exists())

    def test_incomplete_runs(self):
        for stage in ("positive", "negative", "grade"):
            for name in ("lab.jsonl", "report.json"):
                path = self.job/stage/name
                with self.subTest(path=path):
                    original = path.read_bytes()
                    path.write_bytes(original[:len(original)//2])
                    self.refused()
                    path.write_bytes(original)

    def test_requires_existing_exclusive_lock(self):
        with self.lock.open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            self.refused()
        self.lock.unlink()
        self.refused()
        self.assertFalse(self.lock.exists())

    def test_job_must_be_a_direct_private_directory(self):
        alias = self.args.root/"branch-symlink1"
        alias.symlink_to(self.job, target_is_directory=True)
        for name in (alias.name, str(self.job), "./"+self.job.name, self.job.name+"/../"+self.job.name):
            with self.subTest(name=name):
                self.refused(recover=name)
