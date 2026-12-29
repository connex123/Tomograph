"""Boundary tests with simulated Virtax events and real private SQLite journals."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import e1_compare as operator
import test_check_native_ledger as fixtures


def stage(work, strategy, rows):
    events = fixtures.prefix(strategy, rows)
    fixtures.write_fixture(work, events)
    report = dict(schema="tomo.prefix.v1", strategy=strategy, rows=rows, inventory_empty=True,
                  trials=[{k: v for k, v in e["details"].items() if k != "machine"}
                          for e in events if e["action"] == "prefix_trial"])
    path = work/"report.json"
    path.touch(mode=0o600)
    path.write_bytes(operator.compact(report))
    return report


class PrefixComparison(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.recording = self.root/"trial.json"

    def test_capture_and_replay_all_six_dispatches(self):
        binary = Path(sys.executable).resolve()
        env = dict(VIRTAX_API="mock", VIRTAX_API_KEY="unused")
        for size in operator.SIZES:
            expected = operator.ledger.PREFIX_DIGESTS[size]
            for strategy in ("cold-replay", "disk-copy", "paired-restore"):
                def execute(root, lock, env, cmd, *, work):
                    self.assertEqual(cmd, [binary, "--prefix-reuse", strategy, str(size)])
                    stage(work, strategy, size)
                    self.recording = work/"bundle.json"

                with self.subTest(size=size, strategy=strategy), \
                        patch.object(operator.live, "cli_env", return_value=env), \
                        patch.object(operator.live, "execute", side_effect=execute) as driver:
                    bundle = operator.capture(self.root, binary, strategy, size)
                    driver.assert_called_once()
                    raw = self.recording.read_bytes()
                    self.assertEqual(raw, operator.compact(bundle)+b"\n")
                    for private in (b"vm-repo", b"disk-repo", b'"frozen"', fixtures.TOKEN.encode()):
                        self.assertNotIn(private, raw)
                    result = operator.compare(self.recording, digest=hashlib.sha256(raw).hexdigest())
                    self.assertEqual(result["prefix_sha256"], expected["prepare"])
                    self.assertEqual(result["branches_sha256"], {k: expected[k] for k in ("A", "B")})
                    n, operations = (31, 10) if strategy == "cold-replay" else (48, 17)
                    self.assertEqual((result["events"], result["operations"]), (n, operations))
                    self.assertEqual((result["elapsed_us"], result["setup_us"]), (n, 8))
                    self.assertEqual(result["cleanup_us"], 13 if strategy == "cold-replay" else 21)
                    self.assertNotIn("pair_ready_us", result)
                    self.assertNotIn("parent_checks_us", result)
        summary = subprocess.check_output([sys.executable, operator.__file__, "--replay", self.recording],
                                          cwd=self.root, timeout=15)
        self.assertEqual(json.loads(summary), result)

    def test_repeat_only_accepts_large_workload_before_dispatch(self):
        with patch.object(operator.live, "cli_env") as cli:
            for strategy in ("repeat-restore", "repeat-six"):
                with self.assertRaisesRegex(RuntimeError, "100000"):
                    operator.capture(self.root, Path(sys.executable), strategy, 1000)
            cli.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))

    def test_repeat_summary_requires_every_ready_pair_and_parent_check(self):
        binary = Path(sys.executable).resolve()
        env = dict(VIRTAX_API="mock", VIRTAX_API_KEY="unused")

        def execute(root, lock, env, cmd, *, work):
            self.assertEqual(cmd, [binary, "--prefix-reuse", "repeat-restore", "100000"])
            stage(work, "repeat-restore", 100000)
            self.recording = work/"bundle.json"

        with patch.object(operator.live, "cli_env", return_value=env), \
                patch.object(operator.live, "execute", side_effect=execute) as driver:
            bundle = operator.capture(self.root, binary, "repeat-restore", 100000)
            driver.assert_called_once()
        summary = operator.compare(self.recording)
        self.assertEqual(summary["pair_ready_us"], [24, 51, 78])
        self.assertEqual(summary["parent_checks_us"], [27, 54, 81])
        self.assertEqual((summary["elapsed_us"], summary["setup_us"], summary["cleanup_us"]), (102, 8, 21))
        self.assertEqual(summary["operations"], 37)
        pins = operator.ledger.PREFIX_DIGESTS[100000]
        self.assertEqual(summary["branches_sha256"], {k: pins[k] for k in ("A", "B")})
        altered = self.root/"altered.json"
        for key in ("pair_ready_us", "parent_checks_us"):
            changed = deepcopy(bundle)
            changed["summary"][key][1] += 1
            altered.write_bytes(operator.compact(changed))
            with self.assertRaisesRegex(RuntimeError, "incorrect prefix summary"):
                operator.compare(altered)
        changed = deepcopy(bundle)
        changed["rows"][53]["details"]["sha256"] = pins["A"]
        altered.write_bytes(operator.compact(changed))
        with self.assertRaises((ValueError, RuntimeError)):
            operator.compare(altered)

    def test_six_pair_replay_checks_last_round(self):
        stage(self.root, "repeat-six", 100000)
        bundle = operator.collect(self.root, "repeat-six", 100000)
        self.recording.write_bytes(operator.compact(bundle))
        summary = operator.compare(self.recording)
        self.assertEqual(summary["pair_ready_us"], [24, 51, 78, 105, 132, 159])
        self.assertEqual(summary["parent_checks_us"], [27, 54, 81, 108, 135, 162])
        self.assertEqual(summary["operations"], 67)
        bundle["rows"][161]["details"]["sha256"] = summary["branches_sha256"]["B"]
        self.recording.write_bytes(operator.compact(bundle))
        with self.assertRaises((ValueError, RuntimeError)):
            operator.compare(self.recording)

    def test_mixed_arms_and_mismatched_driver_evidence(self):
        report = stage(self.root, "disk-copy", 1000)
        for strategy, rows in (("paired-restore", 1000), ("disk-copy", 100000)):
            with self.assertRaises(RuntimeError):
                operator.collect(self.root, strategy, rows)
        for change in (dict(inventory_empty=1), dict(extra=True), dict(trials=report["trials"][::-1])):
            (self.root/"report.json").write_bytes(operator.compact(dict(report, **change)))
            with self.assertRaises(RuntimeError):
                operator.collect(self.root, "disk-copy", 1000)

    def test_changed_public_trace_or_timings(self):
        stage(self.root, "paired-restore", 100000)
        bundle = operator.collect(self.root, "paired-restore", 100000)
        for label in ("strategy", "elapsed_us", "sha256", "schema", "alias"):
            altered = deepcopy(bundle)
            if label == "strategy":
                altered["rows"][1]["details"]["strategy"] = altered["summary"]["strategy"] = "disk-copy"
            elif label == "elapsed_us":
                altered["summary"]["elapsed_us"] += 1
            elif label == "sha256":
                trial = next(t for t in altered["rows"] if t["action"] == "prefix_trial")
                trial["details"]["sha256"] = altered["summary"]["prefix_sha256"] = "a"*64
            elif label == "schema":
                altered["schema"] = "tomo.prefix.v1"
            else:
                altered["rows"][3]["details"]["disk"] = "private"
            self.recording.write_bytes(operator.compact(altered))
            with self.subTest(label=label), self.assertRaises((RuntimeError, ValueError, KeyError)):
                operator.compare(self.recording)
        with self.assertRaisesRegex(RuntimeError, "digest mismatch"):
            operator.compare(self.recording, digest="0"*64)

    def test_reject_mixed_modes_and_missing_live_fields(self):
        for args in (["--replay", "trial.json", "--rows", "1000"],
                     ["--live-disposable", "driver", "--root", "lab", "--rows", "100000"]):
            result = subprocess.run([sys.executable, operator.__file__, *args], capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 2)
            self.assertFalse(result.stdout)
