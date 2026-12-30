from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import subprocess
import sys
from unittest.mock import patch

import delayed_review as review
import race_review
import witness_review


def fixture():
    # Preserve the recorded CLI calls. Only the delayed schedule is synthetic.
    data = race_review.recording()
    witness = data["witness"]
    first, second = data["races"]
    owner, wake, recover = witness["owners"]
    delayed = next(c for c in second["contenders"] if c["status"] == 0)
    delayed.update(launch_ns=owner["exit_ns"]+1, ready_ns=owner["exit_ns"]+2)
    recover["launch_ns"] = delayed["launch_ns"]
    pair = sorted(first["contenders"], key=lambda c: c["status"])
    schedule = dict(release_ns=first["release_ns"], loser_exit_ns=first["loser_exit_ns"],
                    resume_ns=wake["exit_ns"]+1, contenders=pair+[delayed])
    return dict(schema="tomo.delayed.v1", witness=witness, schedule=schedule)


class DelayedReview(unittest.TestCase):
    def test_public_challenges_explain_the_contradiction_without_changing_evidence(self):
        data = review.recording()
        original = deepcopy(data)
        expected = ("unexpected wake during recovery", "invalid busy exit or loser called CLI",
                    "invalid delayed handoff")
        for case, reason in zip(review.CHALLENGES, expected, strict=True):
            with self.subTest(case=case):
                verdict = review.challenge(data, case)
                self.assertTrue(verdict["rejected"])
                self.assertEqual(verdict["reason"], reason)
                self.assertEqual(data, original)

    def test_challenge_does_not_count_a_broken_baseline_as_detection(self):
        data = fixture()
        data["schedule"]["contenders"][2]["calls"] = []
        with self.assertRaisesRegex(ValueError, "missing fresh provider reads"):
            review.challenge(data, "duplicate-wake")

    def test_review_entry_point(self):
        cmd = [sys.executable, str(Path(__file__).with_name("review.py")), "--handoff"]
        for case in ("original", *review.CHALLENGES):
            result = subprocess.run([*cmd, case, "--json"], capture_output=True, timeout=10)
            self.assertEqual(result.returncode, int(case != "original"), result.stderr)
            response = json.loads(result.stdout)
            self.assertEqual(response["accepted"], case == "original")
            self.assertEqual(response["baseline"], review.published())
            if case != "original":
                self.assertEqual(response["edit"]["change"], case)
                self.assertTrue(response["edit"]["rejected"])
        mixed = subprocess.run([*cmd, "original", "--batch", "17"], capture_output=True, timeout=10)
        self.assertEqual(mixed.returncode, 2)

    def test_published_run(self):
        self.assertEqual(review.published(), dict(busy=1, loser_calls=0, delayed_mutations=0,
                                                  attempts=2, progress=9))

    def test_verified_timeline_and_pin(self):
        data = fixture()
        raw = json.dumps(data).encode()
        with TemporaryDirectory() as folder, patch.object(review, "ROOT", Path(folder)), \
                patch.object(review, "PIN", sha256(raw).hexdigest()):
            path = review.ROOT/"delayed.json"
            path.write_bytes(raw)
            self.assertEqual(review.published(), dict(busy=1, loser_calls=0, delayed_mutations=0,
                                                      attempts=2, progress=9))
            path.write_bytes(raw+b" ")
            with self.assertRaisesRegex(ValueError, "changed delayed recording"):
                review.published()
        lines = review.timeline(data).splitlines()[1:]
        stamps = [float(line.split()[0]) for line in lines]
        self.assertEqual(stamps, sorted(stamps))
        self.assertIn("without another mutation", lines[-1])
        data["schedule"]["contenders"][2]["calls"] = []
        with self.assertRaises(ValueError):
            review.timeline(data)

    def test_existing_witness_still_rejects_overlap(self):
        data = fixture()
        review.analyze(data)
        with self.assertRaisesRegex(ValueError, "overlapping witness"):
            witness_review.analyze(data["witness"])

    def test_fast_owner_can_proceed_before_busy_exit(self):
        data = fixture()
        data["schedule"]["contenders"][:2] = data["schedule"]["contenders"][1::-1]
        # The fast winner already attempted wake when the loser was reaped.
        data["schedule"]["loser_exit_ns"] = data["witness"]["attempts"][1]["at_ns"]+1
        self.assertEqual(review.analyze(data)["loser_calls"], 0)

    def test_reject_bad_schedule_or_contender(self):
        data = fixture()
        schedule = data["schedule"]
        pair = schedule["contenders"]
        winner, loser, late = pair
        first, wake, recover = data["witness"]["owners"]
        for target, changes in (
            ("report", [dict(schema="other"), dict(extra=1), dict(schedule=None)]),
            ("schedule", [dict(contenders=pair[:2]), dict(contenders=pair[::-1]),
                          dict(release_ns=winner["ready_ns"]), dict(release_ns=late["ready_ns"]),
                          dict(loser_exit_ns=loser["try_ns"]), dict(loser_exit_ns=wake["exit_ns"]),
                          dict(resume_ns=wake["exit_ns"]), dict(resume_ns=late["try_ns"])]),
            (0, [dict(status=75), dict(status=-9.0), dict(launch_ns=winner["launch_ns"]-1),
                 dict(try_ns=wake["locked_ns"]), dict(try_ns=schedule["release_ns"])]),
            (1, [dict(launch_ns=late["launch_ns"]), dict(launch_ns=winner["launch_ns"]),
                 dict(ready_ns=loser["launch_ns"]), dict(status=-9), dict(extra=1),
                 dict(calls=[winner["calls"][0]]), dict(calls=None)]),
            (2, [dict(status=False), dict(status=75), dict(launch_ns=first["exit_ns"]),
                 dict(launch_ns=late["launch_ns"]+1), dict(try_ns=recover["locked_ns"]),
                 dict(try_ns=schedule["resume_ns"])]),
        ):
            for change in changes:
                copy = deepcopy(data)
                dest = copy if target == "report" else copy["schedule"]
                if type(target) is int:
                    dest = dest["contenders"][target]
                dest.update(change)
                with self.subTest(target=target, change=change), self.assertRaises(ValueError):
                    review.analyze(copy)

    def test_lock_lifetimes_cannot_overlap(self):
        data = fixture()
        first, wake, recover = data["witness"]["owners"]
        for change in (dict(launch_ns=first["exit_ns"]), dict(launch_ns=wake["launch_ns"]),
                       dict(locked_ns=wake["exit_ns"]), dict(locked_ns=wake["locked_ns"])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                copy = deepcopy(data)
                copy["witness"]["owners"][2].update(change)
                review.analyze(copy)

    def test_mandatory_wake_and_fresh_reads_without_repeated_mutation(self):
        data = fixture()
        fast, _, late = data["schedule"]["contenders"]
        missing = [c for c in fast["calls"] if c["action"] != "wake"]
        repeated = dict(action="wake", at_ns=late["calls"][-1]["at_ns"]+1)
        for index, calls in ((0, missing), (0, fast["calls"][1:]), (2, fast["calls"]),
                             (2, late["calls"][1:]), (2, late["calls"]+[repeated])):
            with self.subTest(index=index, calls=calls), self.assertRaises(ValueError):
                copy = deepcopy(data)
                copy["schedule"]["contenders"][index]["calls"] = calls
                review.analyze(copy)
