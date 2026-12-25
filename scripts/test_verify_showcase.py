"""Exercise semantic checks independently of the release pins, then test the file gate."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

if __package__:
    from .verify_showcase import FILES, load_verified, validate
else:
    from verify_showcase import FILES, load_verified, validate


ROOT = Path(__file__).resolve().parents[1]


class ShowcaseGate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = {k: json.loads((ROOT / f"docs/runs/{stem}.json").read_text())
                    for k, (stem, _) in FILES.items()}

    def test_admission_and_walkthrough(self):
        self.reject({
            ("schedule", 0, "execution_mode"): "parallel",
            ("schedule", 1, "overlap_us"): 0,
            ("schedule", 2, "admission", "admitted_children"): 2,
            ("schedule", 2, "reward"): 0,
        })
        if __package__:
            from .showcase import build
        else:
            from showcase import build
        self.assertEqual(build(ROOT), (ROOT / "docs/demo/index.html").read_text())

    def test_release_passes_without_rewriting(self):
        self.assertEqual(set(self.docs), {"schedule", "native", "samples", "drills", "forks", "submissions"})
        self.assertEqual(load_verified(ROOT), self.docs)

    def reject(self, updates):
        for path, value in updates.items():
            with self.subTest(path=path):
                data = deepcopy(self.docs)
                node = data
                for key in path[:-1]:
                    node = node[key]
                node[path[-1]] = value
                with self.assertRaises(ValueError):
                    validate(data)

    def test_witness_and_host_sample_mutations(self):
        self.reject({
            ("native", 0, "verified"): 1,
            ("native", 0, "witness", "grades", "A", "reward"): False,
            ("native", 0, "witness", "grades", "B", "observed"): 154,
            ("native", 0, "witness", "late_restore"): False,
            ("native", 0, "witness", "expected_sum"): 155,
            ("native", 0, "timings_ms", "total"): 4,
            ("native", 4): self.docs["native"][0],
            ("samples", 0, "report"): self.docs["native"][0],
            ("samples", 2, "report", "inventory_empty"): False,
            ("samples", 3, "host_busy_pct"): float("nan"),
            ("samples", 4, "available_drop_kib"): True,
            ("samples", 5, "api_key"): "simulated-private-field",
        })

    def test_distinct_drills_and_exact_trace(self):
        events = self.docs["forks"]["events"]
        self.reject({
            ("drills", 1, "sentinel_checked"): False,
            ("drills", 0, "launch_dispatches"): 2,
            ("forks", "drills", 1, "cut"): "copy",
            ("forks", "drills", 0, "altered_log_refused"): False,
            ("forks", "events"): events[:-1],
            ("forks", "events", 2, 0): 0,
            ("forks", "events", 13, 3): "receipt",
            ("forks", "events", 20, 1): "Fork A",
            ("forks", "events", 25, 2): "Restore",
            ("forks", "viewer", "pending"): 1,
            ("forks", "viewer", "records"): 66,
            ("forks", "candidates", 0, "cases_sha256"): "0" * 64,
            ("forks", "candidates", 1, "grades", "A", "observed", 2): 14,
            ("submissions", "recovery"): self.docs["drills"][1],
        })

    def test_scores_sources_overlap_and_telemetry(self):
        trials = self.docs["submissions"]["trials"]
        path = ("submissions", "trials")
        counter = (*path, "value", "guest_counters", "submission")
        self.reject({
            (*path, "correct", "source_sha256"): trials["buggy"]["source_sha256"],
            (*path, "correct", "trial_windows_us"): trials["buggy"]["trial_windows_us"],
            (*path, "buggy", "passed"): 4,
            (*path, "correct", "reward"): True,
            (*path, "value", "observed", 2): 14,
            (*path, "value", "overlap_us"): 0,
            (*path, "buggy", "trial_windows_us", "baseline"): [1, 2],
            (*path, "correct", "expected"): [1, 1, 14, 0],
            (*counter, "scope"): "host",
            (*counter, "cpu_busy_ticks"): 999,
            (*counter, "cpu_ticks_by_mode", "idle"): -1,
            (*counter, "mem_available_after_bytes"): 512 * 1024**2 + 1,
            (*counter, "secret"): "simulated-private-field",
        })

    def test_file_gate_rejects_missing_duplicate_unreviewed_and_private_input(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            for name, (stem, _) in FILES.items():
                path = root / f"docs/runs/{stem}.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(self.docs[name]))
            self.assertEqual(load_verified(root), self.docs)
            path = root / "docs/runs/native/reports.json"
            original = path.read_text()
            path.unlink()
            with self.assertRaises(ValueError):
                load_verified(root)
            for change in [
                original.replace('"verified":', '"verified":true,"verified":', 1),
                original.replace("7700", "7701", 1),  # plausible but unreviewed
                original.replace("d9ad17fef3331ffd", "simulated-private-field"),
                " " * 65537, "[]", "{", "[NaN]",
            ]:
                path.write_text(change)
                with self.assertRaises(ValueError) as error:
                    load_verified(root)
                self.assertNotIn("simulated-private-field", str(error.exception))


if __name__ == "__main__":
    unittest.main()
