"""Cross-check public measurements without contacting the lab."""
import json
from pathlib import Path
import unittest


class PairedTrials(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = Path(__file__).resolve().parents[1] / "docs/runs/submissions"
        cls.data = json.loads((folder / "results.json").read_text())

    def test_recovery(self):
        drill = self.data["recovery"]
        self.assertEqual(drill["schema"], "tomo.lost-receipt.v1")
        self.assertEqual(drill["launch_dispatches"], 1)
        self.assertEqual(drill["generation"], 3)
        for key in ["sigkill", "reconciled", "inventory_empty", "sentinel_checked", "replay_refused"]:
            self.assertIs(drill[key], True)

    def test_scores(self):
        trials = self.data["trials"]
        self.assertEqual(set(trials), {"correct", "buggy", "value"})
        self.assertEqual(len({t["source_sha256"] for t in trials.values()}), 3)
        for label, trial in trials.items():
            self.assertEqual(trial["batch_size"], 10000)
            full = sum(range(1, 10001))
            subset = sum(range(10000, 0, -2))
            expected = [full, full, 14, subset]
            self.assertEqual(trial["expected"], expected)
            self.assertEqual(trial["baseline"], [full, full + 1, 28, 2 * subset])
            observed = trial["observed"]
            matched = sum(a == b for a, b in zip(observed, expected, strict=True))
            self.assertEqual(matched, {"correct": 4, "value": 3, "buggy": 1}[label])
            self.assertEqual(trial["passed"], matched)
            self.assertEqual(trial["reward"], int(matched == 4))
            self.assertIs(trial["inventory_empty"], True)

    def test_windows_and_accounting(self):
        for trial in self.data["trials"].values():
            windows = trial["trial_windows_us"]
            a, b = windows["baseline"], windows["submission"]
            overlap = min(a[1], b[1]) - max(a[0], b[0])
            self.assertGreater(overlap, 0)
            self.assertEqual(trial["overlap_us"], overlap)
            for key in ("baseline", "submission"):
                meter = trial["guest_counters"][key]
                self.assertEqual(meter["scope"], "guest_wide")
                modes = meter["cpu_ticks_by_mode"]
                self.assertEqual(meter["cpu_busy_ticks"], sum(
                    modes[k] for k in ("user", "nice", "system", "irq", "softirq")))
                for boundary in ("before", "after"):
                    self.assertTrue(0 < meter[f"mem_available_{boundary}_bytes"] <= 512 * 1024**2)


if __name__ == "__main__":
    unittest.main()
