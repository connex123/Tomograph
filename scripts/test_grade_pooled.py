"""Test exact source ownership independently of the Rust driver."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from infra import review_pooled as review
from infra.test_live_crash import Inventory


class SourceOwnership(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.object(review.live, "cli_env", return_value={}):
            self.pool = review.Pool(Path(tmp.name), None)
        self.state = Inventory()
        self.state.update(machine=[], network=[], disk=[], point=[])
        self.state.machine_phases = {}
        self.removed = []
        self.pool.vx = self.vx
        mock = patch.object(review.live, "inventory", side_effect=lambda env: deepcopy(self.state))
        mock.start()
        self.addCleanup(mock.stop)
        self.pool.prepare()

    def vx(self, action, item, *args):
        if action == "from-image":
            role = args[1].removeprefix("tomo-pool-")
            self.assertEqual(args, ("--name", "tomo-pool-" + role, "--label", "tomo-pool=" + role, "--json"))
            self.assertEqual(item, review.PINS[role])
            disk = "dsk_" + role
            self.state["disk"].append(disk)
            return json.dumps({"id": disk}).encode()
        if action == "remove":
            self.removed.append(item)
            self.state["disk"].remove(item)
        else:
            self.assertEqual(action, "wait")

    def test_only_source_ids_excluded(self):
        self.state["disk"].append("dsk_extra")
        self.state["machine"].append("mch_observed")
        self.state.machine_phases["mch_observed"] = "running"
        current = self.pool.inventory({})
        self.assertEqual(current["disk"], ["dsk_extra"])
        self.assertEqual(current.machine_phases, self.state.machine_phases)
        with self.assertRaises(RuntimeError):
            self.pool.release()
        self.assertFalse(self.removed)

    def test_require_both_disks_once(self):
        self.state["disk"].append("dsk_python")
        with self.assertRaises(RuntimeError):
            self.pool.inventory({})
        self.state["disk"] = ["dsk_python"]
        with self.assertRaises(RuntimeError):
            self.pool.inventory({})

    def test_changed_receipt_stops_launch_and_removal(self):
        (self.pool.work / "busybox.json").unlink()
        review.live.publish(self.pool.work, "busybox.json", b'{"id":"dsk_replaced"}')
        for method in (self.pool.driver_env, self.pool.release):
            with self.assertRaises(RuntimeError):
                method()
        self.assertFalse(self.removed)

    def test_cleanup_and_driver_agree_on_exact_sources(self):
        self.assertEqual(json.loads(self.pool.driver_env()["TOMO_POOL"]), self.pool.sources)
        self.pool.release()
        self.assertEqual(self.removed, ["dsk_busybox", "dsk_python"])
        self.assertFalse(any(self.state.values()))

    def test_closed_replay_rechecks_original_provider_receipts(self):
        from infra import replay_pool
        work = self.pool.work
        job = work.parent / "branch-test"
        job.mkdir(mode=0o700)
        manifest = self.pool.manifest()
        review.live.publish(job, "sources.json", manifest)
        self.assertEqual(replay_pool.sources_for(job, work),
                         (self.pool.sources, review.live._digest(manifest)))
        (work / "python.json").unlink()
        review.live.publish(work, "python.json", (work / "busybox.json").read_bytes())
        with self.assertRaises(RuntimeError):
            replay_pool.sources_for(job, work)
