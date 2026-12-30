"""Check the aggregate-only pilot verifier in isolation."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import e1_balanced_summary as summary


class SummaryReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.path = self.directory/"summary.json"
        self.raw = (summary.ROOT/"summary.json").read_bytes()
        self.data = summary.load_summary()

    def test_runs_alone_in_isolated_python(self):
        shutil.copyfile(summary.__file__, self.directory/"verify.py")
        self.path.write_bytes(self.raw)
        cmd = [sys.executable, "-I", "-S", "verify.py", "summary.json"]
        result = subprocess.run(cmd, cwd=self.directory, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        notice, report = result.stdout.split("\n", 1)
        self.assertIn("does not replay", notice)
        self.assertEqual(json.loads(report), summary.summarize(self.data))
        self.path.write_bytes(self.raw + b" ")
        result = subprocess.run(cmd, cwd=self.directory, text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("SHA-256 mismatch", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_metadata_counts_and_fields(self):
        for key in ("scope", "collector", "plan_sha256", "recording_sha256"):
            with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, key):
                summary.summarize(dict(self.data, **{key: "changed"}))
        for key, value in (("machines", 64.0), ("operations", 0), ("events", True), ("extra", 1)):
            arm = dict(self.data["fresh"], **{key: value})
            with self.subTest(key=key), self.assertRaises(RuntimeError):
                summary.summarize(dict(self.data, fresh=arm))
        for changed in ([], {}, dict(self.data, extra=True), dict(self.data, shared=None)):
            with self.assertRaises(RuntimeError):
                summary.summarize(changed)

    def test_invalid_measurements_and_phase_types(self):
        for value in (True, 0, -1, 2**63, None, "7", 1.0):
            for key in ("preparation_us", "grade_us", "fork_us", "cpu_us", "elapsed_us"):
                data = deepcopy(self.data)
                if isinstance(data["shared"][key], list):
                    data["shared"][key][1] = value
                else:
                    data["shared"][key] = value
                with self.subTest(key=key, value=value), self.assertRaises(RuntimeError):
                    summary.summarize(data)

    def test_malformed_or_changed_file(self):
        for raw, reason in ((b'{"fresh":{"x":1,"x":2}}', "duplicate"),
                            (b'{"name":', "summary JSON"), (b'\xff', "summary JSON"),
                            (b' ' * 8193, "exceeds"), (b'{}', "summary fields"),
                            (self.raw.replace(b"52960276", b"52960277"), "SHA-256")):
            self.path.write_bytes(raw)
            with self.subTest(reason=reason), self.assertRaisesRegex(RuntimeError, reason):
                summary.load_summary(self.path)
