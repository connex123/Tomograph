import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import e1_scale as scale
import test_e1_repeat_review as fixtures


class Scale(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.directory = self.root/"results"
        self.binary = self.root/"driver"
        self.binary.write_bytes(b"driver")
        self.pin = scale.freeze(self.directory, self.binary)
        self.calls = []

    def simulate(self, *args):
        return fixtures.RepeatedPairs.simulate(self, *args)

    def test_reverse_sessions_and_duplicate_journal(self):
        def meter():
            ms = 10 * len(self.calls)
            return dict(schema=scale.repeat.e1_meter.SCHEMA, ticks_per_second=100,
                        elapsed_us=ms*1000, cpu_us=ms*10000, peak_memory_bytes=1,
                        peak_storage_bytes=1, samples=[[0, 0, 0, 0], [ms*1000000, ms, 1, 1]])
        with patch.object(scale.op, "capture", self.simulate), \
                patch.object(scale.repeat.e1_meter.Meter, "report", side_effect=meter):
            for session in (1, 2):
                scale.session_run(self.directory, self.root, self.binary, self.pin, session)
        report = scale.replay(self.directory)
        self.assertEqual(len(self.calls), 22)
        self.assertEqual([a["events"] for a in report["arms"]], [144,102,288,183,183,288,102,144])
        six = report["comparisons"][2]
        self.assertEqual(six["fresh"], [100000, 180000])
        self.assertEqual(six["reuse"], [110000, 120000])
        self.assertAlmostEqual(six["combined_pct"], 100*5/28)
        self.assertEqual(six["savings_pct"][0], -10)
        with self.assertRaisesRegex(RuntimeError, "digest mismatch"):
            scale.replay(self.directory, "0"*64)
        target = self.directory/"session-2-1.json"
        arm = json.loads((self.directory/"session-1-4.json").read_bytes())
        arm["block"] = 2
        target.chmod(0o600)
        target.write_bytes(scale.archive.canonical(arm))
        with self.assertRaisesRegex(RuntimeError, "repeated journal"):
            scale.replay(self.directory)

    def test_published_scale(self):
        report = scale.replay(scale.ROOT, scale.PIN)
        self.assertEqual(sum(a["events"] for a in report["arms"]), 1434)
        self.assertEqual(sum(a["operations"] for a in report["arms"]), 514)
        self.assertEqual([round(r["combined_pct"], 1) for r in report["comparisons"]],
                         [54.1, 50.1, 67.9, 62.2])

    def test_bad_endpoint_does_not_consume_attempt(self):
        for value in ("10.0.0.1", "http://127.0.0.1:7400", "https://10.0.0.1:7400",
                      "http://10.0.0.1:7400/", "http://172.32.0.1:7400"):
            with patch.dict("os.environ", VIRTAX_API=value), self.assertRaisesRegex(RuntimeError, "VIRTAX_API"):
                scale.capture(self.directory, self.root, self.binary, self.pin)
        self.assertFalse((self.directory/"started.json").exists())

    @patch.dict("os.environ", VIRTAX_API="http://10.0.0.1:7400", VIRTAX_API_KEY="unused")
    def test_failed_worker_prevents_second_session_and_retry(self):
        with patch.object(scale.multiprocessing, "get_context") as context:
            context.return_value.Process.return_value.exitcode = 1
            with self.assertRaisesRegex(RuntimeError, "incomplete"):
                scale.capture(self.directory, self.root, self.binary, self.pin)
            with self.assertRaisesRegex(RuntimeError, "duplicate"):
                scale.capture(self.directory, self.root, self.binary, self.pin)
            context.return_value.Process.assert_called_once()
