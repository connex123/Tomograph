"""Rehearse the right VM removal interruption with real private ledger files."""
from copy import deepcopy
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import multifile_driver as driver
import test_check_native_ledger as fixture
from infra.test_live_crash import Inventory

op, repo = driver.op, driver.repo


class DriverRecovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.job = self.root/"pending"
        self.job.mkdir(mode=0o700)
        endpoint = "http://lab:7400"
        sdk = patch.dict(os.environ, VIRTAX_API=endpoint)
        sdk.start()
        self.addCleanup(sdk.stop)
        self.env = repo.live.cli_env()
        self.out = self.root/"evidence"
        binary = self.root/"driver"
        binary.write_bytes(b"driver")
        fork = fixture.repo_inspected("before", "after")
        scanner = repo.branch.details(fork, "file_check")[0]["scanner_sha256"]
        self.plan = driver.freeze(self.out, binary, scanner)
        fixture.write_fixture(self.root, fork)
        rows = repo.branch.public_rows(repo.ledger.verify_records(self.root)[1])
        self.request = op.admit(rows, "complete", scanner, op.case.run())
        op.publish(self.job, "request.json", self.request)
        with patch.object(fixture, "TOKEN", "12"*16):
            grades = fixture.repo_graded(self.request["handoff_sha256"], "before", "after")
            self.pending = grades[:18]
            fixture.write_fixture(self.job, self.pending, endpoint=endpoint)
            self.prefix = repo.live._digest((self.job/"lab.jsonl").read_bytes())
            grades[18]["details"].update(recovered=True, absent_reads=2)
            fixture.write_fixture(self.root, grades, restart=19, endpoint=endpoint)
        closed = repo.branch.public_rows(repo.ledger.verify_records(self.root)[1])
        self.recording = driver.evidence(rows, closed)
        self.left, self.right = (grades[i]["details"]["machine"] for i in (5, 12))
        self.disks = sorted(grades[i]["details"]["disk"] for i in (2, 9))

    def inventory(self, retained=False):
        result = Inventory()
        result.update(machine=[self.left], disk=self.disks.copy(), network=[], point=[])
        result.machine_phases[self.left] = "running"
        if retained:
            result["machine"] = sorted([self.left, self.right])
            result.machine_phases[self.right] = "stopped"
        return result

    def preflight(self, observations, *, request=None, prefix=None):
        with patch.object(repo.live, "inventory", side_effect=observations) as read, \
                patch("infra.test_active_grade.time.sleep"), \
                patch.object(repo.live, "execute", side_effect=AssertionError("duplicate dispatch")):
            result = driver.preflight(self.job, self.env, request or self.request, prefix or self.prefix)
            self.assertEqual(read.call_count, len(observations))
            return result

    def test_delayed_removal_requires_two_absent_reads(self):
        checks = [self.inventory(True), self.inventory(), self.inventory()]
        self.assertEqual(self.preflight(checks), self.pending)

    def test_reappearing_target_extra_disk_or_phase_change_blocks_cleanup(self):
        extra = self.inventory()
        extra["disk"].append("unrelated")
        stopped = self.inventory()
        stopped.machine_phases[self.left] = "stopped"
        for conflict in (self.inventory(True), extra, stopped):
            with self.subTest(conflict=conflict), self.assertRaises(RuntimeError):
                self.preflight([self.inventory(), conflict])
        with self.assertRaisesRegex(RuntimeError, "unresolved"):
            self.preflight([self.inventory(True)]*5)

    def test_swapped_request_or_changed_prefix_blocks_inventory(self):
        swapped = dict(self.request, left=self.request["right"], right=self.request["left"])
        with self.assertRaisesRegex(RuntimeError, "journal"):
            self.preflight([], prefix="0"*64)
        with self.assertRaisesRegex(RuntimeError, "request"):
            self.preflight([], request=swapped)
        # A consistent replacement of the request and file still conflicts with the journal.
        path = self.job/"request.json"
        path.chmod(0o600)
        path.write_bytes(repo.compact(swapped))
        path.chmod(0o400)
        with self.assertRaisesRegex(RuntimeError, "grade"):
            self.preflight([], request=swapped)

    def pin(self, recording):
        return op.digest(dict(plan=self.plan, recording=op.digest(recording)))

    def test_replay_and_reject_resealed_tampering(self):
        op.publish(self.out, "driver.json", self.recording)
        result = driver.replay(self.out, self.pin(self.recording))
        self.assertEqual(result["pair"]["events"], 144)
        self.assertEqual((result["pending"], result["receipt"], result["generations"]), (18, 19, 2))
        with self.assertRaisesRegex(RuntimeError, "digest mismatch"):
            driver.replay(self.out, "0"*64)
        path = self.out/"driver.json"
        path.chmod(0o600)
        for change in ("writers", "signal", "prefix", "inventory", "target", "absence", "handoff"):
            altered = deepcopy(self.recording)
            if change == "writers":
                altered["writers"][1][0] = 18
            elif change == "signal":
                altered["signal"] = 15
            elif change == "prefix":
                altered["prefix_sha256"] = "0"*64
            elif change == "inventory":
                altered["inventory"]["machine"] = 2
            else:
                grade = altered["grade"]
                if change == "target":
                    for i in (17, 18):
                        grade[i]["details"]["machine"] = grade[5]["details"]["machine"]
                elif change == "absence":
                    grade[18]["details"]["absent_reads"] = 1
                else:
                    for i in (7, 14):
                        grade[i]["details"]["handoff_sha256"] = "ab"*32
                altered = driver.evidence(altered["rows"], grade)
            path.write_bytes(op.archive.canonical(altered))
            with self.subTest(change=change), self.assertRaises((ValueError, RuntimeError)):
                driver.replay(self.out, self.pin(altered))

    def test_only_the_explicit_boundary_triggers_sigkill(self):
        binary = self.root/"fake-driver"
        binary.write_text("#!/bin/sh\ncat >/dev/null\necho ledger-removal-pending >&2\nexec sleep 10\n")
        binary.chmod(0o700)
        with (self.root/"lock").open("a") as lock:
            self.assertEqual(driver.interrupt(binary, lock, self.job, self.request), self.prefix)
            other = self.root/"other"
            other.mkdir()
            binary.write_text("#!/bin/sh\ncat >/dev/null\necho early-exit >&2\n")
            with self.assertRaisesRegex(RuntimeError, "failed to reach"):
                driver.interrupt(binary, lock, other, self.request)

    def test_uncertain_cleanup_is_reserved_once(self):
        with patch.object(repo.live, "inventory", return_value=self.inventory()), \
                patch.object(driver.subprocess, "run", side_effect=TimeoutError) as invoke, \
                (self.root/"lock").open("a") as lock:
            args = self.job, self.root/"driver", lock, self.env, self.request, self.prefix
            with self.assertRaises(TimeoutError):
                driver.recover(*args)
            with self.assertRaisesRegex(RuntimeError, "duplicate"):
                driver.recover(*args)
            self.assertEqual(invoke.call_count, 1)
            self.assertEqual(invoke.call_args.args[0][1], "--recover-ledger-complete")
