"""The reviewer summary must come from the verified recording."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import held_review

ROOT = Path(__file__).resolve().parents[1]
GRADER = ROOT / "target/debug/tomo"


class HeldSummary(unittest.TestCase):
    def test_recorded_outcomes(self):
        result = held_review.review(ROOT, GRADER)
        self.assertEqual(json.loads(json.dumps(result)), result)
        self.assertEqual((result["events"], result["grade_events"], result["batch"]), (316, 28, 317))
        self.assertEqual(result["scores"], {"left": 1, "right": 9})
        self.assertEqual(result["cases"], 9)
        self.assertEqual(result["case"], dict(number=2, events=318, unique_ids=317,
                                              expected=50403, original=50404, repair=50403))
        self.assertEqual(result["test_edit"], "forbidden_change")
        self.assertEqual(result["challenge_replies_verified"], 0)
        for name in ("positive", "negative"):
            self.assertEqual(result["arms"][name], dict(
                events=144, restart_event=11, generation=2, operation=10, inspections=2, bound_workers=4,
                sums=dict(parent=50403, a=50404, b=50403, cold=None, d=50403)))

    def test_select_case(self):
        self.assertEqual(held_review.review(ROOT, GRADER, 1)["case"],
                         dict(number=1, events=317, unique_ids=317, expected=50403, original=50403, repair=50403))
        self.assertEqual(held_review.review(ROOT, GRADER, 9)["case"],
                         dict(number=9, events=82, unique_ids=41, expected=22334, original=43374, repair=22334))
        for case in (0, 10, True, 2.0):
            with self.subTest(case=case), self.assertRaisesRegex(RuntimeError, "invalid seeded case"):
                held_review.review(ROOT, GRADER, case)

    def test_refuse_changed_recording_before_grading(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / held_review.RECORDING
            path.parent.mkdir(parents=True)
            path.write_bytes((ROOT / held_review.RECORDING).read_bytes() + b" ")
            with self.assertRaisesRegex(RuntimeError, "digest mismatch"):
                held_review.review(Path(directory), Path(directory) / "nonexistent")

    def test_replay_rejects_false_score_even_if_repinned(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / held_review.RECORDING
            path.parent.mkdir(parents=True)
            data = json.loads((ROOT / held_review.RECORDING).read_bytes())
            data["summary"]["decisions"]["left"]["reward"] = 1
            raw = json.dumps(data).encode()
            path.write_bytes(raw)
            with patch.object(held_review, "SHA256", hashlib.sha256(raw).hexdigest()), \
                    self.assertRaisesRegex(RuntimeError, "summary mismatch"):
                held_review.review(Path(directory), GRADER)

    def test_reject_wrong_scanner(self):
        with patch.object(held_review, "PINS", (held_review.PINS[0], "0"*64)), \
                self.assertRaisesRegex(RuntimeError, "wrong artifacts"):
            held_review.review(ROOT, GRADER)
