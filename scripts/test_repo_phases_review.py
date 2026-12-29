"""Check phase coverage and the boundary between evidence replay and timing."""
import unittest
from unittest.mock import patch

import repo_phases as phases


class RepositoryPhases(unittest.TestCase):
    def test_driver_clocks_are_independent(self):
        report = phases.published()
        fork, grade = report["fork_us"], report["grade_us"]
        self.assertEqual(fork["prepare_parent"], 9424312)
        self.assertEqual(fork["restore_pair"], 9557907 - 9424312)
        self.assertEqual(grade["clean_original"], 8602853)
        self.assertEqual(sum(fork.values()), 16906799)
        self.assertEqual(sum(grade.values()), 10375041)
        self.assertEqual(report["driver_us"], sum(fork.values()) + sum(grade.values()))
        # These imports are nested inside phases. Copies of snapshot disks
        # and time before the initial image intent are deliberately excluded.
        self.assertEqual(report["imports_us"], dict(repo=7077561-8954, inspector=1648393,
                                                    inspector2=113766, repoleft=7169913-10685,
                                                    reporight=98000))
        self.assertEqual(report["import_us"], 16087994)

    def test_changed_timing_after_validation_is_rejected(self):
        raw = phases.RECORDING.read_bytes()
        with patch.object(phases.repo, "replay") as replay, \
                patch.object(phases.repo, "read_file", return_value=raw + b" "):
            with self.assertRaisesRegex(RuntimeError, "recording changed"):
                phases.published()
        replay.assert_called_once_with(phases.RECORDING, digest=phases.repo.INSPECTED_PIN,
                                       scanner_pin=phases.repo.SCANNER_PIN)

    def test_unexpected_phase_boundary_is_rejected(self):
        rows = [dict(stage="observed", action="running", elapsed_us=7)]
        with self.assertRaisesRegex(RuntimeError, "phase boundary"):
            phases._split(rows, [("prepare_parent", 1, "point_ready")])
        with self.assertRaisesRegex(RuntimeError, "phase coverage"):
            phases._split(rows * 2, [("restore_pair", 1, "running")])
