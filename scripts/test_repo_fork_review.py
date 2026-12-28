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


def fixture(work):
    rows = fixtures.repo_fork()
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
