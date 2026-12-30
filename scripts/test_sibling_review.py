from copy import deepcopy
import json
import unittest

import sibling_review as replay


class Siblings(unittest.TestCase):
    def test_shared_scope_and_lifetime_drift(self):
        run = replay.published()["confirmation"]
        self.assertTrue(run["shared_cgroup"])
        self.assertFalse(run["enforcement"])
        self.assertFalse(run["lifetime_stable"])
        self.assertEqual(len(run["task_changes"]), 3)
        self.assertEqual(run["threshold_ticks"], 6)
        self.assertEqual(run["max_residual_ns"], 14678200)

    def test_inconsistent_samples_cannot_support_activity_claim(self):
        report = json.loads((replay.ROOT/"confirmation.json").read_bytes())
        for fault in ("sequence", "reuse", "reset", "clock", "threads", "membership",
                      "scope", "vcpu", "overlap", "missing", "swapped", "cleanup"):
            with self.subTest(fault=fault), self.assertRaises(ValueError):
                changed = deepcopy(report)
                steps = changed["steps"]
                phases = steps["phases"]
                active = phases[2]
                sample = active["after"]
                row = sample["holders"][1]
                if fault == "sequence":
                    sample["start_ns"] = active["before"]["start_ns"]
                elif fault == "reuse":
                    row["holder"] += 10
                elif fault == "reset":
                    row["cpu_ticks"] = 0
                elif fault == "clock":
                    row["clock_ns"] += 100_000_000
                elif fault == "threads":
                    row["task_set"] += 1
                elif fault == "membership":
                    row["members"] = 1
                elif fault == "scope":
                    row["scope"] = 42
                elif fault == "vcpu":
                    row["vcpu"] = 2
                elif fault == "overlap":
                    active["cli_overlap_ns"] = 0
                elif fault == "missing":
                    phases.pop()
                elif fault == "swapped":
                    for phase in phases:
                        for key in ("before", "after"):
                            a, b = phase[key]["holders"][1:3]
                            for counter in ("cpu_ticks", "clock_ns"):
                                a[counter], b[counter] = b[counter], a[counter]
                else:
                    steps["final"]["holders"].append(row)
                replay.analyze(changed, 2)
