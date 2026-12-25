"""Tests use constructed data only. No VM or external service is contacted."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

if __package__:
    from .live_report import render, unique_object
else:
    from live_report import render, unique_object


def sample():
    return {
        "schema": "tomo.live.v1", "build": "test-only", "sdk": "0.1.15",
        "timings_ms": {"parent": 1234, "capture": 123, "A": 123, "B": 123,
                       "cold": 123, "D": 123, "cleanup": 123, "total": 2345},
        "verified": True, "inventory_empty": True,
        "witness": {
            "batch_size": 10, "expected_sum": 55, "shared_origin": True,
            "volatile_continuity": True, "cold_distinct": True,
            "branch_isolation": True, "late_restore": True,
            "grades": {"A": {"observed": 56, "reward": 0},
                       "B": {"observed": 55, "reward": 1}},
        },
    }


class LiveReport(unittest.TestCase):
    def test_cli_renders_reproducible_offline_file(self):
        with tempfile.TemporaryDirectory() as folder:
            src, dest = Path(folder) / "run.json", Path(folder) / "run.html"
            src.write_text(json.dumps(sample()))
            script = Path(__file__).with_name("live_report.py")
            subprocess.run([sys.executable, script, src, dest], check=True, timeout=10)
            page = dest.read_text(encoding="utf-8")
            self.assertEqual(page, render(sample()))
            for text in ("Reported verified", "Cold boot", "Late restore",
                         "2,345 ms", "CLI times SDK operations", "guest commands"):
                self.assertIn(text, page)
            self.assertNotIn("<script", page)
            self.assertNotIn("https://", page)

    def test_missing_or_conflicting_evidence_downgrades_status(self):
        for key in ("verified", "inventory_empty"):
            self.assertIn("Review required", render({**sample(), key: False}))
        witness = sample()["witness"]
        for key, value in witness.items():
            if type(value) is bool:
                modified = {**witness, key: False}
                self.assertIn("Review required", render({**sample(), "witness": modified}))
        self.assertIn("Review required", render({**sample(), "witness": {}}))
        witness["grades"]["A"]["reward"] = 1
        self.assertIn("Review required", render({**sample(), "witness": witness}))

    def test_synthetic_and_untrusted_values(self):
        data = sample()
        data["witness"].update(source="synthetic", secret="never include this")
        data["build"] = '</code><script>alert("x")</script>'
        page = render(data)
        self.assertIn("Synthetic fixture", page)
        self.assertNotIn("Reported verified", page)
        self.assertNotIn("never include this", page)
        self.assertNotIn("<script>", page)
        self.assertIn("&lt;script&gt;", page)

    def test_invalid_data_and_zero_duration(self):
        for value in (None, False, -1, float("inf"), float("nan"), "2; color:red"):
            data = sample()
            data["timings_ms"]["A"] = value
            with self.assertRaises(ValueError):
                render(data)
        with self.assertRaises(ValueError):
            render({**sample(), "verified": "true"})
        with self.assertRaises(ValueError):
            json.loads('{"verified":false, "verified":true}', object_pairs_hook=unique_object)
        data = sample()
        data["timings_ms"] = dict.fromkeys(data["timings_ms"], 0)
        self.assertIn("width:0.0000%", render(data))



class RecordedCampaign(unittest.TestCase):
    def test_published_matrix_and_dashboard(self):
        folder = Path(__file__).resolve().parents[1] / "docs/runs/native"
        runs = json.loads((folder / "reports.json").read_text(), object_pairs_hook=unique_object)
        self.assertEqual([r["witness"]["batch_size"] for r in runs], [17, 2, 1000, 10000, 17, 73])
        for report in runs:
            self.assertIn("Reported verified", render(report))
            timings = report["timings_ms"]
            self.assertGreaterEqual(timings["total"], sum(v for k, v in timings.items() if k != "total"))
        self.assertEqual((folder / "batch-17.html").read_text(), render(runs[0]))


if __name__ == "__main__":
    unittest.main()
