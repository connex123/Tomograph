from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pending_review as review


def fixture():
    # Add synthetic CLI observations and refusal windows to the prior reply drill.
    reply = review.reply_review.recording()
    attempts, refusals = [], []
    for writer, parent in zip(reply["epoch"]["supervisor"]["writers"][:2], reply["supervisors"][:2], strict=True):
        action = writer["mode"]
        attempts.append(dict(action=action, machine=1, at_ns=writer["marker_ns"]+1))
        for offset in (1, 4):
            start = parent["cli"]["reaped_ns"]+offset
            refusals.append(dict(pending=action, start_ns=start, drop_ns=start+1, end_ns=start+2, status=76))
    return dict(schema="tomo.pending.v1", reply=reply, attempts=attempts, refusals=refusals)


class PendingReview(unittest.TestCase):
    def test_published_run(self):
        self.assertEqual(review.published(), dict(attempts=2, refusals=4, confirmed=2, progress=9))

    def test_pin_covers_entire_recording(self):
        raw = json.dumps(fixture()).encode()
        with TemporaryDirectory() as directory, patch.object(review, "ROOT", Path(directory)), \
                patch.object(review, "PIN", sha256(raw).hexdigest()):
            path = review.ROOT/"pending.json"
            path.write_bytes(raw)
            self.assertEqual(review.published(), dict(attempts=2, refusals=4, confirmed=2, progress=9))
            path.write_bytes(raw+b" ")
            with self.assertRaisesRegex(ValueError, "changed pending recording"):
                review.published()

    def test_timeline_requires_validated_evidence(self):
        report = fixture()
        lines = review.timeline(report).splitlines()[1:]
        elapsed = [float(line.split()[0]) for line in lines]
        self.assertEqual(elapsed, sorted(elapsed))
        self.assertEqual(sum("Recovery refused" in line for line in lines), 4)
        self.assertEqual(sum("CLI attempt" in line for line in lines), 2)
        report["reply"]["supervisors"][1]["confirmed"] = None
        with self.assertRaises(ValueError):
            review.timeline(report)

    def test_missing_duplicate_or_reordered_events(self):
        report = fixture()
        for key in ("attempts", "refusals"):
            events = report[key]
            for value in (None, events[1:], events+[events[0]], events[::-1], [events[0]]*len(events)):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    review.analyze(report | {key: value})
        for change in ({"schema": "tomo.reply.v1"}, {"extra": 0}):
            with self.assertRaises(ValueError):
                review.analyze(report | change)

    def test_mutation_matches_the_dispatch_window_and_target(self):
        report = fixture()
        reply = report["reply"]
        writers = reply["epoch"]["supervisor"]["writers"]
        for i in (0, 1):
            cli = reply["supervisors"][i]["cli"]
            for values in (dict(machine=0), dict(machine=True), dict(machine=1.0), dict(extra=True),
                           dict(action=writers[1-i]["mode"]), dict(at_ns=writers[i]["launch_ns"]),
                           dict(at_ns=cli["done_ns"]), dict(at_ns=float(writers[i]["marker_ns"]))):
                changed = deepcopy(report)
                changed["attempts"][i].update(values)
                with self.subTest(i=i, values=values), self.assertRaises(ValueError):
                    review.analyze(changed)
        report["attempts"][1]["at_ns"] = reply["epoch"]["identity"]["steps"]["hibernated"]["host"]["end_ns"]
        with self.assertRaises(ValueError):
            review.analyze(report)

    def test_refusals_are_disjoint_and_precede_replacement(self):
        report = fixture()
        parents = report["reply"]["supervisors"]
        for i, event in enumerate(report["refusals"]):
            action = i//2
            previous = parents[action]["cli"]["reaped_ns"] if i%2 == 0 else report["refusals"][i-1]["end_ns"]
            for values in (dict(status=0), dict(status=76.0), dict(extra=None),
                           dict(pending=parents[1-action]["mode"]), dict(start_ns=previous),
                           dict(drop_ns=event["start_ns"]), dict(drop_ns=event["end_ns"]),
                           dict(drop_ns=float(event["drop_ns"])), dict(end_ns=parents[action+1]["launch_ns"])):
                changed = deepcopy(report)
                changed["refusals"][i].update(values)
                with self.subTest(i=i, values=values), self.assertRaises(ValueError):
                    review.analyze(changed)
