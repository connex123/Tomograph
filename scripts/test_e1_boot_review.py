"""Exercise the boot boundary with simulated VM journals and offline replay."""
import json
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import e1_archive
import e1_boot as boot
import test_check_native_ledger as ledger
import test_e1_compare_review as prefix
import test_repo_fork_review as repo


class BootReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.directory = self.root/"results"
        self.binary = self.root/"driver"
        self.binary.write_bytes(b"driver")
        self.pin = boot.freeze(self.directory, self.binary)
        self.calls = []

    def simulate(self, root, binary, strategy="repository", rows=None):
        self.assertEqual(binary, self.binary)
        self.calls.append(strategy)
        work = root/str(len(self.calls))
        work.mkdir(mode=0o700)
        with patch.object(ledger, "TOKEN", f"{len(self.calls):032x}"):
            if strategy == "repository":
                repo.fixture(work)
                return repo.operator.collect(work)
            prefix.stage(work, strategy, rows)
            return boot.op.collect(work, strategy, rows)

    def capture(self, number, identity):
        # Fixed host observations keep replay independent of local scheduler load.
        meters = [dict(schema=boot.repeat.e1_meter.SCHEMA, ticks_per_second=100,
                       elapsed_us=100000, cpu_us=10000, peak_memory_bytes=1,
                       peak_storage_bytes=1, samples=[[0, i, 0, 0], [100000000, i+1, 1, 1]])
                  for i in range(3)]
        with patch.object(boot, "boot_hash", return_value=identity*64), \
                patch.object(boot, "usage", side_effect=[[3*i, 5*i] for i in range(6)]), \
                patch.object(boot.repeat.e1_meter.Meter, "report", side_effect=meters), \
                patch.object(boot.scale, "check_endpoint"), \
                patch.object(boot.op, "capture", self.simulate), \
                patch.object(boot.op.repo, "capture", self.simulate):
            return boot.capture(self.directory, self.root, self.binary, self.pin, number)

    def test_reversed_order_and_distinct_boot_identity(self):
        self.capture(1, "a")
        first = self.directory/"boot-1.json"
        original = first.read_bytes()
        with self.assertRaises(RuntimeError):
            self.capture(1, "b")
        self.assertEqual(first.read_bytes(), original)
        with self.assertRaises(RuntimeError):
            self.capture(2, "a")
        self.assertEqual(len(self.calls), 8)
        self.capture(2, "b")
        paired = [boot.scale.FRESH]*6 + [boot.scale.SIX]
        self.assertEqual([s for s in self.calls if s != "repository"], paired + paired[::-1])
        self.assertEqual(self.calls.count("repository"), 2)
        report = boot.replay(self.directory)
        self.assertEqual([a["events"] for a in report["arms"]], [288, 183, 60, 183, 288, 60])
        for arm in report["arms"]:
            self.assertEqual((arm["self_us"], arm["waited_children_us"]), (3, 5))
        self.assertEqual(boot.replay(self.directory, report["sha256"]), report)
        with self.assertRaises(RuntimeError):
            boot.replay(self.directory, "0"*64)
        target = self.directory/"boot-2.json"
        record = json.loads(target.read_bytes())
        target.chmod(0o600)
        for key, value in (("boot_sha256", "a"*64), ("boot", 1), ("plan_sha256", "0"*64),
                           ("arms", record["arms"][:-1])):
            target.write_bytes(e1_archive.canonical({**record, key: value}))
            with self.subTest(field=key), self.assertRaises(RuntimeError):
                boot.replay(self.directory)

        first_repo = json.loads(original)["arms"][-1]["record"]["runs"][0]
        for name in ("cpu_reset", "zero_delta", "boolean", "host_reset", "reused_repo", "wrong_repair"):
            altered = deepcopy(record)
            repository = altered["arms"][-1]["record"]["runs"]
            if name == "cpu_reset":
                altered["arms"][1]["before"][1] = 0
            elif name == "zero_delta":
                altered["arms"][0]["after"][0] = 0
            elif name == "boolean":
                altered["arms"][0]["before"][0] = False
            elif name == "host_reset":
                for row in altered["arms"][1]["record"]["meter"]["samples"]:
                    row[1] -= 1
            elif name == "reused_repo":
                repository[0] = first_repo
            else:
                repository[0]["summary"]["repair"] = 7
            target.write_bytes(e1_archive.canonical(altered))
            with self.subTest(name=name), self.assertRaises(RuntimeError):
                boot.replay(self.directory)

    def test_interruption_cannot_be_retried(self):
        with patch.object(self, "simulate", side_effect=SystemExit("interrupted")):
            with self.assertRaises(SystemExit):
                self.capture(1, "a")
        with self.assertRaises(RuntimeError):
            self.capture(1, "a")
        self.assertFalse(self.calls)

    def test_changed_binary_cannot_dispatch(self):
        self.binary.write_bytes(b"other driver")
        with self.assertRaises(RuntimeError):
            self.capture(1, "a")
        self.assertFalse(self.calls)
