"""Check the private-to-public boundary with real journals and a simulated lab."""
from copy import deepcopy
import fcntl
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import review_repo_fork as operator
import test_check_native_ledger as fixtures


def fixture(work, *, controls=False):
    rows = fixtures.repo_fork(controls=controls)
    fixtures.write_fixture(work, rows)
    trials = [dict(row["details"]) for row in rows if row["action"] == "repo_trial"]
    for trial in trials:
        del trial["machine"]
    report = dict(schema="tomo.repo-fork.v1", trials=trials, inventory_empty=True)
    path = work/"report.json"
    path.touch(mode=0o600)
    path.write_bytes(operator.compact(report))
    return report


class RepositoryFork(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.report = fixture(self.work)
        self.recording = self.work/"public.json"

    def test_replay_matches_private_records_and_local_regression(self):
        bundle = operator.collect(self.work)
        raw = operator.compact(bundle)
        for private in (b"vm-repo", b"disk-repo", b'"origin"', b'"frozen"', fixtures.TOKEN.encode()):
            self.assertNotIn(private, raw)
        self.recording.write_bytes(raw)
        result = subprocess.check_output([sys.executable, operator.__file__, "--replay", self.recording],
                                         cwd=self.work, timeout=20)
        summary = json.loads(result)
        self.assertEqual(summary, bundle["summary"])
        self.assertEqual([summary[k] for k in ("events", "operations", "cases", "original", "repair", "tamper")],
                         [60, 22, 8, 6, 8, "rejected"])

    def test_controls_capture_and_replay(self):
        binary = Path(sys.executable).resolve()

        def execute(root, lock, env, command, *, work):
            self.assertEqual(command, [binary, "--control-repo-fork"])
            fixture(work, controls=True)

        env = dict(VIRTAX_API="lab", VIRTAX_API_KEY="mock")
        with patch.object(operator.live, "cli_env", return_value=env), \
                patch.object(operator.live, "execute", side_effect=execute) as driver:
            result = operator.capture(self.work, binary, controls=True)
            driver.assert_called_once()
        [published] = self.work.glob("repo-fork-*/bundle.json")
        self.assertEqual(result["schema"], "tomo.repo-fork.controls.v1")
        for private in (b"vm-repo", b"disk-repo", fixtures.TOKEN.encode()):
            self.assertNotIn(private, published.read_bytes())
        summary, local = operator.compare(published)
        self.assertEqual(summary, result["summary"])
        self.assertEqual([summary[k] for k in ("events", "operations", "cases", "original", "masked", "test_edit")],
                         [60, 22, 8, 6, 7, "rejected"])
        self.assertNotIn("repair", summary)
        self.assertEqual(summary["mask_sha256"], local["mask"]["sha256"])
        self.assertEqual(summary["test_sha256"], operator.ledger.REPO_EDIT)
        local["mask"]["passed"] = 8
        with patch.object(operator.repo_case, "run", return_value=local), self.assertRaises(RuntimeError):
            operator.replay(published)

    def test_controls_cannot_be_relabelled(self):
        work = self.work/"controls"
        work.mkdir(mode=0o700)
        fixture(work, controls=True)
        bundle = operator.collect(work, controls=True)
        legacy = operator.collect(self.work)
        for original, substitute in ((legacy, bundle), (bundle, legacy)):
            self.recording.write_bytes(operator.compact(dict(substitute, rows=original["rows"])))
            with self.assertRaises(RuntimeError):
                operator.replay(self.recording)
        for index, fields in ((23, dict(passed=8)), (32, dict(test_sha256="0"*64)), (32, dict(passed=0))):
            changed = deepcopy(bundle)
            changed["rows"][index]["details"].update(fields)
            self.recording.write_bytes(operator.compact(changed))
            with self.subTest(index=index), self.assertRaises((RuntimeError, ValueError)):
                operator.replay(self.recording)
        bundle["summary"]["repair"] = 8
        self.recording.write_bytes(operator.compact(bundle))
        with self.assertRaises(RuntimeError):
            operator.replay(self.recording)

    def test_controls_only_with_uninspected_live_mode(self):
        for args in (["--replay", "recording"], ["--live-disposable", "driver", "--scanner", "scanner",
                                                "--scanner-sha256", "0"*64]):
            result = subprocess.run([sys.executable, operator.__file__, "--controls", *args],
                                    capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 2)
            self.assertIn(b"--controls requires", result.stderr)

    def test_published_inspection_requires_both_pins(self):
        path = Path(__file__).resolve().parents[1]/"docs/runs/repository/inspected.json"
        with self.assertRaisesRegex(RuntimeError, "recording digest mismatch"):
            operator.replay(path, digest="0"*64, scanner_pin=operator.SCANNER_PIN)
        with self.assertRaisesRegex(RuntimeError, "wrong scanner"):
            operator.replay(path, digest=operator.INSPECTED_PIN, scanner_pin="0"*64)

    def test_private_report_and_generation_must_match(self):
        path = self.work/"report.json"
        for change in (dict(inventory_empty=1), dict(extra="private"), dict(trials=self.report["trials"][::-1])):
            path.write_bytes(operator.compact(dict(self.report, **change)))
            with self.assertRaises(RuntimeError):
                operator.collect(self.work)
        path.write_bytes(operator.compact(self.report))
        counts, rows, _ = operator.ledger.verify_writers(self.work)
        with patch.object(operator.ledger, "verify_writers", return_value=(counts, rows, [(1, 2)])), \
                self.assertRaises(RuntimeError):
            operator.collect(self.work)

    def test_guest_agreement_requires_local_result(self):
        local = operator.repo_case.run()
        local["after"]["passed"] = 7
        with patch.object(operator.repo_case, "run", return_value=local), self.assertRaises(RuntimeError):
            operator.collect(self.work)

    def test_reject_relabelled_control_and_false_summary(self):
        bundle = operator.collect(self.work)
        for index, fields in ((23, dict(passed=6)), (24, dict(role="b")), (32, dict(passed=0)),
                              (0, dict(rules=11)), (8, dict(parent="vm-repo"))):
            changed = deepcopy(bundle)
            changed["rows"][index]["details"].update(fields)
            self.recording.write_bytes(operator.compact(changed))
            with self.subTest(index=index), self.assertRaises((RuntimeError, ValueError)):
                operator.replay(self.recording)
        bundle["summary"]["points"] = True
        self.recording.write_bytes(operator.compact(bundle))
        with self.assertRaises(RuntimeError):
            operator.replay(self.recording)

    def test_exclusive_lock_and_publication(self):
        binary = Path(sys.executable).resolve()

        def execute(root, lock, env, command, *, work):
            self.assertEqual(command, [binary, "--live-repo-fork"])
            with (root/"native.lock").open("rb") as probe, self.assertRaises(BlockingIOError):
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fixture(work)

        env = dict(VIRTAX_API="lab", VIRTAX_API_KEY="mock")
        with patch.object(operator.live, "cli_env", return_value=env), \
                patch.object(operator.live, "execute", side_effect=execute) as driver:
            with (self.work/"native.lock").open("xb") as lock:
                (self.work/"native.lock").chmod(0o600)
                fcntl.flock(lock, fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    operator.capture(self.work, binary)
                driver.assert_not_called()
            result = operator.capture(self.work, binary)
            driver.assert_called_once()
        [published] = self.work.glob("repo-fork-*/bundle.json")
        self.assertEqual(operator.replay(published), result["summary"])

    def test_recorded_run_requires_exact_reviewed_bytes(self):
        source = Path(__file__).resolve().parents[1]/"docs/runs/repository/sqlite.json"
        self.assertEqual(operator.replay(source, digest=operator.PIN)["repair"], 8)
        self.recording.write_bytes(source.read_bytes() + b" ")
        with self.assertRaisesRegex(RuntimeError, "digest mismatch"):
            operator.replay(self.recording, digest=operator.PIN)


class InspectedFork(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.binary = Path(sys.executable).resolve()
        self.scanner = self.root/"tomo-scan"
        self.scanner.write_bytes(b"scanner"*10)
        (self.root/"alias").hardlink_to(self.scanner)
        self.pin = operator.live._digest(self.scanner.read_bytes())
        self.out = self.root/"result.json"
        self.calls = []

    def driver(self, root, lock, env, command, payload=None, *, work):
        self.calls.append(command[1])
        with (root/"native.lock").open("rb") as probe, self.assertRaises(BlockingIOError):
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if command[1] == "--inspect-repo-fork":
            self.assertEqual(command, [self.binary, "--inspect-repo-fork", self.scanner, self.pin])
            self.assertIsNone(payload)
            rows = fixtures.repo_inspected()
            scans = operator.branch.details(rows, "file_check")
            for scan in scans:
                scan["scanner_sha256"] = self.pin
            fixtures.write_fixture(work, rows)
            trials = operator.trials(rows)
            report = dict(schema="tomo.repo-fork.v1", inventory_empty=True, trials=trials, inspections=scans)
            history = operator.compact(operator.branch.public_rows(rows))
            self.expected = dict(handoff_sha256=operator.live._digest(history),
                                 left=trials[0]["source_sha256"], right=trials[1]["source_sha256"])
        else:
            self.assertEqual(command, [self.binary, "--grade-repo-fork"])
            self.assertEqual(payload, operator.compact(self.expected))
            with patch.object(fixtures, "TOKEN", "7"*32):
                rows = fixtures.repo_graded(self.expected["handoff_sha256"])
                fixtures.write_fixture(work, rows)
            report = dict(schema="tomo.repo-grade.v1", inventory_empty=True,
                          trials=operator.trials(rows, "repo_grade"))
        operator.live.publish(work, "report.json", operator.compact(report))

    def run_lab(self, driver=None):
        env = dict(VIRTAX_API="lab", VIRTAX_API_KEY="mock")
        with patch.object(operator.live, "cli_env", return_value=env), \
                patch.object(operator.live, "execute", side_effect=driver or self.driver):
            return operator.capture(self.root, self.binary, self.scanner, self.pin)

    def test_replay_two_fresh_grades(self):
        bundle = self.run_lab()
        self.assertEqual(self.calls, ["--inspect-repo-fork", "--grade-repo-fork"])
        self.assertEqual(bundle["schema"], "tomo.repo-fork.recording.v2")
        [published] = self.root.glob("repo-fork-*/bundle.json")
        self.assertEqual(json.loads(published.read_bytes()), bundle)
        for value in (b"vm-repo", b"machine-right", fixtures.TOKEN.encode(), b"7"*32):
            self.assertNotIn(value, published.read_bytes())
        summary = operator.replay(published, scanner_pin=self.pin)
        self.assertEqual([summary[k] for k in ("events", "operations", "machines", "points", "disks",
                                              "inspections", "clean_original", "clean_repair")],
                         [144, 54, 8, 3, 12, 2, 6, 8])
        self.assertEqual(summary["handoff_sha256"], self.expected["handoff_sha256"])
        with self.assertRaises(RuntimeError):
            operator.replay(published, scanner_pin="aa"*32)

    def test_wrong_binary_stops_before_dispatch(self):
        self.scanner.write_bytes(b"changed"*10)
        with self.assertRaisesRegex(RuntimeError, "scanner digest"):
            self.run_lab()
        self.assertFalse(self.calls)

    def test_wrong_scan_report_blocks_grade(self):
        def invalid(*args, work, **kwargs):
            self.driver(*args, work=work, **kwargs)
            path = work/"report.json"
            report = json.loads(path.read_bytes())
            report["inspections"][0]["scanner_sha256"] = "1"*64
            path.chmod(0o600)
            path.write_bytes(operator.compact(report))

        with self.assertRaisesRegex(RuntimeError, "driver report"):
            self.run_lab(invalid)
        self.assertEqual(self.calls, ["--inspect-repo-fork"])
        self.assertFalse(list(self.root.glob("repo-fork-*/bundle.json")))

    def test_public_journals_must_be_linked(self):
        original = self.run_lab()
        for change in ("history", "grade", "identity", "summary", "downgrade", "missing"):
            bundle = deepcopy(original)
            if change == "history":
                bundle["rows"][-1]["elapsed_us"] += 1
            elif change == "grade":
                for row in operator.branch.details(bundle["grade"], "repo_grade"):
                    row["handoff_sha256"] = "a"*64
            elif change == "identity":
                for i in (0, -1):
                    bundle["grade"][i]["details"]["run_token"] = bundle["rows"][0]["details"]["run_token"]
            elif change == "summary":
                bundle["summary"]["clean_original"] = 8
            elif change == "downgrade":
                bundle["schema"] = operator.SCHEMA
            else:
                del bundle["grade"]
            self.out.write_bytes(operator.compact(bundle))
            with self.subTest(change=change), self.assertRaises((RuntimeError, ValueError)):
                operator.replay(self.out)
