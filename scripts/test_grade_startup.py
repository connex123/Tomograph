"""Cross-check the template and fresh schedules with real SQLite migrations."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from infra import test_grade_startup as startup
from test_check_native_ledger import grade_inspection, template_inspection, write_fixture
from test_grade_flow import CLI, prepare

live = startup.live


class Startup(unittest.TestCase):
    def test_comparison(self):
        calls = []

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
            factory = template_inspection if template else grade_inspection
            rows = factory(request["handoff_sha256"], request["seed"])
            write_fixture(work, rows)
            trials = [r["details"] for r in rows if r["action"] == "grade_trial"]
            schema = "tomo.grade-template.v1" if template else "tomo.grade.v2"
            path = work/"report.json"
            path.touch(mode=0o600)
            path.write_bytes(live._encode(dict(schema=schema, trials=trials, inventory_empty=True)))
            return work

        with tempfile.TemporaryDirectory() as root, patch.object(live, "execute", execute):
            report = startup.compare(Path(root), None, {"VIRTAX_API": "test"}, "driver", "scanner",
                                     "ab"*32, CLI, 42, startup.ORDERS[1])
            self.assertEqual(calls[2:], ["--live-seeded-grade", "--live-template-grade", "--live-seeded-grade"])
            self.assertEqual(report["decisions"]["right"]["reward"], 1)
            self.assertEqual(report["isolation_checks"], 4)
            self.assertEqual(len(list(Path(root).glob("*/comparison.json"))), 1)
            self.assertFalse(list(Path(root).rglob("verdict.json")))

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
        root = Path(__file__).resolve().parents[1]/"docs/runs/grading"
        data, previous = [json.loads((root/name).read_bytes(), object_pairs_hook=live.unique)
                          for name in ("startup-021.json", "seeded-021.json")]
        self.assertEqual(data["schema"], "tomo.grade-startup.v1")
        self.assertEqual(data["scanner_sha256"], previous["scanner_sha256"])
        self.assertEqual(startup.bench.compact(data["summary_us"]),
                         startup.bench.compact(startup.summary(data["runs"])))
        for run, reference in zip(data["runs"], previous["runs"], strict=True):
            for name in ("seed", "decisions", "tamper"):
                self.assertEqual(startup.bench.compact(run[name]), startup.bench.compact(reference[name]))
            self.assertEqual(run["isolation_checks"], 4)
            self.assertEqual(run["cli_empty_reads"], 10)
            self.assertRegex(run["handoff_sha256"], r"^[0-9a-f]{64}$")
            self.assertNotEqual(run["handoff_sha256"], reference["handoff_sha256"])
            expected = [dict(t, handoff_sha256=run["handoff_sha256"]) for t in reference["trials"]]
            self.assertEqual(startup.bench.compact(run["trials"]), startup.bench.compact(expected))
