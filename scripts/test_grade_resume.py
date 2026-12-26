"""Recover a verdict only from the original closed job and its two controls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from infra import test_attachment_live as live
from infra.test_grade_crash import drill
from test_check_native_ledger import grade_inspection, write_fixture
from test_grade_flow import CLI, ROOT, prepare

PIN = "ab" * 32
ENV = {"VIRTAX_API": "http://127.0.0.1:7400", "VIRTAX_API_KEY": "unused"}


class GradeResume(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        environment = patch.dict(os.environ, ENV)
        environment.start()
        self.addCleanup(environment.stop)
        inventory = patch.object(live, "inventory", return_value={})
        self.inventory = inventory.start()
        self.addCleanup(inventory.stop)

    def setup_job(self):
        source = self.root/"attachment-original"
        negative = self.root/"attachment-negative"
        self.work = self.root/"attachment-gradejob"
        self.work.mkdir(mode=0o700)
        handoff, _ = prepare(source)
        prepare(negative, True)
        live.reserve(self.work, source, negative, PIN, CLI, live.cli_env())
        write_fixture(self.work, grade_inspection(live.grade_request(handoff)["handoff_sha256"]))

    def test_missing_stdout_retry_and_conflicting_receipt(self):
        self.setup_job()
        path = self.work/"verdict.json"
        self.inventory.side_effect = [{}, {"machine": ["remaining"]}]
        with self.assertRaises(RuntimeError):
            live.resume(self.root, self.work.name, PIN, CLI)
        self.assertFalse(path.exists())
        self.inventory.side_effect = None
        first = live.resume(self.root, self.work.name, PIN, CLI)
        self.assertTrue(first.pop("created"))
        self.assertEqual(path.read_bytes(), live._encode(first))
        self.assertFalse((self.work/"report.json").exists())
        self.assertEqual(live.resume(self.root, self.work.name, PIN, CLI), dict(first, created=False))
        path.chmod(0o600)
        path.write_bytes(b"{}")
        path.chmod(0o400)
        with self.assertRaises(ValueError):
            live.resume(self.root, self.work.name, PIN, CLI)
        self.assertEqual(path.read_bytes(), b"{}")

    def test_reject_mismatched_inputs_before_publication(self):
        self.setup_job()
        for name, pin, cli in (("../attachment-gradejob", PIN, CLI),
                               (self.work.name, "00"*32, CLI),
                               (self.work.name, PIN, Path(sys.executable))):
            with self.assertRaises((RuntimeError, ValueError)):
                live.resume(self.root, name, pin, cli)
        with patch.dict(os.environ, VIRTAX_API="http://127.0.0.2:7400"):
            with self.assertRaises(RuntimeError):
                live.resume(self.root, self.work.name, PIN, CLI)
        (self.root/"attachment-negative"/"handoff.json").write_bytes(b"{}")
        with self.assertRaises(RuntimeError):
            live.resume(self.root, self.work.name, PIN, CLI)
        self.assertFalse((self.work/"verdict.json").exists())
        self.inventory.assert_not_called()

    def test_standalone_replay(self):
        self.setup_job()
        vx = self.root/"vx"
        vx.write_text("""#!/bin/sh
test "$2" = list && test "$3" = --json || exit 1
printf '{"%ss":[]}\\n' "$1"
""")
        vx.chmod(0o700)
        args = [sys.executable, ROOT/"infra/test_attachment_live.py", "--root", self.root,
                "--resume-grade", self.work.name, "--scanner-sha256", PIN, "--grader", CLI]
        for created in (True, False):
            raw = subprocess.check_output(args, env=dict(ENV, PATH=str(self.root)), timeout=15)
            self.assertIs(json.loads(raw)["created"], created)

    def test_crash_drill(self):
        def execute(root, lock, env, command, payload=None, *, work=None):
            if work is None:
                control = command[1] == "--live-file-probe"
                work = root/("attachment-original" if control else "attachment-negative")
                prepare(work, not control)
                (work/"handoff.json").unlink()
            else:
                rows = grade_inspection(json.loads(payload)["handoff_sha256"])
                write_fixture(work, rows)
                trials = [r["details"] for r in rows if r["action"] == "grade_trial"]
                path = work/"report.json"
                path.touch(mode=0o600)
                path.write_bytes(live._encode(dict(schema="tomo.grade.v1", trials=trials, inventory_empty=True)))
            return work

        with patch.object(live, "execute", execute):
            report = drill(self.root, "driver", "scanner", PIN, CLI)
        self.assertEqual(report["unchanged_replays"], 2)
        self.assertEqual(report["decisions"]["right"]["reward"], 1)
        self.assertEqual(len(list(self.root.glob("*/verdict.json"))), 1)

    def test_recorded_recovery_matches_functional_controls(self):
        from check_native_ledger import unique
        folder = ROOT/"docs/runs/grading"
        data = json.loads((folder/"recovery-021.json").read_bytes(), object_pairs_hook=unique)
        reference = json.loads((folder/"functional-021.json").read_bytes(), object_pairs_hook=unique)
        self.assertEqual(data["schema"], "tomo.grade-recovery.v1")
        self.assertEqual(data["cuts"], ["before_publication", "after_publication"])
        self.assertEqual(data["unchanged_replays"], 2)
        self.assertEqual(data["verdict_records"], 1)
        self.assertEqual(data["grade_ledger"], reference["graded"]["ledger"])
        self.assertEqual(data["decisions"], reference["graded"]["decisions"])
        self.assertEqual(data["tamper"], reference["tamper"]["policy"]["right"])
        for key in ("job", "receipt_sha256"):
            self.assertRegex(data[key], r"^[0-9a-f]{64}$")
        hands = {trial["handoff_sha256"] for trial in data["trials"]}
        self.assertEqual(len(hands), 1)
        self.assertRegex(next(iter(hands)), r"^[0-9a-f]{64}$")
        for trial, baseline in zip(data["trials"], reference["graded"]["report"]["trials"], strict=True):
            self.assertNotEqual(trial.pop("handoff_sha256"), baseline.pop("handoff_sha256"))
            self.assertEqual(trial, baseline)
