"""Run the real epoch controller against a local CLI fixture without a cloud."""
import fcntl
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
    if state == "hibernated" and Path("pending-fault").exists():
        # The first read is the witness, then two injected outages, then recovery.
        read = Path("calls").read_text().splitlines().count("wait")
        fault = Path("pending-fault").read_text()
        if read == 2 and fault == "get-error":
            sys.exit(74)
        if read == 4 and fault == "migration":
            data["moving"] = "other"
    if state == "running":
        data["on"] = "lab"
    if Path("migration").exists() or (Path("drift").exists() and Path("hibernate.intent").exists()):
        data["moving"] = "other"
    if Path("different-worker").exists():
        data["on"] = "other"
    print(json.dumps(data))
    # The witness sees a settled machine. The next read sees migration.
    if state == "hibernated" and Path("drift-after-witness").exists():
        Path("migration").touch()
    if state == "running" and Path("wake.intent").exists() and Path("drift-after-wake").exists():
        Path("migration").touch()
elif action == "wait":
    print("Waiting for the machine to be "+state, file=sys.stderr)
    assert args == [state]
else:
    valid = {"hibernate": ("running","hibernated"), "wake": ("hibernated","running")}
    before, after = valid[action]
    assert state == before
    if Path("check-cli").exists():
        import fcntl, os, time
        # An independent open must conflict even inside the surviving CLI.
        lease = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            Path(action+".mutation").write_text(str(time.monotonic_ns()))
        else:
            sys.exit("unlocked dispatch")
        finally:
            os.close(lease)
    if action == "hibernate" and Path("no-effect").exists():
        sys.exit(0)
    Path("phase").write_text(after)
    if action == "hibernate" and Path("fault").exists():
        fault = Path("fault").read_text()
        if fault == "moving":
            Path("migration").touch()
        elif fault == "cli-error":
            sys.exit(42)
        elif fault == "worker":
            Path("different-worker").touch()
        elif fault == "alias":
            data = json.loads(Path("bindings.json").read_bytes())
            data["workers"] = {"other":0}
            Path("bindings.json").write_text(json.dumps(data))
        elif fault == "unexpected":
            Path("phase").write_text("running")
        elif fault == "receipt":
            Path("B.json").write_text('{"id":"mch_changed"}')
        elif fault == "intent":
            Path("hibernate.intent").write_text('{"machine":"mch_a","action":"hibernate"}')
        elif fault == "missing":
            Path("hibernate.intent").unlink()
        elif fault == "replace-lock":
            Path("../native.lock").rename("../old.lock")
            Path("../native.lock").touch(mode=0o600)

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

    def launch(self, script="epoch_supervisor.py"):
        cmd = 'umask 077; exec 9>>../native.lock; flock -n 9 || exit 2; exec "$@"'
        return subprocess.run(["bash","-c",cmd,"test",sys.executable,
                               str(ROOT/"infra"/script), str(BINARY)], env=self.env,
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
        (work/"lifetimes.json").write_text("[]")
        self.assertIn(b"wrong recovery profile", export().stderr)
        (work/"lifetimes.json").rename(work/"other-profile.json")
        original = (work/"B.json").read_bytes()
        (work/"B.json").write_bytes(original+b" ")
        self.assertIn(b"wrong slot", export().stderr)
        (work/"B.json").write_bytes(original)
        self.assertEqual(export().returncode, 0)
        self.assertNotEqual(export().returncode, 0)
        public = (work/"epoch.json").read_bytes()
        self.assertNotIn(b"mch_b", public)
        self.assertEqual(json.loads(public)["journal"]["receipts"], [[1, 1, 1], [2, 3, 3]])

    def test_new_supervisors_reconcile_without_repeating_dispatch(self):
        self.assertEqual(self.launch("supervisor_loss.py"), 0)
        self.assertNotEqual(self.launch("supervisor_loss.py"), 0)
        events = json.loads((self.work/"lifetimes.json").read_bytes())
        self.assertEqual([e["status"] for e in events], [-9, -9, 0])
        self.assertEqual([e["confirmed"]["phase"] for e in events[1:]], ["hibernated", "running"])
        calls = (self.work/"calls").read_text().splitlines()
        self.assertEqual([c for c in calls if c != "get"], ["hibernate","wait","wait","wake","wait","wait"])
        self.assertEqual(json.loads((self.work/"verdict.json").read_bytes())["old"], "stale")

    def refuse(self, fault):
        (self.work/"fault").write_text(fault)
        self.assertNotEqual(self.launch("supervisor_loss.py"), 0)
        self.assertNotEqual(self.launch("supervisor_loss.py"), 0)
        self.assertFalse((self.work/"lifetimes.json").exists())
        self.assertFalse((self.work/"wake.reserved").exists())
        calls = (self.work/"calls").read_text().splitlines()
        self.assertEqual([c for c in calls if c in ("hibernate", "wake")], ["hibernate"])

    def test_changed_target(self):
        self.refuse("receipt")

    def test_missing_intent(self):
        self.refuse("missing")

    def test_wrong_intent(self):
        self.refuse("intent")

    def test_transition_unknown(self):
        self.refuse("unexpected")

    def test_migration_before_recovery(self):
        self.refuse("moving")

    def test_placement_still_present_during_hibernation(self):
        self.refuse("worker")

    def test_worker_alias_replaced(self):
        self.refuse("alias")

    def test_orphan_keeps_lease_before_and_after_dispatch(self):
        self.assertEqual(self.launch("orphan_writer.py"), 0)
        self.assertNotEqual(self.launch("orphan_writer.py"), 0)
        parents = json.loads((self.work/"lifetimes.json").read_bytes())
        writers = json.loads((self.work/"supervisor.json").read_bytes())["writers"]
        for parent, writer in zip(parents[:2], writers[:2], strict=True):
            first, last = parent["blocked_ns"]
            times = [parent["ready_ns"], parent["exit_ns"], first, parent["release_ns"],
                     writer["marker_ns"], last, writer["exit_ns"]]
            self.assertEqual(times, sorted(set(times)))
        self.assertEqual([p["status"] for p in parents], [-9, -9, 0])
        self.assertEqual([w["status"] for w in writers], [-9, -9, 0])
        self.assertEqual((self.work/"calls").read_text().splitlines(),
                         ["get", "get", "hibernate", "wait", "get", "wait", "get", "get",
                          "get", "wake", "wait", "get", "wait", "get", "get"])

    def test_orphan_rechecks_placement_after_release(self):
        (self.work/"drift").touch()
        self.assertNotEqual(self.launch("orphan_writer.py"), 0)
        self.assertEqual((self.work/"calls").read_text().splitlines(), ["get", "get"])
        self.assertEqual((self.work/"phase").read_text(), "running")
        self.assertFalse((self.work/"lifetimes.json").exists())

    def test_cli_retains_lease_after_both_parents_die(self):
        (self.work/"check-cli").touch()
        self.assertEqual(self.launch("cli_loss.py"), 0)
        self.assertNotEqual(self.launch("cli_loss.py"), 0)
        parents = json.loads((self.work/"lifetimes.json").read_bytes())
        writers = json.loads((self.work/"supervisor.json").read_bytes())["writers"]
        self.assertEqual([p["status"] for p in parents], [-9, -9, 0])
        self.assertEqual([w["status"] for w in writers], [-9, -9, 0])
        self.assertIsNone(parents[-1]["cli"])
        for i, action in enumerate(("hibernate", "wake")):
            parent, writer, replacement = parents[i], writers[i], parents[i+1]
            cli = parent["cli"]
            self.assertEqual(cli["status"], 0)
            mutation = int((self.work/(action+".mutation")).read_text())
            times = [writer["marker_ns"], parent["exit_ns"], writer["exit_ns"],
                     cli["blocked_ns"], cli["resume_ns"], mutation, cli["exit_ns"],
                     replacement["launch_ns"], replacement["confirmed"]["start_ns"],
                     replacement["confirmed"]["end_ns"], writers[i+1]["launch_ns"]]
            self.assertEqual(times, sorted(set(times)))
        self.assertEqual((self.work/"calls").read_text().splitlines(),
                         ["get", "hibernate", "wait", "get", "wait", "get", "get",
                          "wake", "wait", "get", "wait", "get", "get"])

    def refuse_cli(self, fault, expected):
        (self.work/"fault").write_text(fault)
        self.assertNotEqual(self.launch("cli_loss.py"), 0)
        self.assertNotEqual(self.launch("cli_loss.py"), 0)
        self.assertEqual((self.work/"calls").read_text().splitlines(), expected)
        self.assertEqual((self.work/"phase").read_text(), "hibernated")
        self.assertTrue((self.work/"hibernate.intent").exists())
        for name in ("wake.reserved", "wake.intent", "lifetimes.json", "supervisor.json"):
            self.assertFalse((self.work/name).exists())

    def test_cli_error_after_mutation_does_not_retry(self):
        self.refuse_cli("cli-error", ["get", "hibernate"])

    def test_cli_success_with_migration_does_not_advance(self):
        self.refuse_cli("moving", ["get", "hibernate", "wait", "get"])

    def recover_reply(self, first_status, script="reply_loss.py"):
        self.assertEqual(self.launch(script), 0)
        self.assertNotEqual(self.launch(script), 0)
        parents = json.loads((self.work/"lifetimes.json").read_bytes())
        writers = json.loads((self.work/"supervisor.json").read_bytes())["writers"]
        self.assertEqual([p["status"] for p in parents], [-9, -9, 0])
        self.assertEqual([w["status"] for w in writers], [-9, -9, 0])
        self.assertIsNone(parents[-1]["cli"])
        for i, phase in enumerate(("hibernated", "running")):
            parent, writer, replacement = parents[i], writers[i], parents[i+1]
            cli = parent["cli"]
            self.assertEqual(cli["status"], first_status if i == 0 else 0)
            observed, confirmed = cli["observed"], replacement["confirmed"]
            self.assertEqual(observed["phase"], phase)
            self.assertEqual(confirmed["phase"], phase)
            times = [writer["marker_ns"], cli["done_ns"], observed["start_ns"], observed["end_ns"],
                     parent["exit_ns"], writer["exit_ns"], cli["reaped_ns"], replacement["launch_ns"],
                     confirmed["start_ns"], confirmed["end_ns"], writers[i+1]["launch_ns"]]
            self.assertEqual(times, sorted(set(times)))
        self.assertEqual((self.work/"calls").read_text().splitlines(),
                         ["get", "hibernate", "wait", "get", "wait", "get", "wait", "get", "get",
                          "wake", "wait", "get", "wait", "get", "wait", "get", "get"])
        return parents

    def test_reply_lost_after_success(self):
        self.recover_reply(0)

    def test_reply_lost_after_error_with_effect(self):
        (self.work/"fault").write_text("cli-error")
        self.recover_reply(42)

    def refuse_reply(self, fault, state, expected, script="reply_loss.py"):
        (self.work/fault).touch()
        self.assertNotEqual(self.launch(script), 0)
        self.assertNotEqual(self.launch(script), 0)
        self.assertEqual((self.work/"calls").read_text().splitlines(), expected)
        self.assertEqual((self.work/"phase").read_text(), state)
        self.assertTrue((self.work/"hibernate.intent").exists())
        for name in ("wake.reserved", "wake.intent", "lifetimes.json", "supervisor.json"):
            self.assertFalse((self.work/name).exists())

    def test_reply_success_without_effect_cannot_advance(self):
        self.refuse_reply("no-effect", "running", ["get", "hibernate", "wait"])

    def test_reply_replacement_cannot_reuse_witness_observation(self):
        self.refuse_reply("drift-after-witness", "hibernated",
                          ["get", "hibernate", "wait", "get", "wait", "get"])

    def pending_attempts(self):
        return [json.loads(line) for line in (self.work/"attempts.jsonl").read_text().splitlines()]

    def test_pending_reads_resume_without_repeating_mutations(self):
        self.assertEqual(self.launch("pending_loss.py"), 0)
        self.assertNotEqual(self.launch("pending_loss.py"), 0)
        # Compare the independent counter with the real arguments seen by the fake.
        checks = ["wait", "get"] * 5 + ["get"]
        self.assertEqual((self.work/"calls").read_text().splitlines(),
                         ["get", "hibernate"] + checks + ["wake"] + checks)
        attempts = self.pending_attempts()
        self.assertEqual([(a["action"], a["machine"]) for a in attempts],
                         [("hibernate", 1), ("wake", 1)])
        refusals = json.loads((self.work/"refusals.json").read_bytes())
        self.assertEqual(len(refusals), 4)
        parents = json.loads((self.work/"lifetimes.json").read_bytes())
        writers = json.loads((self.work/"supervisor.json").read_bytes())["writers"]
        for i, attempt in enumerate(attempts):
            cli = parents[i]["cli"]
            times = [writers[i]["launch_ns"], attempt["at_ns"], cli["done_ns"], cli["reaped_ns"]]
            for j, refusal in enumerate(refusals[2*i:2*i+2]):
                log = self.work / f"{attempt['action']}.{j}.stderr"
                self.assertIn("Waiting for the machine", log.read_text())
                self.assertEqual(refusal["pending"], attempt["action"])
                self.assertEqual(refusal["status"], 76)
                times.extend([refusal["start_ns"], refusal["drop_ns"], refusal["end_ns"]])
            times.extend([parents[i+1]["launch_ns"], parents[i+1]["confirmed"]["start_ns"]])
            self.assertEqual(times, sorted(set(times)))

    def refuse_pending(self, fault, reads):
        (self.work/"pending-fault").write_text(fault)
        self.assertNotEqual(self.launch("pending_loss.py"), 0)
        self.assertNotEqual(self.launch("pending_loss.py"), 0)
        self.assertEqual((self.work/"calls").read_text().splitlines(),
                         ["get", "hibernate"] + ["wait", "get"] * reads)
        self.assertEqual([a["action"] for a in self.pending_attempts()], ["hibernate"])
        self.assertEqual((self.work/"phase").read_text(), "hibernated")
        self.assertTrue((self.work/"hibernate.intent").exists())
        for name in ("wake.reserved", "wake.intent", "lifetimes.json", "supervisor.json", "refusals.json"):
            self.assertFalse((self.work/name).exists())

    def test_pending_real_get_error_is_not_an_injected_drop(self):
        self.refuse_pending("get-error", 2)

    def test_pending_recovery_rechecks_placement_after_two_drops(self):
        self.refuse_pending("migration", 4)

    def test_witness_reopens_lock_and_reconstructs_pending_action(self):
        parents = self.recover_reply(0, "witness_loss.py")
        owners = json.loads((self.work/"owners.json").read_bytes())
        self.assertEqual([o["mode"] for o in owners], ["hibernate", "wake", "recover"])
        self.assertEqual([o["source"] for o in owners], ["inherited", "reopened", "reopened"])
        self.assertEqual([o["status"] for o in owners], [-9, -9, 0])
        times = []
        for owner, parent in zip(owners, parents, strict=True):
            times.extend([owner["launch_ns"], owner["locked_ns"], parent["launch_ns"], parent["exit_ns"]])
            if parent["cli"] is not None:
                times.append(parent["cli"]["reaped_ns"])
            times.extend([owner["blocked_ns"], owner["exit_ns"]])
        self.assertEqual(times, sorted(set(times)))
        self.assertEqual([(a["action"], a["machine"]) for a in self.pending_attempts()],
                         [("hibernate", 1), ("wake", 1)])

    def test_witness_rejects_replacement_lock_inode(self):
        (self.work/"fault").write_text("replace-lock")
        self.assertNotEqual(self.launch("witness_loss.py"), 0)
        lab = self.work.parent
        self.assertFalse((lab/"native.lock").samefile(lab/"old.lock"))
        self.assertEqual((self.work/"phase").read_text(), "hibernated")
        self.assertEqual([a["action"] for a in self.pending_attempts()], ["hibernate"])
        self.assertNotIn("wake", (self.work/"calls").read_text().splitlines())
        self.assertFalse((self.work/"wake.reserved").exists())
        self.assertFalse((self.work/"owners.json").exists())

    def test_witness_busy_before_recovery_reads(self):
        with (self.work.parent/"native.lock").open("xb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = subprocess.run([sys.executable, str(ROOT/"infra/witness_loss.py"), str(BINARY), "--owner"],
                                    env=self.env, cwd=self.work, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 75)
        self.assertEqual(result.stdout, b"")
        self.assertFalse((self.work/"calls").exists())
        self.assertFalse((self.work/"supervisor.intent").exists())

    def test_witness_rejects_lock_replaced_between_owners(self):
        script = str(ROOT/"infra/witness_loss.py")
        start = 'umask 077; exec 9>>../native.lock; flock -n 9 || exit 2; exec "$@"'
        cmd = [sys.executable, script, str(BINARY)]
        result = subprocess.run(["bash", "-c", start, "test", *cmd, "--initial"],
                                env=self.env, cwd=self.work, capture_output=True, timeout=12)
        self.assertEqual(result.returncode, -9)
        calls = (self.work/"calls").read_bytes()
        lock = self.work.parent/"native.lock"
        lock.rename(lock.with_name("detached.lock"))
        lock.touch(mode=0o600)
        result = subprocess.run([*cmd, "--owner"], env=self.env, cwd=self.work,
                                capture_output=True, timeout=5)
        self.assertIn(b"changed lab identity", result.stderr)
        self.assertEqual((self.work/"calls").read_bytes(), calls)
        self.assertFalse((self.work/"wake.reserved").exists())

    def test_witness_shell_releases_and_reacquires(self):
        script = str(ROOT/"infra/witness_loss.py")
        cmd = ('set -eu; umask 077; exec 9>>../native.lock; flock -n 9; '
               'source "$1"; run_witness_drill "$2" "$3"')
        result = subprocess.run(["bash", "-c", cmd, "test", str(ROOT/"infra/witness-lock.sh"),
                                 script, str(BINARY)], env=self.env, cwd=self.work, capture_output=True, timeout=18)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_race_only_winner_calls_provider(self):
        parents = self.recover_reply(0, "race_loss.py")
        races = json.loads((self.work/"races.json").read_bytes())
        owners = json.loads((self.work/"owners.json").read_bytes())
        self.assertEqual(len(races), 2)
        self.assertEqual([a["action"] for a in self.pending_attempts()], ["hibernate", "wake"])
        reads = ["wait", "get", "wait", "get", "get"]
        for i, race in enumerate(races, 1):
            owner = owners[i]
            contenders = race["contenders"]
            self.assertCountEqual([c["status"] for c in contenders], [75, owner["status"]])
            for c in contenders:
                times = [owners[i-1]["exit_ns"], c["launch_ns"], c["ready_ns"],
                         race["release_ns"], c["try_ns"]]
                if c["status"] == 75:
                    self.assertEqual(c["calls"], [])
                    times.append(race["loser_exit_ns"])
                else:
                    self.assertEqual(c["launch_ns"], owner["launch_ns"])
                    times.append(owner["locked_ns"])
                    expected = reads + ["wake", "wait", "get"] if i == 1 else reads
                    self.assertEqual([call["action"] for call in c["calls"]], expected)
                times.extend([race["proceed_ns"], parents[i]["launch_ns"]])
                times.extend(call["at_ns"] for call in c["calls"])
                times.append(owner["blocked_ns"])
                self.assertEqual(times, sorted(set(times)))

    def test_race_winner_stops_on_placement_drift(self):
        self.refuse_reply("drift-after-witness", "hibernated",
                          ["get", "hibernate", "wait", "get", "wait", "get"], "race_loss.py")
        self.assertEqual([a["action"] for a in self.pending_attempts()], ["hibernate"])
        self.assertFalse((self.work/"races.json").exists())

    def test_delayed_contender_reconciles_latest_state(self):
        parents = self.recover_reply(0, "delayed_loss.py")
        owners = json.loads((self.work/"owners.json").read_bytes())
        schedule = json.loads((self.work/"schedule.json").read_bytes())
        first, second, delayed = schedule["contenders"]
        winner, loser = sorted((first, second), key=lambda c: c["status"])
        self.assertEqual([c["status"] for c in (winner, loser, delayed)], [-9, 75, 0])
        self.assertEqual(loser["calls"], [])
        self.assertEqual([a["action"] for a in self.pending_attempts()], ["hibernate", "wake"])
        reads = ["wait", "get", "wait", "get", "get"]
        self.assertEqual([c["action"] for c in winner["calls"]], reads + ["wake", "wait", "get"])
        self.assertEqual([c["action"] for c in delayed["calls"]], reads)
        for contender in (winner, loser):
            times = [owners[0]["exit_ns"], delayed["launch_ns"], contender["launch_ns"],
                     contender["ready_ns"], schedule["release_ns"], contender["try_ns"]]
            self.assertEqual(times, sorted(set(times)))
        self.assertLess(loser["try_ns"], schedule["loser_exit_ns"])
        self.assertLess(schedule["loser_exit_ns"], owners[1]["exit_ns"])
        self.assertEqual(winner["launch_ns"], owners[1]["launch_ns"])
        self.assertEqual(delayed["launch_ns"], owners[2]["launch_ns"])
        times = [delayed["launch_ns"], delayed["ready_ns"], schedule["release_ns"],
                 winner["try_ns"], owners[1]["locked_ns"], parents[1]["launch_ns"],
                 winner["calls"][5]["at_ns"], parents[1]["cli"]["observed"]["end_ns"],
                 owners[1]["exit_ns"], schedule["resume_ns"], delayed["try_ns"],
                 owners[2]["locked_ns"], parents[2]["confirmed"]["start_ns"],
                 delayed["calls"][0]["at_ns"], delayed["calls"][1]["at_ns"],
                 parents[2]["confirmed"]["end_ns"]]
        self.assertEqual(times, sorted(set(times)))

    def test_delayed_contender_stops_on_drift_after_wake(self):
        (self.work/"drift-after-wake").touch()
        self.assertNotEqual(self.launch("delayed_loss.py"), 0)
        self.assertNotEqual(self.launch("delayed_loss.py"), 0)
        self.assertEqual((self.work/"calls").read_text().splitlines(),
                         ["get", "hibernate", "wait", "get", "wait", "get", "wait", "get", "get",
                          "wake", "wait", "get", "wait", "get"])
        self.assertEqual([a["action"] for a in self.pending_attempts()], ["hibernate", "wake"])
        self.assertTrue((self.work/"migration").exists())
        self.assertTrue((self.work/"wake.intent").exists())
        self.assertEqual((self.work/"phase").read_text(), "running")
        for name in ("recover.reserved", "supervisor.json", "owners.json", "schedule.json"):
            self.assertFalse((self.work/name).exists())
