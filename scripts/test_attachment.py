"""Compare a public probe result with the private, completed attachment journal."""
import json
from pathlib import Path
import tempfile
import unittest

from infra.test_attachment_live import check
from test_check_native_ledger import attachment, file_inspection, write_fixture
from check_native_ledger import check_attachment, unique


class Attachment(unittest.TestCase):
    def test_file_inspection_rechecks_both_rounds_and_scanner(self):
        with tempfile.TemporaryDirectory() as root:
            work = Path(root)
            rows = file_inspection()
            write_fixture(work, rows)
            path = work / "report.json"
            path.touch(mode=0o600)
            rounds = [r["details"] for r in rows if r["action"] == "file_check"]
            report = dict(schema="tomo.files.v1", rounds=rounds, inventory_empty=True)
            pin = rounds[0]["scanner_sha256"]
            path.write_text(json.dumps(report))
            self.assertEqual(check(work, pin)["report"], report)
            with self.assertRaises(RuntimeError):
                check(work, "00"*32)
            rounds[1]["files"]["right"]["source"] = rounds[0]["files"]["left"]["source"]
            path.write_text(json.dumps(report))
            with self.assertRaises(RuntimeError):
                check(work, pin)

    def test_published_measurements(self):
        path = Path(__file__).resolve().parents[1] / "docs/runs/inspection/attachment-021.json"
        data = json.loads(path.read_bytes(), object_pairs_hook=unique)
        self.assertEqual(data["ledger"], dict(events=47, operations=18, generations=1,
                                              machines=2, disks=4, points=2))
        self.assertEqual(data["cli_empty_reads"], 2)
        self.assertIs(data["report"].pop("inventory_empty"), True)
        check_attachment(data["report"])

    def test_result_requires_successful_matching_evidence(self):
        with tempfile.TemporaryDirectory() as root:
            work = Path(root)
            path = work / "report.json"
            path.touch(mode=0o600)
            rows = attachment()
            write_fixture(work, rows)
            report = dict(rows[25]["details"]["report"], inventory_empty=True)
            path.write_text(json.dumps(report))
            self.assertEqual(check(work)["report"], report)
            for key, value in (("readings", []), ("inventory_empty", 1), ("nics", False)):
                path.write_text(json.dumps({**report, key: value}))
                with self.assertRaises(RuntimeError):
                    check(work)
            path.write_text(json.dumps(report))
            write_fixture(work, attachment(False))
            with self.assertRaises(RuntimeError):
                check(work)

    def test_published_file_measurements(self):
        path = Path(__file__).resolve().parents[1] / "docs/runs/inspection/files-021.json"
        data = json.loads(path.read_bytes(), object_pairs_hook=unique)
        self.assertEqual(data["cli_empty_reads"], 2)
        report = data["report"]
        pin = "84e58969956dc80868e00af17fe4b927e71ea48d6a00b4690fb729fd8010ab75"
        # Exercise the published measurements against a synthetic lifecycle.
        # Only the dedicated lab has the private provider receipts.
        rows = file_inspection()
        observations = [r for r in rows if r["action"] == "file_check"]
        for row, actual in zip(observations, report["rounds"], strict=True):
            for side in ("left", "right"):
                expected = row["details"]["files"][side]
                self.assertEqual(actual["files"][side]["source"], expected["source"])
            row["details"] = actual
        with tempfile.TemporaryDirectory() as root:
            work = Path(root)
            write_fixture(work, rows)
            result = work / "report.json"
            result.touch(mode=0o600)
            result.write_text(json.dumps(report))
            self.assertEqual(check(work, pin), dict(report=report, ledger=data["ledger"]))
