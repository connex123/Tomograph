from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import supervisor_review as review


def fixture():
    # Synthetic supervisor timestamps wrap a real epoch recording for tests only.
    epoch = json.loads((review.ROOT/"epoch.json").read_bytes())
    parents = []
    for writer, phase in zip(epoch["supervisor"]["writers"], (None, "hibernated", "running"), strict=True):
        start = writer["launch_ns"]
        confirmed = None if phase is None else dict(phase=phase, start_ns=start-2, end_ns=start-1)
        parents.append(dict(mode=writer["mode"], launch_ns=start-3, exit_ns=writer["exit_ns"]+1,
                            status=writer["status"], confirmed=confirmed))
    return dict(schema="tomo.supervisor-loss.v1", epoch=epoch, supervisors=parents)


class SupervisorReview(unittest.TestCase):
    def test_live_recording(self):
        self.assertEqual(review.published(), dict(supervisor_kills=2, writer_kills=2, checks=2, progress=9))

    def test_timeline_requires_verified_order(self):
        report = review.recording()
        lines = review.timeline(report).splitlines()[1:]
        times = [float(line.split()[0]) for line in lines]
        self.assertEqual(times[0], 0)
        self.assertEqual(times, sorted(times))
        self.assertEqual(sum(line.endswith("killed") for line in lines), 4)
        report["supervisors"][1]["confirmed"] = None
        with self.assertRaises(ValueError):
            review.timeline(report)

    def test_pinned_replay(self):
        raw = json.dumps(fixture()).encode()
        with TemporaryDirectory() as directory, patch.object(review, "ROOT", Path(directory)), \
                patch.object(review, "PIN", sha256(raw).hexdigest()):
            path = review.ROOT/"supervisor.json"
            path.write_bytes(raw)
            self.assertEqual(review.published(), dict(supervisor_kills=2, writer_kills=2, checks=2, progress=9))
            path.write_bytes(raw+b" ")
            with self.assertRaisesRegex(ValueError, "changed supervisor recording"):
                review.published()

    def test_reject_wrong_sequence_and_outcomes(self):
        original = fixture()
        steps = original["epoch"]["identity"]["steps"]
        writers = original["epoch"]["supervisor"]["writers"]
        parents = original["supervisors"]
        for index, key, value in (
            (0, "launch_ns", steps["resumed"]["host"]["end_ns"]),
            (0, "exit_ns", writers[0]["exit_ns"]),
            (1, "launch_ns", parents[0]["exit_ns"]),
            (1, "exit_ns", parents[2]["launch_ns"]+1),
            (2, "launch_ns", writers[2]["launch_ns"]),
            (2, "exit_ns", steps["stopped"]["host"]["start_ns"]),
            (0, "mode", "wake"), (0, "status", -15), (1, "status", 0), (2, "status", False),
            (0, "confirmed", parents[1]["confirmed"]), (2, "confirmed", None), (1, "pid", 77),
        ):
            changed = deepcopy(original)
            changed["supervisors"][index][key] = value
            with self.subTest(index=index, key=key), self.assertRaises(ValueError):
                review.analyze(changed)

    def test_reject_missing_wrong_or_late_provider_checks(self):
        original = fixture()
        for i in (1, 2):
            parent = original["supervisors"][i]
            writer = original["epoch"]["supervisor"]["writers"][i]
            for key, value in (("phase", "running" if i == 1 else "hibernated"),
                               ("start_ns", parent["launch_ns"]), ("end_ns", writer["launch_ns"]),
                               ("start_ns", parent["confirmed"]["end_ns"]), ("end_ns", 1.5),
                               ("target", "unexpected")):
                changed = deepcopy(original)
                changed["supervisors"][i]["confirmed"][key] = value
                with self.subTest(index=i, key=key), self.assertRaises(ValueError):
                    review.analyze(changed)

    def test_recheck_nested_epoch_and_reject_unknown_fields(self):
        changed = fixture()
        changed["epoch"]["verdict"]["advice"] = True
        with self.assertRaisesRegex(ValueError, "unsafe shadow verdict"):
            review.analyze(changed)
        for change in ({"supervisors": []}, {"extra": 1}, {"schema": "invalid"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                review.analyze(fixture() | change)
