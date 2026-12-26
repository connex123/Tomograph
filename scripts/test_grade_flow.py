"""Cross-check the two scan controls and the isolated grade lifecycle."""
import json
from pathlib import Path
import tempfile
import unittest

from infra.test_attachment_live import (grade_request, grade_result, policy_check,
                                        stage_handoff, verified_handoff)
from test_check_native_ledger import file_inspection, grade_inspection, write_fixture

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "target/debug/tomo"


def record(work, rows, report):
    work.mkdir(mode=0o700)
    write_fixture(work, rows)
    path = work / "report.json"
    path.touch(mode=0o600)
    path.write_text(json.dumps(report))


def prepare(work, tamper=False):
    rows = file_inspection(scoped=True, tamper=tamper)
    rounds = [r["details"] for r in rows if r["action"] == "file_check"]
    record(work, rows, dict(schema="tomo.files.v2", rounds=rounds, inventory_empty=True))
    pin = rounds[0]["scanner_sha256"]
    stage_handoff(work, pin)
    return verified_handoff(work, pin), policy_check(work, pin, CLI)


class GradeFlow(unittest.TestCase):
    def test_tamper_skips_guest(self):
        with tempfile.TemporaryDirectory() as root:
            handoff, policy = prepare(Path(root)/"tamper", True)
            self.assertEqual(policy["right"]["policy"], "reject")
            self.assertEqual(policy["right"]["functional"], "skipped")
            self.assertIsNone(policy["right"]["reward"])
            with self.assertRaises(RuntimeError):
                grade_request(handoff)

    def test_trial_binding_and_verdict(self):
        with tempfile.TemporaryDirectory() as root:
            handoff, policy = prepare(Path(root)/"control")
            request = grade_request(handoff)
            self.assertEqual(set(request), {"cases", "left", "right", "handoff_sha256"})
            for side in ("left", "right"):
                self.assertIsNone(policy[side]["reward"])
                self.assertEqual(set(request[side]), {"source", "source_sha256"})
            for key in ("valid", "swapped", "report", "wrong"):
                work = Path(root)/key
                rows = grade_inspection("00"*32 if key == "swapped" else request["handoff_sha256"])
                trials = [r["details"] for r in rows if r["action"] == "grade_trial"]
                if key == "wrong":
                    trials[1]["answers"][2] = "28"
                report = dict(schema="tomo.grade.v1", trials=trials, inventory_empty=True)
                record(work, rows, report)
                if key == "valid":
                    scores = grade_result(work, handoff, CLI)["decisions"]
                    self.assertEqual([scores[s]["reward"] for s in ("left", "right")], [0, 1])
                    continue
                if key == "report":
                    report["inventory_empty"] = 1
                    (work/"report.json").write_text(json.dumps(report))
                with self.assertRaises((ValueError, RuntimeError)):
                    grade_result(work, handoff, CLI)
