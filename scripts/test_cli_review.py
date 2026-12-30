from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cli_review as review


def fixture():
    # Only the inner observations are real. The outer times exercise replay locally.
    epoch = json.loads((review.ROOT/"epoch.json").read_bytes())
    parents = []
    for writer, phase in zip(epoch["supervisor"]["writers"], (None, "hibernated", "running"), strict=True):
        launch, end = writer["launch_ns"], writer["exit_ns"]
        confirmed = None if phase is None else dict(phase=phase, start_ns=launch-2, end_ns=launch-1)
        parent = dict(mode=writer["mode"], status=writer["status"], confirmed=confirmed,
                      launch_ns=launch-3, exit_ns=end+1, cli=None)
        if writer["status"] == -9:
            parent.update(exit_ns=writer["marker_ns"]+1,
                          cli=dict(blocked_ns=end+1, resume_ns=end+2, exit_ns=end+3, status=0))
        parents.append(parent)
    return dict(schema="tomo.cli.v1", epoch=epoch, supervisors=parents)


class CliReview(unittest.TestCase):
    def test_published_run(self):
        self.assertEqual(review.published(),
                         dict(supervisor_kills=2, writer_kills=2, blocked=2, completed=2, progress=9))

    def test_pinned_replay(self):
        raw = json.dumps(fixture()).encode()
        with TemporaryDirectory() as directory, patch.object(review, "ROOT", Path(directory)), \
                patch.object(review, "PIN", sha256(raw).hexdigest()):
            path = review.ROOT/"cli.json"
            path.write_bytes(raw)
            self.assertEqual(review.published(), dict(supervisor_kills=2, writer_kills=2, blocked=2, completed=2, progress=9))
            path.write_bytes(raw+b" ")
            with self.assertRaisesRegex(ValueError, "changed cli recording"):
                review.published()

    def test_only_the_cli_survives_contention(self):
        original = fixture()
        for i in (0, 1):
            cli = original["supervisors"][i]["cli"]
            writer = original["epoch"]["supervisor"]["writers"][i]
            for field, value in (
                ("exit_ns", writer["marker_ns"]), ("exit_ns", writer["exit_ns"]),
                ("cli", None), ("cli", cli | {"pid": 123}),
                ("cli", cli | {"blocked_ns": writer["exit_ns"]}),
                ("cli", cli | {"resume_ns": cli["blocked_ns"]}),
                ("cli", cli | {"exit_ns": cli["resume_ns"]}),
                ("cli", cli | {"exit_ns": original["supervisors"][i+1]["launch_ns"]}),
                ("cli", cli | {"resume_ns": float(cli["resume_ns"])}),
                ("cli", cli | {"status": False}), ("cli", cli | {"status": -9}),
                ("status", 0), ("mode", "recover"),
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
            (2, "confirmed", None), (2, "status", False), (2, "exit_ns", writers[2]["exit_ns"]),
            (2, "exit_ns", steps["stopped"]["host"]["start_ns"]), (2, "cli", parents[0]["cli"]),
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
