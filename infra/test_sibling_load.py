import subprocess
import unittest
from unittest.mock import patch

import sibling_load as load


class SiblingLoad(unittest.TestCase):
    def test_schedule_and_privacy(self):
        calls = {"mch_left": [], "mch_right": []}

        def execute(machine, active, ready):
            calls[machine].append(active)
            ready.wait(timeout=2)
            return (1, 8) if machine == "mch_left" else (2, 10)

        with patch.object(load, "_execute", execute):
            phases = load.run("mch_left", "mch_right", iter(range(10)).__next__)
        self.assertEqual([p["phase"] for p in phases], ["idle", "quiet", "A", "B", "AB"])
        self.assertEqual(calls["mch_left"], [False, False, True, False, True])
        self.assertEqual(calls["mch_right"], [False, False, False, True, True])
        self.assertNotIn("mch_", repr(phases))
        for i, p in enumerate(phases):
            self.assertEqual((p["before"], p["after"], p["cli_overlap_ns"]), (2*i, 2*i+1, 6))

    def test_bad_receipt_or_timeout(self):
        for fault in (subprocess.TimeoutExpired("mch_left", 30), subprocess.CalledProcessError(1, "mch_left")):
            with patch.object(subprocess, "run", side_effect=fault):
                with self.assertRaisesRegex(RuntimeError, "load failed"):
                    load.run("mch_left", "mch_right", lambda: None)
        with patch.object(subprocess, "run") as run:
            run.return_value.stdout = b"active"
            with self.assertRaisesRegex(RuntimeError, "receipt"):
                load.run("mch_left", "mch_right", lambda: None)

    def test_invalid_pair_and_disjoint_intervals(self):
        for name in ("mch_left", "bad"):
            with self.assertRaises(ValueError):
                load.run("mch_left", name, lambda: None)
        with patch.object(load, "_execute", side_effect=[(1, 4), (4, 9)]):
            with self.assertRaisesRegex(RuntimeError, "overlap"):
                load.run("mch_left", "mch_right", lambda: None)


if __name__ == "__main__":
    unittest.main()
