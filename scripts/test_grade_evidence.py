"""Only a complete private grading lifecycle may replace missing driver stdout."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest

from infra.grade_evidence import closed_grade
from infra.test_attachment_live import grade_request
from test_check_native_ledger import grade_inspection, write_fixture
from test_grade_flow import CLI, prepare, record


class ClosedGrade(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.handoff, _ = prepare(root / "source")
        self.work = root / "grade"
        self.rows = grade_inspection(grade_request(self.handoff)["handoff_sha256"])
        trials = [r["details"] for r in self.rows if r["action"] == "grade_trial"]
        self.report = dict(schema="tomo.grade.v1", trials=trials, inventory_empty=True)
        record(self.work, self.rows, self.report)
        self.path = self.work / "report.json"

    def test_reconstruct_only_in_memory(self):
        expected = closed_grade(self.work, self.handoff, CLI)
        self.assertEqual(expected["report"], self.report)
        self.assertEqual([expected["decisions"][s]["reward"] for s in ("left", "right")], [0, 1])
        self.path.write_bytes(b"")
        for missing in (False, True):
            if missing:
                self.path.unlink()
            snapshot = {p.name: p.read_bytes() for p in self.work.iterdir()}
            with self.assertRaises(RuntimeError):
                closed_grade(self.work, self.handoff, CLI)
            for _ in range(2):
                self.assertEqual(closed_grade(self.work, self.handoff, CLI, repair=True), expected)
            self.assertEqual({p.name: p.read_bytes() for p in self.work.iterdir()}, snapshot)

    def test_no_repair_after_incomplete_cleanup_or_torn_projection(self):
        self.path.unlink()
        for cut in (8, 15, 19, 23, 25, 27):
            with self.subTest(cut=cut):
                write_fixture(self.work, deepcopy(self.rows[:cut]))
                with self.assertRaises(ValueError):
                    closed_grade(self.work, self.handoff, CLI, repair=True)
        write_fixture(self.work, deepcopy(self.rows))
        with (self.work / "lab.jsonl").open("ab") as log:
            log.write(b'{"partial":')
        with self.assertRaises(ValueError):
            closed_grade(self.work, self.handoff, CLI, repair=True)

    def test_no_fixed_profile_repair_of_seeded_trials(self):
        self.path.unlink()
        digest = grade_request(self.handoff)["handoff_sha256"]
        for restart in (None, 16):
            with self.subTest(restart=restart):
                write_fixture(self.work, grade_inspection(digest, seed=42), restart=restart)
                with self.assertRaisesRegex(RuntimeError, "fixed grading profile required"):
                    closed_grade(self.work, self.handoff, CLI, repair=True)
                self.assertFalse(self.path.exists())

    def test_no_repair_with_different_handoff(self):
        self.path.unlink()
        changed = deepcopy(self.handoff)
        changed["bindings"]["right"]["point"] = "other-point"
        with self.assertRaises(RuntimeError):
            closed_grade(self.work, changed, CLI, repair=True)

    def test_conflicts_are_not_missing_output(self):
        valid = self.path.read_bytes()
        changed = deepcopy(self.report)
        changed["trials"][1]["answers"][2] = "28"
        for raw in (b" ", b"\xff", valid[:-1], valid + b"{}", b" " * 4097, json.dumps(changed).encode(),
                    b'{"inventory_empty":false,' + valid[1:], valid.replace(b"true", b"1")):
            self.path.write_bytes(raw)
            with self.assertRaises((ValueError, RuntimeError)):
                closed_grade(self.work, self.handoff, CLI, repair=True)
            self.assertEqual(self.path.read_bytes(), raw)

    def test_no_repair_for_unsafe_report_files(self):
        self.path.write_bytes(b"")
        self.path.chmod(0o644)
        with self.assertRaises(ValueError):
            closed_grade(self.work, self.handoff, CLI, repair=True)
        self.path.chmod(0o600)
        os.link(self.path, self.work / "alias")
        with self.assertRaises(ValueError):
            closed_grade(self.work, self.handoff, CLI, repair=True)
        self.path.unlink()
        self.path.symlink_to("missing")
        with self.assertRaises(ValueError):
            closed_grade(self.work, self.handoff, CLI, repair=True)
        self.path.unlink()
        os.mkfifo(self.path, 0o600)
        with self.assertRaises(ValueError):
            closed_grade(self.work, self.handoff, CLI, repair=True)
