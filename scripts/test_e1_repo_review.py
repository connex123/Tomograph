"""Exercise the full pilot and replay against simulated provisioning and real SQLite journals."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import e1_repo as pilot
import test_check_native_ledger as fixtures


class Pilot(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.binary = self.root/"driver"
        self.binary.write_bytes(b"test")
        self.directory = self.root/"archive"
        self.pin = pilot.freeze(self.directory, self.binary)
        self.calls = []

    def execute(self, root, lock, env, cmd, *, work):
        self.assertEqual(cmd[:2], [self.binary, "--e1-repo"])
        strategy = cmd[-1]
        self.calls.append(strategy)
        with patch.object(fixtures, "TOKEN", f"{len(self.calls):032x}"):
            rows = fixtures.e1(strategy, reverse=strategy == "tomograph" and len(self.calls) % 2 == 0)
            for row in (rows[0], rows[-1]):
                row["details"]["run_token"] = fixtures.TOKEN
            fixtures.write_fixture(work, rows)
        report = dict(schema="tomo.e1.repo.v1", strategy=strategy, inventory_empty=True,
                      trials=pilot.repo.trials(rows))
        (work/"report.json").write_bytes(pilot.canonical(report))

    def collect(self):
        env = dict(VIRTAX_API="fake", VIRTAX_API_KEY="fake")
        meter = dict(schema=pilot.e1_meter.SCHEMA, ticks_per_second=100, elapsed_us=1000,
                     cpu_us=10000, peak_memory_bytes=500, peak_storage_bytes=1000,
                     samples=[[0, 1, 0, 0], [1000000, 2, 500, 1000]])
        with patch.object(pilot.live, "execute", self.execute), patch.object(pilot.live, "cli_env", return_value=env), \
                patch.object(pilot.e1_meter.Meter, "report", return_value=meter):
            return pilot.collect(self.directory, self.pin, self.root, self.binary)

    def test_order_coverage_and_recomputation(self):
        result = self.collect()
        self.assertEqual((result["complete_blocks"], result["trials"]), (6, 18))
        self.assertEqual(self.calls[:3], list(pilot.e1.STRATEGIES))
        plan = pilot.e1.load(self.directory/"plan.json")
        self.assertEqual(self.calls[3:], [r["strategy"] for r in plan["trials"]])
        with self.assertRaises(ValueError):
            pilot.replay(self.directory, "0"*64)
        path = self.directory/"trials/0001.json"
        raw = pilot.e1.load(path)
        raw["observations"]["meter"]["samples"][1][1] += 1
        path.chmod(0o600)
        path.write_bytes(pilot.canonical(raw))
        results = self.directory/"results.json"
        doc = pilot.e1.load(results)
        doc["trials"][0]["evidence_sha256"] = pilot.e1.digest(raw)
        results.chmod(0o600)
        results.write_bytes(pilot.canonical(doc))
        with self.assertRaisesRegex(ValueError, "host metric mismatch"):
            pilot.replay(self.directory, self.pin)

    def test_changed_binary_blocks_all_dispatches(self):
        self.binary.write_bytes(b"unexpected")
        with self.assertRaisesRegex(ValueError, "profile"):
            self.collect()
        self.assertFalse(self.calls)

    def test_interruption_preserves_intent_and_forbids_retry(self):
        with patch.object(self, "execute", side_effect=SystemExit("interrupted")):
            with self.assertRaises(SystemExit):
                self.collect()
        self.assertEqual(len(list(self.root.glob("e1-*/intent-*.json"))), 1)
        self.assertFalse((self.directory/"results.json").exists())
        with self.assertRaises(FileExistsError):
            self.collect()
        self.assertFalse(self.calls)
