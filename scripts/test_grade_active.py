"""Exercise the active grade reconciler against two generations of real SQLite rows."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from infra import test_active_grade as active
from infra import test_attachment_live as live
from test_check_native_ledger import grade_inspection, write_fixture
from test_grade_flow import CLI, prepare

PIN = "ab" * 32


class ActiveGrade(unittest.TestCase):
    def job(self, root, cut):
        source, negative, work = [root/("attachment-" + name)
                                  for name in ("original", "negative", "gradejob")]
        handoff, _ = prepare(source)
        prepare(negative, True)
        self.env = {"VIRTAX_API": "127.0.0.1"}
        work.mkdir(mode=0o700)
        live.reserve(work, source, negative, PIN, CLI, self.env)
        self.rows = grade_inspection(live.grade_request(handoff)["handoff_sha256"])
        if cut == 14:
            del self.rows[14]
        write_fixture(work, deepcopy(self.rows[:cut]))
        return work

    def test_reconcile(self):
        for cut in (14, 15, 19):
            with self.subTest(cut=cut), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                work = self.job(root, cut)
                retained = active.retained(active.verify_native(work), cut)
                self.assertEqual(len(retained["machine"]), 1 if cut == 19 else 2)
                self.assertEqual(len(retained["disk"]), 2)
                empty = dict(machine=[], disk=[], network=[], point=[])
                actual_run = subprocess.run

                def driver(cmd, **kwargs):
                    if cmd[0] != "driver":
                        return actual_run(cmd, **kwargs)
                    self.assertEqual(cmd, ["driver", "--recover-active-grade"])
                    self.assertEqual(json.loads(kwargs["input"])["handoff_sha256"],
                                     self.rows[7]["details"]["handoff_sha256"])
                    write_fixture(work, self.rows, restart=cut+1)
                    reply = dict(schema="tomo.grade-cleanup.v1", cut=cut, inventory_empty=True)
                    return subprocess.CompletedProcess(cmd, 0, stdout=live._encode(reply))

                with (patch.object(live, "inventory", side_effect=[retained, retained]+[empty]*6),
                      patch.object(subprocess, "run", driver), (root/"native.lock").open("a") as lock):
                    result = active.reconcile(work, lock, self.env, "driver", PIN, CLI, cut)
                    self.assertEqual(result["ledger"]["generations"], 2)
                    self.assertEqual((work/"verdict.json").exists(), cut != 14)
                    if cut == 14:
                        self.assertIsNone(result["decisions"])
                        with self.assertRaises(RuntimeError):
                            live.finish(work, PIN, CLI, self.env, repair=True)
                    else:
                        self.assertEqual(result["decisions"]["right"]["reward"], 1)

    def test_foreign_inventory_blocks_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = self.job(Path(tmp), 15)
            wanted = active.retained(active.verify_native(work), 15)
            changed = dict(wanted, network=["unknown"])
            with (patch.object(live, "inventory", side_effect=[wanted, changed]),
                  patch.object(live, "verified_job", return_value=live.verified_job(
                      work, PIN, CLI, self.env)), patch.object(subprocess, "run") as driver):
                with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
                    active.reconcile(work, None, self.env, "driver", PIN, CLI)
                driver.assert_not_called()
            self.assertFalse(os.path.lexists(work/"verdict.json"))

    def test_recorded_active_interruptions(self):
        from check_native_ledger import unique
        folder = Path(__file__).resolve().parents[1]/"docs/runs/grading"
        evidence = json.loads((folder/"active-021.json").read_bytes(), object_pairs_hook=unique)
        reference = json.loads((folder/"functional-021.json").read_bytes(), object_pairs_hook=unique)
        self.assertEqual(evidence["schema"], "tomo.active-grade.v1")
        self.assertEqual(len({r["job"] for r in evidence["runs"]}), 3)
        for cut, result in zip((14, 15, 19), evidence["runs"], strict=True):
            self.assertRegex(result["job"], r"^[0-9a-f]{64}$")
            expected = dict(cut=cut, job=result["job"], sigkill=True,
                            retained_machines=1 if cut == 19 else 2, retained_disks=2,
                            recorded_answers=1 if cut == 14 else 2, cli_empty_reads=2,
                            ledger=dict(events=27 if cut == 14 else 28, operations=10,
                                        generations=2, machines=2, disks=2, points=0),
                            status="inconclusive" if cut == 14 else "graded",
                            decisions=None if cut == 14 else reference["graded"]["decisions"])
            self.assertEqual(live._encode(result), live._encode(expected))
