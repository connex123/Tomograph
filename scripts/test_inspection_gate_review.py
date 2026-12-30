"""Exercise the operator audit with real child processes and private fixture journals."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import inspection_gate as gate
import review_multifile as op
import test_multifile_live_review as live


class PublishedGate(unittest.TestCase):
    def test_same_files_cannot_authorize_a_different_fork(self):
        original = gate.read(op.ROOT, "complete.json")["rows"]
        control = gate.read(op.ROOT/"gate", "gate.json")["bundle"]["rows"]
        scanner = gate.read(op.ROOT/"gate", "plan.json")["workload"]["scanner_sha256"]
        local = op.case.run()
        first, second = [op.admit(rows, "complete", scanner, local) for rows in (original, control)]
        for side in op.SIDES:
            self.assertEqual(first[side], second[side])
        self.assertNotEqual(first["handoff_sha256"], second["handoff_sha256"])
        for rows, stale in ((original, second), (control, first)):
            with self.subTest(stale=stale["handoff_sha256"]), TemporaryDirectory() as directory:
                job = Path(directory)
                with patch.object(op.repo.live, "execute") as execute:
                    with self.assertRaisesRegex(RuntimeError, "grading handoff changed"):
                        op.dispatch_grade(None, None, None, None, job, dict(rows=rows, request=stale),
                                          "complete", scanner, local)
                    execute.assert_not_called()
                self.assertEqual(list(job.iterdir()), [])

    def test_control_matches_independent_run(self):
        result = gate.published()
        self.assertEqual(result["pair"]["results"], op.published()["pairs"][0]["results"])
        self.assertEqual((result["blocked"], result["agreeing_blocked"], result["blocked_launches"]),
                         (9, 3, 0))
        self.assertEqual((result["approved_launches"], result["approved_boots"]), (1, 2))


class InspectionGate(unittest.TestCase):
    def setUp(self):
        lab = self.lab = live.LivePair()
        self.addCleanup(lab.doCleanups)
        lab.setUp()
        lab.binary.write_text('#!/bin/sh\n[ "$1" = "--grade-ledger-complete" ]\n')
        lab.binary.chmod(0o700)
        # Exercise the real list commands and parser without access to a live CLI.
        vx = lab.root/"vx"
        vx.write_text("""#!/bin/sh
[ "$2" = list ] && [ "$3" = --json ] || exit 1
printf '{"%ss":[]}\\n' "$1"
""")
        vx.chmod(0o700)
        self.out = lab.root/"gate"
        self.pin = gate.freeze(self.out, lab.binary, lab.pin)
        self.env = dict(PATH=str(lab.root), VIRTAX_API="lab", VIRTAX_API_KEY="fixture-only")
        self.launch = True

    def dispatch(self, root, lock, env, command, payload=None, *, work):
        if payload is not None:
            self.assertFalse(any(op.repo.live.inventory(env).values()))
            if self.launch:
                subprocess.run(command, cwd=work, input=payload, check=True, env=env, pass_fds=(lock.fileno(),))
            for _ in range(2):
                self.assertFalse(any(op.repo.live.inventory(env).values()))
        self.lab.dispatch(root, lock, env, command, payload, work=work)

    def capture(self):
        lab = self.lab
        with patch.object(op.e1_scale, "check_endpoint"), \
                patch.object(op.repo.live, "cli_env", return_value=self.env), \
                patch.object(op.repo.live, "execute", self.dispatch):
            return gate.capture(self.out, lab.root, lab.binary, lab.scanner, self.pin)

    def test_rejections_and_positive_control_share_one_inspection(self):
        report = self.capture()
        self.assertEqual(report["blocked"], 9)
        self.assertEqual(report["agreeing_blocked"], 3)
        self.assertEqual(report["approved_launches"], 1)
        self.assertEqual(report["blocked_launches"], 0)
        self.assertEqual(report["approved_boots"], 2)
        self.assertEqual(gate.replay(self.out, report["sha256"]), report)
        self.assertEqual(self.lab.calls, ["--inspect-ledger-complete", "--grade-ledger-complete"])
        with self.assertRaises((ValueError, RuntimeError)):
            self.capture()
        self.assertEqual(len(self.lab.calls), 2)
        with self.assertRaises((ValueError, RuntimeError)):
            gate.replay(self.out, "0"*64)

        path = self.out/"gate.json"
        saved = path.read_bytes()
        self.assertNotIn(self.env["VIRTAX_API_KEY"].encode(), saved)
        self.assertNotIn(str(self.lab.root).encode(), saved)
        original = json.loads(saved)
        attempts = original["attempts"]
        self.assertEqual(len(attempts), 10)
        self.assertEqual(len({a["fork_sha256"] for a in attempts}), 10)
        self.assertEqual([a["events"].count("driver") for a in attempts], [0]*9 + [1])
        sweep = ["machine", "disk", "point", "network"]
        self.assertEqual(attempts[-1]["events"], sweep*2 + ["driver"] + sweep*3)
        self.assertTrue(all(a["events"] == sweep*2 for a in attempts[:-1]))
        self.assertEqual([a["request_published"] for a in attempts], [False]*9 + [True])
        path.chmod(0o600)
        for change in ("extra_launch", "missing_launch", "wrong_order", "swapped", "duplicate", "wrong_fork",
                       "wrong_request", "missing_read"):
            modified = deepcopy(original)
            controls = modified["attempts"]
            if change == "extra_launch":
                controls[0]["events"].append("driver")
            elif change == "missing_launch":
                controls[-1]["events"].remove("driver")
            elif change == "wrong_order":
                controls[-1]["events"] = sweep*3 + ["driver"] + sweep*2
            elif change == "wrong_request":
                controls[0]["request_published"] = True
            elif change == "swapped":
                controls[0], controls[-1] = controls[-1], controls[0]
            elif change == "duplicate":
                controls[1] = controls[0]
            elif change == "wrong_fork":
                controls[0]["fork_sha256"] = controls[-1]["fork_sha256"]
            else:
                controls[-1]["events"].remove("disk")
            path.write_bytes(op.archive.canonical(modified))
            pin = op.digest(dict(plan=self.pin, recording=op.digest(modified)))
            with self.subTest(change=change), self.assertRaises((ValueError, RuntimeError)):
                gate.replay(self.out, pin)

    def test_journal_alone_cannot_replace_positive_launch(self):
        self.launch = False
        with self.assertRaisesRegex(RuntimeError, "dispatch trace"):
            self.capture()
        self.assertEqual(self.lab.calls, ["--inspect-ledger-complete", "--grade-ledger-complete"])
        self.assertFalse((self.out/"gate.json").exists())

    def test_changed_handoff_does_not_publish_or_launch(self):
        lab = self.lab
        work = lab.root/"inspection"
        work.mkdir(mode=0o700)
        lab.dispatch(lab.root, None, self.env, [lab.binary, "--inspect-ledger-complete", lab.scanner, lab.pin],
                     work=work)
        rows = op.repo.public_journal(work, op.repo.INSPECTED)
        local = op.case.run()
        request = op.admit(rows, "complete", lab.pin, local)
        job = lab.root/"grade"
        job.mkdir(mode=0o700)
        with patch.object(op.repo.live, "execute", side_effect=AssertionError("unexpected grade")):
            for key in ("left", "right", "handoff_sha256"):
                inspection = dict(rows=rows, request={**request, key: "0"*64})
                with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, "handoff changed"):
                    op.dispatch_grade(lab.root, None, self.env, lab.binary, job, inspection,
                                      "complete", lab.pin, local)
                self.assertEqual(list(job.iterdir()), [])
