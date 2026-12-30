"""Cross-check the standalone verifier against the full collector's replay."""
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import e1_candidates as collector
import independent_review
import test_e1_balanced_review as fixture


def recording_pin(directory):
    def digest(name):
        return sha256((directory/name).read_bytes()).hexdigest()
    return collector.digest(dict(plan=digest("plan.json"),
                                 arms=[digest(f"arm-{i}.json") for i in range(1, 5)]))


class IndependentReview(unittest.TestCase):
    def copy_matched(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        directory = Path(tmp.name)/"evidence"
        directory.mkdir()
        for name in ("plan.json", "arm-1.json", "arm-2.json", "arm-3.json", "arm-4.json"):
            shutil.copyfile(collector.MATCHED_ROOT/name, directory/name)
        self.assertEqual(recording_pin(directory), collector.MATCHED_PIN)
        return directory

    def check_parity(self, result, replay):
        self.assertEqual(result["recording_sha256"], replay["sha256"])
        for key in ("cpu_us", "elapsed_us"):
            self.assertAlmostEqual(result["combined_savings_pct"][key],
                                   replay["comparisons"][key]["combined_pct"])
        self.assertEqual(result["events"], sum(a["events"] for a in replay["arms"]))
        runs = [r for a in replay["arms"] for r in a["runs"]]
        jobs = sum(len(r["outcomes"]) for r in runs)
        self.assertEqual(result["journals"], len(runs)+jobs)
        self.assertEqual(result["clean_grades"], 2*jobs)
        for name in ("fresh", "shared"):
            arms = [a for a in replay["arms"] if a["workflow"] == name]
            totals = {k: sum(a[k] for a in arms) for k in
                      ("preparation_us", "fork_us", "grade_us", "events", "machines", "operations")}
            for k in ("elapsed_us", "cpu_us"):
                totals[k] = [a[k] for a in arms]
            self.assertEqual(result[name], totals)

    def test_isolated_matched_replay(self):
        directory = self.copy_matched()
        script = directory.parent/"standalone.py"
        shutil.copyfile(independent_review.__file__, script)
        code = """
import json, runpy, sys
from pathlib import Path
verify = runpy.run_path('standalone.py')['verify']
print(json.dumps(verify(Path('evidence'), sys.argv[1])))
"""
        proc = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", code, collector.MATCHED_PIN],
                              cwd=directory.parent, capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.check_parity(json.loads(proc.stdout), collector.published_matched())
        with self.assertRaises(ValueError):
            independent_review.verify(directory, "0"*64)

    def test_synthetic_balanced_replay_and_intent(self):
        pilot = fixture.Balanced()
        self.addCleanup(pilot.doCleanups)
        pilot.setUp()
        replay = pilot.record()
        self.check_parity(independent_review.verify(pilot.out, replay["sha256"]), replay)
        summary = pilot.root/"summary.json"
        script = Path(independent_review.__file__)
        cmd = [sys.executable, "-I", "-S", "-B", str(script), str(pilot.out),
               "--pin", replay["sha256"], "--summary", str(summary)]
        data = independent_review.verify(pilot.out, replay["sha256"])
        summary.write_text(json.dumps(data))
        subprocess.run(cmd, check=True, capture_output=True, timeout=10)
        data["fresh"]["cpu_us"][0] += 1
        summary.write_text(json.dumps(data))
        result = subprocess.run(cmd, capture_output=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"summary mismatch", result.stderr)
        # Intent files sit outside the recording digest and need their own checks.
        intent = pilot.out/"intent-8.json"
        intent.chmod(0o600)
        intent.write_bytes((pilot.out/"intent-1.json").read_bytes())
        with self.assertRaises(ValueError):
            independent_review.verify(pilot.out, replay["sha256"])

    def test_inconsistent_evidence_even_when_outer_pin_is_recomputed(self):
        directory = self.copy_matched()
        path = directory/"arm-2.json"
        original = path.read_bytes()
        for case in ("meter", "wrong disk", "wrong failure", "wrong handoff", "reused journal"):
            with self.subTest(case=case):
                arm = json.loads(original)
                journal = arm["runs"][0]["grades"][0]
                grade = next(row["details"] for row in journal if row["action"] == "repo_grade"
                             and row["details"]["role"] == "reporight")
                if case == "meter":
                    arm["meter"]["elapsed_us"] += 1
                elif case == "wrong disk":
                    # A grade journal has no fork handoff over its own machine lifecycle.
                    boot = next(r for r in journal if r["action"] == "boot" and r["stage"] == "intent")
                    boot["details"]["disk"] = "r99"
                elif case == "wrong failure":
                    # Keep the 7/8 score and the failure count unchanged.
                    grade["failed"] = {"orphan_index": "accepted"}
                elif case == "wrong handoff":
                    grade["handoff_sha256"] = "f"*64
                else:
                    # Preserve every grade and both endpoints, but reuse a prior identity.
                    earlier = json.loads((directory/"arm-1.json").read_bytes())
                    token = earlier["runs"][0]["grades"][0][0]["details"]["run_token"]
                    for row in (journal[0], journal[-1]):
                        row["details"]["run_token"] = token
                path.write_bytes(collector.archive.canonical(arm))
                pin = recording_pin(directory)
                self.assertNotEqual(pin, collector.MATCHED_PIN)
                with self.assertRaises(ValueError):
                    independent_review.verify(directory, pin)
