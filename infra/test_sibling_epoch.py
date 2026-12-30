"""Run the real epoch controller against a local CLI fixture without a cloud."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BINARY = ROOT/"target/debug/examples/epoch_worker"
FAKE = """
import json,sys
from pathlib import Path
_, machine, action, mid, *args = sys.argv
assert machine == "machine" and mid == "mch_b"
state = Path("phase").read_text()
with open("calls","a") as f:
    print(action, file=f)
if action == "get":
    data = dict(id=mid,name="tomo-fixture-B",phase=state,wanted=state)
    if state == "running":
        data["on"] = "lab"
    if Path("migration").exists():
        data["moving"] = "other"
    print(json.dumps(data))
elif action == "wait":
    assert args == [state]
else:
    valid = {"hibernate": ("running","hibernated"), "wake": ("hibernated","running")}
    before, after = valid[action]
    assert state == before
    Path("phase").write_text(after)
"""
PROBE = """
import json,sys
from pathlib import Path
stage,a,b = sys.argv[1:]
assert (a,b) == ("mch_a","mch_b")
assert Path("phase").read_text() == {"hibernated":"hibernated","awake":"running"}[stage]
source = json.loads(Path("fixture").read_text())["steps"][stage]
samples = json.loads(Path("samples.json").read_text())
samples["steps"][stage] = source
Path("samples.json").write_text(json.dumps(samples))
"""


class Controller(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        lab = Path(tmp.name)
        self.work = work = lab/"tomo-fixture"
        work.mkdir(mode=0o700)
        (work/"vx").write_text(f"#!{sys.executable}\n"+FAKE)
        (work/"vx").chmod(0o700)
        (work/"probe.py").write_text(PROBE)
        (work/"phase").write_text("running")
        for name in "AB":
            (work/f"{name}.json").write_text(json.dumps(dict(id=f"mch_{name.lower()}")))
        (work/"bindings.json").write_text(json.dumps(dict(
            holders={"100/12":2,"110/35":4}, groups={"23":0}, workers={"lab":0},
            machines={"mch_a":0,"mch_b":1}, boot="0123456789abcdef0123456789abcdef")))
        source = (ROOT/"docs/runs/siblings/identity/wake.json").read_bytes()
        (work/"fixture").write_bytes(source)
        (work/"samples.json").write_text(json.dumps(dict(steps=dict(resumed=json.loads(source)["steps"]["resumed"]))))
        self.env = dict(PATH=f"{work}:/usr/bin:/bin", LAB_ROOT=str(lab), TOMO_IDENTITY_PROBE=str(work/"probe.py"))

    def launch(self):
        cmd = 'umask 077; exec 9>>../native.lock; flock -n 9 || exit 2; exec "$@"'
        return subprocess.run(["bash","-c",cmd,"test",sys.executable,
                               str(ROOT/"infra/epoch_supervisor.py"), str(BINARY)], env=self.env,
                              cwd=self.work, capture_output=True, timeout=15).returncode

    def test_real_guard_and_one_shot_dispatch(self):
        self.assertEqual(self.launch(),0)
        self.assertNotEqual(self.launch(),0)
        calls = (self.work/"calls").read_text().splitlines()
        self.assertEqual([x for x in calls if x != "get"], ["hibernate","wait","wake","wait"])
        self.assertEqual(json.loads((self.work/"verdict.json").read_bytes()),
                         dict(old="stale", duplicate="conflict", fresh="unattributed", advice=False))

    def test_placement_change_blocks_dispatch(self):
        (self.work/"migration").touch()
        self.assertNotEqual(self.launch(),0)
        self.assertEqual((self.work/"calls").read_text().splitlines(),["get"])
        self.assertFalse((self.work/"hibernate.intent").exists())

    def test_export_checks_private_digests_and_slot(self):
        # Reuse a historical lifecycle with synthetic marker times. Only
        # these two observations are submitted to the actual Rust journal.
        self.assertEqual(self.launch(), 0)
        work = self.work
        samples = json.loads((work/"fixture").read_bytes())
        steps = samples["steps"]
        timing = json.loads((work/"supervisor.json").read_bytes())
        start = steps["resumed"]["host"]["end_ns"]
        for writer, stage in zip(timing["writers"], (None, "hibernated", "awake"), strict=True):
            marker = steps[stage]["host"]["end_ns"]+1 if stage else start+2
            writer.update(launch_ns=start+1, marker_ns=marker, exit_ns=marker+1)
            start = marker+1
        (work/"supervisor.json").rename(work/"local-supervisor.json")
        (work/"supervisor.json").write_text(json.dumps(timing))
        (work/"journal").write_text("complete\n")

        def export():
            return subprocess.run([sys.executable, str(ROOT/"infra/epoch_export.py")], cwd=work,
                                  capture_output=True, timeout=5)

        steps["awake"]["host"]["end_ns"] -= 1
        (work/"samples.json").write_text(json.dumps(samples))
        self.assertIn(b"wrong observation digest", export().stderr)
        self.assertFalse((work/"epoch.json").exists())
        (work/"samples.json").write_bytes((work/"fixture").read_bytes())
        original = (work/"B.json").read_bytes()
        (work/"B.json").write_bytes(original+b" ")
        self.assertIn(b"wrong slot", export().stderr)
        (work/"B.json").write_bytes(original)
        self.assertEqual(export().returncode, 0)
        self.assertNotEqual(export().returncode, 0)
        public = (work/"epoch.json").read_bytes()
        self.assertNotIn(b"mch_b", public)
        self.assertEqual(json.loads(public)["journal"]["receipts"], [[1, 1, 1], [2, 3, 3]])
