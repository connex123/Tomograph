from copy import deepcopy
import json
import unittest

import epoch_review as review


def fixture():
    # The clocks here exercise the verifier only. Nothing synthetic is published.
    identity = json.loads((review.identity_review.ROOT/"wake.json").read_bytes())
    steps = identity["steps"]
    before = steps["resumed"]["host"]["end_ns"]
    sleep = steps["hibernated"]["host"]
    wake = steps["awake"]["host"]
    writers = [
        dict(mode="hibernate", status=-9, launch_ns=before+1, marker_ns=before+2, exit_ns=before+3),
        dict(mode="wake", status=-9, launch_ns=sleep["start_ns"]-1,
             marker_ns=sleep["end_ns"]+1, exit_ns=sleep["end_ns"]+2),
        dict(mode="recover", status=0, launch_ns=wake["start_ns"]-1,
             marker_ns=wake["end_ns"]+1, exit_ns=wake["end_ns"]+2),
    ]
    return dict(schema="tomo.live-epoch.v1", identity=identity,
                supervisor=dict(schema="tomo.supervisor.v1", writers=writers),
                journal=dict(generation=3, high=2, receipts=[[1, 1, 1], [2, 3, 3]]),
                verdict=dict(old="stale", duplicate="conflict", fresh="unattributed", advice=False))


class EpochReview(unittest.TestCase):
    def test_published_drill(self):
        self.assertEqual(review.published(), dict(kills=2, writers=3, progress=9, retired=2))

    def test_extra_private_fields_cannot_enter_public_evidence(self):
        report = fixture()
        identity = report["identity"]
        stage = identity["steps"]["resumed"]
        for obj in (identity, stage, stage["host"], stage["host"]["holders"][0]):
            with self.assertRaises(ValueError):
                obj["pid"] = 100
                review.analyze(report)
            del obj["pid"]

    def test_timeline(self):
        self.assertEqual(review.analyze(fixture()), dict(kills=2, writers=3, progress=9, retired=2))

    def test_invalid_timeline_without_pin(self):
        original = fixture()
        steps = original["identity"]["steps"]
        for index, field, value in (
            (0, "launch_ns", steps["resumed"]["host"]["end_ns"]),
            (0, "marker_ns", original["supervisor"]["writers"][0]["launch_ns"]),
            (0, "exit_ns", original["supervisor"]["writers"][1]["launch_ns"]),
            (1, "launch_ns", steps["hibernated"]["host"]["start_ns"]),
            (1, "marker_ns", steps["hibernated"]["host"]["end_ns"]),
            (2, "launch_ns", steps["awake"]["host"]["start_ns"]),
            (2, "marker_ns", steps["awake"]["host"]["end_ns"]),
            (2, "exit_ns", steps["stopped"]["host"]["start_ns"]),
            (1, "mode", "hibernate"), (0, "status", -15), (2, "status", False),
        ):
            changed = deepcopy(original)
            changed["supervisor"]["writers"][index][field] = value
            with self.subTest(index=index, field=field), self.assertRaises(ValueError):
                review.analyze(changed)

    def test_invalid_evidence_without_pin(self):
        for section, field, value in (
            ("journal", "generation", 4), ("journal", "high", 1),
            ("journal", "receipts", [[1, 1, 2], [2, 3, 3]]),
            ("journal", "receipts", [[True, 1, 1], [2, 3, 3]]),
            ("journal", "receipts", [[1, 1, 1], [2, 2, 3]]),
            ("verdict", "advice", 0), ("verdict", "advice", True), ("verdict", "old", "ok"),
            ("verdict", "fresh", "ok"), ("verdict", "duplicate", "accepted"),
            ("supervisor", "writers", []), ("identity", "schema", "tomo.identity.v1"),
        ):
            changed = fixture()
            changed[section][field] = value
            with self.subTest(section=section, field=field), self.assertRaises(ValueError):
                review.analyze(changed)
        changed = fixture()
        changed["identity"]["steps"]["hibernated"]["a"]["progress"] = 1
        with self.assertRaisesRegex(ValueError, "sibling lost progress"):
            review.analyze(changed)
