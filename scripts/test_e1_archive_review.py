"""Offline E1 archive checks on generated records only."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import branch_comparison as e1
import e1_archive as archive


class Archive(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.trials = self.root/"trials"
        self.trials.mkdir()
        self.first = self.trials/"0001.json"
        profile = dict(cpu=1, timeout_seconds=60)
        expected = dict(ordered=[dict(score=6), dict(score=8)])
        (self.root/"profile.json").write_bytes(archive.canonical(profile))
        (self.root/"expected.json").write_bytes(archive.canonical(expected))
        self.plan = e1.plan(seed=42, branches=2, prefix_steps=1, start="warm",
                            profile_sha256=e1.digest(profile), expected_sha256=e1.digest(expected))
        self.rows = []
        for i, schedule in enumerate(self.plan["trials"], 1):
            result = dict(status="ok", completed=2, clean=True, outcome_sha256=e1.digest(expected),
                          metrics=dict.fromkeys(e1.METRICS, 10))
            result["metrics"]["elapsed_us"] = 100
            raw = archive.canonical(dict(scheduled=schedule, result=result, outcome=expected,
                                         observations=dict(sequence=i)))
            (self.trials/f"{i:04}.json").write_bytes(raw)
            self.rows.append(dict(schedule, **result, evidence_sha256=hashlib.sha256(raw).hexdigest()))
        self.results = dict(plan_sha256=self.plan["plan_sha256"], trials=self.rows)

    def verify(self, **options):
        return archive.verify(self.plan, self.results, self.root, **options)

    def replace(self, raw):
        self.first.write_bytes(raw)
        self.rows[0]["evidence_sha256"] = hashlib.sha256(raw).hexdigest()

    def test_cli_checks_inputs_and_emits_only_after_success(self):
        (self.root/"plan.json").write_text(json.dumps(self.plan))
        (self.root/"results.json").write_text(json.dumps(self.results))
        cmd = [sys.executable, archive.__file__, self.root]
        self.assertEqual(json.loads(subprocess.check_output(cmd)), e1.check(self.plan, self.results))
        (self.trials/"0018.json").write_bytes(self.first.read_bytes())
        result = subprocess.run(cmd, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(result.stdout)
        self.assertIn(b"trial 18", result.stderr)

    def test_inputs_bound_as_bytes(self):
        for name in ("profile.json", "expected.json"):
            path = self.root/name
            raw = path.read_bytes()
            path.write_bytes(raw + b"\n")
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "digest mismatch"):
                self.verify()
            path.write_bytes(raw)

    def test_rehashing_substituted_evidence_is_insufficient(self):
        raw = self.first.read_bytes()
        for field, change in (("scheduled", {"block": True}), ("result", {"clean": 1}),
                              ("outcome", {"ordered": [{"score": 8}, {"score": 6}]})):
            data = json.loads(raw)
            data[field].update(change)
            self.replace(archive.canonical(data))
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.verify()
        for change in (dict(observations=None), dict(notes={}), dict(outcome=[]), dict(outcome=None)):
            self.replace(archive.canonical(dict(json.loads(raw), **change)))
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.verify()

    def test_failures_need_evidence_too(self):
        trial = json.loads(self.first.read_bytes())
        trial["outcome"] = None
        trial["result"].update(status="timeout", completed=0, clean=False, outcome_sha256=None,
                               metrics=dict.fromkeys(e1.METRICS))
        self.rows[0].update(trial["result"])
        self.replace(archive.canonical(trial))
        self.assertEqual(self.verify()["incomplete_blocks"], [1])
        trial["outcome"] = {}
        self.replace(archive.canonical(trial))
        with self.assertRaisesRegex(ValueError, "outcome digest"):
            self.verify()
        self.first.unlink()
        with self.assertRaisesRegex(ValueError, "missing trial"):
            self.verify()

    def test_refuse_invalid_even_if_hash_matches(self):
        raw = self.first.read_bytes()
        for bad in (b"\xff", b"[]", raw.replace(b'"sequence":1', b'"sequence":1,"sequence":2'),
                    raw.replace(b'"sequence":1', b'"sequence":1e999'),
                    raw.replace(b'"sequence":1', b'"sequence":NaN')):
            self.replace(bad)
            with self.assertRaises(ValueError):
                self.verify()
        self.replace(raw)
        (self.trials/"0019.json").write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "extra trial"):
            self.verify()

    def test_reject_links_and_special_files(self):
        saved = self.first.rename(self.root/"saved")
        for create in (lambda: self.first.symlink_to(saved), lambda: self.first.hardlink_to(saved),
                       lambda: os.mkfifo(self.first)):
            create()
            with self.assertRaises(ValueError):
                self.verify()
            self.first.unlink()
        saved.rename(self.first)
        real = self.trials.rename(self.root/"data")
        self.trials.symlink_to(real)
        with self.assertRaises(OSError):
            self.verify()
        self.trials.unlink()
        real.rename(self.trials)
        alias = self.root/"alias"
        alias.symlink_to(self.root)
        with self.assertRaises(OSError):
            archive.verify(self.plan, self.results, alias)

    def test_optional_observation_checks_are_enforced(self):
        def reject(scheduled, result, outcome, observations):
            if observations["sequence"] == 9:
                raise ValueError("bad sample")
        with self.assertRaisesRegex(ValueError, "trial 9.*bad sample"):
            self.verify(validate_observations=reject)

    def test_coverage_rules_still_apply(self):
        self.rows.reverse()
        with self.assertRaisesRegex(ValueError, "execution order"):
            self.verify()
