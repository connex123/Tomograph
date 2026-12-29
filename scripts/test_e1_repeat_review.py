"""Exercise replay, evidence ordering and interruption using simulated VM records."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import e1_repeat as repeat
import test_check_native_ledger as ledger
import test_e1_compare_review as fixtures


class RepeatedPairs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.directory = self.root/"results"
        self.binary = self.root/"driver"
        self.binary.write_bytes(b"driver")
        self.pin = repeat.freeze(self.directory, self.binary)
        self.calls = []

    def simulate(self, root, binary, strategy, rows):
        self.calls.append(strategy)
        work = root/str(len(self.calls))
        work.mkdir(mode=0o700)
        with patch.object(ledger, "TOKEN", f"{len(self.calls):032x}"):
            fixtures.stage(work, strategy, rows)
            return repeat.op.collect(work, strategy, rows)

    def capture(self):
        meter = dict(schema=repeat.e1_meter.SCHEMA, ticks_per_second=100, elapsed_us=1000,
                     cpu_us=10000, peak_memory_bytes=500, peak_storage_bytes=1000,
                     samples=[[0, 1, 0, 0], [1000000, 2, 500, 1000]])
        with patch.object(repeat.op, "capture", self.simulate), \
                patch.object(repeat.e1_meter.Meter, "report", return_value=meter):
            return repeat.capture(self.directory, self.root, self.binary, self.pin)

    def test_reversed_order_and_evidence_substitution(self):
        report = self.capture()
        self.assertEqual(self.calls, [repeat.FRESH]*3+[repeat.REUSE]*2+[repeat.FRESH]*3)
        self.assertEqual([r["events"] for r in report["arms"]], [144, 102, 102, 144])
        self.assertEqual(report, repeat.replay(self.directory, report["sha256"]))
        with self.assertRaisesRegex(RuntimeError, "recording digest"):
            repeat.replay(self.directory, "0"*64)
        arm = json.loads((self.directory/"arm-1.json").read_bytes())
        with self.assertRaisesRegex(RuntimeError, "slot"):
            repeat.arm(arm, 2, repeat.FRESH, set())
        arm["runs"][1] = arm["runs"][0]
        with self.assertRaisesRegex(RuntimeError, "repeated journal"):
            repeat.arm(arm, 1, repeat.FRESH, set())
        arm["meter"]["cpu_us"] = 0
        with self.assertRaisesRegex(ValueError, "metric"):
            repeat.arm(arm, 1, repeat.FRESH, set())

    def test_interrupted_capture_cannot_resume(self):
        with patch.object(self, "simulate", side_effect=SystemExit("incomplete")):
            with self.assertRaises(SystemExit):
                self.capture()
        with self.assertRaisesRegex(RuntimeError, "duplicate"):
            self.capture()
        self.assertFalse(self.calls)

    def test_driver_change_prevents_dispatch(self):
        self.binary.write_bytes(b"other")
        with self.assertRaisesRegex(RuntimeError, "driver changed"):
            self.capture()
        self.assertFalse(self.calls)

    def test_published_measurements_and_chart(self):
        import e1_repeat_chart
        import xml.etree.ElementTree as xml
        report = repeat.published()
        self.assertEqual([a["block"] for a in report["arms"]], [1, 1, 2, 2])
        self.assertEqual([a["elapsed_us"] for a in report["arms"]],
                         [33482699, 15232741, 15230100, 33103787])
        self.assertEqual(report["totals"][repeat.REUSE]["cpu_us"], 25000000)
        for arm in report["arms"]:
            self.assertGreater(arm["driver_us"], arm["preparation_us"] + sum(arm["copy_to_check_us"]))
        chart = e1_repeat_chart.render()
        xml.fromstring(chart)
        self.assertEqual(chart, (repeat.ROOT/"comparison.svg").read_text())
