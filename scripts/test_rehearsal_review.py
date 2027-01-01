"""Verify the second live trial independently and refuse misleading comparisons."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import compare_replays as pair


class Rehearsal(unittest.TestCase):
    def test_published_pair_matches_native_grader(self):
        result = pair.compare(pair.FIRST, pair.SECOND)
        self.assertEqual(result["matching_events_by_action_and_stage"], 347)
        self.assertEqual(result["matching_guest_observations"], 20)
        self.assertEqual(result["matching_inspections"], 4)
        self.assertEqual(result["matching_answers"], 36)
        for path, expected in zip((pair.FIRST, pair.SECOND), result["recordings"], strict=True):
            native = json.loads(subprocess.check_output(
                [sys.executable, "infra/public_pool.py", path], cwd=pair.HERE.parent, timeout=30))
            for field, value in expected.items():
                if field != "sha256":
                    self.assertEqual(native[field], value)

    def test_summary_reports_verified_results_only(self):
        command = [sys.executable, "-I", "-S", pair.HERE / "compare_replays.py", "--summary"]
        with TemporaryDirectory() as tmp:
            output = subprocess.check_output(command, cwd=tmp, text=True, timeout=15)
            self.assertIn("20 guest observations, 4 inspections, 36 answers", output)
            self.assertIn("PASS", output)
            rejected = subprocess.run(command + [pair.FIRST], cwd=tmp, text=True,
                                      capture_output=True, timeout=15)
            self.assertEqual(rejected.returncode, 1)
            self.assertFalse(rejected.stdout)
            self.assertIn("duplicate history", rejected.stderr)

    def test_duplicate_and_modified_repeats_fail(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "repeat.json"
            bundle = json.loads(pair.FIRST.read_bytes())
            path.write_text(json.dumps(bundle, indent=2))
            with self.assertRaisesRegex(ValueError, "duplicate history"):
                pair.compare(pair.FIRST, path)
            bundle = json.loads(pair.SECOND.read_bytes())
            bundle["grade"][36]["details"]["answers"][0] = "50404"
            path.write_text(json.dumps(bundle))
            failed = subprocess.run([sys.executable, "-I", "-S", pair.HERE / "compare_replays.py", path],
                                    cwd=tmp, capture_output=True, timeout=15)
            self.assertEqual(failed.returncode, 1)
            self.assertIn(b"Comparison refused", failed.stderr)
            self.assertFalse(failed.stdout)

    def test_reused_grade_token_cannot_count_as_a_new_trial(self):
        first = json.loads(pair.FIRST.read_bytes())
        repeat = json.loads(pair.SECOND.read_bytes())
        for index in (0, -1):
            repeat["grade"][index]["details"]["run_token"] = first["grade"][index]["details"]["run_token"]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "shared.json"
            path.write_text(json.dumps(repeat))
            with self.assertRaisesRegex(ValueError, "shared run"):
                pair.compare(pair.FIRST, path)
