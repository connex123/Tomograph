import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

import vm_accounting as cpu


class ProcessAccounting(unittest.TestCase):
    def test_lab_calibration_from_raw_samples(self):
        path = Path(__file__).resolve().parents[1]/"docs/runs/multifile/swap/process.json"
        report = json.loads(path.read_text())
        hz = report["ticks_per_second"]
        phases = report["phases"]
        idle = max(max(r["proc_ns"], r["clock_ns"]) for r in phases["idle"].values())
        bound = 2 * ((10**9 + hz - 1) // hz + report["clock_resolution_ns"]) + idle
        self.assertEqual(bound, report["tolerance_ns"])
        self.assertEqual(report["target_ns"], cpu.TARGET_NS)
        self.assertLess(3 * bound, cpu.TARGET_NS)
        previous = {}
        for phase in cpu.PHASES:
            rows = phases[phase]
            for name in "AB":
                row = rows[name]
                if name in previous:
                    cpu.delta(previous[name], row["before"], hz)
                previous[name] = row["after"]
                measured = cpu.delta(row["before"], row["after"], hz)
                self.assertEqual(row["proc_ns"], measured)
                self.assertEqual(row["residual_ns"], measured - row["clock_ns"])
            cpu.score(rows, phase, bound)

    def test_warmup_finishes_before_baseline_and_keeps_pid_checks(self):
        pipe = Mock()
        workers = {"A": (pipe, 11)}
        with patch.object(cpu, "_sample", side_effect=[[3, 6, 0], [3, 7, 0]]):
            self.assertEqual(cpu._warm_up(workers, 100), {"A": [3, 7, 0]})
        pipe.send.assert_called_once_with(False)
        pipe.recv.assert_called_once_with()
        with patch.object(cpu, "_sample", side_effect=[[3, 6, 0], [4, 7, 0]]):
            with self.assertRaisesRegex(ValueError, "worker replaced"):
                cpu._warm_up(workers, 100)

    def test_stat_handles_arbitrary_comm_and_skips_child_cpu(self):
        raw = b"81 (worker ) (a\n) S " + b"0 " * 10 + b"7 11 101 202 0 0 0 0 89"
        self.assertEqual(cpu.counters(raw, 81), [89, 7, 11])
        for invalid in (raw.replace(b" S ", b" Z "), raw.replace(b"81", b"18"),
                        raw[:-4], raw.replace(b" 11 ", b" -1 ")):
            with self.assertRaises(ValueError):
                cpu.counters(invalid, 81)

    def test_counter_replacement_and_individual_reset(self):
        self.assertEqual(cpu.delta([100, 7, 11], [100, 9, 14], 100), 50_000_000)
        for after in ([101, 9, 14], [100, 6, 18], [100, 20, 10]):
            with self.assertRaisesRegex(ValueError, "replaced or counter reset"):
                cpu.delta([100, 7, 11], after, 100)

    def test_wrong_charge_missing_load_and_disjoint_windows(self):
        def row(value):
            return dict(start_ns=1, end_ns=cpu.TARGET_NS+1, proc_ns=value,
                        clock_ns=value, residual_ns=0)
        rows = dict(A=row(cpu.TARGET_NS), B=row(0))
        cpu.score(rows, "A", 100)
        for phase in ("B", "AB", "quiet"):
            with self.assertRaises(ValueError):
                cpu.score(rows, phase, 100)
        rows["B"]["start_ns"] = rows["A"]["end_ns"]
        with self.assertRaisesRegex(ValueError, "disjoint"):
            cpu.score(rows, "A", 100)

    @unittest.skipUnless(sys.platform == "linux", "needs Linux /proc")
    def test_two_owned_workers(self):
        report = cpu.calibrate()
        self.assertEqual(tuple(report["phases"]), ("idle", "quiet", "A", "B", "AB"))
        self.assertLess(report["tolerance_ns"] * 3, cpu.TARGET_NS)
        for phase, rows in report["phases"].items():
            self.assertEqual(set(rows), {"A", "B"})
            for name, row in rows.items():
                measured = cpu.delta(row["before"], row["after"], report["ticks_per_second"])
                self.assertEqual(row["residual_ns"], measured - row["clock_ns"])
                self.assertLessEqual(abs(row["residual_ns"]), report["tolerance_ns"])
                self.assertEqual(measured >= cpu.TARGET_NS // 2, name in phase)


if __name__ == "__main__":
    unittest.main()
