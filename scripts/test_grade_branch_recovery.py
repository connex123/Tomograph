"""Recover reviewer-challenged grading jobs and their publications."""
from argparse import Namespace
import fcntl
import json
import signal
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

    def interrupted(self):
        self.digest = json.loads(self.request.read_bytes())["handoff_sha256"]
        self.work = self.job/"grade"
        (self.work/"report.json").write_bytes(b"")
        self.trials = fixtures.grade_inspection(self.digest, branch.SEED)
        fixtures.write_fixture(self.work, self.trials[:15])
        self.env = dict(VIRTAX_API="lab")
        attempt = branch.branch_cleanup.identity(self.job, self.request.read_bytes(), CLI, CLI, self.env)
        branch.live.publish(self.job, "attempt.json", attempt)
        self.retained = dict(machine=["machine-left", "machine-right"], disk=["disk-left", "disk-right"],
                             point=[], network=[])

    def test_active_cleanup_and_offline_retry(self):
        self.interrupted()

        def cleanup(command, **kwargs):
            self.assertEqual(command, [CLI, "--recover-seeded-grade"])
            self.assertEqual(json.loads(kwargs["input"]), dict(token=fixtures.TOKEN,
                             seed=branch.SEED, handoff_sha256=self.digest))
            fixtures.write_fixture(self.work, self.trials, restart=16)
            return Namespace(stdout=branch.live._encode(dict(schema="tomo.grade-cleanup.v1",
                                                             cut=15, inventory_empty=True)))

        with patch.object(branch.live, "cli_env", return_value=self.env), \
             patch.object(branch.live, "inventory", side_effect=[self.retained]*2 + [{}, {}]), \
             patch.object(branch.branch_cleanup, "subprocess") as process:
            process.run.side_effect = cleanup
            bundle = branch.recover(self.args, self.challenges, CLI)
            process.run.assert_called_once()
        self.assertEqual(bundle["grade_restart"], dict(first_event=16, generation=2))
        self.assertEqual(branch.replay(bundle, CLI), bundle["summary"])
        self.assertEqual(branch.recover(self.args, self.challenges), bundle)
        for key, value in (("first_event", 15), ("generation", 3), ("generation", True)):
            with self.assertRaises(RuntimeError):
                branch.replay(dict(bundle, grade_restart=dict(bundle["grade_restart"], **{key: value})), CLI)

    def test_refuse_foreign_inventory_and_changed_endpoint_before_cleanup(self):
        self.interrupted()
        foreign = dict(self.retained, disk=["disk-left", "other-disk"])
        for env, reads in ((dict(VIRTAX_API="elsewhere"), []), (self.env, [self.retained, foreign])):
            with patch.object(branch.live, "cli_env", return_value=env), \
                 patch.object(branch.live, "inventory", side_effect=reads), \
                 patch.object(branch.branch_cleanup, "subprocess") as process:
                with self.assertRaises(RuntimeError):
                    branch.recover(self.args, self.challenges, CLI)
                process.run.assert_not_called()
                self.assertFalse(self.output.exists())

    def test_incomplete_grade_never_reaches_provider(self):
        self.interrupted()
        fixtures.write_fixture(self.work, self.trials[:14])
        with patch.object(branch.live, "cli_env", return_value=self.env), \
             patch.object(branch.branch_cleanup, "subprocess") as process:
            with self.assertRaises(RuntimeError):
                branch.recover(self.args, self.challenges, CLI)
            process.run.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_lost_reply_and_second_crash(self):
        self.interrupted()
        reduced = dict(self.retained, machine=["machine-left"])
        commands = []

        def driver(command, **kwargs):
            commands.append(command[1])
            if len(commands) == 1:
                fixtures.write_fixture(self.work, self.trials[:18], restart=16)
                return Namespace(returncode=-signal.SIGKILL, stdout=b"")
            self.trials[18]["details"].update(recovered=True, absent_reads=2)
            fixtures.write_fixture(self.work, self.trials, restart=16, again=19)
            return Namespace(stdout=branch.live._encode(dict(schema="tomo.grade-cleanup.v1",
                                                             cut=15, inventory_empty=True)))

        with patch.object(branch.live, "cli_env", return_value=self.env), \
             patch.object(branch.live, "inventory", side_effect=[self.retained]*3 + [reduced]*2 + [{}, {}]), \
             patch("time.sleep"), patch.object(branch.branch_cleanup, "subprocess") as process:
            process.run.side_effect = driver
            pending = branch.recover(self.args, self.challenges, CLI, disconnect=True)
            self.assertFalse(pending["published"])
            self.assertFalse(self.output.exists())
            with self.assertRaises(RuntimeError):
                branch.recover(self.args, self.challenges, CLI, disconnect=True)
            bundle = branch.recover(self.args, self.challenges, CLI)
        self.assertEqual(commands, ["--disconnect-seeded-removal", "--resume-seeded-cleanup"])
        self.assertEqual(bundle["grade_restart"], dict(first_event=16, generation=2,
                                                       resume=dict(first_event=19, generation=3)))
        self.assertEqual(branch.replay(bundle, CLI), bundle["summary"])
        self.assertEqual(branch.recover(self.args, self.challenges), bundle)
        for key, value in (("first_event", 20), ("generation", 2), ("generation", True)):
            changed = dict(bundle["grade_restart"], resume=dict(bundle["grade_restart"]["resume"],
                                                               **{key: value}))
            with self.assertRaises(RuntimeError):
                branch.replay(dict(bundle, grade_restart=changed), CLI)
        with self.assertRaises(RuntimeError):
            branch.replay(dict(bundle, schema=branch.RECOVERED), CLI)

    def test_uncertain_removal_never_reissues(self):
        self.interrupted()
        fixtures.write_fixture(self.work, self.trials[:18], restart=16)
        reduced = dict(self.retained, machine=["machine-left"])
        for reads in ([self.retained]*5, [reduced, self.retained],
                      [dict(reduced, machine=["machine-right"])], [dict(reduced, disk=[])]):
            with patch.object(branch.live, "cli_env", return_value=self.env), \
                 patch.object(branch.live, "inventory", side_effect=reads), \
                 patch("time.sleep"), patch.object(branch.branch_cleanup, "subprocess") as process:
                with self.assertRaises(RuntimeError):
                    branch.recover(self.args, self.challenges, CLI)
                process.run.assert_not_called()
                self.assertFalse(self.output.exists())

    def test_changed_pending_target_refused_before_inventory(self):
        self.interrupted()
        self.trials[17]["details"]["machine"] = "machine-left"
        fixtures.write_fixture(self.work, self.trials[:18], restart=16)
        with patch.object(branch.live, "cli_env", return_value=self.env), \
             patch.object(branch.branch_cleanup, "subprocess") as process:
            with self.assertRaisesRegex(RuntimeError, "wrong pending removal"):
                branch.recover(self.args, self.challenges, CLI)
            process.run.assert_not_called()
