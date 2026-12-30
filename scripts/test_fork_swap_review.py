"""Exercise the live swap operator with local subprocesses and private journals."""
from copy import deepcopy
from inspect import signature
import json
import unittest
from unittest.mock import patch

import fork_swap as swap
import review_multifile as op
import test_inspection_gate_review as fixture


class PublishedSwap(unittest.TestCase):
    def test_both_controls_match_original_run(self):
        report = swap.published()
        expected = op.published()["pairs"][0]["results"]
        self.assertEqual([pair["results"] for pair in report["pairs"]], [expected, expected])
        self.assertEqual((report["blocked"], report["blocked_launches"], report["approved_boots"]), (2, 0, 4))


class ForkSwap(unittest.TestCase):
    def setUp(self):
        self.operator = fixture.InspectionGate()
        self.addCleanup(self.operator.doCleanups)
        self.operator.setUp()
        lab = self.lab = self.operator.lab
        self.out = lab.root/"swap"
        self.pin = swap.freeze(self.out, lab.binary, lab.pin)
        self.path = self.out/"swap.json"

    def capture(self):
        lab = self.lab
        with patch.object(op.e1_scale, "check_endpoint"), \
                patch.object(op.repo.live, "cli_env", return_value=self.operator.env), \
                patch.object(op.repo.live, "execute", self.operator.dispatch):
            return swap.capture(self.out, lab.root, lab.binary, lab.scanner, self.pin)

    def test_both_directions_before_matched_controls(self):
        parameters = signature(op.dispatch_grade)
        with patch.object(op, "dispatch_grade", wraps=op.dispatch_grade) as dispatch:
            report = self.capture()
        self.assertEqual([report[k] for k in ("blocked", "blocked_launches", "approved_launches",
                                              "approved_boots")], [2, 0, 2, 4])
        self.assertEqual(self.lab.calls, ["--inspect-ledger-complete"]*2 + ["--grade-ledger-complete"]*2)
        raw = self.path.read_bytes()
        self.assertNotIn(self.operator.env["VIRTAX_API_KEY"].encode(), raw)
        self.assertNotIn(str(self.lab.root).encode(), raw)
        data = json.loads(raw)
        rows = [b["rows"] for b in data["bundles"]]
        local = op.case.run()
        requests = [op.admit(r, "complete", self.lab.pin, local) for r in rows]
        self.assertNotEqual(requests[0]["handoff_sha256"], requests[1]["handoff_sha256"])
        for side in op.SIDES:
            self.assertEqual(requests[0][side], requests[1][side])
        expected = [(0, 1), (1, 0), (0, 0), (1, 1)]
        for call, (fork, source) in zip(dispatch.call_args_list, expected, strict=True):
            args = parameters.bind(*call.args, **call.kwargs).arguments
            self.assertEqual(args["inspection"], dict(rows=rows[fork], request=requests[source]))
            if fork != source:
                self.assertFalse(any(args["job"].iterdir()))
        self.assertEqual(swap.replay(self.out, report["sha256"]), report)
        with self.assertRaises((RuntimeError, ValueError)):
            swap.replay(self.out, "0"*64)
        with self.assertRaises((RuntimeError, ValueError)):
            self.capture()
        self.assertEqual(len(self.lab.calls), 4)

    def test_replay_checks_semantics_even_with_a_new_digest(self):
        self.capture()
        original = json.loads(self.path.read_bytes())
        self.path.chmod(0o600)
        for change in ("swap_order", "duplicate_swap", "missing_launch", "extra_launch",
                       "missing_inventory", "missing_control", "duplicate_fork", "crossed_grades",
                       "duplicate_token", "unknown_field", "matched_request", "matched_fork", "published"):
            altered = deepcopy(original)
            attempts = altered["attempts"]
            first, second = altered["bundles"]
            if change == "swap_order":
                attempts[0], attempts[1] = attempts[1], attempts[0]
            elif change == "duplicate_swap":
                attempts[1] = attempts[0]
            elif change == "matched_request":
                attempts[0]["request_sha256"] = attempts[2]["request_sha256"]
            elif change == "matched_fork":
                attempts[0]["fork_sha256"] = attempts[3]["fork_sha256"]
            elif change == "published":
                attempts[1]["request_published"] = True
            elif change == "missing_launch":
                attempts[-1]["events"].remove("driver")
            elif change == "extra_launch":
                attempts[0]["events"].append("driver")
            elif change == "missing_inventory":
                attempts[1]["events"].remove("disk")
            elif change == "missing_control":
                attempts.pop()
            elif change == "duplicate_fork":
                altered["bundles"][1] = first
            elif change == "crossed_grades":
                first["grade"], second["grade"] = second["grade"], first["grade"]
            elif change == "duplicate_token":
                token = first["rows"][0]["details"]["run_token"]
                for i in (0, -1):
                    second["grade"][i]["details"]["run_token"] = token
            else:
                attempts[0]["unexpected"] = True
            self.path.write_bytes(op.archive.canonical(altered))
            pin = op.digest(dict(plan=self.pin, recording=op.digest(altered)))
            with self.subTest(change=change), self.assertRaises((RuntimeError, ValueError)):
                swap.replay(self.out, pin)

    def test_unrelated_failure_does_not_count_as_rejection(self):
        with patch.object(op, "dispatch_grade", side_effect=RuntimeError("unrelated failure")), \
                self.assertRaisesRegex(RuntimeError, "unrelated failure"):
            self.capture()
        self.assertFalse(self.path.exists())

    def test_control_needs_observed_subprocess(self):
        self.operator.launch = False
        with self.assertRaises(RuntimeError):
            self.capture()
        self.assertFalse(self.path.exists())
