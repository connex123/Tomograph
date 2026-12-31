"""Synthetic placement reports and fixed vectors for the SQLite replay."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import placement_review as review

PARENT = "1fb2e76a80e3fa51dc8470bb5aa5552deeef806ac49248318d6f7caeaf637cb1"
A = "dad2041024d430688dd11149eb6e07b7c4d0626bd7e77ab0c0b719c5122ed0bc"
B = "18adad90599a4b43fcbe8f4078a08c17f7342cb600a79030dd1cc1195d385a2a"
FIXTURE = dict(schema="tomo.placement-demo.v1", build="8c7846ee18fee6db", rules=10,
               sdk="0.1.21", strategy="paired-restore", rows=1000, inventory_empty=True,
               trials=[dict(action="prepare", role="repo", sha256=PARENT),
                       dict(action="A", role="a", sha256=A),
                       dict(action="B", role="b", sha256=B),
                       dict(action="check", role="repo", sha256=PARENT)],
               placement=dict(machines=3, workers=1, machine_reads=4, worker_reads=2,
                              process_binding_verified=False, automatic_enforcement=False))


FINAL = deepcopy(FIXTURE)
FINAL["schema"] = "tomo.placement-demo.v2"
FINAL["trials"][3:3] = [
    dict(action="verify-A", role="a", sha256=A),
    dict(action="verify-B", role="b", sha256=B),
]


class PlacementReview(unittest.TestCase):
    def test_recompute_without_using_supplied_digests(self):
        with patch.object(review.e1_prefix, "run", wraps=review.e1_prefix.run) as replay:
            summary = review.analyze(FIXTURE)
            replay.assert_called_once_with(1000)
        self.assertEqual(summary["verified_digests"], 4)
        self.assertIs(summary["final_sibling_reads"], False)
        self.assertEqual(summary["distinct_states"], 3)
        self.assertIs(summary["process_binding_verified"], False)
        self.assertIs(summary["automatic_enforcement"], False)

    def test_replay_both_final_sibling_reads(self):
        with patch.object(review.e1_prefix, "run", wraps=review.e1_prefix.run) as replay:
            summary = review.analyze(FINAL, require_final_reads=True)
            replay.assert_called_once_with(1000)
        self.assertEqual(summary["verified_digests"], 6)
        self.assertEqual(summary["distinct_states"], 3)
        self.assertIs(summary["final_sibling_reads"], True)
        self.assertIs(summary["automatic_enforcement"], False)
        self.assertIs(summary["process_binding_verified"], False)

    def test_version_cannot_be_inferred_from_trial_count(self):
        with self.assertRaisesRegex(ValueError, "lacks final sibling reads"):
            review.analyze(FIXTURE, require_final_reads=True)
        for report, schema in [(FINAL, FIXTURE["schema"]), (FIXTURE, FINAL["schema"]),
                               (FINAL, []), (FINAL, None), (FINAL, "tomo.placement-demo.v3")]:
            with self.subTest(schema=schema), self.assertRaises(ValueError):
                review.analyze(report | dict(schema=schema))

    def test_final_reads_must_follow_both_writes_in_exact_order(self):
        trials = FINAL["trials"]
        for indices in [(0, 1, 3, 2, 4, 5), (0, 1, 2, 4, 3, 5), (0, 1, 2, 3, 3, 5),
                        (0, 1, 2, 3, 5, 4), (0, 1, 2, 3, 5), (0, 1, 2, 4, 5),
                        (0, 1, 2, 1, 2, 5), (0, 1, 2, 3, 4, 4, 5)]:
            with self.subTest(indices=indices), self.assertRaises(ValueError):
                review.analyze(FINAL | dict(trials=[trials[i] for i in indices]))
        for i in (3, 4):
            for patch_fields in [dict(action="check"), dict(role="repo"), dict(private="extra")]:
                report = deepcopy(FINAL)
                report["trials"][i].update(patch_fields)
                with self.subTest(i=i, patch_fields=patch_fields), self.assertRaises(ValueError):
                    review.analyze(report)

    def test_final_reads_reject_diverged_or_consistently_forged_state(self):
        for indices, digest in [((3,), B), ((4,), A), ((3,), PARENT), ((4,), PARENT),
                                ((1, 3), "a"*64), ((2, 4), "b"*64), ((0, 5), A)]:
            report = deepcopy(FINAL)
            for i in indices:
                report["trials"][i]["sha256"] = digest
            with self.subTest(indices=indices), self.assertRaisesRegex(ValueError, "digest"):
                review.analyze(report)

    def test_reject_incorrect_fork_or_parent(self):
        for index, replacement in enumerate((A, B, A, B)):
            report = deepcopy(FIXTURE)
            report["trials"][index]["sha256"] = replacement
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, "digest"):
                review.analyze(report)

    def test_order_roles_and_exact_fields(self):
        trials = FIXTURE["trials"]
        for wrong in [None, trials[::-1], trials[:3], trials + trials[:1],
                      [trials[0], trials[2], trials[1], trials[3]]]:
            with self.assertRaises(ValueError):
                review.analyze(FIXTURE | dict(trials=wrong))
        for path in [(), ("placement",), ("trials", 1)]:
            for field in [None, "private"]:
                report = deepcopy(FIXTURE)
                obj = report
                for key in path:
                    obj = obj[key]
                if field:
                    obj[field] = "extra"
                else:
                    obj.pop(next(iter(obj)))
                with self.subTest(path=path, field=field), self.assertRaises(ValueError):
                    review.analyze(report)
        report = deepcopy(FIXTURE)
        report["trials"][1]["role"] = "b"
        with self.assertRaises(ValueError):
            review.analyze(report)

    def test_exact_version_counts_and_safety_claims(self):
        for change in [dict(schema="other"), dict(build="other"), dict(sdk="0.1.20"),
                       dict(strategy="replay"), dict(rows=100000), dict(rows=1000.0),
                       dict(rules=9), dict(rules=10.0), dict(inventory_empty=False),
                       dict(inventory_empty=1)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                review.analyze(FIXTURE | change)
        for change in [dict(workers=True), dict(workers=2), dict(machines=3.0), dict(machines=2),
                       dict(machine_reads=3), dict(worker_reads=1), dict(automatic_enforcement=True),
                       dict(process_binding_verified=True), dict(process_binding_verified=0)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                review.analyze(FIXTURE | dict(placement=FIXTURE["placement"] | change))

    def test_duplicate_keys_and_oversized_input(self):
        raw = json.dumps(FIXTURE)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"input.json"
            for fragment in ['"rules": 10', '"workers": 1', '"action": "prepare"']:
                path.write_text(raw.replace(fragment, f"{fragment}, {fragment}"))
                with self.assertRaisesRegex(ValueError, "duplicate"):
                    review.load(path)
            path.write_text(raw + " " * 16384)
            with self.assertRaisesRegex(ValueError, "oversized"):
                review.load(path)

    def test_cli_no_partial_report_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"report.json"
            cmd = [sys.executable, review.__file__, str(path)]
            path.write_text(json.dumps(FIXTURE))
            verified = json.loads(subprocess.check_output(cmd, timeout=10))
            self.assertTrue(verified["inventory_empty_reported"])
            self.assertIs(verified["final_sibling_reads"], False)
            strict = [*cmd, "--require-final-reads"]
            legacy = subprocess.run(strict, capture_output=True, timeout=10)
            self.assertNotEqual(legacy.returncode, 0)
            self.assertEqual(legacy.stdout, b"")
            self.assertIn(b"lacks final sibling reads", legacy.stderr)
            path.write_text(json.dumps(FINAL))
            self.assertIs(json.loads(subprocess.check_output(strict, timeout=10))["final_sibling_reads"], True)
            path.write_text(json.dumps(FIXTURE | dict(private="secret sentinel")))
            bad = subprocess.run(cmd, capture_output=True, timeout=10)
            self.assertNotEqual(bad.returncode, 0)
            self.assertEqual(bad.stdout, b"")
            self.assertNotIn(b"secret sentinel", bad.stderr)
