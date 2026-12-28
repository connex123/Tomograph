"""Exercise the real vx inventory parser against retained branch observations."""
import json
import unittest
from unittest.mock import patch

from infra import branch_capture, test_live_crash
from test_check_native_ledger import branch_inspection


class RetainedInventory(unittest.TestCase):
    def setUp(self):
        self.rows = branch_inspection()[:69]
        self.ids = {"network": []}
        for kind, action in (("machine", "running"), ("disk", "disk_ready"), ("point", "point_ready")):
            self.ids[kind] = sorted(row["details"][kind] for row in self.rows if row["action"] == action)

    def readings(self, *phases):
        for index, phase in enumerate(phases):
            for kind in ("machine", "disk", "point", "network"):
                items = [{"id": rid} for rid in self.ids[kind]]
                if kind == "machine" and phase is not None:
                    for item in items:
                        item["phase"] = "running"
                    items[-1].update(phase)
                if index:
                    items.reverse()
                yield json.dumps({kind + "s": items}).encode()

    def observe(self, first, second):
        with patch.object(test_live_crash.subprocess, "check_output",
                          side_effect=self.readings(first, second)):
            return branch_capture.retained(self.rows, {})

    def test_running_or_id_only_listings_ignore_order(self):
        for phase in (None, {"phase": "running"}):
            ids, states = self.observe(phase, phase)
            self.assertEqual(ids, self.ids)
            self.assertEqual(bool(states), phase is not None)

    def test_same_ids_do_not_excuse_stopped_or_invalid_phase(self):
        for value in ("stopped", "paused", "hibernated", "unknown", False, None, []):
            with self.subTest(value=value), self.assertRaisesRegex(RuntimeError, "phase mismatch"):
                self.observe({"phase": "running"}, {"phase": value})
        with self.assertRaisesRegex(RuntimeError, "phase mismatch"):
            self.observe({"phase": "stopped"}, {"phase": "stopped"})

    def test_phase_visibility_must_remain_stable(self):
        for pair in ((None, {}), ({}, None)):
            with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
                self.observe(*pair)

    def test_cleanup_can_still_list_stopped_machines(self):
        with patch.object(test_live_crash.subprocess, "check_output",
                          side_effect=self.readings({"phase": "stopped"})):
            self.assertEqual(test_live_crash.inventory({}), self.ids)

    def test_nonfinite_number_in_ignored_field_is_rejected(self):
        for number in ("NaN", "Infinity", "-Infinity", "1e999"):
            raw = ('{"machines":[{"id":"m1","extra":' + number + '}]}').encode()
            with self.subTest(number=number), patch.object(test_live_crash.subprocess, "check_output",
                                                          return_value=raw):
                with self.assertRaisesRegex(RuntimeError, "nonfinite inventory number"):
                    test_live_crash.inventory({})
