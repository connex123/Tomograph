from copy import deepcopy
import json
import unittest

import identity_review as review


class IdentityReview(unittest.TestCase):
    def test_both_trials(self):
        runs = review.published()
        self.assertEqual([run["progress"] for run in runs.values()], [7, 9])
        self.assertEqual([run["distinct_target_holders"] for run in runs.values()], [3, 4])
        stages = runs["wake"]["observations"]
        self.assertEqual(stages["before"], stages["resumed"])
        self.assertEqual(stages["resumed"]["boot"], stages["awake"]["boot"])
        self.assertNotEqual(stages["resumed"]["holder"], stages["awake"]["holder"])
        self.assertFalse(any(run["enforcement"] for run in runs.values()))

    def test_semantics_without_pin(self):
        source = json.loads((review.ROOT/"wake.json").read_bytes())
        for fault in ("progress", "migration", "reused", "restart", "boot", "memory", "replaced",
                      "disk", "reset", "cleanup", "missing", "stopped"):
            report = deepcopy(source)
            steps = report["steps"]
            with self.subTest(fault=fault), self.assertRaises(ValueError):
                if fault == "progress":
                    steps["paused"]["a"]["progress"] = 1
                elif fault == "migration":
                    steps["awake"]["b"]["worker"] = 1
                elif fault == "reused":
                    steps["awake"]["host"]["holders"][-1]["holder"] = 2
                elif fault == "restart":
                    steps["restarted"]["b"]["machine"] = 2
                elif fault == "boot":
                    steps["awake"]["b"]["boot"] = 2
                elif fault == "memory":
                    steps["resumed"]["b"]["memory"] = 1
                elif fault == "replaced":
                    steps["replacement"]["b"]["machine"] = 1
                elif fault == "disk":
                    steps["replacement"]["b"]["disk"] = "A"
                elif fault == "reset":
                    steps["stopped"]["host"]["holders"][1]["clock_ns"] = 0
                elif fault == "cleanup":
                    steps["final"]["holders"] = steps["parent"]["holders"]
                elif fault == "missing":
                    del steps["absent"]
                else:
                    steps["stopped"]["b"]["worker"] = 0
                review.analyze(report, 2)
