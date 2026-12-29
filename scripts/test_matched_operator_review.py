"""Exercise equally graded forks with real private SQLite journals and a simulated lab."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import matched_operator as operator
import matched_verify as verify
import review_repo_fork as repo
import test_check_native_ledger as fixtures

PAIRS = {"shared": ("mask", "repair"), "mask": ("baseline", "mask"), "repair": ("baseline", "repair")}
FLAGS = {"shared": "candidates", "mask": "mask-fork", "repair": "repo-fork"}
ORDER = ("mask", "repair")


class MatchedOperator(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.binary = Path(sys.executable).resolve()
        self.scanner = self.root/"scanner"
        self.scanner.write_bytes(b"scanner"*10)
        self.pin = repo.live._digest(self.scanner.read_bytes())

    def capture(self, mode="shared", order=ORDER, *, inspect_as=None, substitute=False, change_fork=False, change_request=False):
        self.calls = []
        self.payloads = []

        def simulate(root, lock, env, command, payload=None, *, work):
            self.calls.append(command[1])
            if payload is None:
                self.assertEqual(command, [self.binary, "--inspect-"+FLAGS[mode], self.scanner, self.pin])
                self.fork = work
                rows = fixtures.repo_inspected(*PAIRS[inspect_as or mode])
                scans = repo.branch.details(rows, "file_check")
                for scan in scans:
                    scan["scanner_sha256"] = self.pin
                fixtures.write_fixture(work, rows)
                report = dict(schema="tomo.repo-fork.v1", inventory_empty=True,
                              trials=repo.trials(rows), inspections=scans)
            else:
                candidate = order[len(self.payloads)]
                self.assertEqual(command, [self.binary, "--grade-"+FLAGS[candidate]])
                request = json.loads(payload)
                self.payloads.append(request)
                self.assertEqual(request["left"], repo.ledger.REPO_ORIGINAL)
                expected = repo.ledger.REPO_MASK if candidate == "mask" else repo.ledger.REPO_REPAIR
                self.assertEqual(request["right"], expected)
                # A valid grade for the other candidate still carries the requested handoff.
                actual = "mask" if substitute and candidate == "repair" else candidate
                with patch.object(fixtures, "TOKEN", str(len(self.payloads))*32):
                    rows = fixtures.repo_graded(request["handoff_sha256"], *PAIRS[actual])
                    fixtures.write_fixture(work, rows)
                report = dict(schema="tomo.repo-grade.v1", inventory_empty=True,
                              trials=repo.trials(rows, "repo_grade"))
                if change_request and len(self.payloads) == 2:
                    path = self.fork/("request-" + order[0] + ".json")
                    path.chmod(0o600)
                    path.write_bytes(payload)
                if change_fork:
                    path = self.fork/"report.json"
                    path.chmod(0o600)
                    path.write_bytes(b"{}")
            self.assertTrue(repo.live.publish(work, "report.json", repo.compact(report)))

        with patch.object(repo.live, "cli_env", return_value=dict(VIRTAX_API="lab", VIRTAX_API_KEY="mock")), \
                patch.object(repo.live, "execute", side_effect=simulate):
            return operator.capture(self.root, self.binary, self.scanner, self.pin, mode=mode, order=order)

    def test_each_candidate_gets_a_clean_original_grade_in_both_workflows(self):
        for mode, order in (("mask", ("mask",)), ("repair", ("repair",)),
                            ("shared", ORDER), ("shared", ORDER[::-1])):
            with self.subTest(mode=mode, order=order):
                result = self.capture(mode, order)
                rows, grades = result["rows"], result["grades"]
                self.assertEqual(self.payloads, verify.requests(rows, self.pin, mode, order))
                self.assertEqual(len(grades), len(order))
                observed = [[t["passed"] for t in repo.trials(g, "repo_grade")] for g in grades]
                self.assertEqual(observed, [[6, 7 if name == "mask" else 8] for name in order])
                verify.check(rows, grades, self.pin, mode, order)

    def test_replay_binds_grade_count_order_identity_and_handoff(self):
        result = self.capture()
        rows, grades = result["rows"], result["grades"]
        for changed in (grades[:1], grades[::-1], grades + grades[:1]):
            with self.assertRaises(RuntimeError):
                verify.check(rows, changed, self.pin, "shared", ORDER)
        # Even moving both grades and labels together changes the promised order.
        with self.assertRaises(RuntimeError):
            verify.check(rows, grades[::-1], self.pin, "shared", ORDER[::-1])
        for source in (rows, grades[0]):
            changed = deepcopy(grades)
            for position in (0, -1):
                changed[1][position]["details"]["run_token"] = source[0]["details"]["run_token"]
            with self.assertRaises(RuntimeError):
                verify.check(rows, changed, self.pin, "shared", ORDER)
        changed = deepcopy(grades)
        for trial in repo.branch.details(changed[1], "repo_grade"):
            trial["handoff_sha256"] = "f"*64
        with self.assertRaises(RuntimeError):
            verify.check(rows, changed, self.pin, "shared", ORDER)
        with self.assertRaises(RuntimeError):
            verify.requests(rows, "0"*64, "shared", ORDER)
        with self.assertRaises(RuntimeError):
            verify.requests(rows, self.pin, "shared", ("mask", "mask"))

    def test_wrong_fork_cannot_dispatch_any_grade(self):
        with self.assertRaises(RuntimeError):
            self.capture(inspect_as="repair")
        self.assertEqual(self.calls, ["--inspect-candidates"])

    def test_changed_fork_blocks_second_grade(self):
        with self.assertRaises(RuntimeError):
            self.capture(change_fork=True)
        self.assertEqual(self.calls, ["--inspect-candidates", "--grade-mask-fork"])

    def test_first_request_is_rechecked_after_second_dispatch(self):
        with self.assertRaises(RuntimeError):
            self.capture(change_request=True)
        self.assertEqual(self.calls, ["--inspect-candidates", "--grade-mask-fork", "--grade-repo-fork"])
        self.assertFalse((self.fork/"bundle.json").exists())

    def test_second_valid_but_mismatched_grade_cannot_publish(self):
        with self.assertRaises(RuntimeError):
            self.capture(substitute=True)
        self.assertEqual(self.calls, ["--inspect-candidates", "--grade-mask-fork", "--grade-repo-fork"])
        self.assertFalse((self.fork/"bundle.json").exists())
