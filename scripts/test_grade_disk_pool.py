"""The disk rehearsal may only boot copies under the active guard."""
from contextlib import contextmanager
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from infra import review_disk_pool as pool


class DiskPool(unittest.TestCase):
    def exercise(self, duplicate=False, unexpected=False):
        active = False
        inventory = dict(disk=[], machine=[], point=[], network=[])
        sources = []
        issued = []
        self.removed = []
        self.results = []

        @contextmanager
        def isolated(device):
            nonlocal active
            self.assertEqual(len(sources), 2)
            active = True
            try:
                yield iter(range(4)).__next__
            finally:
                active = False

        def vx(command, **kwargs):
            _, kind, action, item, *args = command
            self.assertEqual(active, action != "from-image" and
                             not (action == "wait" and item in sources))
            if action in ("from-image", "copy", "create"):
                key = ("mch_" if kind == "machine" else "dsk_") + str(len(issued))
                if action == "from-image":
                    sources.append(key)
                elif action == "copy":
                    self.assertIn(item, sources)
                else:
                    self.assertNotIn(item, sources)
                    self.assertIn(item, inventory["disk"])
                issued.append(key)
                inventory[kind].append(key)
                return json.dumps(dict(id=key)).encode()
            if action == "exec":
                if unexpected:
                    inventory["point"].append("foreign")
                index = (len(issued) - 4) // 2
                return (str(0 if duplicate else index).zfill(36) + "\n" + str(10+index)).encode()
            if action == "remove":
                self.removed.append(item)
                inventory[kind].remove(item)

        with TemporaryDirectory() as tmp, (Path(tmp)/"lock").open("a") as lock, \
                patch.object(pool.live, "cli_env", return_value={}), \
                patch.object(pool.live, "inventory", return_value=inventory), \
                patch.object(pool.guard, "isolated", isolated), \
                patch.object(pool.guard, "probe", lambda addr, blocked: self.assertEqual(active, blocked)), \
                patch.object(pool.subprocess, "check_output", vx):
            try:
                return pool.run(Path(tmp), lock, "uplink", "test", 10)
            finally:
                self.results = list(Path(tmp).glob("pool-*/result.json"))

    def test_sources_never_boot_and_are_removed_last(self):
        self.assertEqual(self.exercise()["fresh_boots"], 4)
        self.assertEqual(self.removed[-2:], ["dsk_0", "dsk_1"])
        self.assertEqual(len(self.results), 1)

    def test_no_success_on_duplicate_boot_or_foreign_inventory(self):
        with self.assertRaises(RuntimeError):
            self.exercise(duplicate=True)
        self.assertFalse(self.results)
        with self.assertRaises(RuntimeError):
            self.exercise(unexpected=True)
        self.assertFalse(self.removed)
        self.assertFalse(self.results)
