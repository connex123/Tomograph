"""Candidate admission must bind the requested fork to both clean graders."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import review_repo_fork as op
import test_check_native_ledger as fixtures


class CandidateOperator(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.binary = Path(sys.executable).resolve()
        self.scanner = self.root/"scanner"
        self.scanner.write_bytes(b"scanner"*10)
        self.pin = op.live._digest(self.scanner.read_bytes())
        self.calls = []

    def run_pair(self, mode, *, substitute=None, grade_as=None):
        commands = {"mask": "mask-fork", "shared": "candidates"}
        pairs = {"mask": ("baseline", "mask"), "shared": ("mask", "repair")}
        inspected = pairs[substitute or mode]

        def driver(root, lock, env, command, payload=None, *, work):
            self.calls.append(command[1])
            if payload is None:
                self.assertEqual(command, [self.binary, "--inspect-"+commands[mode], self.scanner, self.pin])
                rows = fixtures.repo_inspected(*inspected)
                scans = op.branch.details(rows, "file_check")
                for scan in scans:
                    scan["scanner_sha256"] = self.pin
                fixtures.write_fixture(work, rows)
                report = dict(schema="tomo.repo-fork.v1", inventory_empty=True,
                              trials=op.trials(rows), inspections=scans)
                handoff = op.live._digest(op.compact(op.branch.public_rows(rows)))
                self.request = dict(handoff_sha256=handoff,
                                    left=report["trials"][2]["source_sha256"],
                                    right=report["trials"][1]["source_sha256"])
            else:
                self.assertEqual(command, [self.binary, "--grade-"+commands[mode]])
                self.assertEqual(payload, op.compact(self.request))
                with patch.object(fixtures, "TOKEN", "7"*32):
                    rows = fixtures.repo_graded(self.request["handoff_sha256"], *pairs[grade_as or mode])
                    fixtures.write_fixture(work, rows)
                report = dict(schema="tomo.repo-grade.v1", inventory_empty=True,
                              trials=op.trials(rows, "repo_grade"))
            self.assertTrue(op.live.publish(work, "report.json", op.compact(report)))

        with patch.object(op.live, "cli_env", return_value=dict(VIRTAX_API="lab", VIRTAX_API_KEY="mock")), \
                patch.object(op.live, "execute", side_effect=driver):
            return op.capture(self.root, self.binary, self.scanner, self.pin, mode=mode)

    def test_fresh_and_shared_capture_require_matching_replay_mode(self):
        for mode, expected in (("mask", (6, 7)), ("shared", (7, 8))):
            bundle = self.run_pair(mode)
            summary = bundle["summary"]
            self.assertEqual((summary["original"], summary["masked"], summary["mode"]), (6, 7, mode))
            self.assertEqual((summary["clean_left"], summary["clean_right"]), expected)
            self.assertEqual((summary["events"], summary["operations"]), (144, 54))
            self.assertNotIn("clean_original", summary)
            self.assertEqual("repair" in summary, mode == "shared")
            path = self.root/(mode + ".json")
            path.write_bytes(op.compact(bundle))
            self.assertEqual(op.replay(path, scanner_pin=self.pin, mode=mode), summary)
            for wrong in set(op.VERSIONS) - {mode}:
                with self.subTest(mode=mode, wrong=wrong), self.assertRaises(RuntimeError):
                    op.replay(path, scanner_pin=self.pin, mode=wrong)
            with self.assertRaisesRegex(RuntimeError, "wrong scanner"):
                op.replay(path, scanner_pin="0"*64, mode=mode)
            changed = json.loads(path.read_bytes())
            changed["summary"]["clean_left"] = 8
            path.write_bytes(op.compact(changed))
            with self.assertRaisesRegex(RuntimeError, "invalid recording summary"):
                op.replay(path, mode=mode)

    def test_other_valid_inspection_cannot_authorize_grading(self):
        with self.assertRaisesRegex(RuntimeError, "wrong fork experiment"):
            self.run_pair("shared", substitute="mask")
        self.assertEqual(self.calls, ["--inspect-candidates"])
        self.assertFalse(list(self.root.glob("repo-fork-*/request.json")))

    def test_matching_handoff_cannot_hide_wrong_source_pair(self):
        with self.assertRaisesRegex(RuntimeError, "clean grade disagrees"):
            self.run_pair("mask", grade_as="shared")
        self.assertEqual(self.calls, ["--inspect-mask-fork", "--grade-mask-fork"])
        self.assertFalse(list(self.root.glob("repo-fork-*/bundle.json")))

    def test_no_uninspected_candidate_dispatch(self):
        with patch.object(op.live, "execute") as execute:
            for mode in ("shared", "mask", "invalid"):
                with self.assertRaises(RuntimeError):
                    op.capture(self.root, self.binary, mode=mode)
                with self.assertRaises(RuntimeError):
                    op.capture(self.root, self.binary, self.scanner, self.pin, controls=True, mode=mode)
            execute.assert_not_called()
