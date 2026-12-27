"""Keep the judge page tied to the reviewed live recording."""
from copy import deepcopy
import json
import unittest

from inspection_replay import ROOT, branch, build


class InspectionReplay(unittest.TestCase):
    def test_verified_page_matches_repository(self):
        self.assertTrue((ROOT/"docs/demo/inspection.html").read_text() == build(),
                        "Rebuild with python3 scripts/inspection_replay.py")

    def test_both_restarts_preserve_first_scan(self):
        bundle = json.loads((ROOT/"docs/runs/branch-grade/inspection.json").read_bytes())
        for name in ("positive", "negative"):
            with self.subTest(arm=name):
                rows = bundle[name]
                self.assertEqual(rows[69]["writer_generation"], 2)
                self.assertEqual(rows[69]["details"]["role"], "inspector2")
                self.assertEqual([i for i, row in enumerate(rows, 1)
                                  if row["action"] == "file_check"], [69, 82])
                self.assertFalse(any(row["action"] in ("capture", "restore") for row in rows[69:]))
                changed = deepcopy(bundle)
                changed[name][69]["writer_generation"] = 3
                with self.assertRaisesRegex(RuntimeError, "identity mismatch"):
                    branch.replay(changed, ROOT/"target/debug/tomo")
                changed = deepcopy(bundle)
                changed[name][81]["details"]["files"]["right"]["bytes_read"] += 1
                with self.assertRaises(ValueError):
                    branch.replay(changed, ROOT/"target/debug/tomo")
