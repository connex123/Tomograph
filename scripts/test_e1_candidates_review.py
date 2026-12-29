"""Simulate full reviewed bundles and exercise comparison-level rejection gates."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import e1_candidates as lab
import test_check_native_ledger as fixtures


class Candidates(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root/"results"
        self.driver = self.root/"live"
        self.driver.write_bytes(b"fixture")
        self.pin = lab.freeze(self.out, self.driver, lab.repo.SCANNER_PIN)
        self.calls = []

    def public(self, rows, index):
        work = self.root/str(index)
        work.mkdir(mode=0o700)
        with patch.object(fixtures, "TOKEN", f"{index:032x}"):
            rows[0]["details"]["run_token"] = rows[-1]["details"]["run_token"] = fixtures.TOKEN
            fixtures.write_fixture(work, rows)
        return lab.repo.branch.public_rows(rows)

    def simulate(self, root, binary, scanner, scanner_pin, *, mode):
        self.calls.append(mode)
        pair = {"repair": ("baseline", "repair"), "mask": ("baseline", "mask"),
                "shared": ("mask", "repair")}[mode]
        rows = fixtures.repo_inspected(*pair)
        for row in rows:
            if row["action"] == "file_check":
                row["details"]["scanner_sha256"] = scanner_pin
        rows = self.public(rows, len(self.calls)*2)
        handoff = lab.repo.live._digest(lab.repo.compact(rows))
        grade = self.public(fixtures.repo_graded(handoff, *pair), len(self.calls)*2+1)
        summary, _ = lab.repo.verify_grade(rows, grade, scanner_pin, mode=mode)
        return dict(schema=lab.repo.GRADED, rows=rows, grade=grade, summary=summary)

    def record(self):
        def meter(i, ms):
            return dict(schema=lab.e1_meter.SCHEMA, ticks_per_second=100, cpu_us=ms*10000,
                        elapsed_us=ms*1000, peak_memory_bytes=0, peak_storage_bytes=0,
                        samples=[[0, i*10, 0, 0], [ms*1000000, i*10+ms, 0, 0]])
        with patch.object(lab.e1_scale, "check_endpoint"), \
                patch.object(lab.repo, "capture", self.simulate), \
                patch.object(lab.e1_meter.Meter, "report",
                             side_effect=[meter(i, ms) for i, ms in enumerate((2, 3, 1, 6))]):
            return lab.capture(self.out, self.root, self.driver, self.root/"scanner", self.pin)

    def test_workflow_order_replay_and_reused_review(self):
        report = self.record()
        self.assertEqual(self.calls, ["mask", "repair", "shared", "shared", "repair", "mask"])
        self.assertEqual(lab.replay(self.out, report["sha256"]), report)
        self.assertEqual([a["machines"] for a in report["arms"]], [16, 8, 8, 16])
        savings = report["comparisons"]["elapsed_us"]
        self.assertEqual(savings["by_block_pct"][0], -50)
        self.assertEqual(savings["combined_pct"], 50)
        with self.assertRaisesRegex(RuntimeError, "digest mismatch"):
            lab.replay(self.out, "f"*64)
        target = self.out/"arm-3.json"
        record = json.loads(target.read_bytes())
        record["runs"] = json.loads((self.out/"arm-2.json").read_bytes())["runs"]
        target.chmod(0o600)
        target.write_bytes(lab.archive.canonical(record))
        with self.assertRaisesRegex(RuntimeError, "repeated candidate journal"):
            lab.replay(self.out)

    def test_matched_order_and_rejection_of_legacy_recording(self):
        def simulate(root, binary, scanner, scanner_pin, *, mode, order):
            self.calls.append(order)
            pair = {"repair": ("baseline", "repair"), "mask": ("baseline", "mask"),
                    "shared": ("mask", "repair")}[mode]
            rows = fixtures.repo_inspected(*pair)
            for scan in lab.repo.branch.details(rows, "file_check"):
                scan["scanner_sha256"] = scanner_pin
            offset = 3*len(self.calls)
            rows = self.public(rows, offset)
            requests = lab.matched_verify.requests(rows, scanner_pin, mode, order)
            grades = [self.public(fixtures.repo_graded(request["handoff_sha256"], "baseline", name), offset+i)
                      for i, (request, name) in enumerate(zip(requests, order), 1)]
            return dict(rows=rows, grades=grades)

        directory = self.root/"matched"
        pin = lab.freeze(directory, self.driver, lab.repo.SCANNER_PIN, matched=True)
        self.assertNotEqual(pin, self.pin)
        meters = [dict(schema=lab.e1_meter.SCHEMA, ticks_per_second=100, cpu_us=10000,
                       elapsed_us=100000, peak_memory_bytes=0, peak_storage_bytes=0,
                       samples=[[0, i, 0, 0], [100000000, i+1, 0, 0]]) for i in range(4)]
        with patch.object(lab.e1_scale, "check_endpoint"), \
                patch.object(lab.matched_operator, "capture", simulate), \
                patch.object(lab.e1_meter.Meter, "report", side_effect=meters):
            report = lab.capture(directory, self.root, self.driver, self.root/"scanner", pin, matched=True)
        self.assertEqual(self.calls, [("mask",), ("repair",), ("mask", "repair"),
                                      ("repair", "mask"), ("repair",), ("mask",)])
        self.assertEqual([a["machines"] for a in report["arms"]], [16, 10, 10, 16])
        for a in report["arms"]:
            self.assertEqual(sum(len(r["outcomes"]) for r in a["runs"]), 2)
        with self.assertRaisesRegex(RuntimeError, "wrong candidate plan"):
            lab.replay(directory)
        with self.assertRaisesRegex(RuntimeError, "wrong candidate plan"):
            lab.replay(lab.ROOT, matched=True)

    def test_pinned_workflows_and_chart(self):
        import e1_candidate_chart
        import xml.etree.ElementTree as xml
        report = lab.published()
        self.assertEqual([a["events"] for a in report["arms"]], [288, 144, 144, 288])
        self.assertEqual([a["elapsed_us"] for a in report["arms"]],
                         [53251839, 26397051, 26489694, 53045824])
        for arm in report["arms"]:
            scores = {k: v["passed"] for run in arm["runs"] for k, v in run["outcomes"].items()}
            self.assertEqual((scores["mask"], scores["after"]), (7, 8))
        chart = e1_candidate_chart.render()
        xml.fromstring(chart)
        self.assertEqual(chart, (lab.ROOT/"comparison.svg").read_text())

    def test_matched_published_grades_and_chart(self):
        import e1_candidate_chart
        import xml.etree.ElementTree as xml
        report = lab.published_matched()
        self.assertEqual(sum(a["events"] for a in report["arms"]), 920)
        self.assertEqual(sum(a["operations"] for a in report["arms"]), 344)
        for arm in report["arms"]:
            outcomes = [g for r in arm["runs"] for g in r["outcomes"]]
            self.assertEqual(sorted((g["baseline"], g["passed"]) for g in outcomes), [(6, 7), (6, 8)])
        chart = e1_candidate_chart.render(matched=True)
        xml.fromstring(chart)
        self.assertEqual(chart, (lab.MATCHED_ROOT/"comparison.svg").read_text())

    def test_interruption_and_driver_substitution(self):
        self.driver.write_bytes(b"other")
        with self.assertRaisesRegex(RuntimeError, "driver"):
            self.record()
        self.driver.write_bytes(b"fixture")
        with patch.object(self, "simulate", side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                self.record()
        with self.assertRaisesRegex(RuntimeError, "duplicate"):
            self.record()
        self.assertFalse(self.calls)
