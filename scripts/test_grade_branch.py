"""Cross-run and sibling substitution checks for the fork-to-grade evidence."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from infra import test_branch_grade as branch
import test_check_native_ledger as fixtures
from test_grade_flow import CLI, record


class BranchGrade(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.work.cleanup)
        root = Path(cls.work.name)
        arms = []
        for i, name in enumerate(("positive", "negative")):
            with patch.object(fixtures, "TOKEN", str(i+1)*32):
                rows = fixtures.branch_inspection(bool(i))
                record(root/name, rows, dict(schema="tomo.files.v2", inventory_empty=True,
                                             rounds=branch.details(rows, "file_check")))
            arms.append(branch.collect(root/name, bytes(range(32))))
        handoff, _ = branch.admit(*arms, CLI)
        digest = branch.bench.request(handoff, branch.SEED)["handoff_sha256"]
        rows = fixtures.grade_inspection(digest, branch.SEED)
        record(root/"grade", rows, dict(schema="tomo.grade.v2", inventory_empty=True,
                                       trials=branch.details(rows, "grade_trial")))
        grade = branch.collect(root/"grade")
        cls.bundle = dict(schema=branch.SCHEMA, positive=arms[0], negative=arms[1], grade=grade,
                          summary=branch.evaluate(*arms, grade, CLI))

    def test_recorded_live_run(self):
        path = Path(__file__).resolve().parents[1]/"docs/runs/branch-grade/run.json"
        bundle = json.loads(path.read_bytes(), object_pairs_hook=branch.live.unique)
        result = branch.replay(bundle, CLI)
        self.assertEqual(result["handoff_sha256"],
                         "208cca93ad49b223bb02f76e08a79afac9808551b78a25b14bf40221399e0db2")
        self.assertEqual(result["grade_sha256"],
                         "119f476983cba320cc582d55a09949ce397b531fe5f529503690c8df9b73ca79")

    def test_replay(self):
        raw = json.dumps(self.bundle)
        for private in ("private-", "frozen-", "machine-", fixtures.TOKEN, '"run_token": "' + "1"*32):
            self.assertNotIn(private, raw)
        result = branch.replay(json.loads(raw), CLI)
        self.assertEqual(result["tamper"]["reason"], "forbidden_change")
        self.assertEqual([result["decisions"][s]["reward"] for s in ("left", "right")], [0, 1])

    def test_wrong_challenge(self):
        with self.assertRaisesRegex(RuntimeError, "challenge"):
            branch.collect(Path(self.work.name)/"positive", bytes(32))

    def test_reject_mutations(self):
        for action, offset, field, value in [
            ("capture", 2, "parent", "r01"), ("copy_disk", -8, "source", "r04"),
            ("branch_ready", 0, "side", "right"), ("query", 0, "nonce", "f"*64),
            ("branch_plan", 0, "tamper", True), ("cold_final", 0, "nonce", "e"*64),
            ("remove_point", 0, "operation", 1), ("grade_trial", 1, "uid", 0),
        ]:
            with self.subTest(action=action):
                bundle = deepcopy(self.bundle)
                arm = "grade" if action == "grade_trial" else "positive"
                branch.details(bundle[arm], action)[offset][field] = value
                with self.assertRaises((RuntimeError, ValueError, KeyError)):
                    branch.replay(bundle, CLI)

    def test_transplanted_grade(self):
        bundle = deepcopy(self.bundle)
        bundle["negative"][-1]["elapsed_us"] += 1
        with self.assertRaisesRegex(RuntimeError, "identity mismatch"):
            branch.replay(bundle, CLI)

    def test_summary(self):
        bundle = deepcopy(self.bundle)
        bundle["summary"]["decisions"]["left"]["reward"] = 1
        with self.assertRaisesRegex(RuntimeError, "summary"):
            branch.replay(bundle, CLI)
