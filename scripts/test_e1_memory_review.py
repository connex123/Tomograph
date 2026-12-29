"""The RAM diagnostic must preserve zero peaks, negative deltas and sample timing."""
from copy import deepcopy
import json
from pathlib import Path
import unittest

if __package__:
    from . import e1_memory
else:
    import e1_memory


TRIAL = Path(__file__).resolve().parents[1]/"docs/runs/e1/sqlite/trials/0014.json"


class MemoryReview(unittest.TestCase):
    def setUp(self):
        self.meter = json.loads(TRIAL.read_bytes())["observations"]["meter"]

    def test_trial_14_peak_is_the_baseline(self):
        original = deepcopy(self.meter)
        result = e1_memory.diagnose(self.meter)
        self.assertEqual(original, self.meter)
        series = result.pop("series")
        self.assertEqual(result, dict(
            baseline_bytes=2065276928, minimum_bytes=1895034880, maximum_bytes=2065276928,
            end_bytes=1921605632, peak_delta_bytes=0, max_gap_ns=101499380, samples=110))
        self.assertEqual(len(series), 110)
        self.assertEqual(series[0], [0, 0])
        self.assertEqual(series[-1], [10926, -143671296])
        self.assertTrue(all(delta < 0 for _, delta in series[1:]))

    def test_preserve_all_samples_and_integer_timing(self):
        report = dict(self.meter, samples=[[0, 0, 10, 0], [999999, 1, 18, 0], [1010001, 2, 5, 0]],
                      elapsed_us=1010, cpu_us=20000, ticks_per_second=100,
                      peak_memory_bytes=8, peak_storage_bytes=0)
        result = e1_memory.diagnose(report)
        self.assertEqual(result["series"], [[0, 0], [0, 8], [1, -5]])
        self.assertEqual(result["peak_delta_bytes"], 8)
        self.assertEqual(result["max_gap_ns"], 999999)

    def test_invalid_meter_fails_before_diagnosis(self):
        for change in (dict(samples=[]), dict(samples=[[0, 0, 1, 0], [1, 1, False, 1]]),
                       dict(peak_memory_bytes=1), dict(cpu_us=0), dict(schema="unknown")):
            with self.subTest(change=change), self.assertRaises(ValueError):
                e1_memory.diagnose(dict(self.meter, **change))
