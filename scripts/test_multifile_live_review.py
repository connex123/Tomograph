"""Simulate both forks and four clean grades with real private SQLite journals."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import review_multifile as op
import test_check_native_ledger as fixture


class LivePair(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.binary = self.root/"driver"
        self.binary.write_bytes(b"driver")
        self.scanner = self.root/"scanner"
        self.scanner.write_bytes(b"scanner"*16)
        self.pin = op.repo.live._digest(self.scanner.read_bytes())
        self.out = self.root/"results"
        self.plan = op.freeze(self.out, self.binary, self.pin)
        self.calls = []
        self.substitute = False

    def dispatch(self, root, lock, env, command, payload=None, *, work):
        self.calls.append(command[1])
        mode = command[1].rsplit("-", 1)[-1]
        left, right = op.PAIRS[mode]
        with patch.object(fixture, "TOKEN", f"{len(self.calls):032x}"):
            if payload is None:
                self.assertEqual(command, [self.binary, "--inspect-ledger-"+mode, self.scanner, self.pin])
                rows = fixture.repo_inspected(*(op.PAIRS["partials"] if self.substitute else (left, right)))
                scans = op.repo.branch.details(rows, "file_check")
                for scan in scans:
                    scan["scanner_sha256"] = self.pin
                report = dict(schema="tomo.repo-fork.v1", inventory_empty=True,
                              trials=op.repo.trials(rows), inspections=scans)
            else:
                self.assertEqual(command, [self.binary, "--grade-ledger-"+mode])
                request = json.loads(payload)
                for side, name in zip(op.SIDES, (left, right)):
                    self.assertEqual(request[side], op.digest(op.case.manifest(name)))
                rows = fixture.repo_graded(request["handoff_sha256"], left, right)
                report = dict(schema="tomo.repo-grade.v1", inventory_empty=True,
                              trials=op.repo.trials(rows, "repo_grade"))
            fixture.write_fixture(work, rows)
            self.assertTrue(op.repo.live.publish(work, "report.json", op.repo.compact(report)))

    def run_lab(self):
        with patch.object(op.e1_scale, "check_endpoint"), patch.object(op.repo.live, "cli_env",
                return_value=dict(VIRTAX_API="lab", VIRTAX_API_KEY="mock")), \
                patch.object(op.repo.live, "execute", self.dispatch):
            return op.capture(self.out, self.root, self.binary, self.scanner, self.plan)

    def test_both_pairs_replay_and_reject_substitutions(self):
        result = self.run_lab()
        self.assertEqual(result, op.replay(self.out, result["sha256"]))
        self.assertEqual(len(self.calls), 4)
        self.assertEqual([p["events"] for p in result["pairs"]], [144, 144])
        partials = result["pairs"][1]["results"]
        self.assertEqual(partials["writer_only"]["passed"], partials["reader_only"]["passed"])
        self.assertNotEqual(partials["writer_only"]["failed"], partials["reader_only"]["failed"])
        with self.assertRaisesRegex(RuntimeError, "digest mismatch"):
            op.replay(self.out, "0"*64)
        target = self.out/"partials.json"
        original = target.read_bytes()
        target.chmod(0o600)
        for change in ("handoff", "partial", "mixed", "duplicate", "wrong_failed"):
            data = json.loads(original)
            scans = op.repo.branch.details(data["rows"], "file_check")
            grades = op.repo.branch.details(data["grade"], "repo_grade")
            if change == "handoff":
                for grade in grades:
                    grade["handoff_sha256"] = "a"*64
            elif change == "partial":
                del scans[1]["files"]["left"]["files"]["journal.py"]
            elif change == "mixed":
                for scan in scans:
                    scan["files"]["left"]["files"]["balance.py"] = scan["files"]["right"]["files"]["balance.py"]
            elif change == "duplicate":
                token = json.loads((self.out/"complete.json").read_bytes())["grade"][0]["details"]["run_token"]
                for index in (0, -1):
                    data["grade"][index]["details"]["run_token"] = token
            else:
                grades[0]["failed"] = grades[1]["failed"]
            target.write_bytes(op.archive.canonical(data))
            with self.subTest(change=change), self.assertRaises((ValueError, RuntimeError)):
                op.replay(self.out, None)

    def test_published_ledger_and_case_chart(self):
        import multifile_chart
        import xml.etree.ElementTree as xml
        report = op.published()
        self.assertEqual(sum(pair["events"] for pair in report["pairs"]), 288)
        self.assertEqual(sum(pair["operations"] for pair in report["pairs"]), 108)
        self.assertEqual([pair["inspections"] for pair in report["pairs"]], [2, 2])
        chart = multifile_chart.render()
        xml.fromstring(chart)
        self.assertEqual(chart.count("Fail ·"), 8)
        self.assertEqual(chart, (op.ROOT/"grades.svg").read_text())

    def test_wrong_inspection_never_dispatches_grade_or_retries(self):
        self.substitute = True
        with self.assertRaisesRegex(RuntimeError, "guest disagrees"):
            self.run_lab()
        with self.assertRaisesRegex(RuntimeError, "duplicate"):
            self.run_lab()
        self.assertEqual(self.calls, ["--inspect-ledger-complete"])
