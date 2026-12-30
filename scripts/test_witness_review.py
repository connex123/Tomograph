from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pending_review
import witness_review as review


def fixture():
    # Retain the recorded replies and CLI counts. Only witness lifetimes are synthetic.
    recorded = pending_review.recording()
    reply = recorded["reply"]
    owners = []
    for i, parent in enumerate(reply["supervisors"]):
        launch = parent["launch_ns"]
        last = parent["cli"]["reaped_ns"] if parent["cli"] else parent["exit_ns"]
        owners.append(dict(mode=parent["mode"], launch_ns=launch-2, locked_ns=launch-1,
                           source="inherited" if i == 0 else "reopened",
                           blocked_ns=last+1, exit_ns=last+2, status=parent["status"]))
    return dict(schema="tomo.witness.v1", reply=reply, attempts=recorded["attempts"], owners=owners)


class WitnessReview(unittest.TestCase):
    def test_published_run(self):
        self.assertEqual(review.published(), dict(kills=2, reopened=2, blocked=3,
                                                  attempts=2, confirmed=2, progress=9))

    def test_pin_covers_witness_and_reply(self):
        raw = json.dumps(fixture()).encode()
        with TemporaryDirectory() as directory, patch.object(review, "ROOT", Path(directory)), \
                patch.object(review, "PIN", sha256(raw).hexdigest()):
            path = review.ROOT/"witness.json"
            path.write_bytes(raw)
            self.assertEqual(review.published(), dict(kills=2, reopened=2, blocked=3, attempts=2,
                                                     confirmed=2, progress=9))
            path.write_bytes(raw+b" ")
            with self.assertRaisesRegex(ValueError, "changed witness recording"):
                review.published()

    def test_timeline_replays_only_verified_handoffs(self):
        report = fixture()
        lines = review.timeline(report).splitlines()[1:]
        elapsed = [float(line.split()[0]) for line in lines]
        self.assertEqual(elapsed, sorted(elapsed))
        self.assertEqual(sum("Contender refused" in line for line in lines), 3)
        self.assertEqual(sum("Lab lock reopened" in line for line in lines), 2)
        report["reply"]["supervisors"][1]["confirmed"] = None
        with self.assertRaises(ValueError):
            review.timeline(report)

    def test_rejects_missing_extra_or_reordered_evidence(self):
        report = fixture()
        for key in ("owners", "attempts"):
            events = report[key]
            for value in (None, events[:-1], events[::-1], events+[events[0]], [events[0]]*len(events)):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    review.analyze(report | {key: value})
        for change in ({"schema": "tomo.reply.v1"}, {"extra": 1}):
            with self.assertRaises(ValueError):
                review.analyze(report | change)
        report["attempts"][0]["machine"] = 0
        with self.assertRaises(ValueError):
            review.analyze(report)

    def test_requires_exclusive_ownership_through_contention(self):
        report = fixture()
        parents = report["reply"]["supervisors"]
        steps = report["reply"]["epoch"]["identity"]["steps"]
        previous = steps["resumed"]["host"]["end_ns"]
        for i, owner in enumerate(report["owners"]):
            last = parents[i]["cli"]["reaped_ns"] if i < 2 else parents[i]["exit_ns"]
            for change in (
                dict(mode="other"), dict(extra=1), dict(source="reopened" if i == 0 else "inherited"),
                dict(status=0 if i < 2 else -9), dict(status=float(owner["status"])),
                dict(launch_ns=previous), dict(locked_ns=owner["launch_ns"]),
                dict(locked_ns=parents[i]["launch_ns"]), dict(locked_ns=float(owner["locked_ns"])),
                dict(blocked_ns=last), dict(blocked_ns=owner["exit_ns"]), dict(blocked_ns=True),
                dict(exit_ns=owner["blocked_ns"]),
            ):
                data = deepcopy(report)
                data["owners"][i].update(change)
                with self.subTest(index=i, change=change), self.assertRaises(ValueError):
                    review.analyze(data)
            previous = owner["exit_ns"]
        report["owners"][-1]["exit_ns"] = steps["stopped"]["host"]["start_ns"]
        with self.assertRaises(ValueError):
            review.analyze(report)
