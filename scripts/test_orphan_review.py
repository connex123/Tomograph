from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import orphan_review as review


def fixture():
    # Only the inner observations are real. The outer times exercise replay locally.
    epoch = json.loads((review.ROOT/"epoch.json").read_bytes())
    parents = []
    for writer, phase in zip(epoch["supervisor"]["writers"], (None, "hibernated", "running"), strict=True):
        launch, marker = writer["launch_ns"], writer["marker_ns"]
        confirmed = None if phase is None else dict(phase=phase, start_ns=launch-2, end_ns=launch-1)
        parent = dict(mode=writer["mode"], status=writer["status"], confirmed=confirmed,
                      launch_ns=launch-3, exit_ns=writer["exit_ns"]+1, ready_ns=None, release_ns=None,
                      blocked_ns=[])
        if writer["status"] == -9:
            parent.update(ready_ns=marker-4, exit_ns=marker-3, release_ns=marker-1,
                          blocked_ns=[marker-2, marker+1])
        parents.append(parent)
    return dict(schema="tomo.orphan.v1", epoch=epoch, supervisors=parents)


class OrphanReview(unittest.TestCase):
    def test_published_run(self):
        self.assertEqual(review.published(), dict(supervisor_kills=2, writer_kills=2, blocked=4, progress=9))

    def test_pinned_replay(self):
        raw = json.dumps(fixture()).encode()
        with TemporaryDirectory() as directory, patch.object(review, "ROOT", Path(directory)), \
                patch.object(review, "PIN", sha256(raw).hexdigest()):
            path = review.ROOT/"orphan.json"
            path.write_bytes(raw)
            self.assertEqual(review.published(), dict(supervisor_kills=2, writer_kills=2, blocked=4, progress=9))
            path.write_bytes(raw+b" ")
            with self.assertRaisesRegex(ValueError, "changed orphan recording"):
                review.published()

    def test_both_blocked_attempts_must_bracket_release_and_dispatch(self):
        original = fixture()
        for i in (0, 1):
            p = original["supervisors"][i]
            first, second = p["blocked_ns"]
            w = original["epoch"]["supervisor"]["writers"][i]
            for field, value in (
                ("ready_ns", w["launch_ns"]), ("ready_ns", p["exit_ns"]),
                ("exit_ns", first), ("release_ns", first), ("release_ns", w["marker_ns"]),
                ("blocked_ns", [first]), ("blocked_ns", [first, first]), ("blocked_ns", [second, first]),
                ("blocked_ns", [first, w["marker_ns"]]), ("blocked_ns", [first, w["exit_ns"]]),
                ("blocked_ns", [first, second, second]), ("blocked_ns", [first, float(second)]),
                ("blocked_ns", None), ("release_ns", True), ("status", 0), ("mode", "recover"),
            ):
                changed = deepcopy(original)
                changed["supervisors"][i][field] = value
                with self.subTest(i=i, field=field, value=value), self.assertRaises(ValueError):
                    review.analyze(changed)

    def test_takeover_requires_death_and_fresh_confirmation(self):
        original = fixture()
        parents = original["supervisors"]
        writers = original["epoch"]["supervisor"]["writers"]
        for i in (1, 2):
            for key, value in (("phase", "wrong"), ("start_ns", parents[i]["launch_ns"]),
                               ("end_ns", writers[i]["launch_ns"]), ("worker", "extra")):
                changed = deepcopy(original)
                changed["supervisors"][i]["confirmed"][key] = value
                with self.subTest(index=i, field=key), self.assertRaises(ValueError):
                    review.analyze(changed)
        steps = original["epoch"]["identity"]["steps"]
        for i, field, value in (
            (0, "launch_ns", steps["resumed"]["host"]["end_ns"]),
            (0, "confirmed", parents[1]["confirmed"]), (0, "pid", 5),
            (1, "launch_ns", writers[0]["exit_ns"]), (2, "launch_ns", writers[1]["exit_ns"]),
            (1, "ready_ns", steps["hibernated"]["host"]["end_ns"]),
            (2, "confirmed", None), (2, "status", False), (2, "exit_ns", writers[2]["exit_ns"]),
            (2, "exit_ns", steps["stopped"]["host"]["start_ns"]), (2, "blocked_ns", [1]),
            (2, "ready_ns", 0), (2, "release_ns", 0),
        ):
            changed = deepcopy(original)
            changed["supervisors"][i][field] = value
            with self.subTest(index=i, field=field), self.assertRaises(ValueError):
                review.analyze(changed)

    def test_epoch_and_schema_checked_without_pin(self):
        changed = fixture()
        changed["epoch"]["verdict"]["advice"] = True
        with self.assertRaisesRegex(ValueError, "unsafe shadow verdict"):
            review.analyze(changed)
        for edit in ({"supervisors": []}, {"schema": "wrong"}, {"extra": 1}):
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                review.analyze(fixture() | edit)
