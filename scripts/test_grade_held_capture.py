"""Drive both lost replies through private SQLite and public replay."""
from argparse import Namespace
import hashlib
import json
from pathlib import Path
import signal
import tempfile
import unittest
from unittest.mock import patch

import checkpoint_review
from infra import test_branch_grade as branch
from infra.test_live_crash import Inventory
import test_check_native_ledger as fixtures
from test_grade_flow import CLI


class HeldOperator(unittest.TestCase):
    challenges = (bytes(range(32)), bytes(range(32, 64)))

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.args = Namespace(root=Path(root.name), live_disposable=CLI, scanner=CLI, worker=CLI, grader=CLI,
                              worker_sha256="cd"*32, scanner_sha256="ab"*32, held_checkpoint=True,
                              resume_capture=None, interrupt_capture=False, interrupt_inspection=False,
                              interrupt_grade=False, disconnect_checkpoint=True)
        self.calls = []
        view = Inventory()
        view.update(machine=["private-m-parent"], disk=["private-d-parent"], point=["private-p"], network=[])
        for mock in (patch.dict("os.environ", VIRTAX_API="http://lab:7400"),
                     patch.object(checkpoint_review, "retained", return_value=view),
                     patch.object(branch.live, "inventory", return_value={}),
                     patch.object(branch.live, "execute", side_effect=self.grade),
                     patch.object(branch.branch_capture, "subprocess", Namespace(run=self.driver))):
            mock.start()
            self.addCleanup(mock.stop)

    def driver(self, command, *, cwd, input, stdout, **kwargs):
        flag = command[1]
        self.calls.append(flag)
        tamper = cwd.name == "negative"
        token = ("2" if tamper else "1") * 32
        key = hashlib.sha256(b"tomo-held-branch-v1/" + b"ab"*32 + bytes([tamper]) + input).digest()
        marker = hashlib.sha256(b"tomo-held-recovery-v1/" + token.encode() + key).hexdigest()[:32]
        with patch.object(fixtures, "TOKEN", token):
            rows = fixtures.held_branch(tamper, input, recovered=True, marker=marker)
            if flag.startswith("--disconnect-"):
                fixtures.write_fixture(cwd, rows[:10], endpoint="http://lab:7400")
                return Namespace(returncode=-signal.SIGKILL)
            fixtures.write_fixture(cwd, rows, restart=11, endpoint="http://lab:7400")
            stdout.write(branch.live._encode(dict(schema="tomo.files.v2", inventory_empty=True,
                                                 rounds=branch.details(rows, "file_check"))))
            return Namespace(returncode=0)

    def grade(self, root, lock, env, command, payload, *, work):
        self.calls.append(command[1])
        rows = fixtures.grade_inspection(json.loads(payload)["handoff_sha256"], branch.SEED)
        fixtures.write_fixture(work, rows)
        report = work/"report.json"
        report.touch(mode=0o600)
        report.write_bytes(branch.live._encode(dict(schema="tomo.grade.v2", inventory_empty=True,
                                                   trials=branch.details(rows, "grade_trial"))))

    def test_both_arms(self):
        args = self.args
        for i, name in enumerate(("positive", "negative"), 1):
            args.disconnect_checkpoint = True
            result = branch.run(args, self.challenges)
            args.resume_capture = result["job"]
            self.assertEqual(result["arm"], name)
            args.disconnect_checkpoint = False
            args.check_only = True
            self.assertEqual(branch.run(args, self.challenges)["events"], 10)
            with self.assertRaises(RuntimeError):
                branch.run(args, self.challenges[::-1])
            args.held_checkpoint = False
            with self.assertRaises(RuntimeError):
                branch.run(args, self.challenges)
            args.held_checkpoint = True
            args.check_only = False
            self.assertEqual(len(self.calls), 2*i-1)
        data = branch.run(args, self.challenges)
        self.assertEqual(self.calls, ["--disconnect-held-branch-grade", "--resume-held-branch-grade",
                                     "--disconnect-held-branch-tamper", "--resume-held-branch-tamper",
                                     "--live-seeded-grade"])
        report = branch.replay(data, CLI, self.challenges, branch.pins(args))
        self.assertEqual(report["challenge_replies_verified"], 16)
        with self.assertRaises(RuntimeError):
            branch.run(args, self.challenges)
        self.assertEqual(len(self.calls), 5)
