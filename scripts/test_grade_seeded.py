"""Seeded controls, independent policy and journal timing checks."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from infra import test_seeded_grade as bench
from test_grade_flow import CLI, prepare
from test_check_native_ledger import grade_inspection, write_fixture


class SeededGrade(unittest.TestCase):
    def test_full_benchmark_with_disposable_ledgers(self):
        def execute(root, lock, env, command, payload=None, *, work=None):
            if work is None:
                control = command[1] == "--live-file-probe"
                work = root/("attachment-original" if control else "attachment-negative")
                prepare(work, not control)
                (work/"handoff.json").unlink()
            else:
                self.assertEqual(command[1], "--live-seeded-grade")
                request = json.loads(payload)
                self.assertEqual(request["cases"], bench.seeded_cases(42))
                rows = grade_inspection(request["handoff_sha256"], seed=42)
                trials = [r["details"] for r in rows if r["action"] == "grade_trial"]
                write_fixture(work, rows)
                path = work/"report.json"
                path.touch(mode=0o600)
                path.write_bytes(bench.compact(dict(schema="tomo.grade.v2", trials=trials, inventory_empty=True)))
            return work

        with tempfile.TemporaryDirectory() as root, patch.object(bench.live, "execute", execute):
            result = bench.benchmark(Path(root), None, {"VIRTAX_API": "test"}, "driver",
                                     "scanner", "ab"*32, CLI, 42)
            self.assertEqual(result["decisions"]["right"]["reward"], 1)
            self.assertIsNone(result["tamper"]["reward"])
            self.assertEqual(bench.windows(result["elapsed_us"]),
                             dict(capture=[2]*4, inspection=[1]*4, grade=[1]*2, cleanup=[30,30,12]))
            with self.assertRaises(RuntimeError):
                bench.summarize([result]*3)
            for invalid in (True, -1, 4.0, 0):
                stamps = deepcopy(result["elapsed_us"])
                stamps["graded"][7] = invalid
                with self.assertRaises(RuntimeError):
                    bench.windows(stamps)

    def test_reject_stale_cases_and_wrong_answer(self):
        with tempfile.TemporaryDirectory() as root:
            handoff, _ = prepare(Path(root)/"source")
            request = bench.request(handoff, 1)
            rows = grade_inspection(request["handoff_sha256"], seed=1)
            trials = [r["details"] for r in rows if r["action"] == "grade_trial"]
            self.assertEqual(bench.evaluate(CLI, handoff, 1, trials)["left"]["reward"], 0)
            for key, value in (("seed", 42), ("seed", True), ("handoff_sha256", "00"*32),
                               ("cases_sha256", bench.cases_hash(42)), ("uid", 0)):
                bad = deepcopy(trials)
                bad[1][key] = value
                with self.assertRaises(RuntimeError):
                    bench.evaluate(CLI, handoff, 1, bad)
            trials[1]["answers"][3] = "50403"
            with self.assertRaises(RuntimeError):
                bench.evaluate(CLI, handoff, 1, trials)

    def test_live_results_and_timing(self):
        from check_native_ledger import unique
        from grade_chart import chart
        folder = Path(__file__).resolve().parents[1]/"docs/runs/grading"
        public = json.loads((folder/"seeded-021.json").read_bytes(), object_pairs_hook=unique)
        self.assertEqual(public["schema"], "tomo.seeded-benchmark.v1")
        self.assertEqual(chart(public["runs"]), (folder/"intervals.svg").read_text())
        self.assertEqual(bench.compact(public["summary_us"]), bench.compact(bench.summarize(public["runs"])))
        with tempfile.TemporaryDirectory() as root:
            handoff, _ = prepare(Path(root)/"control")
            negative, _ = prepare(Path(root)/"negative", True)
            for run in public["runs"]:
                seed = run["seed"]
                self.assertEqual(run["cli_empty_reads"], 6)
                self.assertEqual(len(run["trials"]), 2)
                self.assertRegex(run["handoff_sha256"], r"^[0-9a-f]{64}$")
                rows = grade_inspection(run["handoff_sha256"], seed=seed)
                expected = [r["details"] for r in rows if r["action"] == "grade_trial"]
                self.assertEqual(bench.compact(run["trials"]), bench.compact(expected))
                # Rebind to the synthetic Point and copy receipts for public replay.
                trials = deepcopy(run["trials"])
                for trial in trials:
                    trial["handoff_sha256"] = bench.request(handoff, seed)["handoff_sha256"]
                self.assertEqual(bench.compact(bench.evaluate(CLI, handoff, seed, trials)),
                                 bench.compact(run["decisions"]))
                scan = negative["bindings"]["right"]["grade_input"]["scan"]
                self.assertEqual(bench.decision(CLI, scan, seed), run["tamper"])
                self.assertEqual(run["tamper"]["policy"], "reject")
                self.assertIsNone(run["tamper"]["reward"])
