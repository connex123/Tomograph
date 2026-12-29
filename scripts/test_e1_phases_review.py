"""Cross-check driver intervals against the published E1 evidence."""
from copy import deepcopy
from pathlib import Path
import shutil
import tempfile
import unittest

import e1_dashboard
import e1_phases as phases


class PilotBreakdown(unittest.TestCase):
    def test_every_trial_partitions_without_double_counting(self):
        records = list(phases.records())
        self.assertEqual(len(records), 18)
        self.assertEqual([r["index"] for r, _ in records if not r["included"]], [13, 14, 15])
        for trial, _ in records:
            self.assertEqual(sum(trial["phases"].values()), trial["metrics"]["elapsed_us"])
            self.assertGreater(min(trial["phases"].values()), 0)
        trial, observations = records[0]
        self.assertEqual(trial["phases"]["branch_us"], 9464556 - 8657340)
        self.assertEqual(trial["phases"]["import_us"], 7135076 - 11902)
        self.assertEqual(trial["phases"]["boot_us"], 8270785 - 7138931)
        for key in ("setup_us", "cleanup_us", "elapsed_us"):
            metrics = dict(trial["metrics"], **{key: 0})
            with self.assertRaises(ValueError):
                phases.split(observations["rows"], metrics, trial["strategy"])
        rows = deepcopy(observations["rows"])
        rows[4]["elapsed_us"] = 0
        with self.assertRaises(ValueError):
            phases.split(rows, trial["metrics"], trial["strategy"])

    def test_complete_blocks_only(self):
        report = phases.summarize()
        self.assertEqual(report["trials"], 15)
        self.assertEqual((report["import_us"], report["boot_us"]), (7071612, 1118119))
        self.assertAlmostEqual(report["import_share"], 0.6433048147944602)

    def test_altered_trial_fails_before_first_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp)/"pilot"
            shutil.copytree(phases.e1_summary.ROOT, copy)
            path = copy/"trials/0018.json"
            path.write_bytes(path.read_bytes()+b" ")
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                next(phases.records(copy))

    def test_dashboard_is_current(self):
        self.assertEqual(e1_dashboard.render(), e1_dashboard.OUTPUT.read_text())
