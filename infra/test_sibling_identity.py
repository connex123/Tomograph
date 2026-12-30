"""Exercise identity evidence collection without a provider."""
import json
import unittest
from unittest.mock import patch

import identity_probe as probe


class Identity(unittest.TestCase):
    def setUp(self):
        self.ids = {name: {} for name in ("workers", "machines", "boots", "memory")}
        self.machine = dict(id="mch_b", phase="running", wanted="running", on="worker")

    def test_refuse_movement_transitions_and_wrong_machine(self):
        for change in (dict(id="mch_a"), dict(phase="paused"), dict(wanted="stopped"),
                       dict(moving="worker2"), dict(arriving="worker3"), dict(on=None), dict(on=""), dict(on=1),
                       {"from": "pnt_1"}):
            with self.subTest(change=change), patch.object(probe, "vx", return_value=json.dumps(
                    self.machine | change)), self.assertRaises(ValueError):
                probe.machine(self.ids, "mch_b", "running")

    def test_transition_fields_even_when_falsey(self):
        for field in ("moving", "arriving", "waiting", "gently", "held_still_at_most", "heldStillAtMost"):
            for value in ("", 0, "pending"):
                with self.subTest(field=field, value=value), patch.object(
                        probe, "vx", return_value=json.dumps(self.machine | {field: value})), self.assertRaises(
                        ValueError):
                    probe.machine(self.ids, "mch_b", "running")

    def test_alias_persists_across_stop(self):
        stopped = dict(id="mch_b", phase="stopped", wanted="stopped")
        with patch.object(probe, "vx", side_effect=[json.dumps(self.machine), json.dumps(stopped)]):
            before = probe.machine(self.ids, "mch_b", "running")
            after = probe.machine(self.ids, "mch_b", "stopped")
        self.assertEqual(before["machine"], after["machine"])
        self.assertIsNone(after["worker"])
        self.assertNotIn("mch_", str(before))

    def test_lost_sibling_progress_fails(self):
        with patch.object(probe, "machine", return_value={}), patch.object(
                probe, "ask", side_effect=["A", "progress-1", "A"]), self.assertRaisesRegex(ValueError, "advance"):
            probe.inspect(self.ids, "before", "mch_a", "mch_b")

    def test_still_present_after_removal(self):
        with patch.object(probe, "machine", return_value={}), patch.object(
                probe, "vx", return_value=json.dumps({"machines": [self.machine]})), self.assertRaisesRegex(
                ValueError, "remains"):
            probe.inspect(self.ids, "absent", "mch_a", "mch_b")

    def test_hibernated_has_no_worker(self):
        data = dict(id="mch_b", phase="hibernated", wanted="hibernated")
        with patch.object(probe, "vx", return_value=json.dumps(data)):
            self.assertIsNone(probe.machine(self.ids, "mch_b", "hibernated")["worker"])
        with patch.object(probe, "vx", return_value=json.dumps(data | {"on":"worker"})), self.assertRaises(
                ValueError):
            probe.machine(self.ids, "mch_b", "hibernated")
