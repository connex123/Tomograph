"""Synthetic guest batches over the recorded wake lifecycle. No live guest calls."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import work_review


def fixture():
    path = Path(__file__).resolve().parents[1]/"docs/runs/siblings/identity/wake.json"
    identity = json.loads(path.read_bytes())
    batches = []
    previous = identity["steps"]["cold"]
    # Fixed cumulative vectors, including a zero to distinguish False from 0.
    for stage, nonce, totals in (
        ("before", "0"*29 + "bfa", [2886, -7603, 1819, 0]),
        ("paused", "af"*16, [4860, -5824, 3604, -1948]),
        ("resumed", "bc"*16, [4523, -1255, -970, -3569]),
    ):
        current = identity["steps"][stage]["host"]
        batches.append(dict(stage=stage, nonce=nonce, totals=totals,
                            start_ns=previous["end_ns"] + 1, end_ns=current["start_ns"] - 1))
        previous = current
    return dict(schema="tomo.work.v1", identity=identity, batches=batches)


class WorkReview(unittest.TestCase):
    def setUp(self):
        self.report = fixture()

    def test_signed_cumulative_vectors(self):
        self.assertEqual(work_review.analyze(self.report),
                         dict(batches=3, events=384, totals=[4523, -1255, -970, -3569], enforcement=False))

    def test_duplicate_nested_key(self):
        raw = json.dumps(self.report).replace('"stage": "paused"', '"stage": "before", "stage": "paused"')
        with TemporaryDirectory() as tmp:
            path = Path(tmp)/"work.json"
            path.write_text(raw)
            with self.assertRaises(ValueError):
                work_review.load(path)

    def test_malformed_identity(self):
        for identity in (None, {}, {"schema": "tomo.identity.v2", "steps": []}):
            with self.subTest(identity=identity), self.assertRaises(ValueError):
                work_review.analyze(self.report | dict(identity=identity))
        self.report["identity"]["steps"]["empty"]["holders"] = {}
        with self.assertRaises(ValueError):
            work_review.analyze(self.report)

    def test_nonce_rules_even_with_correct_results(self):
        for nonce in ("AF"*16, "f"*31, "f"*33, "g"*32, "0"*29 + "bfa"):
            report = deepcopy(self.report)
            report["batches"][1]["nonce"] = nonce
            totals = [0]*4
            for batch in report["batches"]:
                for i in range(128):
                    digest = sha256(f"{batch['nonce']}:{i}".encode()).hexdigest()
                    totals[int(digest[:2], 16) % 4] += int(digest[2:6], 16) % 2001 - 1000
                batch["totals"] = totals.copy()
            with self.subTest(nonce=nonce), self.assertRaises(ValueError):
                work_review.analyze(report)

    def test_wrong_work_or_reset(self):
        for totals in ([1974, 1779, 1785, -1948], [4860, -5824, 3604, -1947],
                       self.report["batches"][0]["totals"], [4860, -5824, 3604],
                       [4860, -5824, 3604, -1948, 0], [4860.0, -5824, 3604, -1948], None):
            report = deepcopy(self.report)
            report["batches"][1]["totals"] = totals
            with self.subTest(totals=totals), self.assertRaises(ValueError):
                work_review.analyze(report)
        self.report["batches"][0]["totals"][3] = False
        with self.assertRaises(ValueError):
            work_review.analyze(self.report)

    def test_open_windows_at_every_stage(self):
        for index, batch in enumerate(self.report["batches"]):
            start, end = batch["start_ns"], batch["end_ns"]
            for begin, finish in ((start-1, end), (start, end+1), (start, start),
                                  (end, start), (float(start), end), (start, float(end))):
                report = deepcopy(self.report)
                report["batches"][index].update(start_ns=begin, end_ns=finish)
                with self.subTest(stage=batch["stage"], interval=(begin, finish)), self.assertRaises(ValueError):
                    work_review.analyze(report)

    def test_exact_schema_and_sequence(self):
        batches = self.report["batches"]
        for change in (dict(schema="tomo.work.v2"), dict(extra=True), dict(batches=None),
                       dict(batches=batches[:2]), dict(batches=batches + batches[:1]),
                       dict(batches=batches[::-1])):
            with self.subTest(fields=list(change)), self.assertRaises(ValueError):
                work_review.analyze(self.report | change)
        for change in (dict(stage="before"), dict(extra=True), dict(nonce=123)):
            report = deepcopy(self.report)
            report["batches"][1].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                work_review.analyze(report)
        del self.report["batches"][1]["totals"]
        with self.assertRaises(ValueError):
            work_review.analyze(self.report)

    def test_require_full_identity_and_cleanup(self):
        for stage, role, change in (("paused", "b", dict(phase="running")),
                                    ("paused", "a", dict(progress=1)),
                                    ("resumed", "b", dict(worker=1)),
                                    ("awake", "b", dict(memory=2))):
            report = deepcopy(self.report)
            report["identity"]["steps"][stage][role].update(change)
            with self.subTest(stage=stage, role=role), self.assertRaises(ValueError):
                work_review.analyze(report)
        del self.report["identity"]["steps"]["final"]
        with self.assertRaises(ValueError):
            work_review.analyze(self.report)
