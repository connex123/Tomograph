"""Synthetic E1 collector records for plan and coverage tests."""
from copy import deepcopy
import itertools
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import branch_comparison as e1


class BranchComparison(unittest.TestCase):
    def setUp(self):
        self.config = dict(seed=42, branches=4, prefix_steps=100, start="warm",
                           profile_sha256="ab"*32, expected_sha256="cd"*32)
        self.plan = e1.plan(**self.config)
        metrics = dict(elapsed_us=100, cpu_us=110, setup_us=20, cleanup_us=10,
                       peak_memory_bytes=200, peak_storage_bytes=150)
        self.rows = [dict(row, status="ok", completed=4, clean=True,
                          outcome_sha256=self.config["expected_sha256"],
                          evidence_sha256=e1.digest(i), metrics=metrics.copy())
                     for i, row in enumerate(self.plan["trials"])]
        self.results = dict(plan_sha256=self.plan["plan_sha256"], trials=self.rows)

    def test_each_permutation_once_per_cycle(self):
        plan = e1.plan(**self.config, cycles=2)
        self.assertEqual(plan, e1.plan(**self.config, cycles=2))
        other = e1.plan(**dict(self.config, seed=13))
        self.assertNotEqual([r["strategy"] for r in self.plan["trials"]],
                            [r["strategy"] for r in other["trials"]])
        orders = [tuple(r["strategy"] for r in plan["trials"] if r["block"] == i) for i in range(1, 13)]
        self.assertNotEqual(orders[:6], orders[6:])
        for cycle in (orders[:6], orders[6:]):
            self.assertCountEqual(cycle, itertools.permutations(e1.STRATEGIES))

    def test_keep_failures_and_missing_metrics(self):
        for i, status in enumerate(("timeout", "partial", "failed")):
            self.rows[3*i].update(status=status, completed=i, clean=False, outcome_sha256=None,
                                  metrics=dict.fromkeys(e1.METRICS))
        report = e1.check(self.plan, self.results)
        self.assertEqual((report["trials"], report["blocks"], report["complete_blocks"]), (18, 6, 3))
        self.assertEqual(report["incomplete_blocks"], [1, 2, 3])
        self.assertEqual(report["unclean_trials"], 3)
        for counts in report["counts"].values():
            self.assertEqual(sum(counts.values()), 6)
        self.rows.pop(0)
        with self.assertRaises(ValueError):
            e1.check(self.plan, self.results)

    def test_refuse_invalid_records(self):
        for key, value in (("strategy", "other"), ("start", "cold"), ("block", True),
                           ("profile_sha256", "ff"*32), ("expected_sha256", "ee"*32),
                           ("evidence_sha256", self.rows[-1]["evidence_sha256"]),
                           ("branches", 3), ("prefix_steps", 99), ("seed", 40), ("completed", 3),
                           ("clean", 1), ("clean", False), ("outcome_sha256", "ef"*32),
                           ("status", "partial"), ("status", "unknown"), ("score", 1)):
            changed = deepcopy(self.results)
            changed["trials"][0][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                e1.check(self.plan, changed)
        for key, value in (("cpu_us", 0), ("peak_memory_bytes", None), ("peak_storage_bytes", False),
                           ("setup_us", 99), ("elapsed_us", 1.5), ("cleanup_us", -1)):
            changed = deepcopy(self.results)
            changed["trials"][0]["metrics"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                e1.check(self.plan, changed)

    def test_refuse_mismatched_plan_and_order(self):
        with self.assertRaises(ValueError):
            e1.check(self.plan, dict(self.results, plan_sha256="00"*32))
        self.rows.reverse()
        with self.assertRaises(ValueError):
            e1.check(self.plan, self.results)
        self.plan["trials"].reverse()
        with self.assertRaises(ValueError):
            e1.check(self.plan, self.results)

    def test_cli_round_trip_and_duplicate_keys(self):
        cli = [sys.executable, e1.__file__]
        args = [item for k, v in self.config.items() for item in ("--"+k.replace("_", "-"), str(v))]
        with tempfile.TemporaryDirectory() as root:
            manifest, observed = Path(root)/"plan.json", Path(root)/"results.json"
            manifest.write_bytes(subprocess.check_output(cli + ["plan", *args]))
            observed.write_text(json.dumps(self.results))
            check = cli + ["check", manifest, observed]
            self.assertEqual(json.loads(subprocess.check_output(check))["complete_blocks"], 6)
            observed.write_text('{"trials":[],"trials":[]}')
            failure = subprocess.run(check, capture_output=True)
            self.assertNotEqual(failure.returncode, 0)
            self.assertEqual(failure.stdout, b"")
            self.assertIn(b"duplicate JSON key", failure.stderr)
