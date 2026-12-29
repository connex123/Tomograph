"""Counter semantics, raw replay and lifecycle of the Linux E1 host sampler."""
from copy import deepcopy
import json
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import e1_meter as meter


class MeterReview(unittest.TestCase):
    def setUp(self):
        self.observed = dict(schema=meter.SCHEMA, ticks_per_second=250,
                             samples=[[0, 300, 1000, 700], [100_000_000, 320, 1500, 600],
                                      [200_000_976, 350, 800, 710]],
                             elapsed_us=200_000, cpu_us=200_000, peak_memory_bytes=500, peak_storage_bytes=10)

    def test_counter_sources(self):
        self.assertEqual(meter._busy("cpu 40 20 1 900 30 2 3 20 35 10"), 66)
        self.assertEqual(meter._memory(["MemTotal: 20 kB", "MemFree: 3 kB", "MemAvailable: 17 kB"]),
                         (20*1024, 3*1024))
        fs = SimpleNamespace(f_blocks=100, f_bfree=40, f_bavail=20, f_frsize=4096, f_bsize=8192)
        with patch.object(meter.os, "statvfs", return_value=fs):
            self.assertEqual(meter._observe(".")[1][-1], 60*4096)
            fs.f_bfree = 101
            with self.assertRaises(ValueError):
                meter._observe(".")

    def test_refuse_missing_or_invalid_counters(self):
        for line in ("cpu0 1 2 3 4 5 6 7", "", "cpu 1 2 3 4 5 6", "cpu 1 2 -3 4 5 6 7"):
            with self.subTest(cpu=line), self.assertRaises(ValueError):
                meter._busy(line)
        for lines in ([], ["MemTotal: 1 kB"], ["MemTotal: 5 kB", "MemAvailable: 6 kB"],
                      ["MemTotal: 1 kB", "MemAvailable: 1 MB"], ["MemTotal: 5 kB"]*2 + ["MemAvailable: 3 kB"]):
            with self.subTest(memory=lines), self.assertRaises(ValueError):
                meter._memory(lines)

    def test_replay_without_local_clock_or_cpu_assumptions(self):
        with patch.object(meter, "_observe", side_effect=AssertionError), \
                patch.object(meter.os, "sysconf", side_effect=AssertionError):
            self.assertEqual(meter.validate(json.loads(json.dumps(self.observed))),
                             {name: self.observed[name] for name in meter.METRICS})
        for key, value in [("extra", 1), ("schema", "other"), ("ticks_per_second", 0),
                           ("ticks_per_second", True), ("ticks_per_second", 100),
                           ("peak_storage_bytes", 10.0), ("samples", []), ("samples", [[0]*4])]:
            with self.subTest(field=key), self.assertRaises(ValueError):
                meter.validate(dict(self.observed, **{key: value}))
        for key in meter.METRICS:
            with self.subTest(field=key), self.assertRaises(ValueError):
                meter.validate(dict(self.observed, **{key: self.observed[key]+1}))

    def test_reject_sample_gaps_resets_and_bad_types(self):
        for index, field, value in ((0, 0, 1), (1, 1, 299), (1, 0, 0), (1, 0, 200_000_977),
                                    (1, 3, True), (2, 2, -1), (1, 3, 1.5)):
            doc = deepcopy(self.observed)
            doc["samples"][index][field] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                meter.validate(doc)
        doc = deepcopy(self.observed)
        doc["samples"][-1][0] += meter.MAX_GAP_NS
        doc["elapsed_us"] += meter.MAX_GAP_NS // 1000
        with self.assertRaisesRegex(ValueError, "gap"):
            meter.validate(doc)
        with patch.object(meter, "MAX_SAMPLES", 2), self.assertRaises(ValueError):
            meter.validate(self.observed)

    def test_use_the_same_sampler_on_failed_trials(self):
        with self.assertRaisesRegex(RuntimeError, "workload"):
            with meter.Meter(".") as m:
                with self.assertRaises(ValueError):
                    m.report()
                raise RuntimeError("workload")
        saved = m.report()
        meter.validate(saved)
        saved["samples"][0].clear()
        meter.validate(m.report())
        with self.assertRaises(ValueError):
            with m:
                self.fail("reused sampler")

    def test_failed_background_read_is_visible(self):
        attempted = Event()

        def read(path):
            if not attempted.is_set() and path == m.path and m._samples:
                attempted.set()
                raise OSError("read failed")
            return (1, [100, 200, 300, 400])

        m = meter.Meter(".")
        with patch.object(meter, "_observe", side_effect=read), m:
            self.assertTrue(attempted.wait(timeout=3))
        with self.assertRaisesRegex(ValueError, "sampling failed") as result:
            m.report()
        self.assertIsInstance(result.exception.__cause__, OSError)

    def test_reject_replaced_filesystem_and_excess_samples(self):
        with patch.object(meter, "_observe", side_effect=[(1, [1, 2, 3, 4]), (2, [2, 3, 4, 5])]), \
                meter.Meter(".") as changed:
            pass
        with self.assertRaisesRegex(ValueError, "sampling failed"):
            changed.report()
        with patch.object(meter, "MAX_SAMPLES", 1), meter.Meter(".") as full:
            pass
        with self.assertRaisesRegex(ValueError, "sampling failed"):
            full.report()
