"""Regression tests for the local SQLite preparation workload."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import e1_prefix as prefix


class Prefix(unittest.TestCase):
    def test_cli_checks_both_prefixes_and_conflicting_adjustments(self):
        output = subprocess.check_output([sys.executable, prefix.__file__], timeout=90)
        report = json.loads(output)
        self.assertIs(report["live"], False)
        small, large = report["checks"]
        self.assertEqual([small["rows"], large["rows"]], [1000, 100000])
        self.assertEqual(small["prefix_sha256"], "1fb2e76a80e3fa51dc8470bb5aa5552deeef806ac49248318d6f7caeaf637cb1")
        self.assertEqual(large["prefix_sha256"], "5ca990250edb1496effa6a4eb46d2b7cb5af347c799ecb5e37c064c88ae2db89")
        for result in (small, large):
            arms = result["branches_sha256"]
            self.assertEqual(arms["replay"], arms["backup"])
            self.assertEqual(len({result["prefix_sha256"], arms["backup"]["A"], arms["backup"]["B"]}), 3)

    def test_bounded_prefix(self):
        for n in (True, 1000.0, -1, 0, 100001):
            with self.assertRaises(ValueError):
                prefix.run(n)

    def test_corrupt_state_or_schema_rejected(self):
        for change in ("DELETE FROM postings WHERE seq=999",
                       "UPDATE postings SET cents=-cents WHERE seq IN (83, 107)",
                       "INSERT INTO postings VALUES (1001, 42, 700)",
                       "DROP INDEX by_account"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp).resolve()/"parent"/"ledger.db"
                prefix.prepare(path, 1000)
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute(change)
                with self.assertRaises(ValueError):
                    prefix.verify(path, 1000)

    def test_reject_cross_branch_and_parent_writes(self):
        prepare = prefix.prepare
        for target in ("A", "B", "parent"):
            def corrupt(path, rows, parent=None):
                prepare(path, rows, parent)
                if path.parent.name == "backup-B":
                    victim = parent if target == "parent" else path.parent.parent/f"backup-{target}"/path.name
                    with closing(sqlite3.connect(victim)) as db, db:
                        db.execute("UPDATE postings SET cents=0 WHERE seq=22")
            with self.subTest(target=target), patch.object(prefix, "prepare", corrupt):
                with self.assertRaisesRegex(ValueError, "prefix diverged"):
                    prefix.run(1000)
