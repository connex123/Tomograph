"""Resume both sibling pairs with real private journals and a simulated provider."""
from argparse import Namespace
from contextlib import closing
from copy import deepcopy
import fcntl
import io
import json
import os
from pathlib import Path
import signal
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from infra import test_branch_grade as branch
from infra.test_live_crash import Inventory
import test_check_native_ledger as fixtures
from test_grade_flow import CLI


class CaptureRecovery(unittest.TestCase):
    stage, cut, schema = "branch", 56, branch.RESUMED
    secrets = (bytes(range(32)), bytes(range(32, 64)))

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.args = Namespace(root=self.root, live_disposable=CLI, scanner=CLI, worker=CLI, grader=CLI,
                              worker_sha256="cd"*32, scanner_sha256="ab"*32,
                              resume_capture=None, interrupt_capture=self.stage == "branch",
                              interrupt_scan=self.stage == "scan", retire_inspector=False,
                              interrupt_inspection=self.stage == "inspection", interrupt_grade=False)
        self.empty = dict(machine=[], disk=[], point=[], network=[])
        self.inventory = self.empty
        self.commands = []
        self.env = dict(VIRTAX_API="lab")
        for guard in (patch.object(branch.live, "inventory", side_effect=lambda env: self.inventory),
                      patch.object(branch.live, "cli_env", return_value=self.env),
                      patch.object(branch.live, "execute", side_effect=self.grade),
                      patch.object(branch.branch_capture, "subprocess", Namespace(run=self.driver, PIPE=-1))):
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
        self.args.retire_inspector = self.stage == "scan"
        for path in (self.root/"native.lock", self.job/"positive/report.json", self.job/"positive/driver.log"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def driver(self, command, *, cwd, input, stdout, **kwargs):
        flag = command[1]
        self.commands.append(flag)
        tamper = cwd.name == "negative"
        self.assertEqual(input, self.secrets[int(tamper)])
        with patch.object(fixtures, "TOKEN", ("2" if tamper else "1")*32):
            fixture = fixtures.unfinished_branch if self.stage == "scan" else fixtures.branch_inspection
            rows = fixture(tamper, input)
            retirement = flag.split("-")[-2] == "retirement"
            if retirement:
                self.assertEqual(self.stage, "scan")
                self.assertEqual(kwargs["timeout"], 1300)
                prior = (cwd/"lab.jsonl").read_bytes().splitlines()
                source = len(prior)
                transitions = [i for i, line in enumerate(prior, 1)
                               if json.loads(line)["details"].get("recovered")]
                if source != 68:
                    transitions.append(source+1)
                for event in transitions:
                    if event == 71:
                        rows[event-1]["details"].update(recovered=True, stopped_reads=2)
                    elif event != 74:
                        rows[event-1]["details"].update(recovered=True, absent_reads=2)
                again = transitions[0] if transitions else None
                more = tuple(transitions[1:])
                if flag.startswith(("--interrupt-", "--disconnect-")):
                    count = {"--disconnect-stop-retirement": 70, "--interrupt-retirement": 73, "--disconnect-retirement": 72,
                             "--disconnect-disk-retirement": 74, "--disconnect-left-retirement": 76,
                             "--disconnect-boot-retirement": 78}[flag.rsplit("-", 1)[0]]
                    fixtures.write_fixture(cwd, rows[:count], restart=69, again=again, more=more,
                                           endpoint="http://lab:7400")
                    for op in (74, 76, 78):
                        if source < op <= count:
                            self.inventory["disk"].remove(rows[op-1]["details"]["id"])
                    machine = rows[67]["details"]["machine"]
                    if count == 70:
                        observed = Inventory()
                        observed.update(self.inventory)
                        observed.machine_phases = dict.fromkeys(observed["machine"], "running")
                        observed.machine_phases[machine] = "stopped"
                        self.inventory = observed
                    elif source in (68, 70):
                        self.inventory = dict(self.inventory)
                        self.inventory["machine"].remove(machine)
                    return Namespace(returncode=-signal.SIGKILL)
            elif flag.startswith("--interrupt-projection-"):
                self.assertEqual(self.stage, "inspection")
            else:
                self.assertEqual(flag.split("-")[-2], self.stage)
            if flag.startswith("--resume-scan-"):
                self.assertEqual(kwargs["timeout"], 1300)
            if flag.startswith("--interrupt-"):
                prefix = rows[:self.cut]
                fixtures.write_fixture(cwd, prefix, endpoint=f'http://{self.env["VIRTAX_API"]}:7400')
                if flag.startswith("--interrupt-projection-"):
                    log = cwd/"lab.jsonl"
                    lines = log.read_bytes().splitlines(keepends=True)
                    size = (len(lines[-1]) - 1) // 2 if tamper else 0
                    log.write_bytes(b"".join(lines[:-1]) + lines[-1][:size])
                points = branch.details(prefix, "point_ready")
                self.inventory = dict(machine=sorted(r["machine"] for r in branch.details(prefix, "running")),
                                      disk=sorted(r["disk"] for r in branch.details(prefix, "disk_ready")),
                                      point=sorted(r["point"] for r in points), network=[])
                return Namespace(returncode=-signal.SIGKILL)
            if flag.startswith("--refuse-"):
                self.assertEqual(flag, "--refuse-inspection-" + ("tamper" if tamper else "grade"))
                self.assertEqual(kwargs["stderr"], -1)
                self.advance_fence(cwd)
                if getattr(self, "change", None):
                    self.change(cwd, stdout)
                return Namespace(returncode=1, stderr=getattr(self, "refusal_message",
                                 b"live: injected inspector admission refusal\n"))
            if getattr(self, "refuse", False):
                # Native::open took the fence but guest admission wrote no events.
                self.advance_fence(cwd)
                return Namespace(returncode=1)
            if getattr(self, "mismatch", False):
                branch.details(rows, "file_check")[1]["files"]["right"]["bytes_read"] += 1
            start = self.cut + 1
            if not retirement:
                again = start if getattr(self, "retry", False) else None
                more = ()
            fixtures.write_fixture(cwd, rows, restart=start, again=again, more=more)
            if retirement and getattr(self, "skip_fence", False):
                with closing(sqlite3.connect(cwd/"native.sqlite")) as db:
                    for table in ("runs", "native_events", "outbox"):
                        db.execute(f"UPDATE {table} SET generation=4 WHERE generation=3")
                    db.commit()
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
        args.interrupt_inspection = args.interrupt_capture = args.interrupt_scan = args.retire_inspector = False
        return branch.run(args, self.secrets)

    def inject(self):
        args = deepcopy(self.args)
        args.refuse_inspection = True
        args.interrupt_inspection = args.interrupt_capture = args.interrupt_scan = args.retire_inspector = False
        return branch.run(args, self.secrets)

    def test_retirement_only_for_unfinished_scan(self):
        self.args.retire_inspector = not self.args.retire_inspector
        with self.assertRaisesRegex(RuntimeError, "retire-inspector"):
            branch.run(self.args, self.secrets)
        self.assertEqual(len(self.commands), 1)
        self.assertFalse((self.job/"positive/resume.log").exists())

    def test_refusal_requires_first_inspection_restart(self):
        if self.stage == "inspection":
            self.advance_fence(self.job/"positive")
        with self.assertRaisesRegex(RuntimeError, "requires first inspection restart"):
            self.inject()
        self.assertEqual(len(self.commands), 1)

    def test_refused_admission_then_retry_on_each_fork(self):
        count = self.cut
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
                self.args.interrupt_inspection = self.args.interrupt_capture = self.args.interrupt_scan = False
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
        self.args.interrupt_capture = self.args.interrupt_inspection = self.args.interrupt_scan = False
        bundle = branch.run(self.args, self.secrets)
        self.assertEqual(bundle["schema"], self.schema)
        stage = self.stage
        self.assertEqual(self.commands, [f"--interrupt-{stage}-grade", f"--resume-{stage}-grade",
                                         f"--interrupt-{stage}-tamper", f"--resume-{stage}-tamper",
                                         "--live-seeded-grade"])
        self.assertEqual(branch.replay(bundle, CLI), bundle["summary"])
        self.args.recover = self.job.name
        self.assertEqual(branch.recover(self.args, self.secrets), bundle)
        with self.assertRaisesRegex(RuntimeError, "already reserved"):
            branch.run(self.args, self.secrets)
        for name in ("positive", "negative"):
            self.assertEqual(bundle[name][self.cut]["writer_generation"], 2)
            changed = deepcopy(bundle)
            changed[name][self.cut]["writer_generation"] = 3
            with self.assertRaisesRegex(RuntimeError, "identity mismatch"):
                branch.replay(changed, CLI)

    def test_fresh_job_rejects_lock_that_resume_would_refuse(self):
        lock = self.root/"native.lock"
        self.args.resume_capture = None
        self.args.retire_inspector = False
        self.inventory = self.empty
        lock.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, "invalid private file"):
            branch.run(self.args, self.secrets)
        lock.chmod(0o600)
        os.link(lock, self.root/"lock-alias")
        with self.assertRaisesRegex(RuntimeError, "invalid private file"):
            branch.run(self.args, self.secrets)
        self.assertEqual(list(self.root.glob("branch-*")), [self.job])
        self.assertEqual(len(self.commands), 1)

    def test_report_changed_during_inventory_blocks_dispatch(self):
        report = self.job/"positive/report.json"
        for change in ("write", "unlink"):
            with self.subTest(change=change):
                report.write_bytes(b"")

                def drift(env):
                    if change == "write":
                        report.write_bytes(b"unexpected result")
                    else:
                        report.unlink(missing_ok=True)
                    return self.inventory

                with patch.object(branch.live, "inventory", side_effect=drift):
                    with self.assertRaises((RuntimeError, FileNotFoundError)):
                        branch.run(self.args, self.secrets)
                self.assertEqual(report.exists(), change == "write")
                self.assertEqual(len(self.commands), 1)
                self.assertFalse((self.job/"positive/resume.log").exists())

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
    stage, cut, schema = "inspection", 69, branch.INSPECTED

    def repair(self, **flags):
        args = deepcopy(self.args)
        args.interrupt_inspection = False
        args.repair_inspection_log = True
        vars(args).update(flags)
        return branch.run(args, self.secrets)

    def test_interrupt_grade_conflicts_before_dispatch(self):
        self.args.interrupt_inspection = False
        self.args.interrupt_grade = True
        for name in ("interrupt_capture", "interrupt_scan", "interrupt_inspection", "interrupt_projection",
                     "interrupt_retirement", "disconnect_inspector", "disconnect_disk", "interrupt_repair", "check_only", "refuse_inspection",
                     "retire_inspector", "repair_inspection_log", "disconnect_removal"):
            args = deepcopy(self.args)
            setattr(args, name, "after-sync" if name == "interrupt_repair" else True)
            with self.subTest(flag=name), self.assertRaisesRegex(RuntimeError, "grade interruption"):
                branch.run(args, self.secrets)
        self.assertEqual(len(self.commands), 1)
        self.assertFalse((self.job/"request.json").exists())

    def test_plain_resume_cli_can_interrupt_grade_and_recover(self):
        self.assertEqual(branch.run(self.args, self.secrets)["arm"], "negative")
        argv = ["test_branch_grade.py", "--resume-capture", self.job.name, "--interrupt-grade",
                "--review-stdin", "--root", str(self.root), "--grader", str(CLI),
                "--live-disposable", str(CLI), "--worker", str(CLI), "--scanner", str(CLI),
                "--worker-sha256", self.args.worker_sha256, "--scanner-sha256", self.args.scanner_sha256]
        stream = Namespace(buffer=io.BytesIO(b"".join(self.secrets)))
        previous = os.umask(0o077)
        self.addCleanup(os.umask, previous)

        def interrupt(work, binary, lock, env, payload):
            self.assertEqual(self.commands[-1], "--resume-inspection-tamper")
            self.assertEqual((self.job/"request.json").read_bytes(), payload)
            rows = fixtures.grade_inspection(json.loads(payload)["handoff_sha256"], branch.SEED)
            fixtures.write_fixture(work, rows[:15], endpoint="http://lab:7400")
            (work/"report.json").touch(mode=0o600)

        with patch.dict(os.environ, VIRTAX_API="http://lab:7400", VIRTAX_API_KEY="fixture"), \
             patch.object(branch.sys, "stdin", stream), patch.object(branch.sys, "stderr", io.StringIO()), \
             patch.object(branch.branch_cleanup, "interrupt", side_effect=interrupt) as drill:
            for flag in ("--interrupt-projection", "--check-only", "--repair-inspection-log",
                         "--retire-inspector", "--refuse-inspection"):
                with self.subTest(flag=flag), patch.object(branch.sys, "argv", argv + [flag]), \
                     self.assertRaises(SystemExit) as failed:
                    branch.main()
                self.assertEqual(failed.exception.code, 2)
            drill.assert_not_called()
            self.assertEqual(stream.buffer.tell(), 0)
            with patch.object(branch.sys, "argv", argv), patch.object(branch.sys, "stdout", io.StringIO()) as out:
                branch.main()
            self.assertEqual(json.loads(out.getvalue()), dict(schema="tomo.branch-interrupted.v1", published=False))
            drill.assert_called_once()
        self.assertFalse((self.job/"bundle.json").exists())
        self.args.recover = self.job.name
        self.inventory = dict(machine=["machine-left", "machine-right"], disk=["disk-left", "disk-right"],
                              point=[], network=[])
        check = branch.recover(self.args, self.secrets, CLI, check_only=True)
        self.assertEqual((check["events"], check["generation"]), (15, 1))

    def test_projection_drill_reports_exact_gap_before_either_repair(self):
        self.args.resume_capture = None
        self.inventory = self.empty
        self.args.interrupt_inspection = False
        self.args.interrupt_projection = True
        for name in ("positive", "negative"):
            result = branch.run(self.args, self.secrets)
            if name == "positive":
                self.job = next(j for j in self.root.glob("branch-*") if j != self.job)
                self.args.resume_capture = self.job.name
            self.assertEqual(result["arm"], name)
            self.assertFalse(result["published"])
            self.assertGreater(result["missing_bytes"], 1)
            with self.assertRaises(ValueError):
                branch.ledger.branch_snapshot(self.job/name)
            fixed = self.repair(interrupt_projection=False)
            self.assertEqual(fixed["appended_bytes"], result["missing_bytes"])
        self.args.interrupt_projection = False
        bundle = branch.run(self.args, self.secrets)
        self.assertEqual(branch.replay(bundle, CLI), bundle["summary"])

    def test_projection_rejects_busy_ledger_and_replaced_log(self):
        path = self.job/"positive"
        log = path/"lab.jsonl"
        raw = log.read_bytes()[:-1]
        log.write_bytes(raw)
        with (path/"native.sqlite").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH)
            with self.assertRaises(BlockingIOError):
                self.repair()

        def replace(env):
            if not (path/"old").exists():
                log.rename(path/"old")
                log.touch(mode=0o600)
                log.write_bytes(raw)
            return self.inventory

        with patch.object(branch.live, "inventory", side_effect=replace), self.assertRaises(ValueError):
            self.repair()
        self.assertEqual(log.read_bytes(), raw)
        self.assertEqual((path/"old").read_bytes(), raw)

    def test_repair_missing_and_torn_inspection_then_resume_both_arms(self):
        for name in ("positive", "negative"):
            path = self.job/name
            log = path/"lab.jsonl"
            original = log.read_bytes()
            lines = original.splitlines(keepends=True)
            end = len(lines[-1]) if name == "positive" else len(lines[-1]) // 2
            interrupted = original[:-end]
            log.write_bytes(interrupted)
            before = self.commands.copy()
            with self.assertRaises(ValueError):
                branch.run(self.args, self.secrets)
            with self.assertRaises(ValueError):
                self.check()

            observed = iter([interrupted, interrupted, original, original])

            def observe(env):
                self.assertEqual(log.read_bytes(), next(observed))
                return self.inventory

            with patch.object(branch.live, "inventory", side_effect=observe) as reads:
                result = self.repair()
            self.assertEqual(reads.call_count, 4)
            self.assertEqual(result['inventory_reads'], 4)
            self.assertEqual(result["arm"], name)
            self.assertEqual((result["events"], result["generation"]), (69, 1))
            self.assertFalse(result["published"])
            self.assertEqual(result["appended_bytes"], end)
            self.assertEqual(log.read_bytes(), original)
            self.assertEqual(self.repair()["appended_bytes"], 0)
            self.assertEqual(log.read_bytes(), original)
            self.assertEqual(self.check()["next_generation"], 2)
            self.assertEqual(self.commands, before)
            self.assertFalse((path/"resume.log").exists())
            self.assertFalse((self.job/"request.json").exists())
            self.args.interrupt_inspection = name == "positive"
            bundle = branch.run(self.args, self.secrets)
        self.assertEqual(branch.replay(bundle, CLI), bundle["summary"])

    def test_repair_requires_exact_prefix_and_first_writer(self):
        path = self.job/"positive"
        log = path/"lab.jsonl"
        original = log.read_bytes()
        lines = original.splitlines(keepends=True)
        for bad in (b"".join(lines[:-2]), b"!" + original[1:-1], original[:-3] + b"!",
                    original + b"x", original + lines[-1]):
            with self.subTest(size=len(bad)):
                log.write_bytes(bad)
                with self.assertRaises((RuntimeError, ValueError)):
                    self.repair()
                self.assertEqual(log.read_bytes(), bad)
        log.write_bytes(original[:-1])
        self.advance_fence(path)
        with self.assertRaises((RuntimeError, ValueError)):
            self.repair()
        self.assertEqual(log.read_bytes(), original[:-1])
        self.assertEqual(len(self.commands), 1)

    def test_repair_conflicts_and_inventory_drift_leave_log_untouched(self):
        log = self.job/"positive/lab.jsonl"
        interrupted = log.read_bytes()[:-1]
        log.write_bytes(interrupted)
        for flag in ("check_only", "interrupt_inspection", "refuse_inspection",
                     "retire_inspector", "interrupt_grade"):
            with self.subTest(flag=flag), self.assertRaises(RuntimeError):
                self.repair(**{flag: True})
        with patch.object(branch.live, "inventory", side_effect=[self.inventory, self.empty]):
            with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
                self.repair()
        self.assertEqual(log.read_bytes(), interrupted)
        self.assertEqual(len(self.commands), 1)
        self.assertFalse((self.job/"request.json").exists())

    def test_repair_rechecks_report_before_append(self):
        path = self.job/"positive"
        log = path/"lab.jsonl"
        interrupted = log.read_bytes()[:-1]
        log.write_bytes(interrupted)

        def drift(env):
            (path/"report.json").write_bytes(b"unexpected")
            return self.inventory

        with patch.object(branch.live, "inventory", side_effect=drift):
            with self.assertRaises(RuntimeError):
                self.repair()
        self.assertEqual(log.read_bytes(), interrupted)
        self.assertEqual(len(self.commands), 1)

    def test_repair_refuses_unbound_native_policy(self):
        path = self.job/"positive"
        log = path/"lab.jsonl"
        interrupted = log.read_bytes()[:-1]
        log.write_bytes(interrupted)
        with closing(sqlite3.connect(path/"native.sqlite")) as db:
            db.execute("UPDATE runs SET policy=?", (b"x"*32,))
            db.commit()
        with self.assertRaises((RuntimeError, ValueError)):
            self.repair()
        self.assertEqual(log.read_bytes(), interrupted)
        self.assertEqual(len(self.commands), 1)

    def test_repair_process_death_releases_locks_and_preserves_exact_prefix(self):
        path = self.job/"positive"
        log = path/"lab.jsonl"
        original = log.read_bytes()
        before = original[:-101]
        for cut in ("partial", "before-sync", "after-sync"):
            with self.subTest(cut=cut):
                log.write_bytes(before)
                pid = os.fork()
                if pid == 0:
                    try:
                        self.repair(interrupt_repair=cut)
                    finally:
                        os._exit(1)
                _, status = os.waitpid(pid, 0)
                self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGKILL)
                remaining = 51 if cut == "partial" else 0
                self.assertEqual(log.read_bytes(), original[:len(original)-remaining])
                self.assertFalse((self.job/"request.json").exists())
                with patch.object(os, "fsync", wraps=os.fsync) as sync:
                    result = self.repair()
                    sync.assert_called_once()
                self.assertEqual(result["appended_bytes"], remaining)
                self.assertEqual(result["generation"], 1)
                self.assertEqual(log.read_bytes(), original)
                self.assertEqual(self.repair()["appended_bytes"], 0)
                self.assertEqual(self.check()["next_generation"], 2)

    def test_repair_drill_needs_explicit_repair_and_missing_bytes(self):
        with patch.object(os, "kill") as kill:
            args = deepcopy(self.args)
            args.interrupt_inspection = False
            args.interrupt_repair = "partial"
            with self.assertRaises(RuntimeError):
                branch.run(args, self.secrets)
            with self.assertRaises(ValueError):
                self.repair(interrupt_repair="partial")
            with self.assertRaises(RuntimeError):
                self.repair(interrupt_repair="other")
            kill.assert_not_called()

    def test_repair_post_sync_drift_withholds_success_and_preserves_append(self):
        path = self.job/"positive"
        log = path/"lab.jsonl"
        original = log.read_bytes()
        log.write_bytes(original[:-10])
        with patch.object(branch.live, "inventory", side_effect=[self.inventory]*2 + [self.empty]):
            with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
                self.repair()
        self.assertEqual(log.read_bytes(), original)
        self.assertEqual(self.repair()["appended_bytes"], 0)
        calls = 0

        def drift(env):
            nonlocal calls
            calls += 1
            if calls == 4:
                with closing(sqlite3.connect(path/"native.sqlite")) as db:
                    db.execute("UPDATE runs SET policy=?", (b"x"*32,))
                    db.commit()
            return self.inventory

        with patch.object(branch.live, "inventory", side_effect=drift), self.assertRaises(ValueError):
            self.repair()
        self.assertEqual(calls, 4)
        self.assertEqual(log.read_bytes(), original)
        self.assertFalse((self.job/"request.json").exists())

    def test_repair_retries_failed_sync_without_duplicating_tail(self):
        log = self.job/"positive/lab.jsonl"
        original = log.read_bytes()
        log.write_bytes(original[:-8])
        with patch.object(os, "fsync", side_effect=OSError("failed log sync")):
            with self.assertRaisesRegex(OSError, "failed log sync"):
                self.repair()
        self.assertEqual(log.read_bytes(), original)
        with patch.object(os, "fsync", wraps=os.fsync) as sync:
            self.assertEqual(self.repair()["appended_bytes"], 0)
            sync.assert_called_once()
        self.assertEqual(log.read_bytes(), original)
        self.assertEqual(len(self.commands), 1)
        self.assertFalse((self.job/"request.json").exists())

    def test_injected_refusal_and_retry_on_both_arms(self):
        for name in ("positive", "negative"):
            path = self.job/name
            original = (path/"lab.jsonl").read_bytes()
            self.assertEqual(self.inject(), dict(schema="tomo.inspection-refused.v1", arm=name,
                             events=69, generation=2, next_generation=3, inventory_reads=4,
                             challenge_replies_verified=8, published=False))
            self.assertEqual((path/"lab.jsonl").read_bytes(), original)
            self.assertEqual((path/"report.json").read_bytes(), b"")
            self.assertFalse((self.job/"request.json").exists())
            self.assertEqual(self.check()["next_generation"], 3)
            with self.assertRaisesRegex(RuntimeError, "requires first inspection restart"):
                self.inject()
            self.retry = True
            self.args.interrupt_inspection = name == "positive"
            bundle = branch.run(self.args, self.secrets)
        self.assertEqual(self.commands, ["--interrupt-inspection-grade", "--refuse-inspection-grade",
                         "--resume-inspection-grade", "--interrupt-inspection-tamper",
                         "--refuse-inspection-tamper", "--resume-inspection-tamper", "--live-seeded-grade"])
        for name in ("positive", "negative"):
            self.assertEqual(bundle[name][69]["writer_generation"], 3)
        self.assertEqual(branch.replay(bundle, CLI), bundle["summary"])
        self.args.recover = self.job.name
        self.assertEqual(branch.recover(self.args, self.secrets), bundle)

    def assert_quarantined(self):
        with self.assertRaisesRegex(RuntimeError, "uncertain or changed admission refusal"):
            branch.run(self.args, self.secrets)
        self.assertEqual(len(self.commands), 2)
        self.assertFalse((self.job/"negative").exists())
        self.assertFalse((self.job/"request.json").exists())

    def test_unknown_failure_after_fence_blocks_retry(self):
        self.refusal_message = b"live: inspector unavailable\n"
        with self.assertRaisesRegex(RuntimeError, "unexpected admission outcome"):
            self.inject()
        self.assert_quarantined()

    def test_fence_drift_during_refusal_blocks_retry(self):
        self.change = lambda cwd, stdout: self.advance_fence(cwd)
        with self.assertRaisesRegex(RuntimeError, "capture changed"):
            self.inject()
        self.assert_quarantined()

    def test_inventory_drift_after_refusal_blocks_retry(self):
        with patch.object(branch.live, "inventory", side_effect=[self.inventory]*3 + [self.empty]):
            with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
                self.inject()
        self.assert_quarantined()

    def test_stale_confirmation_blocks_retry(self):
        self.inject()
        self.advance_fence(self.job/"positive")
        self.assert_quarantined()

    def test_unexpected_output_blocks_confirmation(self):
        self.change = lambda cwd, stdout: stdout.write(b"unexpected report")
        with self.assertRaisesRegex(RuntimeError, "report changed"):
            self.inject()
        self.assertFalse((self.job/"positive"/branch.branch_capture.CONFIRMED).exists())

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


class UnfinishedScanRecovery(CaptureRecovery):
    stage, cut, schema = "scan", 68, branch.REPLACED

    def test_check_never_retires(self):
        self.assertEqual(self.check()["events"], 68)
        self.args.interrupt_scan = False
        self.args.check_only = True
        with self.assertRaisesRegex(RuntimeError, "retirement requires"):
            branch.run(self.args, self.secrets)
        self.assertEqual(self.commands, ["--interrupt-scan-grade"])

    def test_only_replacement_copies_supply_the_grade(self):
        branch.run(self.args, self.secrets)
        self.args.interrupt_scan = False
        bundle = branch.run(self.args, self.secrets)
        handoff, _ = branch.admit(bundle["positive"], bundle["negative"], CLI)
        for arm in ("positive", "negative"):
            rows = bundle[arm]
            self.assertEqual(len(rows), 162)
            self.assertEqual(rows[68]["action"], "scan_abandoned")
            self.assertEqual([i for i, r in enumerate(rows, 1) if r["action"] == "file_check"], [92, 105])
            changed = deepcopy(bundle)
            changed[arm][68]["details"]["machine"] = branch.details(rows, "running")[0]["machine"]
            with self.assertRaises(ValueError):
                branch.replay(changed, CLI)
            changed = deepcopy(bundle)
            del changed[arm][68]["writer_generation"]
            with self.assertRaisesRegex(RuntimeError, "invalid branch restart"):
                branch.replay(changed, CLI)
        rows = bundle["positive"]
        for side in ("left", "right"):
            copies = handoff["bindings"][side]["copies"]
            self.assertNotIn(rows[67]["details"][side], copies)
            self.assertEqual(copies, [rows[i]["details"][side] for i in (90, 103)])
        changed = deepcopy(bundle)
        changed["schema"] = branch.INSPECTED
        with self.assertRaisesRegex(RuntimeError, "invalid resumed capture"):
            branch.replay(changed, CLI)

    def test_missing_retained_copy_blocks_retirement(self):
        self.inventory["disk"].pop()
        with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
            branch.run(self.args, self.secrets)
        self.assertEqual(self.commands, ["--interrupt-scan-grade"])
        self.assertFalse((self.job/"request.json").exists())

    def disconnect(self, disk=False):
        args = deepcopy(self.args)
        args.interrupt_scan = False
        args.disconnect_inspector = not disk
        args.disconnect_disk = disk
        return branch.run(args, self.secrets)

    def test_lost_stop_alone_and_before_all_removals(self):
        self.exercise_removals((70,), (70, 72, 74, 76, 78))

    def test_consecutive_lost_vm_and_disk_replies(self):
        self.exercise_removals((72, 74, 76, 78), (72, 76, 78))

    def test_lost_left_and_boot_replies_after_ordinary_deletions(self):
        self.exercise_removals((76,), (78,))

    def exercise_removals(self, positive, negative):
        schedules = {"positive": positive, "negative": negative}
        for name, cuts in schedules.items():
            log = self.job/name/"lab.jsonl"
            for generation, op in enumerate(cuts, 2):
                original = log.read_bytes()
                old = deepcopy(dict(self.inventory))
                args = deepcopy(self.args)
                args.interrupt_scan = False
                flag = next(k for k, (cut, _) in branch.RETIREMENT_CUTS.items() if cut == op)
                setattr(args, flag, True)
                result = branch.run(args, self.secrets)
                self.assertEqual((result["arm"], result["events"], result["generation"]),
                                 (name, op, generation))
                self.assertEqual(self.check()["next_generation"], generation+1)
                pending = log.read_bytes()
                self.assertTrue(pending.startswith(original))
                with self.assertRaisesRegex(RuntimeError, "requires an unfinished scan"):
                    branch.run(args, self.secrets)
                if op == 70:
                    self.assertEqual(self.inventory, old)
                    old = deepcopy(self.inventory)
                    old.machine_phases = dict.fromkeys(old["machine"], "running")
                with patch.object(branch.live, "inventory", side_effect=[self.inventory, old]):
                    with self.assertRaisesRegex(RuntimeError, "phase mismatch" if op == 70 else "inventory mismatch"):
                        branch.run(self.args, self.secrets)
                self.assertEqual(log.read_bytes(), pending)
                self.assertFalse((self.job/"request.json").exists())
            self.args.interrupt_scan = name == "positive"
            bundle = branch.run(self.args, self.secrets)
            self.assertTrue(log.read_bytes().startswith(pending))
        self.assertEqual(bundle["schema"], branch.STOP_RECONCILED if 70 in positive+negative else branch.RETIREMENT_CHAIN)
        self.assertEqual(branch.replay(bundle, CLI), bundle["summary"])
        for name, cuts in schedules.items():
            rows = bundle[name]
            self.assertEqual(branch.restart_indices(rows), (68, *cuts))
            for generation, op in enumerate(cuts, 3):
                self.assertEqual(rows[op]["writer_generation"], generation)
                reads = {"stopped_reads": 2} if op == 70 else {"absent_reads": 2}
                self.assertEqual(rows[op]["details"], dict(rows[op-1]["details"], recovered=True, **reads))
                changed = deepcopy(bundle)
                del changed[name][op]["writer_generation"]
                with self.assertRaises((RuntimeError, ValueError)):
                    branch.replay(changed, CLI)

    def test_lost_disk_reply_reconciles_only_the_right_copy(self):
        for name in ("positive", "negative"):
            log = self.job/name/"lab.jsonl"
            original = log.read_bytes()
            old = deepcopy(self.inventory)
            result = self.disconnect(disk=True)
            self.assertEqual((result["arm"], result["events"], result["generation"]), (name, 74, 2))
            pending = log.read_bytes()
            self.assertTrue(pending.startswith(original))
            self.assertEqual(self.check()["next_generation"], 3)
            with self.assertRaisesRegex(RuntimeError, "requires an unfinished scan"):
                self.disconnect(disk=True)
            current = self.inventory
            for wrong in (dict(current, disk=old["disk"]), dict(current, machine=old["machine"]),
                          dict(current, disk=current["disk"][:-1])):
                with patch.object(branch.live, "inventory", side_effect=[current, wrong]):
                    with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
                        branch.run(self.args, self.secrets)
            self.assertEqual(log.read_bytes(), pending)
            self.assertFalse((self.job/"request.json").exists())
            self.args.interrupt_scan = name == "positive"
            bundle = branch.run(self.args, self.secrets)
            self.assertTrue(log.read_bytes().startswith(pending))
        self.assertEqual(bundle["schema"], branch.DISK_RECONCILED)
        self.assertEqual(branch.replay(bundle, CLI), bundle["summary"])
        for name in ("positive", "negative"):
            rows = bundle[name]
            self.assertEqual(branch.restart_indices(rows), (68, 74))
            self.assertEqual(rows[74]["details"], dict(id=rows[67]["details"]["right"],
                             operation=74, recovered=True, absent_reads=2))
            for field, value in (("absent_reads", 1), ("recovered", False), ("id", rows[67]["details"]["left"])):
                changed = deepcopy(bundle)
                changed[name][74]["details"][field] = value
                with self.assertRaises((RuntimeError, ValueError)):
                    branch.replay(changed, CLI)
        with self.assertRaisesRegex(RuntimeError, "invalid resumed capture"):
            branch.replay(dict(bundle, schema=branch.RECONCILED_INSPECTOR), CLI)

    def test_lost_inspector_reply_closes_original_dispatch_on_each_fork(self):
        for name in ("positive", "negative"):
            path = self.job/name
            log = path/"lab.jsonl"
            start = log.read_bytes()
            old = self.inventory["machine"].copy()
            disks = self.inventory["disk"].copy()
            result = self.disconnect()
            self.assertEqual((result["arm"], result["events"], result["generation"]), (name, 72, 2))
            pending = log.read_bytes()
            self.assertTrue(pending.startswith(start))
            self.assertEqual(self.inventory["disk"], disks)
            self.assertEqual(len(set(old) - set(self.inventory["machine"])), 1)
            self.assertEqual(self.check()["next_generation"], 3)
            with self.assertRaisesRegex(RuntimeError, "requires an unfinished scan"):
                self.disconnect()
            self.assertEqual(log.read_bytes(), pending)
            self.assertFalse((self.job/"request.json").exists())
            self.args.interrupt_scan = name == "positive"
            bundle = branch.run(self.args, self.secrets)
            self.assertTrue(log.read_bytes().startswith(pending))
        self.assertEqual(self.commands, ["--interrupt-scan-grade", "--disconnect-retirement-grade",
                        "--resume-pending-retirement-grade", "--interrupt-scan-tamper",
                        "--disconnect-retirement-tamper", "--resume-pending-retirement-tamper",
                        "--live-seeded-grade"])
        self.assertEqual(bundle["schema"], branch.RECONCILED_INSPECTOR)
        self.assertEqual(branch.replay(bundle, CLI), bundle["summary"])
        for name in ("positive", "negative"):
            rows = bundle[name]
            self.assertEqual(branch.restart_indices(rows), (68, 72))
            self.assertEqual(rows[72]["details"], dict(machine=rows[67]["details"]["machine"],
                             operation=72, recovered=True, absent_reads=2))
            for field, value in (("absent_reads", 1), ("recovered", False), ("operation", 70)):
                changed = deepcopy(bundle)
                changed[name][72]["details"][field] = value
                with self.assertRaises((RuntimeError, ValueError)):
                    branch.replay(changed, CLI)
        with self.assertRaisesRegex(RuntimeError, "invalid resumed capture"):
            branch.replay(dict(bundle, schema=branch.RETIRED), CLI)

    def test_pending_inspector_refuses_reappearance_and_disk_drift(self):
        old = deepcopy(self.inventory)
        self.disconnect()
        current = self.inventory
        for wrong in (old, dict(current, disk=current["disk"][:-1]),
                      dict(current, disk=sorted(current["disk"]+["foreign"]))):
            with patch.object(branch.live, "inventory", side_effect=[current, wrong]):
                with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
                    branch.run(self.args, self.secrets)
        self.args.retire_inspector = False
        with self.assertRaisesRegex(RuntimeError, "retire-inspector"):
            branch.run(self.args, self.secrets)
        self.assertEqual(len(self.commands), 2)
        self.assertFalse((self.job/"request.json").exists())

    def interrupt_retirement(self):
        args = deepcopy(self.args)
        args.interrupt_retirement = True
        args.interrupt_scan = False
        return branch.run(args, self.secrets)

    def test_interrupt_retirement_then_resume_both_forks(self):
        for name in ("positive", "negative"):
            path = self.job/name
            original = (path/"lab.jsonl").read_bytes()
            self.assertEqual(self.interrupt_retirement(), dict(schema="tomo.retirement-interrupted.v1",
                             arm=name, events=73, generation=2, next_generation=3, inventory_reads=2,
                             published=False))
            retired = (path/"lab.jsonl").read_bytes()
            self.assertTrue(retired.startswith(original))
            self.assertEqual(self.check()["events"], 73)
            self.assertEqual((path/"report.json").read_bytes(), b"")
            self.assertFalse((self.job/"request.json").exists())
            with self.assertRaisesRegex(RuntimeError, "requires an unfinished scan"):
                self.interrupt_retirement()
            self.args.interrupt_scan = name == "positive"
            bundle = branch.run(self.args, self.secrets)
            self.assertTrue((path/"lab.jsonl").read_bytes().startswith(retired))
        self.assertEqual(self.commands, ["--interrupt-scan-grade", "--interrupt-retirement-grade",
                                        "--resume-retirement-grade", "--interrupt-scan-tamper",
                                        "--interrupt-retirement-tamper", "--resume-retirement-tamper",
                                        "--live-seeded-grade"])
        self.assertEqual(bundle["schema"], branch.RETIRED)
        self.assertEqual(branch.replay(bundle, CLI), bundle["summary"])
        self.args.recover = self.job.name
        self.assertEqual(branch.recover(self.args, self.secrets), bundle)
        for name in ("positive", "negative"):
            rows = bundle[name]
            self.assertEqual(branch.restart_indices(rows), (68, 73))
            self.assertEqual([rows[i]["writer_generation"] for i in (68, 73)], [2, 3])
            for i, value, reason in ((68, True, "invalid inspection writer"), (73, 2, "invalid inspection writer"),
                                     (73, 4, "identity mismatch")):
                changed = deepcopy(bundle)
                changed[name][i]["writer_generation"] = value
                with self.assertRaisesRegex(RuntimeError, reason):
                    branch.replay(changed, CLI)
        changed = deepcopy(bundle)
        changed["schema"] = branch.REPLACED
        with self.assertRaisesRegex(RuntimeError, "invalid resumed capture"):
            branch.replay(changed, CLI)

    def test_retirement_retry_preserves_previous_writer_across_fence_gap(self):
        self.interrupt_retirement()
        self.advance_fence(self.job/"positive")
        self.assertEqual(self.check()["next_generation"], 4)
        self.skip_fence = True
        self.assertEqual(branch.run(self.args, self.secrets)["arm"], "negative")
        self.args.interrupt_scan = False
        bundle = branch.run(self.args, self.secrets)
        self.assertEqual([bundle["positive"][i]["writer_generation"] for i in (68, 73)], [2, 4])
        self.assertEqual(branch.replay(bundle, CLI), bundle["summary"])

    def test_retirement_requires_old_machine_absent_and_all_disks_present(self):
        old = self.inventory["machine"].copy()
        self.interrupt_retirement()
        survivors = self.inventory["machine"]
        self.inventory["machine"] = old
        with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
            branch.run(self.args, self.secrets)
        self.inventory["machine"] = survivors
        self.inventory["disk"].pop()
        with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
            self.check()
        self.assertEqual(len(self.commands), 2)
        self.assertFalse((self.job/"request.json").exists())

    def test_retirement_restart_needs_explicit_opt_in(self):
        self.interrupt_retirement()
        self.args.retire_inspector = False
        with self.assertRaisesRegex(RuntimeError, "retire-inspector"):
            branch.run(self.args, self.secrets)
        self.assertEqual(len(self.commands), 2)
