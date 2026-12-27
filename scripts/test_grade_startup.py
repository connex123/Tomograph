"""Cross-check the template and fresh schedules with real SQLite migrations."""
from copy import deepcopy
import json
import os
import signal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from infra import test_grade_startup as startup
from infra.recover_grade_startup import recover
from test_check_native_ledger import bounded_inspection, cancelled_inspection, grade_inspection, template_inspection, write_fixture
from test_grade_flow import CLI, prepare

live = startup.live


class Startup(unittest.TestCase):
    @staticmethod
    def driver(calls):
        def execute(root, lock, env, command, payload=None, *, work=None):
            calls.append(command[1])
            if work is None:
                control = command[1] == "--live-file-probe"
                work = root/("attachment-original" if control else "attachment-negative")
                prepare(work, not control)
                (work/"handoff.json").unlink()
                return work
            template = command[1] == "--live-template-grade"
            request = json.loads(payload)
            factory = bounded_inspection if template else grade_inspection
            if command[1] == "--cancel-template-grade":
                factory = cancelled_inspection
            rows = factory(request["handoff_sha256"], request["seed"])
            write_fixture(work, rows)
            trials = [r["details"] for r in rows if r["action"] == "grade_trial"]
            schema = "tomo.grade-template.v2" if template else "tomo.grade.v2"
            path = work/"report.json"
            path.touch(mode=0o600)
            report = dict(schema=schema, trials=trials, inventory_empty=True)
            if factory is cancelled_inspection:
                report = dict(schema="tomo.grade-cancelled.v1", completed_pairs=1, inventory_empty=True)
            path.write_bytes(live._encode(report))
            return work

        return execute

    def test_killed_controller(self):
        env = {"VIRTAX_API": "test"}
        publish = live.publish

        def interrupt(job, name, payload):
            if name == "comparison.json":
                os.kill(os.getpid(), signal.SIGKILL)
            return publish(job, name, payload)

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            pid = os.fork()
            if pid == 0:
                try:
                    with patch.object(live, "execute", self.driver([])), patch.object(live, "publish", interrupt):
                        startup.compare(root, None, env, "driver", "scanner", "ab"*32, CLI,
                                        startup.SEEDS[1], startup.ORDERS[1])
                finally:
                    os._exit(1)
            self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), -signal.SIGKILL)
            [plan] = root.glob("*/startup.json")
            job = plan.parent
            receipt = job/"comparison.json"
            self.assertFalse(receipt.exists())
            args = job, env, "ab"*32, CLI
            with patch.object(live, "execute", side_effect=AssertionError), patch.object(live, "inventory") as inv:
                inv.return_value = {"machines": ["unexpected"]}
                with self.assertRaisesRegex(RuntimeError, "resources remain"):
                    recover(*args)
                self.assertFalse(receipt.exists())
                inv.return_value = {}
                report = job/json.loads(plan.read_bytes())["jobs"]["template"]/"report.json"
                raw = report.read_bytes()
                report.write_bytes(b"{}")
                with self.assertRaises(RuntimeError):
                    recover(*args)
                self.assertFalse(receipt.exists())
                report.write_bytes(raw)
                result = recover(*args)
                self.assertTrue(result["created"])
                self.assertTrue(result["comparison"]["recovered"])
                self.assertEqual(result["comparison"]["cli_empty_reads"], 2)
                inode = receipt.stat().st_ino
                self.assertFalse(recover(*args)["created"])
                self.assertEqual(receipt.stat().st_ino, inode)
                self.assertFalse((job/"verdict.json").exists())

    def test_comparison(self):
        calls = []
        execute = self.driver(calls)
        with tempfile.TemporaryDirectory() as root, patch.object(live, "execute", execute):
            report = startup.compare(Path(root), None, {"VIRTAX_API": "test"}, "driver", "scanner",
                                     "ab"*32, CLI, startup.SEEDS[1], startup.ORDERS[1])
            self.assertEqual(calls[2:], ["--live-seeded-grade", "--live-template-grade", "--live-seeded-grade"])
            self.assertEqual(report["decisions"]["right"]["reward"], 1)
            self.assertEqual(report["isolation_checks"], 4)
            self.assertEqual(len(list(Path(root).glob("*/comparison.json"))), 1)
            self.assertFalse(list(Path(root).rglob("verdict.json")))
            [receipt] = Path(root).glob("*/comparison.json")
            with patch.object(live, "inventory", return_value={}):
                replay = recover(receipt.parent, {"VIRTAX_API": "test"}, "ab"*32, CLI)
            self.assertFalse(replay["created"])
            self.assertEqual(live._encode(replay["comparison"]), receipt.read_bytes())

            self.assertEqual(report["template_peak"], dict(machines=2, disks=3))

        with tempfile.TemporaryDirectory() as root, patch.object(live, "execute", execute):
            cancelled = startup.cancellation(Path(root), None, {"VIRTAX_API": "test"},
                                             "driver", "scanner", "ab"*32, CLI)
            self.assertIsNone(cancelled["verdict"])
            self.assertEqual(cancelled["peak"], report["template_peak"])
            self.assertFalse(list(Path(root).rglob("comparison.json")))

    def test_capacity_and_retirement_windows(self):
        with self.assertRaisesRegex(RuntimeError, "capacity exceeded"):
            startup.capacity(template_inspection())
        times = [i*i for i in range(59)]
        spans = startup.intervals(times, True, bounded=True)
        self.assertEqual(spans["teardown"], 29**2-18**2 + 58**2-44**2)
        self.assertEqual(spans["disks"], [20, 48, 124, 152])

    def test_window_indices_and_negative_savings(self):
        times = dict(first=list(range(28)), second=list(range(28)), template=list(range(59)))
        runs = [dict(elapsed_us=deepcopy(times), seed=s, order=o, handoff_sha256=str(s))
                for s, o in zip(startup.SEEDS, startup.ORDERS, strict=True)]
        result = startup.summary(runs)
        self.assertEqual(result["saved"], dict(n=3, min=-4, median=-4, max=-4))
        self.assertEqual(result["copies"]["n"], 12)
        self.assertEqual(result["copy_cleanup"]["median"], 26)
        for bad in (True, -1, 0, 4.0):
            runs[0]["elapsed_us"]["first"][4] = bad
            with self.assertRaises(RuntimeError):
                startup.summary(runs)

    def test_published_campaign(self):
        self.replay("startup-021.json", False)

    def test_published_bounded_campaign(self):
        self.replay("bounded-021.json", True)

    def replay(self, filename, bounded):
        root = Path(__file__).resolve().parents[1]/"docs/runs/grading"
        data, previous = [json.loads((root/name).read_bytes(), object_pairs_hook=live.unique)
                          for name in (filename, "seeded-021.json")]
        self.assertEqual(data["schema"], "tomo.grade-startup.v2" if bounded else "tomo.grade-startup.v1")
        if bounded:
            cancel = data["cancellation"]
            self.assertRegex(cancel["handoff_sha256"], r"^[0-9a-f]{64}$")
            self.assertNotIn(cancel["handoff_sha256"], {r["handoff_sha256"] for r in data["runs"]})
            self.assertEqual(cancel, dict(seed=startup.SEEDS[0], handoff_sha256=cancel["handoff_sha256"],
                                          ledger=dict(events=34, operations=12, generations=1,
                                                      machines=2, disks=3, points=0),
                                          peak=dict(machines=2, disks=3), completed_pairs=1,
                                          cli_empty_reads=6, verdict=None))
        self.assertEqual(data["scanner_sha256"], previous["scanner_sha256"])
        self.assertEqual(startup.bench.compact(data["summary_us"]),
                         startup.bench.compact(startup.summary(data["runs"], bounded=bounded)))
        for run, reference in zip(data["runs"], previous["runs"], strict=True):
            for name in ("seed", "decisions", "tamper"):
                self.assertEqual(startup.bench.compact(run[name]), startup.bench.compact(reference[name]))
            if bounded:
                self.assertEqual(run["template_peak"], dict(machines=2, disks=3))
            self.assertEqual(run["isolation_checks"], 4)
            self.assertEqual(run["cli_empty_reads"], 10)
            self.assertRegex(run["handoff_sha256"], r"^[0-9a-f]{64}$")
            self.assertNotEqual(run["handoff_sha256"], reference["handoff_sha256"])
            expected = [dict(t, handoff_sha256=run["handoff_sha256"]) for t in reference["trials"]]
            self.assertEqual(startup.bench.compact(run["trials"]), startup.bench.compact(expected))
