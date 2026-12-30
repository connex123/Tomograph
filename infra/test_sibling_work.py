"""Exercise the guest program in a temporary directory without Virtax."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import sibling_work as work
import identity_probe as probe


class Work(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def guest(self, mid, command):
        self.assertEqual(mid, "mch_a")
        self.assertTrue(command.startswith("cd /tmp"))
        return subprocess.check_output(["sh", "-ec", command.replace("cd /tmp", "cd .", 1)],
                                       cwd=self.root, text=True, timeout=5).strip()

    def test_guest_rolls_forward(self):
        prior = []
        with patch.object(work.secrets, "token_hex", side_effect=["0"*29+"bfa", "af"*16, "bc"*16]):
            for stage in work.STAGES:
                prior.append(work.batch(self.guest, "mch_a", stage, prior))
        self.assertEqual([b["totals"] for b in prior], [
            [2886, -7603, 1819, 0], [4860, -5824, 3604, -1948], [4523, -1255, -970, -3569]])

    def test_stale_guest_state(self):
        prior = [work.batch(self.guest, "mch_a", "before", [])]
        (self.root/"tomo-balances").write_text("stale 0 0 0 0\n")
        with self.assertRaises(subprocess.CalledProcessError):
            work.batch(self.guest, "mch_a", "paused", prior)

    def test_readback_required(self):
        def stale(mid, command):
            return "stale" if command == work.READ else self.guest(mid, command)
        with self.assertRaises(ValueError):
            work.batch(stale, "mch_a", "before", [])

    def test_placement_changed_after_work(self):
        a = dict(machine=0, phase="running", worker=0)
        b = dict(machine=1, phase="paused", worker=0)
        with patch.object(probe, "machine", side_effect=[a.copy(), b, a, b | dict(worker=1)]), \
                patch.object(probe, "ask", side_effect=["progress-1", "progress-2", "progress-2"]), \
                patch.object(probe, "witness", return_value=dict(boot=0, disk="A")), \
                patch.object(probe, "snapshot"), patch.object(work, "batch") as batch:
            with self.assertRaisesRegex(ValueError, "placement changed"):
                probe.inspect({"batches": [{}]}, "paused", "mch_a", "mch_b")
            self.assertEqual(batch.call_args.args[1:3], ("mch_a", "paused"))
