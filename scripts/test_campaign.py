"""Regression checks for the offline campaign explorer."""
import json
import unittest
from pathlib import Path

if __package__:
    from .campaign import generate
else:
    from campaign import generate

NATIVE = Path(__file__).resolve().parents[1] / "docs/runs/native"


class Campaign(unittest.TestCase):
    def setUp(self):
        self.records = json.loads((NATIVE / "reports.json").read_text())

    def test_reproducible_artifact_and_complete_campaign(self):
        page = generate(self.records)
        self.assertEqual(page, (NATIVE / "campaign.html").read_text(encoding="utf-8"))
        self.assertEqual(page.count('type="radio"'), len(self.records))
        for i, r in enumerate(self.records, 1):
            self.assertIn(f"#select{i}:checked) #run{i}", page)
            self.assertIn(f'id="run{i}"', page)
            self.assertIn(f"Batch {r['witness']['batch_size']:,}", page)
        self.assertEqual(page.count("Batch 17<"), 2)
        for text in ("48 ms", "1,228.5 ms", "265.5 ms", "7,526.5 ms",
                     "153 → 154", "153 → 156", "0 → 0"):
            self.assertIn(text, page)

    def test_no_active_content_or_raw_metadata(self):
        run = self.records[0]
        run["build"] = "</code><script>evil()</script>"
        run["private"] = "secret-value"
        page = generate([run])
        self.assertNotIn("<script", page)
        self.assertNotIn("secret-value", page)
        self.assertNotIn("https:", page)
        self.assertIn("&lt;script&gt;", page)
        self.assertIn("left:50.000%", page)

    def test_incomplete_or_mixed_campaign_rejected(self):
        for key, value in [("inventory_empty", False), ("verified", False),
                           ("source", "synthetic"), ("build", "other")]:
            with self.assertRaises(ValueError):
                generate([self.records[0], {**self.records[1], key: value}])
        for value in ([], {}, None):
            with self.assertRaises(ValueError):
                generate(value)
        self.records[-1]["witness"]["grades"]["A"]["observed"] = 0
        with self.assertRaises(ValueError):
            generate(self.records)


if __name__ == "__main__":
    unittest.main()
