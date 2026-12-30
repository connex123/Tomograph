from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import reply_review as review


def fixture():
    # The epoch is recorded. Only the witness and supervisor times are synthetic.
    epoch = json.loads((review.ROOT/"epoch.json").read_bytes())
    parents = []
    previous = None
    for writer in epoch["supervisor"]["writers"]:
        launch, end = writer["launch_ns"], writer["exit_ns"]
        check = None if previous is None else dict(phase=previous, start_ns=launch-2, end_ns=launch-1)
        parent = dict(mode=writer["mode"], status=writer["status"], confirmed=check,
                      launch_ns=launch-3, exit_ns=end+1, cli=None)
        if writer["status"] == -9:
            previous = {"hibernate": "hibernated", "wake": "running"}[writer["mode"]]
            marker = writer["marker_ns"]
            observed = dict(start_ns=marker+2, end_ns=marker+3, phase=previous)
            parent.update(exit_ns=marker+4,
                          cli=dict(done_ns=marker+1, observed=observed, reaped_ns=end+1, status=0))
        parents.append(parent)
    return dict(schema="tomo.reply.v1", epoch=epoch, supervisors=parents)


class ReplyReview(unittest.TestCase):
    def test_published_run(self):
        self.assertEqual(review.published(), dict(lost=2, confirmed=2, errors=0, progress=9))

    def test_timeline_checks_order_before_display(self):
        data = fixture()
        data["supervisors"][0]["cli"]["status"] = 42
        lines = review.timeline(data).splitlines()[1:]
        elapsed = [float(line.split()[0]) for line in lines]
        self.assertEqual(elapsed, sorted(elapsed))
        self.assertIn("Witness collected exit status 42", lines[5])
        self.assertIn("Replacement confirmed B was hibernated", lines[6])
        data["supervisors"][0]["cli"]["reaped_ns"] = 0
        with self.assertRaises(ValueError):
            review.timeline(data)

    def test_pinned_replay(self):
        raw = json.dumps(fixture()).encode()
        with TemporaryDirectory() as directory, patch.object(review, "ROOT", Path(directory)), \
                patch.object(review, "PIN", sha256(raw).hexdigest()):
            path = review.ROOT/"reply.json"
            path.write_bytes(raw)
            self.assertEqual(review.published(), dict(lost=2, confirmed=2, errors=0, progress=9))
            path.write_bytes(raw+b" ")
            with self.assertRaisesRegex(ValueError, "changed reply recording"):
                review.published()

    def test_exit_code_cannot_substitute_for_provider_observations(self):
        report = fixture()
        first, second, final = report["supervisors"]
        first["cli"]["status"] = 42
        self.assertEqual(review.analyze(report), dict(lost=2, confirmed=2, errors=1, progress=9))
        second["cli"]["status"] = 255
        self.assertEqual(review.analyze(report)["errors"], 2)
        final["confirmed"]["phase"] = second["cli"]["observed"]["phase"] = "hibernated"
        with self.assertRaises(ValueError):
            review.analyze(report)

    def test_order_and_observations(self):
        original = fixture()
        parents = original["supervisors"]
        for i in (0, 1):
            parent, replacement = parents[i:i+2]
            writer = original["epoch"]["supervisor"]["writers"][i]
            cli = parent["cli"]
            observed = cli["observed"]
            for patch_cli in (
                {"done_ns": writer["marker_ns"]}, {"done_ns": float(cli["done_ns"])},
                {"reaped_ns": writer["exit_ns"]}, {"reaped_ns": replacement["launch_ns"]},
                {"observed": None}, {"observed": replacement["confirmed"]},
                {"observed": observed | {"phase": "unknown"}},
                {"observed": observed | {"start_ns": cli["done_ns"]}},
                {"observed": observed | {"end_ns": observed["start_ns"]}},
                {"observed": observed | {"end_ns": parent["exit_ns"]}},
                {"observed": observed | {"extra": None}}, {"extra": 1},
                {"status": -9}, {"status": 256}, {"status": False}, {"status": 0.0},
            ):
                changed = deepcopy(original)
                changed["supervisors"][i]["cli"].update(patch_cli)
                with self.subTest(i=i, patch=patch_cli), self.assertRaises(ValueError):
                    review.analyze(changed)
            for confirmation in (None, observed, replacement["confirmed"] | {"phase": "wrong"}):
                changed = deepcopy(original)
                changed["supervisors"][i+1]["confirmed"] = confirmation
                with self.subTest(i=i, confirmation=confirmation), self.assertRaises(ValueError):
                    review.analyze(changed)

    def test_reject_other_profiles_and_unsafe_epoch(self):
        report = fixture()
        with self.assertRaises(ValueError):
            review.analyze(report | {"schema": "tomo.cli.v1"})
        report["epoch"]["verdict"]["advice"] = True
        with self.assertRaisesRegex(ValueError, "unsafe shadow verdict"):
            review.analyze(report)
