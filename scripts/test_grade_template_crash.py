"""Exercise the real job bindings and both SQLite generations with a fixture driver."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from infra import test_active_template as active
from infra.recover_grade_startup import recover
from test_check_native_ledger import aborted_inspection, write_fixture
from test_grade_flow import CLI, prepare

live, startup = active.live, active.startup
PIN = "ab"*32
ENV = {"VIRTAX_API": "127.0.0.1"}


class TemplateCrash(unittest.TestCase):
    def job(self, root, cut):
        source, negative, job = [root/("attachment-"+name) for name in ("original", "negative", "gradejob")]
        handoff, _ = prepare(source)
        prepare(negative, True)
        job.mkdir(mode=0o700)
        live.reserve(job, source, negative, PIN, CLI, ENV)
        seed = startup.SEEDS[0]
        request = active.bench.request(handoff, seed)
        paths, _ = startup.reserve_plan(job, seed, startup.ORDERS[0], active.bench.compact(request))
        self.work = paths["template"]
        (self.work/"report.json").touch(mode=0o600)
        self.rows = aborted_inspection(cut, request["handoff_sha256"], seed)
        write_fixture(self.work, deepcopy(self.rows[:cut]))
        self.wanted = active.retained(active.verify_native(self.work))
        return job

    def test_all_boundaries_cleanup_only(self):
        for n, cut in enumerate(active.CUTS.values(), 1):
            with self.subTest(cut=cut), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                job = self.job(root, cut)
                first = 4 if cut <= 18 else 30
                self.assertEqual(self.wanted["machine"], sorted(
                    self.rows[i]["details"]["machine"] for i in (first+4, first+11)))
                actual = subprocess.run

                def driver(cmd, **kw):
                    if cmd[0] != "driver":
                        return actual(cmd, **kw)
                    self.assertEqual(cmd, ["driver", "--recover-template-grade"])
                    self.assertEqual(kw["cwd"], self.work)
                    self.assertEqual(json.loads(kw["input"])["cut"], cut)
                    write_fixture(self.work, self.rows, restart=cut+1)
                    reply = dict(schema="tomo.template-cleanup.v1", cut=cut, inventory_empty=True)
                    return subprocess.CompletedProcess(cmd, 0, stdout=live._encode(reply))

                with (patch.object(live, "inventory", side_effect=[self.wanted]*2+[{}, {}]),
                      patch.object(subprocess, "run", driver), (root/"native.lock").open("a") as lock):
                    result = active.reconcile(job, lock, ENV, "driver", PIN, CLI, cut)
                    self.assertEqual(result["recorded_trials"], n)
                    self.assertIsNone(result["verdict"])
                    with self.assertRaises(RuntimeError):
                        recover(job, ENV, PIN, CLI)
                    with self.assertRaisesRegex(RuntimeError, "generation"):
                        active.reconcile(job, lock, ENV, "driver", PIN, CLI)
                self.assertFalse((job/"comparison.json").exists())

    def test_inventory_drift_or_completed_report_blocks_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = self.job(Path(tmp), 44)
            stale = dict(self.wanted, disk=self.wanted["disk"]+["retired"])
            with (patch.object(live, "inventory", side_effect=[self.wanted, stale]),
                  patch.object(active, "read_plan", return_value=active.read_plan(job, ENV, PIN, CLI)),
                  patch.object(subprocess, "run") as driver):
                with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
                    active.reconcile(job, None, ENV, "driver", PIN, CLI)
                (self.work/"report.json").write_bytes(b"{}")
                with self.assertRaisesRegex(RuntimeError, "completed report"):
                    active.reconcile(job, None, ENV, "driver", PIN, CLI)
                driver.assert_not_called()

    def test_published_interruptions(self):
        folder = Path(__file__).resolve().parents[1]/"docs/runs/grading"
        evidence = json.loads((folder/"active-template-021.json").read_bytes(), object_pairs_hook=live.unique)
        controls = json.loads((folder/"bounded-021.json").read_bytes(), object_pairs_hook=live.unique)
        self.assertEqual(evidence["schema"], "tomo.active-template.v1")
        for key in ("scanner_sha256", "grader_sha256"):
            self.assertEqual(evidence[key], controls[key])
        self.assertEqual(len({r["job"] for r in evidence["runs"]}), 4)
        for n, (cut, run) in enumerate(zip(active.CUTS.values(), evidence["runs"], strict=True), 1):
            self.assertRegex(run["job"], r"^[a-f0-9]{64}$")
            pair = 1 if n <= 2 else 2
            counts = dict(events=cut+16, operations=10*pair+2, generations=2,
                          machines=2*pair, disks=2*pair+1, points=0)
            expected = dict(job=run["job"], cut=cut, ledger=counts, seed=startup.SEEDS[0],
                            retained_machines=2, retained_disks=3, recorded_trials=n,
                            cli_empty_reads=2, status="aborted", verdict=None, sigkill=True)
            self.assertEqual(live._encode(run), live._encode(expected))

    def test_second_interruption(self):
        for delta, boundary in active.DRILLS+active.STOP_DRILLS:
            cut = active.CUTS[boundary]
            with self.subTest(delta=delta), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                job = self.job(root, cut)
                actual = subprocess.run
                remaining = active.retained(active.verify_native(self.work), delta)
                self.assertEqual((len(remaining["machine"]), len(remaining["disk"])),
                                 (2, 3) if delta < 4 else (1, 3) if delta < 10 else (0, 2) if delta < 14 else (0, 0))

                def driver(cmd, **kw):
                    if cmd[0] != "driver":
                        return actual(cmd, **kw)
                    if cmd[1] == "--interrupt-template-cleanup":
                        self.assertEqual(cmd[2], str(delta))
                        write_fixture(self.work, deepcopy(self.rows[:cut+delta]), restart=cut+1)
                        return subprocess.CompletedProcess(cmd, -9, stdout=b"")
                    self.assertEqual(cmd, ["driver", "--resume-template-cleanup"])
                    if delta % 2 == 0:
                        proof = "stopped_reads" if delta in (2, 6) else "absent_reads"
                        self.rows[cut+delta]["details"].update(recovered=True, **{proof: 2})
                    write_fixture(self.work, self.rows, restart=cut+1, again=cut+delta+1)
                    reply = dict(schema="tomo.template-cleanup.v1", cut=cut, inventory_empty=True)
                    return subprocess.CompletedProcess(cmd, 0, stdout=live._encode(reply))

                reads = [self.wanted]*2 + [remaining]*2 + [{}, {}]
                with (patch.object(live, "inventory", side_effect=reads), patch.object(subprocess, "run", driver),
                      (root/"native.lock").open("a") as lock):
                    result = active.reconcile(job, lock, ENV, "driver", PIN, CLI, cut, delta)
                    self.assertEqual(result["ledger"]["generations"], 3)
                    self.assertEqual(result["recovered_receipts"], int(delta % 2 == 0))
                    self.assertIsNone(result["verdict"])
                    with self.assertRaisesRegex(RuntimeError, "generation"):
                        active.reconcile(job, lock, ENV, "driver", PIN, CLI)

    def test_reappearing_removal_target_blocks_third_writer(self):
        for delta in (4, 10, 14):
            with self.subTest(delta=delta), tempfile.TemporaryDirectory() as tmp:
                cut = 44
                job = self.job(Path(tmp), cut)
                expected = active.retained(active.verify_native(self.work), delta)
                stale = deepcopy(expected)
                intent = self.rows[cut+delta-1]["details"]
                if delta == 4:
                    stale["machine"].append(intent["machine"])
                else:
                    stale["disk"].append(intent["id"])
                write_fixture(self.work, deepcopy(self.rows[:cut+delta]), restart=cut+1)
                prefix = active.native_rows(self.work)
                with (patch.object(live, "inventory", side_effect=[expected, stale]),
                      patch.object(active, "read_plan", return_value=active.read_plan(job, ENV, PIN, CLI)),
                      patch.object(subprocess, "run") as driver):
                    with self.assertRaisesRegex(RuntimeError, "inventory mismatch"):
                        active.reconcile(job, None, ENV, "driver", PIN, CLI)
                    driver.assert_not_called()
                self.assertEqual(active.native_rows(self.work), prefix)
                self.assertFalse((job/"comparison.json").exists())

    def test_published_cleanup_interruptions(self):
        folder = Path(__file__).resolve().parents[1]/"docs/runs/grading"
        evidence, prior = [json.loads((folder/name).read_bytes(), object_pairs_hook=live.unique)
                           for name in ("template-disposal-021.json", "active-template-021.json")]
        self.assertEqual(evidence["schema"], "tomo.template-disposal.v1")
        for key in ("scanner_sha256", "grader_sha256"):
            self.assertEqual(evidence[key], prior[key])
        self.assertEqual(len({r["job"] for r in evidence["runs"]}), 6)
        cases = [(17, 4, 1, 3), (44, 5, 1, 3), (43, 10, 0, 2),
                 (18, 11, 0, 2), (17, 14, 0, 0), (44, 15, 0, 0)]
        controls = {r["cut"]: r for r in prior["runs"]}
        for run, (cut, delta, machines, disks) in zip(evidence["runs"], cases, strict=True):
            self.assertRegex(run["job"], r"^[0-9a-f]{64}$")
            expected = deepcopy(controls[cut])
            expected["ledger"]["generations"] = 3
            expected.update(job=run["job"], cleanup_events=delta, cleanup_sigkill=True,
                            recovered_receipts=int(delta % 2 == 0),
                            retained_machines=machines, retained_disks=disks)
            self.assertEqual(live._encode(run), live._encode(expected))

    def test_delayed_removal_needs_two_absences(self):
        for delta in (4, 10, 14):
            with self.subTest(delta=delta), tempfile.TemporaryDirectory() as tmp:
                cut = 44
                job = self.job(Path(tmp), cut)
                expected = active.retained(active.verify_native(self.work), delta)
                prior = active.before_removal(expected, self.rows[cut+delta-1])
                self.assertNotEqual(expected, prior)
                with (patch.object(active.time, "sleep"),
                      patch.object(live, "inventory", side_effect=[prior, prior, expected, expected]) as reads):
                    active.check_inventory(ENV, expected, prior)
                    self.assertEqual(reads.call_count, 4)
                write_fixture(self.work, deepcopy(self.rows[:cut+delta]), restart=cut+1)
                prefix = active.native_rows(self.work)
                with (patch.object(active.time, "sleep"),
                      patch.object(live, "inventory", return_value=prior) as reads,
                      patch.object(active, "read_plan", return_value=active.read_plan(job, ENV, PIN, CLI)),
                      patch.object(subprocess, "run") as driver):
                    with self.assertRaises(active.StillPresent):
                        active.reconcile(job, None, ENV, "driver", PIN, CLI)
                    driver.assert_not_called()
                    self.assertEqual(reads.call_count, 5)
                self.assertEqual(active.native_rows(self.work), prefix)

    def test_published_stop_interruptions(self):
        folder = Path(__file__).resolve().parents[1]/"docs/runs/grading"
        evidence, prior = [json.loads((folder/name).read_bytes(), object_pairs_hook=live.unique)
                           for name in ("template-stop-021.json", "active-template-021.json")]
        self.assertEqual(evidence["schema"], "tomo.template-stop.v1")
        for key in ("scanner_sha256", "grader_sha256"):
            self.assertEqual(evidence[key], prior[key])
        self.assertEqual(len({r["job"] for r in evidence["runs"]}), 4)
        controls = {r["cut"]: r for r in prior["runs"]}
        cases = [(17, 2, 2), (44, 3, 2), (43, 6, 1), (18, 7, 1)]
        for run, (cut, delta, machines) in zip(evidence["runs"], cases, strict=True):
            self.assertRegex(run["job"], r"^[a-f0-9]{64}$")
            expected = deepcopy(controls[cut])
            expected["ledger"]["generations"] = 3
            expected.update(job=run["job"], cleanup_events=delta, cleanup_sigkill=True,
                            recovered_receipts=int(delta % 2 == 0), retained_machines=machines)
            self.assertEqual(live._encode(run), live._encode(expected))

    def test_transport_loss_with_torn_copies(self):
        for cut in (17, 44):
            with self.subTest(cut=cut), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                job = self.job(root, cut)
                remaining = active.retained(active.verify_native(self.work), 4)
                actual = subprocess.run
                calls = []

                def driver(cmd, **kw):
                    if cmd[0] != "driver":
                        return actual(cmd, **kw)
                    calls.append(cmd[1])
                    if cmd[1] == "--disconnect-template-removal":
                        write_fixture(self.work, deepcopy(self.rows[:cut+4]), restart=cut+1)
                        reply = dict(schema="tomo.removal-unresolved.v1", cut=cut, response_data_dropped=True)
                    else:
                        self.assertEqual(cmd[1], "--resume-template-cleanup")
                        self.rows[cut+4]["details"].update(recovered=True, absent_reads=2)
                        write_fixture(self.work, self.rows, restart=cut+1, again=cut+5)
                        reply = dict(schema="tomo.template-cleanup.v1", cut=cut, inventory_empty=True)
                    return subprocess.CompletedProcess(cmd, 0, stdout=live._encode(reply))

                reads = [self.wanted]*2 + [remaining]*2 + [{}, {}]
                with (patch.object(live, "inventory", side_effect=reads), patch.object(subprocess, "run", driver),
                      (root/"native.lock").open("a") as lock):
                    result = active.reconcile(job, lock, ENV, "driver", PIN, CLI, cut, "disconnect")
                self.assertEqual(calls, ["--disconnect-template-removal", "--resume-template-cleanup"])
                self.assertEqual(result["refused"], ["partial_record", "missing_newline",
                                                      "missing_record", "truncated_sqlite"])
                self.assertEqual(result["recovered_receipts"], 1)
                self.assertIsNone(result["verdict"])
                self.assertFalse(list(self.work.glob("journal-control-*")))

    def test_published_disconnects(self):
        folder = Path(__file__).resolve().parents[1]/"docs/runs/grading"
        evidence, prior = [json.loads((folder/name).read_bytes(), object_pairs_hook=live.unique)
                           for name in ("template-disconnect-021.json", "active-template-021.json")]
        self.assertEqual(evidence["schema"], "tomo.template-disconnect.v1")
        for key in ("scanner_sha256", "grader_sha256"):
            self.assertEqual(evidence[key], prior[key])
        self.assertEqual(len({r["job"] for r in evidence["runs"]}), 2)
        controls = {r["cut"]: r for r in prior["runs"]}
        for run, cut in zip(evidence["runs"], (17, 44), strict=True):
            self.assertRegex(run["job"], r"^[a-f0-9]{64}$")
            expected = deepcopy(controls[cut])
            expected["ledger"]["generations"] = 3
            expected.update(job=run["job"], cleanup_events=4, response_data_dropped=True,
                            recovered_receipts=1, retained_machines=1,
                            refused=["partial_record", "missing_newline", "missing_record", "truncated_sqlite"])
            self.assertEqual(live._encode(run), live._encode(expected))
