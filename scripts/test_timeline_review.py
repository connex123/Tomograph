"""Cross-check the public timeline's three simulated edits with the real replay CLI."""
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
RECORDING = ROOT / "docs/runs/proof/portable/recording.json"


def replay(path):
    return subprocess.run(
        [sys.executable, "infra/public_pool.py", path], cwd=ROOT, capture_output=True, text=True, timeout=30)


class TimelineReview(unittest.TestCase):
    def test_packaged_timeline_matches_checkout(self):
        subprocess.run([sys.executable, "scripts/package_timeline.py", "--check"],
                       cwd=ROOT, capture_output=True, text=True, check=True, timeout=30)

    def test_recorded_evidence_passes(self):
        replayed = replay(RECORDING)
        self.assertEqual(replayed.returncode, 0, replayed.stderr)
        result = json.loads(replayed.stdout)
        self.assertEqual(result["events"], 347)
        self.assertEqual(result["fresh_vms"], 4)
        self.assertEqual((result["original"], result["repair"]), (1, 9))
        self.assertEqual(result["protected_edit"], "rejected")

    def test_one_edit_at_a_time_blocks_replay(self):
        edits = [
            ("positive", 11, ("inventory_reads",), 2, 1),
            ("negative", 87, ("files", "right", "test"),
             "assert retry_total == 50404\n", "assert retry_total == 50403\n"),
            ("grade", 37, ("answers", 0), "50403", "50404"),
        ]
        with TemporaryDirectory() as folder:
            path = Path(folder) / "edited.json"
            for stream, event, fields, original, replacement in edits:
                with self.subTest(stream=stream, event=event):
                    bundle = json.loads(RECORDING.read_bytes())
                    target = bundle[stream][event - 1]["details"]
                    for field in fields[:-1]:
                        target = target[field]
                    self.assertEqual(target[fields[-1]], original)
                    target[fields[-1]] = replacement
                    path.write_text(json.dumps(bundle), encoding="utf-8")
                    standalone = subprocess.run(
                        [sys.executable, "-I", "-S", "scripts/verify_portable.py", path],
                        cwd=ROOT, capture_output=True, timeout=15)
                    self.assertEqual(standalone.returncode, 1)
                    self.assertIn(b"Recording rejected", standalone.stderr)
                    self.assertFalse(standalone.stdout)
                    rejected = replay(path)
                    self.assertEqual(rejected.returncode, 1, rejected.stderr)
                    self.assertEqual(rejected.stdout, "")
                    self.assertRegex(rejected.stderr, r"^Public pool verification failed \((RuntimeError|ValueError)\)$")
