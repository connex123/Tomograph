"""The reviewer must be able to distinguish local computation from VM evidence."""
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import review


class FlagshipReview(unittest.TestCase):
    def invoke(self, *args):
        with tempfile.TemporaryDirectory() as directory:
            return subprocess.run([sys.executable, review.ROOT/"scripts/review.py", *args],
                                  capture_output=True, cwd=directory, timeout=90)

    def test_machine_report_and_fresh_local_batch(self):
        result = self.invoke("--case", "3", "--batch", "17", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertIs(data["live_run"], False)
        recorded, local = data["recorded"], data["local"]
        self.assertEqual(recorded["held"]["case"]["original"], 28)
        self.assertEqual(recorded["held"]["case"]["repair"], 14)
        self.assertEqual(recorded["held"]["batch"], 317)
        self.assertEqual(recorded["held"]["challenge_replies_verified"], 0)
        self.assertEqual(len(recorded["checkpoints"]), 3)
        self.assertEqual(recorded["recovery"]["replies"], 256)
        prefix = recorded["prefix"]["trials"]
        self.assertEqual(len(prefix), 6)
        self.assertEqual(sum(t["events"] for t in prefix), 254)
        self.assertEqual(sum(t["operations"] for t in prefix), 88)
        for size in (1000, 100000):
            group = [t for t in prefix if t["rows"] == size]
            self.assertEqual({t["strategy"] for t in group}, {"cold-replay", "disk-copy", "paired-restore"})
            for key in ("A", "B"):
                self.assertEqual(len({t["branches_sha256"][key] for t in group}), 1)
        pilot = recorded["e1"]
        self.assertEqual(pilot["coverage"]["incomplete_blocks"], [5])
        self.assertEqual(pilot["coverage"]["unclean_trials"], 0)
        self.assertEqual(pilot["failures"], [dict(trial=14, block=5, strategy="direct-virtax",
                                                   zero_counters=["peak_memory_bytes"])])
        self.assertEqual(pilot["medians"]["tomograph"]["elapsed_us"], 10924107)
        self.assertEqual(pilot["paired_minus_serial_us"], [101228, -101206, -2935, -47745, -50160])
        self.assertEqual(recorded["repository_phases"]["import_us"], 16087994)
        boots = recorded["boots"]
        self.assertEqual(sum(a["events"] for a in boots["arms"]), 1062)
        self.assertEqual(sum(a["operations"] for a in boots["arms"]), 382)
        repairs = [a for a in boots["arms"] if a["strategy"] == "repository-repair"]
        self.assertEqual([(a["original"], a["repair"], a["tamper"]) for a in repairs],
                         [(6, 8, "rejected")]*2)
        self.assertEqual([round(p, 1) for p in boots["comparisons"]["elapsed_us"]["by_boot_pct"]],
                         [67.7, 66.9])
        controls = recorded["repository_controls"]
        self.assertEqual((controls["events"], controls["masked"], controls["test_edit"]), (60, 7, "rejected"))
        self.assertEqual(local["repository"]["mask"]["failed"], {"partial_index": "accepted"})
        inspected = recorded["inspected_repository"]
        self.assertEqual((inspected["events"], inspected["operations"], inspected["inspections"]), (144, 54, 2))
        self.assertEqual((inspected["clean_original"], inspected["clean_repair"]), (6, 8))
        fork = recorded["repository"]
        self.assertEqual((fork["events"], fork["operations"], fork["tamper"]), (60, 22, "rejected"))
        self.assertEqual(fork["original"], local["repository"]["before"]["passed"])
        self.assertEqual(fork["repair"], local["repository"]["after"]["passed"])
        self.assertEqual(local["repository"]["checkout"]["passed"], 8)
        multi = local["multifile"]
        self.assertIs(multi["live_run"], False)
        self.assertEqual([multi[k]["passed"] for k in ("before", "writer_only", "reader_only", "after")],
                         [4, 6, 6, 8])
        self.assertEqual(local["batch"]["batch_size"], 17)
        self.assertEqual(local["batch"]["jobs"][2]["answers"][1], "153")

    def test_default_and_invalid_selection(self):
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(b"Expected 50403", result.stdout)
        self.assertIn(b"No VM started", result.stdout)
        self.assertNotIn(b"Local batch", result.stdout)
        for args in (("--case", "0"), ("--case", "10"), ("--batch", "1"), ("--batch", "1001")):
            result = self.invoke(*args)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(result.stdout)

    def test_disagreeing_replay_is_fatal(self):
        with patch.object(subprocess, "check_output", side_effect=[b"{}", b"null"]):
            with self.assertRaisesRegex(ValueError, "disagrees"):
                review.local_batch(17)

    def test_no_partial_report_when_last_check_fails(self):
        with patch.object(sys, "argv", ["review", "--json"]), patch("builtins.print") as output, \
                patch.object(review.review_repo_fork.repo_case, "run", side_effect=ValueError("changed fixture")), \
                patch.object(sys, "stderr"):
            with self.assertRaises(SystemExit) as error:
                review.main()
            self.assertEqual(error.exception.code, 1)
            output.assert_not_called()
