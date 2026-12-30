"""Real subprocess markers, crashes, exclusive lab lock and one-shot publication."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
WORKER = r"""
import os, sys, time
mode = sys.argv[1]
os.fstat(9)
assert os.path.exists("supervisor.intent")
with open("starts", "a") as f:
    print(mode, file=f)
fault = os.environ["FAULT"]
print("PRIVATE_DIAGNOSTICS", file=sys.stderr)
if fault == "wrong":
    print("PRIVATE_MARKER", flush=True)
elif fault == "partial":
    print("DISPATCHED", end="", flush=True)
elif fault == "extra":
    print("DISPATCHED hibernate\nPRIVATE_MARKER", flush=True)
elif mode == "recover":
    print("RECOVERED", flush=True)
    sys.exit(1 if fault == "exit" else 0)
else:
    print("DISPATCHED", mode, flush=True)
time.sleep(15)
"""


class Supervisor(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.binary = self.work/"writer"
        self.binary.write_text(f"#!{sys.executable}\n" + WORKER)
        self.binary.chmod(0o700)

    def launch(self, fault="", lock=True):
        cmd = 'umask 077; exec 9>>native.lock; '
        if lock:
            cmd += 'flock -n 9 || exit 2; '
        cmd += 'exec "$@"'
        env = dict(os.environ, LAB_ROOT=str(self.work), FAULT=fault)
        args = [sys.executable, str(HERE/"epoch_supervisor.py"), str(self.binary)]
        if fault == "partial":
            env["PYTHONPATH"] = str(HERE)
            args = [sys.executable, "-c", "from epoch_supervisor import *; supervise(Path.cwd()/'writer', 1)"]
        run = subprocess.run(["bash", "-c", cmd, "test", *args], cwd=self.work,
                             env=env, capture_output=True, timeout=6)
        self.assertNotIn(b"PRIVATE_", run.stdout + run.stderr)
        return run.returncode

    def test_kills_then_recovery_once(self):
        self.assertEqual(self.launch(), 0)
        report = json.loads((self.work/"supervisor.json").read_bytes())
        self.assertEqual(report["schema"], "tomo.supervisor.v1")
        self.assertEqual([r["status"] for r in report["writers"]], [-9, -9, 0])
        self.assertEqual([r["mode"] for r in report["writers"]], ["hibernate", "wake", "recover"])
        times = [r[k] for r in report["writers"] for k in ("launch_ns", "marker_ns", "exit_ns")]
        self.assertEqual(sorted(set(times)), times)
        self.assertNotEqual(self.launch(), 0)
        self.assertEqual((self.work/"starts").read_text().splitlines(), ["hibernate", "wake", "recover"])

    def test_unlocked_descriptor_refused(self):
        self.assertNotEqual(self.launch(lock=False), 0)
        self.assertFalse((self.work/"supervisor.intent").exists())

    def failure(self, fault, expected):
        self.assertNotEqual(self.launch(fault), 0)
        self.assertFalse((self.work/"supervisor.json").exists())
        self.assertNotEqual(self.launch(), 0)
        self.assertEqual((self.work/"starts").read_text().splitlines(), expected)

    def test_wrong_marker(self):
        self.failure("wrong", ["hibernate"])

    def test_extra_marker(self):
        self.failure("extra", ["hibernate"])

    def test_partial_marker_times_out(self):
        self.failure("partial", ["hibernate"])

    def test_bad_recovery_exit(self):
        self.failure("exit", ["hibernate", "wake", "recover"])


if __name__ == "__main__":
    unittest.main()
