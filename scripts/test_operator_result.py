"""Cross-check operator projections using captured driver reports and mutations."""
import copy
import json
from pathlib import Path
import unittest

if __package__:
    from .operator_result import sanitize
else:
    from operator_result import sanitize


RUNS = Path(__file__).resolve().parents[1] / "docs/runs"
NATIVE = json.loads((RUNS / "native/reports.json").read_text())
SCHEDULED = json.loads((RUNS / "admission/results.json").read_text())
TRIALS = json.loads((RUNS / "submissions/results.json").read_text())["trials"]


class OperatorReport(unittest.TestCase):
    def reject(self, report, mode, batch, mutations):
        for path, value in mutations:
            with self.subTest(path=path, value=value):
                row = copy.deepcopy(report)
                target = row
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
                with self.assertRaises(ValueError):
                    sanitize(row, mode, batch)

    def test_release_projections(self):
        for row in NATIVE:
            self.assertEqual(sanitize(row, "continuity", row["witness"]["batch_size"]), row)
        for row in SCHEDULED:
            self.assertEqual(sanitize(row, "correct", 10000), row)

    def test_both_live_builds_and_optional_report_rules(self):
        for row, mode, batch in [(NATIVE[0], "continuity", 17), (SCHEDULED[0], "correct", 10000),
                                 (SCHEDULED[1], "correct", 10000)]:
            for build, rules in [("d9ad17fef3331ffd", 9), ("8c7846ee18fee6db", 10)]:
                valid = dict(row, build=build)
                if mode == "continuity":
                    if rules == 10:
                        with self.assertRaises(ValueError):
                            sanitize(valid, mode, batch)
                    valid["sdk"] = "0.1.21"
                    self.reject(valid, mode, batch, [(["sdk"], "0.1.22")])
                self.assertEqual(sanitize(valid, mode, batch), valid)
                valid["rules"] = rules
                self.assertEqual(sanitize(valid, mode, batch), valid)
                self.reject(valid, mode, batch, [
                    (["rules"], 19-rules), (["rules"], float(rules)),
                    (["rules"], None), (["rules"], str(rules)), (["build"], build.upper()),
                    (["build"], "unknown"), (["build"], []),
                ])

    def test_unseen_odd_batch_and_all_policies(self):
        for mode, observed, hits in (("correct", [15, 15, 14, 9], 4),
                                     ("buggy", [15, 16, 28, 18], 1),
                                     ("value", [15, 15, 7, 9], 3)):
            row = dict(SCHEDULED[1], source_sha256=TRIALS[mode]["source_sha256"],
                       batch_size=5, expected=[15, 15, 14, 9], baseline=[15, 16, 28, 18],
                       observed=observed, reward=int(hits == 4), passed=hits)
            self.assertEqual(sanitize(row, mode, 5), row)
            with self.assertRaises(ValueError):
                sanitize(row, mode, 6)
            with self.assertRaises(ValueError):
                sanitize(row, "correct" if mode != "correct" else "value", 5)

    def test_no_private_values_or_aliases(self):
        row = copy.deepcopy(SCHEDULED[0])
        for obj in (row, row["trial_windows_us"], row["admission"]["before_parent"],
                    row["guest_counters"]["baseline"]["cpu_ticks_by_mode"]):
            obj["private_id"] = "operator-secret"
        result = sanitize(row, "correct", 10000)
        self.assertEqual(result, SCHEDULED[0])
        row["trial_windows_us"]["submission"][0] = -99
        self.assertEqual(result, SCHEDULED[0])

    def test_bad_continuity(self):
        self.reject(NATIVE[0], "continuity", 17, [
            (["build"], "changed"), (["inventory_empty"], 1), (["verified"], False),
            (["timings_ms", "total"], 1), (["timings_ms", "A"], float("nan")),
            (["witness", "cold_distinct"], False), (["witness", "source"], "synthetic"),
            (["witness", "grades", "A", "reward"], False),
            (["witness", "grades", "B", "observed"], 153.0),
            (["witness", "expected_sum"], 152), (["witness", "late_restore"], 1),
        ])

    def test_bad_submission(self):
        self.reject(SCHEDULED[1], "correct", 10000, [
            (["schema"], "tomo.live.v1"), (["build"], "other"),
            (["admission", "before_parent", "available_mib"], 2943),
            (["admission", "before_children", "available_parallelism"], 2),
            (["admission", "headroom_mib"], 1), (["admission", "max_parallel"], 1),
            (["admission", "admitted_children"], 1), (["serial_ready_us"], {}),
            (["execution_mode"], "serial"), (["pair_ready_us"], 0),
            (["trial_windows_us", "baseline"], [20, 10]), (["overlap_us"], 0),
            (["guest_counters", "baseline", "cpu_busy_ticks"], 9999),
            (["guest_counters", "submission", "source"], "private-host"),
            (["observed", 3], 0), (["baseline", 1], 50005000), (["expected", 2], 28),
            (["passed"], 3), (["reward"], True), (["source_sha256"], "fake"),
        ])
        self.reject(SCHEDULED[0], "correct", 10000, [
            (["admission", "before_replacement", "available_mib"], 1663),
            (["trial_windows_us", "submission"], [1, 2]), (["pair_ready_us"], 55),
        ])

    def test_reject_incomplete_and_invalid_request(self):
        for data, mode, n in [(None, "correct", 2), ({}, "correct", 2),
                              (NATIVE[0], "other", 17), (NATIVE[0], "continuity", True),
                              (SCHEDULED[0], "correct", 10001)]:
            with self.assertRaises(ValueError):
                sanitize(data, mode, n)


if __name__ == "__main__":
    unittest.main()
