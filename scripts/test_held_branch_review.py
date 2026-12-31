"""Replay held branch grading from private journals through the public verifier."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from infra import test_branch_grade as branch
import test_check_native_ledger as fixtures
from test_grade_flow import CLI, record


class HeldBranchReview(unittest.TestCase):
    challenges = (bytes(range(32)), bytes(range(32, 64)))
    pins = ("cd"*32, "ab"*32)

    @classmethod
    def make_bundle(cls, recovered):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            arms = []
            for i, name in enumerate(("positive", "negative")):
                work, secret = root/name, cls.challenges[i]
                with patch.object(fixtures, "TOKEN", str(i+1)*32):
                    rows = fixtures.held_branch(bool(i), secret, recovered=recovered[i])
                    work.mkdir(mode=0o700)
                    fixtures.write_fixture(work, rows, restart=11 if recovered[i] else None)
                    report = dict(schema="tomo.files.v2", inventory_empty=True,
                                  rounds=branch.details(rows, "file_check"))
                    branch.live.publish(work, "report.json", branch.live._encode(report))
                snapshot = (rows[:10], 1, [(1, 1)]) if recovered[i] else None
                arms.append(branch.collect_arm(work, secret, cls.pins, snapshot))
            handoff, _ = branch.admit(*arms, CLI)
            digest = branch.bench.request(handoff, branch.SEED)["handoff_sha256"]
            rows = fixtures.grade_inspection(digest, branch.SEED)
            record(root/"grade", rows, dict(schema="tomo.grade.v2", inventory_empty=True,
                                           trials=branch.details(rows, "grade_trial")))
            branch.publish_bundle(root, arms, CLI)
            return json.loads((root/"bundle.json").read_bytes(), object_pairs_hook=branch.live.unique)

    @classmethod
    def setUpClass(cls):
        cls.bundle = cls.make_bundle((True, True))

    def test_held_summary_requires_both_recoveries_and_private_answers(self):
        raw = json.dumps(self.bundle).encode()
        self.assertEqual(branch.held_summary(raw, CLI, self.challenges, self.pins),
                         dict(events=316, original=1, repair=9, cases=9, protected_edit="rejected",
                              verified_replies=16, sha256=hashlib.sha256(raw).hexdigest()))
        for questions in (None, self.challenges[::-1]):
            with self.assertRaises(RuntimeError):
                branch.held_summary(raw, CLI, questions, self.pins)
        single = json.dumps(self.make_bundle((True, False))).encode()
        with self.assertRaises(RuntimeError):
            branch.held_summary(single, CLI, self.challenges, self.pins)

    def test_held_replay(self):
        histories = set()
        for state in ((False, False), (True, False), (False, True), (True, True)):
            with self.subTest(recovery=state):
                bundle = self.bundle if all(state) else self.make_bundle(state)
                self.assertEqual(bundle["schema"], "tomo.branch-grade.held.v1")
                self.assertNotIn("private-", json.dumps(bundle))
                result = branch.replay(bundle, CLI, self.challenges, self.pins)
                self.assertEqual(result["challenge_replies_verified"], 16)
                self.assertEqual(result["tamper"]["reason"], "forbidden_change")
                self.assertEqual([result["decisions"][s]["reward"] for s in ("left", "right")], [0, 1])
                histories.add(result["handoff_sha256"])
                for restored, key in zip(state, ("positive", "negative"), strict=True):
                    rows = bundle[key]
                    self.assertEqual(branch.restart_indices(rows), (10,) if restored else ())
                    self.assertEqual(len(rows), 144)
                    [held] = branch.details(rows, "checkpoint_held")
                    marker = held["ack"]["marker"]
                    expected = hashlib.sha256(f"{marker}/private-d-parent".encode()).hexdigest()
                    self.assertEqual(held["boot"], expected)
        self.assertEqual(len(histories), 4)

    def test_reject_legacy_mix_or_unrelated_restart(self):
        legacy = json.loads((Path(__file__).resolve().parents[1]/"docs/runs/branch-grade/run.json").read_bytes())
        for change in (dict(schema=branch.SCHEMA), dict(negative=legacy["negative"]),
                       dict(grade_restart=dict(first_event=16, generation=2))):
            with self.subTest(fields=list(change)), self.assertRaises(RuntimeError):
                branch.replay(dict(self.bundle, **change), CLI)

    def test_reject_invalid_session_or_recovery_before_grading(self):
        reused = branch.details(self.bundle["positive"], "checkpoint_bound")[1]["session"]
        for action, index, key, value in (
            ("checkpoint_bound", 2, "session", reused),
            ("checkpoint_held", 0, "boot", "private-d-parent"),
            ("checkpoint_held", 0, "barrier", "0"*64),
            ("branch_plan", 0, "worker_sha256", "a"*64),
            ("capture", 1, "inventory_reads", 1),
            ("capture", 1, "operation", 9),
            ("capture", 1, "recovered", 1),
        ):
            with self.subTest(field=key), self.assertRaises((RuntimeError, ValueError)):
                rows = deepcopy(self.bundle["positive"])
                branch.details(rows, action)[index][key] = value
                branch.arm_protocol(rows)

    def test_reject_changed_writer_fence(self):
        for destination in (None, 9, 11, 56, 68):
            rows = deepcopy(self.bundle["positive"])
            generation = rows[10].pop("writer_generation")
            if destination is not None:
                rows[destination]["writer_generation"] = generation
            with self.subTest(destination=destination), self.assertRaises((RuntimeError, ValueError)):
                branch.arm_protocol(rows)
        bundle = deepcopy(self.bundle)
        bundle["positive"][10]["writer_generation"] += 1
        with self.assertRaisesRegex(RuntimeError, "identity mismatch"):
            branch.replay(bundle, CLI)

    def test_reject_wrong_private_challenge_or_pin(self):
        for pair, pins in ((self.challenges[::-1], self.pins), (self.challenges, self.pins[::-1])):
            with self.assertRaises(RuntimeError):
                branch.replay(self.bundle, CLI, pair, pins)


class RecordedHeldBranch(unittest.TestCase):
    def test_two_lost_capture_replies(self):
        path = Path(__file__).resolve().parents[1]/"docs/runs/branch-grade/held.json"
        raw = path.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(),
                         "54b2adbf55c24c2ae9f0104602045fda57f4be1076689ff7f1d1f6ef708f3179")
        data = json.loads(raw, object_pairs_hook=branch.live.unique)
        report = branch.replay(data, CLI)
        self.assertEqual(data["schema"], branch.HELD_SCHEMA)
        self.assertEqual(len(data["grade"]), 28)
        self.assertEqual(report["tamper"]["reason"], "forbidden_change")
        self.assertEqual([report["decisions"][s]["reward"] for s in ("left", "right")], [0, 1])
        pins = ("bc6510a6bae11315bb4f2c503e50bd1dc8df6e77d4a783fb53ee360142cbe23e",
                "cf79cebd9d0f8cf9f60b15d0a31d3d9c9321c352cc3c78bd58512a911498c744")
        for name in ("positive", "negative"):
            rows = data[name]
            branch.check_pins(rows, pins)
            self.assertEqual(len(rows), 144)
            self.assertEqual(branch.restart_indices(rows), (10,))
            self.assertEqual(rows[10]["writer_generation"], 2)
            self.assertTrue(rows[10]["details"]["recovered"])
            self.assertEqual(len(branch.details(rows, "checkpoint_bound")), 4)
