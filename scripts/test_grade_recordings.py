"""Regression tests for the offline campaign audit."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from audit_recordings import ROOT, audit, check_freshness, verify


class RecordingAudit(unittest.TestCase):
    def test_cli_replays_all_five_drills(self):
        output = subprocess.check_output([sys.executable, ROOT/"scripts/audit_recordings.py", "--json"])
        report = json.loads(output)
        self.assertEqual((report["events"], report["replies"]), (1530, 80))
        rows = {row["name"]: row for row in report["recordings"]}
        self.assertEqual(set(rows), {"review", "active", "removal", "capture", "inspection"})
        self.assertEqual(rows["review"]["restarts"], {})
        self.assertEqual(rows["active"]["restarts"], {"grade": [16]})
        self.assertEqual(rows["removal"]["restarts"], {"grade": [16, 19]})
        for name, n in (("capture", 57), ("inspection", 70)):
            self.assertEqual(rows[name]["restarts"], {"positive": [n], "negative": [n]})
        for row in rows.values():
            self.assertEqual(row["scores"], {"left": 1, "right": 9})
            self.assertEqual(row["test_edit"], "forbidden_change")

    def test_reuse_across_individually_valid_recordings(self):
        first, pair, _ = verify("capture")
        second, other, _ = verify("inspection")
        seen = set()
        check_freshness(seen, first, pair)
        check_freshness(seen.copy(), second, other)
        with self.assertRaisesRegex(RuntimeError, "reviewer input"):
            check_freshness(seen.copy(), second, (other[0], pair[0]))
        with self.assertRaisesRegex(RuntimeError, "run token"):
            check_freshness(seen.copy(), first, pair)
        for action, field in (("prepared", "marker"), ("query", "nonce")):
            with self.subTest(field=field):
                value = next(r["details"][field] for r in second["negative"] if r["action"] == action)
                with self.assertRaisesRegex(RuntimeError, field):
                    check_freshness(seen | {value}, second, other)

    def test_changed_recording_stops_before_grading(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)/"docs/runs/branch-grade"
            base.mkdir(parents=True)
            (base/"review.json").write_bytes(b"{}")
            with self.assertRaisesRegex(RuntimeError, "review failed verification .*unreviewed"):
                audit(Path(temp))
