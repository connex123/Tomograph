"""Cross-run and sibling substitution checks for the fork-to-grade evidence."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import subprocess
import sys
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
        cls.secrets = (bytes(range(32)), bytes(range(32, 64)))
        arms = []
        for i, name in enumerate(("positive", "negative")):
            with patch.object(fixtures, "TOKEN", str(i+1)*32):
                rows = fixtures.branch_inspection(bool(i), cls.secrets[i])
                record(root/name, rows, dict(schema="tomo.files.v2", inventory_empty=True,
                                             rounds=branch.details(rows, "file_check")))
            arms.append(branch.collect(root/name, cls.secrets[i]))
        handoff, _ = branch.admit(*arms, CLI)
        digest = branch.bench.request(handoff, branch.SEED)["handoff_sha256"]
        rows = fixtures.grade_inspection(digest, branch.SEED)
        record(root/"grade", rows, dict(schema="tomo.grade.v2", inventory_empty=True,
                                       trials=branch.details(rows, "grade_trial")))
        grade = branch.collect(root/"grade")
        cls.bundle = dict(schema=branch.SCHEMA, positive=arms[0], negative=arms[1], grade=grade,
                          summary=branch.evaluate(*arms, grade, CLI))

    def test_replay_requires_complete_review_inputs(self):
        pins = ("cd"*32, "ab"*32)
        with self.assertRaisesRegex(RuntimeError, "both challenges and artifact pins"):
            branch.replay(self.bundle, CLI, expected=("12"*32, "ab"*32))
        with self.assertRaisesRegex(RuntimeError, "both challenges and artifact pins"):
            branch.replay(self.bundle, CLI, challenges=self.secrets)
        for pair in ((self.secrets[0],)*2, self.secrets[:1], (*self.secrets, bytes(32)), (bytes(31), bytes(33))):
            with self.assertRaisesRegex(RuntimeError, "distinct"):
                branch.replay(self.bundle, CLI, pair, pins)

    def test_refuse_malformed_recording_before_grading(self):
        path = Path(self.work.name)/"malformed.json"
        command = [sys.executable, branch.__file__, "--replay", path, "--grader", CLI,
                   "--review-stdin", "--worker-sha256", "cd"*32, "--scanner-sha256", "ab"*32]
        bundle = deepcopy(self.bundle)
        response = branch.details(bundle["positive"], "query")[0]["response"]
        for total in (-1, 2**64, "50403", None):
            response["sum"] = total
            path.write_text(json.dumps(bundle))
            result = subprocess.run(command, input=b"".join(self.secrets), capture_output=True)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(result.stdout)
            self.assertEqual(result.stderr, b"Branch verification failed (RuntimeError)\n")
        path.write_text(json.dumps(self.bundle) + " " * (2 << 20))
        result = subprocess.run(command, input=b"".join(self.secrets), capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertFalse(result.stdout)

    def test_bad_worker_sum(self):
        for value in (True, -1, 2**64):
            rows = [dict(action="query", details=dict(nonce="ab"*32,
                    response=dict(status="ready", sum=value)))]
            with self.assertRaisesRegex(RuntimeError, "invalid challenge sum"):
                branch.check_answers(rows, self.secrets[0])

    def test_recorded_live_run(self):
        path = Path(__file__).resolve().parents[1]/"docs/runs/branch-grade/run.json"
        bundle = json.loads(path.read_bytes(), object_pairs_hook=branch.live.unique)
        result = branch.replay(bundle, CLI)
        self.assertEqual(result["handoff_sha256"],
                         "208cca93ad49b223bb02f76e08a79afac9808551b78a25b14bf40221399e0db2")
        self.assertEqual(result["grade_sha256"],
                         "119f476983cba320cc582d55a09949ce397b531fe5f529503690c8df9b73ca79")

    def recorded_review(self, name, digest, challenges=None):
        directory = Path(__file__).resolve().parents[1]/"docs/runs/branch-grade"
        raw = (directory/(name+".json")).read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), digest)
        bundle = json.loads(raw, object_pairs_hook=branch.live.unique)
        data = bytes.fromhex((directory/((challenges or name)+".hex")).read_text())
        self.assertEqual(len(data), 64)
        pair = (data[:32], data[32:])
        pins = ("21607ea668593fed464d241f083b74b2d8289337707aadf30c9fdf839d7f9e38",
                "cf79cebd9d0f8cf9f60b15d0a31d3d9c9321c352cc3c78bd58512a911498c744")
        reviewed = branch.replay(bundle, CLI, pair, pins)
        self.assertEqual(reviewed["challenge_replies_verified"], 16)
        with self.assertRaisesRegex(RuntimeError, "challenge"):
            branch.replay(bundle, CLI, pair[::-1], pins)
        return bundle

    def test_recovered_live_review(self):
        self.recorded_review("review", "c050ce5a59af768df8073a4e7e4304c27aed059ca0c2b0e790455f31f675c987",
                             "challenges")

    def test_capture_restarts_live_review(self):
        bundle = self.recorded_review("capture",
                                      "035e42cf644dda7d185d83b8156fbc8fbd1c1764ad0272502ec3330f4d86a7ad")
        self.assertEqual(bundle["schema"], branch.RESUMED)
        for name in ("positive", "negative"):
            rows = bundle[name]
            self.assertEqual(rows[55]["action"], "point_ready")
            self.assertEqual(rows[56]["writer_generation"], 2)
            self.assertEqual(rows[56]["details"]["role"], "inspector")
            self.assertEqual(len(branch.details(rows, "file_check")), 2)
            self.assertFalse(any(row["action"] in ("capture", "restore") for row in rows[56:]))
            changed = deepcopy(bundle)
            changed[name][56]["writer_generation"] = 3
            with self.assertRaisesRegex(RuntimeError, "identity mismatch"):
                branch.replay(changed, CLI)

    def test_lost_removal_live_review(self):
        bundle = self.recorded_review("removal",
                                      "1a4ac99419696bf48e511a4e2fd75709e512560e957807440c60f7460f7ee588")
        self.assertEqual(bundle["grade_restart"], dict(first_event=16, generation=2,
                                                       resume=dict(first_event=19, generation=3)))
        intent, receipt = bundle["grade"][17:19]
        self.assertEqual(receipt["details"], dict(intent["details"], recovered=True, absent_reads=2))
        target = intent["details"]["machine"]
        self.assertEqual(sum(r["stage"] == "intent" and r["action"] == "remove_machine"
                             and r["details"]["machine"] == target for r in bundle["grade"]), 1)
        for field, value in (("absent_reads", 1), ("operation", 16), ("recovered", False)):
            changed = deepcopy(bundle)
            changed["grade"][18]["details"][field] = value
            # A matching summary hash must never excuse a false receipt.
            changed["summary"]["grade_sha256"] = branch.live._digest(
                branch.bench.compact([changed["grade_restart"], changed["grade"]]))
            with self.assertRaises((RuntimeError, ValueError)):
                branch.replay(changed, CLI)

    def test_live_seeded_cleanup(self):
        bundle = self.recorded_review("active",
                                      "77898a8e079573dc96e1e08e366a79f19f2e3a8fd55eba8da9d7056843f5f616")
        self.assertEqual(bundle["grade_restart"], dict(first_event=16, generation=2))
        self.assertEqual([row["action"] for row in bundle["grade"][15:] if row["stage"] == "intent"],
                         ["stop", "remove_machine"]*2 + ["remove_disk"]*2)
        bundle["grade"][15] = deepcopy(bundle["grade"][14])
        bundle["grade"][15]["elapsed_us"] = 0
        with self.assertRaisesRegex(RuntimeError, "orphan receipt"):
            branch.replay(bundle, CLI)

    def test_replay(self):
        raw = json.dumps(self.bundle)
        for private in ("private-", "frozen-", "machine-", fixtures.TOKEN, '"run_token": "' + "1"*32):
            self.assertNotIn(private, raw)
        result = branch.replay(json.loads(raw), CLI)
        self.assertEqual(result["tamper"]["reason"], "forbidden_change")
        self.assertEqual([result["decisions"][s]["reward"] for s in ("left", "right")], [0, 1])

    def test_review_cli(self):
        path = Path(self.work.name)/"review.json"
        path.write_text(json.dumps(self.bundle))
        command = [sys.executable, branch.__file__, "--replay", path, "--grader", CLI,
                   "--review-stdin", "--worker-sha256", "cd"*32, "--scanner-sha256", "ab"*32]
        frame = b"".join(self.secrets)
        result = subprocess.run(command, input=frame, capture_output=True, check=True)
        self.assertEqual(json.loads(result.stdout)["challenge_replies_verified"], 16)
        for bad in (b"", frame[:-1], frame+b"x", self.secrets[0]*2,
                    b"".join(reversed(self.secrets)), frame[:-1]+b"x"):
            failed = subprocess.run(command, input=bad, capture_output=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertFalse(failed.stdout)
            self.assertNotIn(frame[:32].hex().encode(), failed.stderr)
        command[-1] = "12"*32
        self.assertNotEqual(subprocess.run(command, input=frame, capture_output=True).returncode, 0)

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
