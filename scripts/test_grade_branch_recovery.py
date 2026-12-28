"""Recover reviewer-challenged grading jobs and their publications."""
from argparse import Namespace
from contextlib import closing
import fcntl
import json
import signal
import sqlite3
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from infra import test_branch_grade as branch
from infra.test_live_crash import Inventory
from infra.test_active_grade import InventoryConflict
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

    def write_grade(self, events, *, again=None):
        fixtures.write_fixture(self.work, self.trials[:events], restart=16 if events >= 16 else None,
                               again=again, endpoint="http://lab:7400")

    def interrupted(self):
        self.digest = json.loads(self.request.read_bytes())["handoff_sha256"]
        self.work = self.job/"grade"
        (self.work/"report.json").write_bytes(b"")
        self.trials = fixtures.grade_inspection(self.digest, branch.SEED)
        self.write_grade(15)
        self.env = dict(VIRTAX_API="lab")
        attempt = branch.branch_cleanup.identity(self.job, self.request.read_bytes(), CLI, CLI, self.env)
        branch.live.publish(self.job, "attempt.json", attempt)
        self.retained = dict(machine=["machine-left", "machine-right"], disk=["disk-left", "disk-right"],
                             point=[], network=[])

    def test_check_grade_before_and_after_lost_removal_preserves_evidence(self):
        self.interrupted()
        reduced = dict(self.retained, machine=["machine-left"])
        for count, fence, reads in ((15, 1, [self.retained]*2), (18, 2, [self.retained, reduced, reduced])):
            self.write_grade(count)
            before = {p: p.read_bytes() for p in self.work.iterdir()}
            with self.subTest(events=count), patch.object(branch.live, "cli_env", return_value=self.env), \
                 patch.object(branch.live, "inventory", side_effect=reads) as inventory, \
                 patch("time.sleep"), patch.object(branch.branch_cleanup, "subprocess") as process:
                result = branch.recover(self.args, self.challenges, CLI, check_only=True)
                self.assertEqual(result["events"], count)
                self.assertEqual(result["generation"], fence)
                self.assertEqual(result["next_generation"], fence + 1)
                self.assertIs(result["pending_removal"], count == 18)
                self.assertEqual(result["inventory_reads"], len(reads))
                self.assertEqual(inventory.call_count, len(reads))
                self.assertIs(result["published"], False)
                process.run.assert_not_called()
                self.assertFalse(self.output.exists())
                self.assertEqual({p: p.read_bytes() for p in self.work.iterdir()}, before)

    def test_extra_disk_blocks_both_modes_until_exact_inventory_returns(self):
        self.interrupted()
        for count in (15, 18):
            self.write_grade(count)
            before = {p: p.read_bytes() for p in self.work.iterdir()}
            wanted = self.retained if count == 15 else dict(self.retained, machine=["machine-left"])
            extra = dict(wanted, disk=sorted(wanted["disk"] + ["sentinel"]))
            with self.subTest(count=count), patch.object(branch.live, "cli_env", return_value=self.env), \
                 patch.object(branch.live, "inventory", side_effect=[extra, extra, wanted, wanted]), \
                 patch.object(branch.branch_cleanup, "subprocess") as process:
                for check in (True, False):
                    with self.assertRaises(InventoryConflict):
                        branch.recover(self.args, self.challenges, CLI, check_only=check)
                result = branch.recover(self.args, self.challenges, CLI, check_only=True)
                self.assertEqual(result["events"], count)
                self.assertFalse(result["published"])
                self.assertFalse(self.output.exists())
                process.run.assert_not_called()
                self.assertEqual({p: p.read_bytes() for p in self.work.iterdir()}, before)

    def test_check_pending_removal_reads_fence_after_no_event_retry(self):
        self.interrupted()
        self.write_grade(18)
        with closing(sqlite3.connect(self.work/"native.sqlite")) as db:
            db.execute("UPDATE runs SET generation=3")
            db.commit()
        reduced = dict(self.retained, machine=["machine-left"])
        with patch.object(branch.live, "cli_env", return_value=self.env), \
             patch.object(branch.live, "inventory", side_effect=[reduced]*2), \
             patch.object(branch.branch_cleanup, "subprocess") as process:
            result = branch.recover(self.args, self.challenges, CLI, check_only=True)
            self.assertEqual((result["generation"], result["next_generation"]), (3, 4))
            process.run.assert_not_called()
            self.assertFalse(self.output.exists())

    def test_pending_removal_requires_original_dispatch_before_inventory(self):
        self.interrupted()
        for sql in ("DELETE FROM outbox WHERE seq=(SELECT MAX(seq) FROM outbox)",
                    "UPDATE outbox SET generation=1 WHERE seq=(SELECT MAX(seq) FROM outbox)",
                    "UPDATE commands SET state='pending' WHERE request='native/18/remove_machine'",
                    "UPDATE runs SET policy=zeroblob(32)"):
            self.write_grade(18)
            with closing(sqlite3.connect(self.work/"native.sqlite")) as db:
                self.assertEqual(db.execute(sql).rowcount, 1)
                db.commit()
            with self.subTest(query=sql), patch.object(branch.live, "cli_env", return_value=self.env), \
                 patch.object(branch.live, "inventory") as inventory, \
                 patch.object(branch.branch_cleanup, "subprocess") as process:
                with self.assertRaises((RuntimeError, ValueError)):
                    branch.recover(self.args, self.challenges, CLI)
                inventory.assert_not_called()
                process.run.assert_not_called()
                self.assertFalse(self.output.exists())

    def test_pending_removal_rechecks_fence_after_inventory(self):
        self.interrupted()
        reduced = dict(self.retained, machine=["machine-left"])
        for check_only in (False, True):
            self.write_grade(18)
            reads = 0

            def advance(env):
                nonlocal reads
                reads += 1
                if reads == 2:
                    with closing(sqlite3.connect(self.work/"native.sqlite")) as db:
                        db.execute("UPDATE runs SET generation=generation+1")
                        db.commit()
                return reduced

            with self.subTest(check_only=check_only), patch.object(branch.live, "cli_env", return_value=self.env), \
                 patch.object(branch.live, "inventory", side_effect=advance), \
                 patch.object(branch.branch_cleanup, "subprocess") as process:
                with self.assertRaises((RuntimeError, ValueError)):
                    branch.recover(self.args, self.challenges, CLI, check_only=check_only)
                self.assertEqual(reads, 2)
                process.run.assert_not_called()
                self.assertFalse(self.output.exists())

    def test_cleanup_cannot_publish_a_different_writer_than_admitted(self):
        self.interrupted()
        self.write_grade(18)
        reduced = dict(self.retained, machine=["machine-left"])

        def skipped_fence(command, **kwargs):
            self.assertEqual(command[1], "--resume-seeded-cleanup")
            self.trials[18]["details"].update(recovered=True, absent_reads=2)
            self.write_grade(28, again=19)
            with closing(sqlite3.connect(self.work/"native.sqlite")) as db:
                for table in ("runs", "native_events", "outbox"):
                    db.execute(f"UPDATE {table} SET generation=4 WHERE generation=3")
                db.commit()
            return Namespace(stdout=branch.live._encode(dict(schema="tomo.grade-cleanup.v1",
                                                             cut=15, inventory_empty=True)))

        with patch.object(branch.live, "cli_env", return_value=self.env), \
             patch.object(branch.live, "inventory", side_effect=[reduced]*2 + [{}, {}]), \
             patch.object(branch.branch_cleanup, "subprocess") as process:
            process.run.side_effect = skipped_fence
            with self.assertRaisesRegex(RuntimeError, "unexpected writer generation"):
                branch.recover(self.args, self.challenges, CLI)
            process.run.assert_called_once()
            self.assertFalse(self.output.exists())

    def test_pending_removal_checks_phase_through_delayed_absence(self):
        self.interrupted()
        self.write_grade(18)

        def listing(left, right=None):
            view = Inventory()
            view.update(self.retained)
            if right is None:
                view["machine"] = ["machine-left"]
            else:
                view.machine_phases["machine-right"] = right
            view.machine_phases["machine-left"] = left
            return view

        running = listing("running")
        stopped = listing("stopped")
        prior = listing("running", "stopped")
        hidden = dict(running)
        cases = {
            "changed": [running, stopped],
            "stopped": [stopped, stopped],
            "visibility lost": [running, hidden],
            "early stopped": [listing("stopped", "stopped"), running, running],
            "unconfirmed stop": [listing("running", "running"), running, running],
            "visibility changed during delay": [prior, hidden, hidden],
        }
        for reason, reads in cases.items():
            with self.subTest(reason=reason), patch.object(branch.live, "cli_env", return_value=self.env), \
                 patch.object(branch.live, "inventory", side_effect=reads), patch("time.sleep"), \
                 patch.object(branch.branch_cleanup, "subprocess") as process:
                with self.assertRaises(RuntimeError):
                    branch.recover(self.args, self.challenges, CLI)
                process.run.assert_not_called()
                self.assertFalse(self.output.exists())
        with patch.object(branch.live, "cli_env", return_value=self.env), \
             patch.object(branch.live, "inventory", side_effect=[prior, running, running]), \
             patch("time.sleep"), patch.object(branch.branch_cleanup, "subprocess") as process:
            result = branch.recover(self.args, self.challenges, CLI, check_only=True)
            self.assertEqual(result["inventory_reads"], 3)
            process.run.assert_not_called()
            self.assertFalse(self.output.exists())

    def test_check_pending_removal_refuses_reappearance(self):
        self.interrupted()
        self.write_grade(18)
        reduced = dict(self.retained, machine=["machine-left"])
        with patch.object(branch.live, "cli_env", return_value=self.env), \
             patch.object(branch.live, "inventory", side_effect=[reduced, self.retained]), \
             patch.object(branch.branch_cleanup, "subprocess") as process:
            with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
                branch.recover(self.args, self.challenges, CLI, check_only=True)
            process.run.assert_not_called()
            self.assertFalse(self.output.exists())

    def test_active_cleanup_and_offline_retry(self):
        self.interrupted()

        def cleanup(command, **kwargs):
            self.assertEqual(command, [CLI, "--recover-seeded-grade"])
            self.assertEqual(json.loads(kwargs["input"]), dict(token=fixtures.TOKEN,
                             seed=branch.SEED, handoff_sha256=self.digest))
            self.write_grade(28)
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
        self.write_grade(14)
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
                self.write_grade(18)
                return Namespace(returncode=-signal.SIGKILL, stdout=b"")
            self.trials[18]["details"].update(recovered=True, absent_reads=2)
            self.write_grade(28, again=19)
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
        self.write_grade(18)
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
        self.write_grade(18)
        with patch.object(branch.live, "cli_env", return_value=self.env), \
             patch.object(branch.branch_cleanup, "subprocess") as process:
            with self.assertRaisesRegex(RuntimeError, "wrong pending removal"):
                branch.recover(self.args, self.challenges, CLI)
            process.run.assert_not_called()
