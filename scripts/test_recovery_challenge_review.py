"""Exercise the public review command against copies of both interrupted removals."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import recovery_challenge

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT/"docs/runs/multifile/twice"
PIN = "54eec1059d6ceb28623070de89196da0371a636e343a6e3b4af33fe40758cc86"


def digest(data):
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


class RecoveryChallenge(unittest.TestCase):
    def setUp(self):
        self.plan = (RUN/"plan.json").read_bytes()
        self.record = (RUN/"driver.json").read_bytes()
        self.addCleanup(self.assert_unchanged)

    def assert_unchanged(self):
        self.assertEqual((RUN/"plan.json").read_bytes(), self.plan)
        self.assertEqual((RUN/"driver.json").read_bytes(), self.record)

    def invoke(self, *args):
        with tempfile.TemporaryDirectory() as directory:
            return subprocess.run([sys.executable, ROOT/"scripts/review.py", "--json", *args],
                                  capture_output=True, cwd=directory, timeout=15)

    def check(self, edit, receipt=None, *, valid=False, matches=False):
        args = [] if receipt is None else ["--receipt", str(receipt)]
        result = self.invoke("--challenge", edit, *args)
        self.assertEqual(result.returncode, 0 if matches else 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertIs(report["accepted"], valid and matches)
        self.assertIs(report["protocol_valid"], valid)
        self.assertIs(report["pin_matches"], matches)
        self.assertEqual(report["event"], receipt or 23)
        self.assertEqual(report["original_sha256"], PIN)
        self.assertTrue(report["reason"].strip())
        return report

    def test_original_and_both_clock_controls(self):
        original = self.check("original", valid=True, matches=True)
        self.assertEqual(original["candidate_sha256"], PIN)
        for event in (19, 23):
            # Each writer has its own clock. A new start time can still fit
            # the lifecycle, but must fail comparison with the published pin.
            report = self.check("elapsed_us=0", event, valid=True)
            self.assertNotEqual(report["candidate_sha256"], PIN)

    def test_same_value_and_clock_reversal(self):
        unchanged = self.check("machine=r02", valid=True, matches=True)
        self.assertEqual(unchanged["candidate_sha256"], PIN)
        next_time = json.loads(self.record)["grade"][23]["elapsed_us"]
        self.check(f"elapsed_us={next_time+1}")

    def test_damaged_source_fails_before_challenging_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root/"plan.json").write_bytes(self.plan)
            altered = json.loads(self.record)
            # A plausible clock edit passes structural replay but changes the pinned source.
            altered["grade"][22]["elapsed_us"] = 0
            (root/"driver.json").write_text(json.dumps(altered, sort_keys=True, separators=(",", ":")))
            with patch.object(recovery_challenge, "ROOT", root), self.assertRaisesRegex(RuntimeError, "digest mismatch"):
                recovery_challenge.load()

    def test_machine_and_target_change_different_records(self):
        for event, alias in ((19, "r02"), (23, "r04")):
            for field in ("machine", "target"):
                with self.subTest(event=event, field=field):
                    report = self.check(f"{field}={alias}", event)
                    candidate = json.loads(self.record)
                    candidate["grade"][event-1]["details"]["machine"] = alias
                    if field == "target":
                        candidate["grade"][event-2]["details"]["machine"] = alias
                    self.assertEqual(report["before"], json.loads(self.record)["grade"][event-2:event])
                    self.assertEqual(report["after"], candidate["grade"][event-2:event])
                    for cut in candidate["cuts"]:
                        cut["prefix_sha256"] = digest(candidate["grade"][:cut["operation"]])
                    expected = digest(dict(plan=digest(json.loads(self.plan)), recording=digest(candidate)))
                    self.assertEqual(report["candidate_sha256"], expected)
                    self.assertNotEqual(expected, PIN)

    def test_wrong_operation_missing_absence_or_recovery_marker(self):
        for edit in ("absent_reads=1", "operation=18", "recovered=false"):
            with self.subTest(edit=edit):
                report = self.check(edit)
                self.assertNotEqual(report["candidate_sha256"], PIN)

    def test_reject_invalid_requests_before_evaluation(self):
        for args in (("--challenge", "unknown=2"), ("--challenge", "machine"),
                     ("--receipt", "19"), ("--challenge", "original", "--batch", "17"),
                     ("--challenge", "original", "--case", "2"), ("--challenge", "absent_reads=1.5"),
                     ("--challenge", "original", "--receipt", "22")):
            with self.subTest(args=args):
                result = self.invoke(*args)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(result.stdout)
                self.assertNotIn(b"Traceback", result.stderr)

    def test_published_examples_match_current_verifier(self):
        page = recovery_challenge.page()
        self.assertNotIn("__EXAMPLES__", page)
        self.assertEqual((RUN/"challenge.html").read_bytes(), page.encode("utf-8"))
