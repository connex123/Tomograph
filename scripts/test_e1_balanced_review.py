"""Exercise all four combinations of workflow order and clean grade order."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import e1_candidates as lab
import test_check_native_ledger as fixtures
import test_e1_candidates_review as candidates


class Balanced(unittest.TestCase):
    public = candidates.Candidates.public

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root/"results"
        self.driver = self.root/"driver"
        self.driver.write_bytes(b"fixture")
        self.hz = lab.host_profile()["ticks_per_second"]
        self.pin = lab.freeze(self.out, self.driver, lab.repo.SCANNER_PIN, balanced=True)
        self.calls = []

    def simulate(self, root, binary, scanner, scanner_pin, *, mode, order):
        self.calls.append((mode, order))
        pair = ("mask", "repair") if mode == "shared" else ("baseline", mode)
        rows = fixtures.repo_inspected(*pair)
        for scan in lab.repo.branch.details(rows, "file_check"):
            scan["scanner_sha256"] = scanner_pin
        offset = 3*len(self.calls)
        rows = self.public(rows, offset)
        requests = lab.matched_verify.requests(rows, scanner_pin, mode, order)
        grades = [self.public(fixtures.repo_graded(request["handoff_sha256"], "baseline", name), offset+i)
                  for i, (request, name) in enumerate(zip(requests, order, strict=True), 1)]
        return dict(rows=rows, grades=grades)

    def record(self):
        meters = []
        for i, ms in enumerate((100, 80, 120, 100, 100, 60, 90, 100)):
            samples = [[0, i*10, 0, 0], [ms*1000000, i*10+1, 0, 0]]
            meters.append(dict(schema=lab.e1_meter.SCHEMA, ticks_per_second=self.hz, samples=samples,
                               **lab.e1_meter._metrics(samples, self.hz)))
        with patch.object(lab.e1_scale, "check_endpoint"), \
                patch.object(lab.matched_operator, "capture", self.simulate), \
                patch.object(lab.e1_meter, "Meter") as meter:
            meter.return_value.__enter__.return_value.report.side_effect = meters
            return lab.capture(self.out, self.root, self.driver, self.root/"scanner", self.pin, balanced=True)

    def test_crossed_order_and_full_replay(self):
        report = self.record()
        mask, repair = ("mask", ("mask",)), ("repair", ("repair",))
        forward, reverse = ("shared", ("mask", "repair")), ("shared", ("repair", "mask"))
        self.assertEqual(self.calls, [mask, repair, forward, reverse, repair, mask,
                                      repair, mask, reverse, forward, mask, repair])
        self.assertEqual(lab.replay(self.out, report["sha256"], balanced=True), report)
        self.assertEqual([a["machines"] for a in report["arms"]], [16, 10, 10, 16, 16, 10, 10, 16])
        for arm in report["arms"]:
            outcomes = [g for run in arm["runs"] for g in run["outcomes"]]
            self.assertEqual(sorted((g["baseline"], g["passed"]) for g in outcomes), [(6, 7), (6, 8)])
        self.assertEqual(report["comparisons"]["elapsed_us"]["by_block_pct"], [20, -20, 40, 10])

        self.assertEqual([b["elapsed_saved_us"] for b in report["blocks"]],
                         [20000, -20000, 40000, 10000])
        intent = self.out/"intent-8.json"
        intent.chmod(0o600)
        intent.write_bytes((self.out/"intent-1.json").read_bytes())
        with self.assertRaisesRegex(RuntimeError, "wrong arm intent"):
            lab.replay(self.out, balanced=True)

    def test_drift_stops_at_first_arm_and_preserves_intent(self):
        def drift(*args, **kwargs):
            self.driver.write_bytes(b"replacement")
        with patch.object(self, "simulate", side_effect=drift) as dispatch:
            with self.assertRaisesRegex(RuntimeError, "driver"):
                self.record()
            self.assertEqual(dispatch.call_count, 2)
        self.assertTrue((self.out/"intent-1.json").exists())
        self.assertFalse((self.out/"arm-1.json").exists())
        self.assertFalse((self.out/"intent-2.json").exists())
        self.driver.write_bytes(b"fixture")
        with self.assertRaisesRegex(RuntimeError, "duplicate"):
            self.record()

    def test_host_drift_and_stale_directory_prevent_dispatch(self):
        changed = dict(lab.host_profile(), kernel="other-kernel")
        with patch.object(lab, "host_profile", return_value=changed):
            with self.assertRaisesRegex(RuntimeError, "host profile"):
                self.record()
        (self.out/"arm-8.json").write_bytes(b"stale")
        with self.assertRaisesRegex(RuntimeError, "unexpected pilot files"):
            self.record()
        self.assertFalse(self.calls)
        self.assertFalse((self.out/"started.json").exists())

    def test_legacy_matched_plan_is_ineligible(self):
        with self.assertRaises(RuntimeError):
            lab.replay(lab.MATCHED_ROOT, balanced=True)

    def test_replay_checks_across_block_halves_without_an_external_pin(self):
        self.record()
        target = self.out/"arm-7.json"
        original = target.read_bytes()
        target.chmod(0o600)
        # Arms 2 and 7 legitimately have the same mode and grade order.
        record = json.loads(original)
        record["runs"] = json.loads((self.out/"arm-2.json").read_bytes())["runs"]
        target.write_bytes(lab.archive.canonical(record))
        with self.assertRaisesRegex(RuntimeError, "repeated candidate journal"):
            lab.replay(self.out, balanced=True)
        record = json.loads(original)
        meter = record["meter"]
        meter.update(ticks_per_second=self.hz*2, **lab.e1_meter._metrics(meter["samples"], self.hz*2))
        lab.e1_meter.validate(meter)
        target.write_bytes(lab.archive.canonical(record))
        with self.assertRaises(RuntimeError):
            lab.replay(self.out, balanced=True)


class AggregateArithmetic(unittest.TestCase):
    def test_summary_preserves_all_pairs_and_phase_totals(self):
        import e1_balanced_summary as summary
        data = json.loads((summary.ROOT/"summary.json").read_bytes())
        result = summary.summarize(data)
        self.assertEqual(result["elapsed_us"]["differences"], [17000705, 16635571, 14071324, 17188252])
        self.assertEqual(round(result["elapsed_us"]["combined_pct"], 1), 30.8)
        self.assertEqual(round(result["cpu_us"]["combined_pct"], 1), 33.4)
        for key, phases in result["phases_us"].items():
            self.assertEqual(sum(phases.values()), sum(data[key]["elapsed_us"]))
        data["shared"]["grade_us"] = 10**9
        with self.assertRaisesRegex(RuntimeError, "phase"):
            summary.summarize(data)
        data["fresh"]["elapsed_us"].pop()
        with self.assertRaisesRegex(RuntimeError, "four-block"):
            summary.summarize(data)
