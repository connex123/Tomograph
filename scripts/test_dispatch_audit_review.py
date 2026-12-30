"""Exercise scoped operator launch accounting with actual subprocesses."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import dispatch_audit as audit

FLAG = "--grade-ledger-complete"


class DispatchAudit(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.driver = self.root/"driver"
        self.driver.write_text('#!/bin/sh\necho launched >> launches\n')
        self.driver.chmod(0o700)
        vx = self.root/"vx"
        vx.write_text('#!/bin/sh\necho "{\\"${1}s\\":[]}"\n')
        vx.chmod(0o700)

    def test_positive_control_through_live_operator(self):
        import review_repo_fork as repo
        env = dict(os.environ, PATH=str(self.root))
        with (self.root/"lock").open("w") as lock, audit.observe(self.driver, FLAG) as events:
            repo.live.execute(self.root, lock, env, [self.driver, FLAG], b"{}", work=self.root)
        inventory = ["machine", "disk", "point", "network"]
        self.assertEqual(events, inventory+["driver"]+inventory*2)
        self.assertEqual((self.root/"launches").read_text(), "launched\n")

    def test_idle_between_scopes_and_after_exception(self):
        with patch.object(sys, "addaudithook", wraps=sys.addaudithook) as register:
            for _ in range(3):
                with audit.observe(self.driver, FLAG) as events:
                    self.assertEqual(events, [])
                    with self.assertRaisesRegex(RuntimeError, "overlapping"):
                        with audit.observe(self.driver, FLAG):
                            self.fail("nested observer admitted")
            self.assertLessEqual(register.call_count, 1)
        with self.assertRaises(ZeroDivisionError), audit.observe(self.driver, FLAG):
            raise ZeroDivisionError
        subprocess.run([self.driver, "outside"], cwd=self.root, check=True)
        self.assertEqual(events, [])

    def test_reject_duplicate_before_second_launch(self):
        with self.assertRaisesRegex(RuntimeError, "unexpected dispatch"), audit.observe(self.driver, FLAG):
            for _ in range(2):
                subprocess.run([self.driver, FLAG], cwd=self.root, check=True)
        self.assertEqual((self.root/"launches").read_text(), "launched\n")

    def test_wrong_command_never_runs_or_exposes_arguments(self):
        for cmd, executable in (([self.driver, "secret"], None), ([self.driver, FLAG, "secret"], None),
                                ([self.driver, FLAG], "secret"), (["vx", "machine", "delete", "secret"], None),
                                (["vx", "secret", "list", "--json"], None)):
            with self.subTest(command=cmd), self.assertRaises(RuntimeError) as error:
                with audit.observe(self.driver, FLAG) as events:
                    subprocess.run(cmd, executable=executable, cwd=self.root, check=True)
            self.assertNotIn("secret", str(error.exception))
            self.assertEqual(events, [])
        self.assertFalse((self.root/"launches").exists())

    def test_forbidden_api_attempts_cannot_be_swallowed(self):
        for event in ("os.system", "os.exec", "os.posix_spawn", "socket.connect"):
            with self.subTest(event=event), self.assertRaisesRegex(RuntimeError, "incomplete"):
                with audit.observe(self.driver, FLAG):
                    with self.assertRaisesRegex(RuntimeError, "unexpected dispatch"):
                        sys.audit(event, "secret")

    def test_missing_hook_never_reports_zero(self):
        with patch.object(sys, "audit", return_value=None), self.assertRaisesRegex(RuntimeError, "incomplete"):
            with audit.observe(self.driver, FLAG):
                self.fail("unobserved dispatch admitted")
