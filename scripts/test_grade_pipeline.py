"""A grading request must be bound to both recovered histories and all private replies."""
from copy import deepcopy
import hashlib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from infra import review_pipeline as pipeline, test_branch_grade as branch
from test_grade_flow import CLI
import test_held_branch_review as held


class GradePipeline(unittest.TestCase):
    challenges = held.HeldBranchReview.challenges
    pins = held.HeldBranchReview.pins

    @classmethod
    def setUpClass(cls):
        cls.bundle = held.HeldBranchReview.make_bundle((True, True))
        cls.arms = [cls.bundle["positive"], cls.bundle["negative"]]

    def verify(self, arms, seed=branch.SEED):
        return pipeline.verify_pair(arms, CLI, self.challenges, self.pins, seed)

    def test_matches_recorded_request_and_allows_a_new_seed(self):
        handoff = self.verify(self.arms)
        request = branch.bench.request(handoff, branch.SEED)
        self.assertEqual(request["handoff_sha256"], self.bundle["summary"]["handoff_sha256"])
        other_seed = 482781
        fresh = branch.bench.request(self.verify(self.arms, other_seed), other_seed)
        self.assertEqual(fresh["handoff_sha256"], request["handoff_sha256"])
        self.assertNotEqual(fresh["cases"], request["cases"])
        for side in ("left", "right"):
            source = fresh[side]["source"].encode()
            self.assertEqual(hashlib.sha256(source).hexdigest(),
                             self.bundle["summary"]["decisions"][side]["candidate_sha256"])

    def test_both_histories_bind_the_trials_even_if_inspected_bytes_match(self):
        trials = branch.details(self.bundle["grade"], "grade_trial")
        original = self.verify(self.arms)
        branch.bench.evaluate(CLI, original, branch.SEED, trials)
        for index in (0, 1):
            with self.subTest(arm=index):
                other = deepcopy(self.arms)
                # A different valid closing timestamp leaves all inspected files intact.
                other[index][-1]["elapsed_us"] += 1
                handoff = self.verify(other)
                self.assertEqual(handoff["bindings"], original["bindings"])
                request = branch.bench.request(handoff, branch.SEED)
                self.assertNotEqual(request["handoff_sha256"], trials[0]["handoff_sha256"])
                with self.assertRaisesRegex(RuntimeError, "identity mismatch"):
                    branch.bench.evaluate(CLI, handoff, branch.SEED, trials)

    def test_rejects_wrong_challenges_artifacts_and_swapped_controls(self):
        for i in (0, 1):
            changed = list(self.challenges)
            changed[i] = b"X" * 32
            with self.subTest(challenge=i), self.assertRaises(RuntimeError):
                pipeline.verify_pair(self.arms, CLI, tuple(changed), self.pins, branch.SEED)
            pins = list(self.pins)
            pins[i] = "ef" * 32
            with self.subTest(pin=i), self.assertRaises(RuntimeError):
                pipeline.verify_pair(self.arms, CLI, self.challenges, tuple(pins), branch.SEED)
        # Moving the challenges with the arms keeps the private answers valid.
        with self.assertRaises(RuntimeError):
            pipeline.verify_pair(self.arms[::-1], CLI, self.challenges[::-1], self.pins, branch.SEED)

    def test_each_ready_reply_is_checked(self):
        for i, arm in enumerate(self.arms):
            ready = [j for j, q in enumerate(branch.details(arm, "query"))
                     if q["response"]["status"] == "ready"]
            self.assertEqual(len(ready), 8)
            for j in ready:
                changed = deepcopy(self.arms)
                branch.details(changed[i], "query")[j]["response"]["digest"] = "0" * 64
                with self.subTest(arm=i, query=j), self.assertRaises((RuntimeError, ValueError)):
                    self.verify(changed)

    def test_single_recovery_cannot_claim_the_pair(self):
        for recovered in ((False, True), (True, False)):
            bundle = held.HeldBranchReview.make_bundle(recovered)
            with self.subTest(recovered=recovered), self.assertRaises(RuntimeError):
                self.verify([bundle["positive"], bundle["negative"]])

    def test_first_dispatch_already_has_private_recovery_material(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            driver = root / "adapters/virtax/target/debug/live"
            bins = root / "target/x86_64-unknown-linux-musl/release"
            for path in (driver, bins / "tomo-worker", bins / "tomo-scan"):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
            with (root / "native.lock").open("a") as lock, \
                    patch.object(pipeline.grade, "ROOT", root), \
                    patch.object(pipeline.live, "_digest", side_effect=self.pins), \
                    patch.object(pipeline, "REVIEW_WORKER", self.pins[0]), \
                    patch.object(pipeline.grade, "SCANNER_PIN", self.pins[1]), \
                    patch.object(pipeline.secrets, "token_bytes", side_effect=self.challenges), \
                    patch.object(branch.live, "cli_env", return_value={}), \
                    patch.object(branch.branch_capture, "identity", return_value=b"test"), \
                    patch.object(branch.branch_capture, "drive", side_effect=InterruptedError):
                with self.assertRaises(InterruptedError):
                    pipeline.run(root, lock, "unused", "unused", 1)
            [questions] = root.glob("branch-*/questions.bin")
            self.assertEqual(questions.stat().st_mode & 0o777, 0o400)
            self.assertEqual(questions.read_bytes(), b"".join(self.challenges))
