"""Compare the standalone browser checks and challenge edits with Python."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

import delayed_review as review

ENGINE = Path(__file__).with_name("handoff_engine.js")
RUN = """
const [record, edits] = JSON.parse(require("fs").readFileSync(0, "utf8"));
const results = edits.map(edit => {
  try { return evaluateHandoff(record, edit); }
  catch (error) { return {error: error.message}; }
});
process.stdout.write(JSON.stringify([record, results]));
"""


class HandoffEngineReview(unittest.TestCase):
    def evaluate(self, record, edits):
        proc = subprocess.run(["node", "-e", ENGINE.read_text() + RUN],
                              input=json.dumps([record, edits]), capture_output=True,
                              text=True, timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        unchanged, results = json.loads(proc.stdout)
        self.assertEqual(unchanged, record)
        return results

    def test_cli_and_browser_make_exactly_the_same_edits(self):
        data = review.recording()
        first, *edits, reset = self.evaluate(data, ["original", *review.CHALLENGES, "original"])
        self.assertEqual(first, dict(report=data, accepted=True, reason=None))
        self.assertEqual(reset, first)
        for name, result in zip(review.CHALLENGES, edits, strict=True):
            with self.subTest(name=name):
                # Observe the actual altered copy passed to Python's semantic validator.
                with patch.object(review, "analyze", wraps=review.analyze) as check:
                    expected = review.challenge(data, name)
                self.assertEqual(check.call_count, 2)
                changed = check.call_args.args[0]
                self.assertNotEqual(changed, data)
                self.assertEqual(result, dict(report=changed, accepted=False, reason=expected["reason"]))

    def test_owner_selection_is_independent_of_start_order(self):
        data = review.recording()
        pair = data["schedule"]["contenders"]
        pair[:2] = pair[1::-1]
        original, edited = self.evaluate(data, ["original", "busy-read"])
        self.assertTrue(original["accepted"])
        self.assertEqual(edited["reason"], review.challenge(data, "busy-read")["reason"])
        loser = next(c for c in edited["report"]["schedule"]["contenders"] if c["status"] == 75)
        self.assertEqual(loser["calls"], [dict(action="get", at_ns=loser["try_ns"] + 1)])

    def test_checks_are_semantic_and_bad_baselines_cannot_pass_as_challenges(self):
        data = review.recording()
        winner = next(i for i, c in enumerate(data["schedule"]["contenders"]) if c["status"] == -9)
        for path, value in [
            (("witness", "owners", 2, "locked_ns"), data["witness"]["owners"][1]["exit_ns"]),
            (("witness", "attempts", 1, "action"), "hibernate"),
            (("witness", "reply", "supervisors", 2, "confirmed", "phase"), "hibernated"),
            (("schedule", "contenders", winner, "calls", 0, "action"), "get"),
            (("schedule", "contenders", 2, "calls", 2, "at_ns"), 1),
            (("schedule", "contenders", 2, "calls", 2, "action"), "wake"),
            (("schedule", "resume_ns"), data["witness"]["owners"][1]["exit_ns"]),
        ]:
            with self.subTest(field=path):
                bad = deepcopy(data)
                target = bad
                for part in path[:-1]:
                    target = target[part]
                target[path[-1]] = value
                with self.assertRaises(ValueError) as error:
                    review.analyze(bad)
                original, edit = self.evaluate(bad, ["original", "duplicate-wake"])
                self.assertFalse(original["accepted"])
                self.assertEqual(original["reason"], str(error.exception))
                self.assertEqual(edit, dict(error=str(error.exception)))

    def test_unknown_challenge_fails(self):
        self.assertEqual(self.evaluate(review.recording(), ["other"]), [dict(error="unknown challenge")])
