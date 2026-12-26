"""Opt-in paired restore SIGKILL drill. Run in an empty, exclusive private lab."""
import argparse
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import signal
import sqlite3
import subprocess
import tempfile
import time
import traceback

if __package__:
    from .test_live_crash import cli_env, inventory, require, unique, verify_native
else:
    from test_live_crash import cli_env, inventory, require, unique, verify_native


IMAGE = "docker.io/library/busybox@sha256:aa0fa572d0630601cc88d8f42cd617c4703cef2448bef4a1dbfdcd7c64c39e8a"
WORKER = """marker=$(cat /proc/sys/kernel/random/uuid)
while true; do
    if [ -f /ask ]; then
        challenge=$(cat /ask)
        rm /ask
        echo "$marker $challenge" >/reply.tmp
        mv /reply.tmp /reply
    fi
    sleep 0.05
done"""


def synced(path, data, mode="xb"):
    with path.open(mode) as output:
        output.write(data)
        output.flush()
        os.fsync(output.fileno())
    fd = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def checked_id(value, prefix):
    require(isinstance(value, str) and re.fullmatch(prefix + "_[a-z0-9]+", value),
            "invalid receipt identity")
    return value


class Guard:
    """Only issue destructive CLI calls for successful, distinct creation receipts."""
    def __init__(self, work, diagnostics, reserved):
        self.work = work
        self.diagnostics = diagnostics
        self.env = cli_env()
        self.name = "tomo-guard-" + secrets.token_hex(6)
        self.ids = {}
        self.reserved = reserved

    def record(self, stage, **fields):
        synced(self.work / "guard.jsonl",
               json.dumps(dict(stage=stage, **fields)).encode() + b"\n", "ab")

    def vx(self, *args):
        return subprocess.check_output(["vx", *args], env=self.env, cwd=self.work,
                                       stderr=self.diagnostics, timeout=120)

    def create(self, key, prefix, *args):
        self.record("intent", resource=key, args=args)
        result = json.loads(self.vx(*args, "--json") if args[0] != "machine" or args[1] != "create"
                            else self.vx(*args), object_pairs_hook=unique)
        value = checked_id(result["id"], prefix)
        self.record("receipt", resource=key, id=value)
        require(value not in self.reserved and value not in self.ids.values(),
                "reused resource identity")
        self.ids[key] = value
        return value

    def marker(self, machine):
        challenge = secrets.token_hex(16)
        result = self.vx("machine", "exec", machine, "--no-terminal", "--", "sh", "-ec",
                         f"test ! -e /reply; echo {challenge} >/ask.tmp; mv /ask.tmp /ask; "
                         "while [ ! -f /reply ]; do sleep 0.05; done; cat /reply; rm /reply")
        marker, response = result.decode("ascii").split()
        require(response == challenge and re.fullmatch(
            r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", marker), "invalid guest reply")
        return marker

    def frozen(self, point):
        snapshot = json.loads(self.vx("point", "get", point, "--json"), object_pairs_hook=unique)
        disk, = snapshot["disks"]
        require(snapshot["id"] == point and disk["name"] == "boot", "wrong guard Point")
        return checked_id(disk["disk"], "dsk")

    def protect(self):
        options = ("--name", self.name, "--label", "probe=" + self.name)
        boot = self.create("boot", "dsk", "disk", "from-image", IMAGE, *options)
        self.vx("disk", "wait", boot)
        machine = self.create("machine", "mch", "machine", "create", boot, *options,
                              "--memory", "512M", "--cpus", "1", "--json", "--", "sh", "-ec", WORKER)
        self.vx("machine", "wait", machine, "running")
        marker = self.marker(machine)
        point = self.create("point", "pnt", "machine", "capture", machine, "--name", self.name+"-p")
        self.vx("point", "wait", point)
        frozen = self.frozen(point)
        require(frozen not in self.reserved and frozen != boot, "reused frozen disk")
        self.ids["frozen"] = frozen
        require(self.marker(machine) == marker, "guard restarted at capture")
        self.record("ready", **self.ids)
        synced(self.work / "guard.json", json.dumps(self.ids).encode())
        return marker

    def verify(self, marker):
        machine, point, frozen = (self.ids[key] for key in ("machine", "point", "frozen"))
        require(self.frozen(point) == frozen and self.marker(machine) == marker,
                "guard changed during recovery")
        name = self.name + "-child"
        disk = self.create("copy", "dsk", "disk", "copy", frozen, "--name", name)
        self.vx("disk", "wait", disk)
        child = self.create("child", "mch", "machine", "create", disk, "--point", point,
                            "--name", name, "--json")
        self.vx("machine", "wait", child, "running")
        require(self.marker(child) == self.marker(machine) == marker, "guard memory lost")
        self.record("memory_verified")

    def cleanup(self):
        for key, kind in (("child", "machine"), ("copy", "disk"), ("point", "point"),
                          ("machine", "machine"), ("boot", "disk")):
            value = self.ids[key]
            for action in (["stop", "remove"] if kind == "machine" else ["remove"]):
                self.record("intent", action=action, resource=key, id=value)
                self.vx(kind, action, value, *(["--wait"] if action == "stop" else []))
                self.record("receipt", action=action, resource=key, id=value)


def ledger(work, records):
    """Match commands by operation, since the second restore may complete first."""
    uri = (work / "native.sqlite").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        commands = db.execute("SELECT id,request,digest,state,reply FROM commands ORDER BY id").fetchall()
        outbox = db.execute("SELECT operation,generation,kind FROM outbox ORDER BY seq").fetchall()
    expected, rows, pending = [], [], {}
    cursor = 0
    for _, seq, generation, raw in records:
        row = json.loads(raw, object_pairs_hook=unique)
        rows.append(row)
        stage, action = row["stage"], row["action"]
        if stage == "observed":
            continue
        op = row["details"]["operation"]
        require(type(op) is int, "invalid operation")
        if stage == "intent":
            cmd = commands[cursor]
            cursor += 1
            require(seq == op and cmd[1] == f"native/{seq}/{action}"
                    and cmd[2] == hashlib.sha256(raw).digest(), "intent mismatch")
            pending[op] = action, cmd
            expected.extend((cmd[0], generation, k) for k in ("intent", "dispatch"))
        else:
            original, cmd = pending.pop(op)
            require(stage == "receipt" and action == original and cmd[3:] == ("completed", raw),
                    "invalid completion")
            expected.append((cmd[0], generation, "completed"))
    require(cursor == len(commands) and outbox == expected, "duplicate or missing dispatch")
    require(len(pending) == int(len(rows) == 19) and all(
        kind == "restore" and cmd[3:] == ("dispatching", None) for kind, cmd in pending.values()),
        "unexpected unresolved command")
    return rows


def check_prefix(rows, lost):
    def pair(action):
        return [("intent", action), ("receipt", action)]

    copy = pair("copy_disk") + [("observed", "disk_ready")]
    expected = ([("observed", "inventory")] + pair("import_image") + [("observed", "disk_ready")]
                + pair("boot") + [("observed", "running")] + pair("capture")
                + [("observed", "point_ready")] + copy * 2 + [("intent", "restore")] * 2
                + [("receipt", "restore")])
    require([(r["stage"], r["action"]) for r in rows] == expected, "wrong SIGKILL boundary")
    d = [r["details"] for r in rows]
    require(all("recovered" not in item for item in d), "premature recovery")
    ids = dict(parent=checked_id(d[5]["machine"], "mch"), boot=checked_id(d[2]["disk"], "dsk"),
               point=checked_id(d[8]["point"], "pnt"), frozen=checked_id(d[9]["frozen_boot"], "dsk"))
    for i, role in enumerate("ab"):
        idx = 10 + 3*i
        disk = checked_id(d[idx+1]["disk"], "dsk")
        ids[role+"_disk"] = disk
        require(d[idx]["source"] == ids["frozen"] and d[idx+2]["disk"] == disk
                and all(item["role"] == role for item in d[idx:idx+3])
                and d[16+i] == dict(operation=17+i, disk=disk, point=ids["point"],
                                    role=role, restore=True), "incorrect restore lineage")
        if role != lost:
            ids[role] = checked_id(d[18]["machine"], "mch")
            require(d[18] == dict(role=role, operation=17+i, disk=disk, machine=ids[role]),
                    "wrong sibling receipt")
    require(len(set(ids.values())) == len(ids), "reused experiment ID")
    return ids


def check_closed(rows, ids, guard, lost):
    require(len(rows) == 44, "unexpected final length")
    receipt = rows[19]
    require((receipt["stage"], receipt["action"]) == ("receipt", "restore")
            and receipt["details"] == dict(role=lost, machine=ids[lost], recovered=True,
                                           operation=17+"ab".index(lost), disk=ids[lost+"_disk"])
            and receipt["details"]["recovered"] is True, "wrong restored receipt")
    for i, role in enumerate("ab"):
        row = rows[20+i]
        require((row["stage"], row["action"]) == ("observed", "running")
                and row["details"] == dict(role=role, machine=ids[role], disk=ids[role+"_disk"], nics=0),
                "missing running sibling")
    for row, action in ((rows[22], "protected_inventory"), (rows[-1], "final_protected_inventory")):
        require((row["stage"], row["action"]) == ("observed", action)
                and row["details"] == dict(guard, reads=2), "wrong protected inventory")
    expected = {(action, ids[key]) for key in ("a", "b", "parent")
                for action in ("stop", "remove_machine")}
    expected.update(("remove_disk", ids[key]) for key in ("a_disk", "b_disk", "boot"))
    expected.add(("remove_point", ids["point"]))
    for index in range(23, 43, 2):
        before, after = rows[index:index+2]
        action = before["action"]
        key = "machine" if action in ("stop", "remove_machine") else "id"
        target = before["details"][key]
        require(before["stage"] == "intent" and after["stage"] == "receipt"
                and action == after["action"] and before["details"] == after["details"]
                == {key: target, "operation": index+1}, "cleanup mismatch")
        expected.remove((action, target))
    require(not expected, "incomplete cleanup")


def check_inventory(current, experiment=None, guard=None):
    machines, disks, points, frozen = set(), set(), set(), set()
    if experiment:
        machines.update(experiment[k] for k in ("parent", "a", "b"))
        disks.update(experiment[k] for k in ("boot", "a_disk", "b_disk"))
        points.add(experiment["point"])
        frozen.add(experiment["frozen"])
    if guard:
        machines.add(guard["machine"])
        disks.add(guard["boot"])
        points.add(guard["point"])
        frozen.add(guard["frozen"])
        if "child" in guard:
            machines.add(guard["child"])
            disks.add(guard["copy"])
    # vx disk list may hide Point-owned frozen disks.
    require(not current["network"] and set(current["machine"]) == machines
            and set(current["point"]) == points and set(current["disk"]) in (disks, disks | frozen),
            "CLI inventory mismatch")


def arm(binary, work, lost, diagnostics):
    child = subprocess.Popen([binary, "--arm-pair", lost], cwd=work,
                             stderr=diagnostics, stdout=diagnostics)
    try:
        deadline = time.monotonic() + 300
        while not (work / "ready-for-kill").exists():
            require(child.poll() is None and time.monotonic() < deadline,
                    "failed to reach checkpoint")
            time.sleep(.05)
        child.kill()
        require(child.wait(timeout=10) == -signal.SIGKILL, "unconfirmed kill")
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)


def drill(binary, work, lost, diagnostics):
    env = cli_env()
    check_inventory(inventory(env))
    arm(binary, work, lost, diagnostics)
    armed = verify_native(work)
    ids = check_prefix(ledger(work, armed), lost)
    original = (work / "lab.jsonl").read_bytes()
    known = ids["b" if lost == "a" else "a"]
    current = inventory(env)
    missing, = set(current["machine"]) - {known, ids["parent"]}
    ids[lost] = checked_id(missing, "mch")
    check_inventory(current, ids)
    guard = Guard(work, diagnostics, set(ids.values()))
    guard.record("interrupted", retained=current)
    guard.vx("machine", "wait", known, "running")
    require(guard.vx("machine", "exec", known, "--no-terminal", "--", "sh", "-ec",
                     "echo live") == b"live\n", "known sibling unresponsive")
    guard.record("sibling_responsive")
    marker = guard.protect()
    check_inventory(inventory(env), ids, guard.ids)
    recover = [binary, "--recover-pair", lost]
    result = subprocess.run(recover, cwd=work, check=True, stderr=diagnostics,
                            stdout=subprocess.PIPE, timeout=360)
    report = json.loads(result.stdout, object_pairs_hook=unique)
    require(report == dict(schema="tomo.pair-recovery.v1", lost=lost, generation=2,
                           protected=True, restore_dispatches=2) and report["protected"] is True
            and type(report["generation"]) is int and type(report["restore_dispatches"]) is int,
            "unexpected recovery result")
    resumed = verify_native(work, armed)
    final = (work / "lab.jsonl").read_bytes()
    require(resumed[-1][2] == 2 and final.startswith(original), "incorrect recovery boundary")
    closed = ledger(work, resumed)
    check_closed(closed, ids, guard.ids, lost)
    retained = inventory(env)
    check_inventory(retained, guard=guard.ids)
    guard.record("protected", retained=retained)
    replay = subprocess.run(recover, cwd=work, capture_output=True, timeout=40)
    diagnostics.write(replay.stderr)
    require(replay.returncode == 1 and b"receipt log changed since checkpoint" in replay.stderr
            and verify_native(work, armed) == resumed and ledger(work, resumed) == closed
            and (work / "lab.jsonl").read_bytes() == final and inventory(env) == retained,
            "replay refusal missing or changed state")
    guard.verify(marker)
    check_inventory(inventory(env), guard=guard.ids)
    guard.cleanup()
    for _ in range(2):
        check_inventory(inventory(env))
    guard.record("complete")
    return dict(report, sigkill=True, sibling_responsive=True, replay_refused=True,
                armed_events=len(armed), guard_memory_verified=True, guard_fork_verified=True,
                cli_inventory_empty=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-disposable", required=True, type=Path, metavar="BINARY")
    args = parser.parse_args()
    os.umask(0o077)
    root = Path.cwd()
    require(root.stat().st_uid == os.getuid() and not root.stat().st_mode & 0o077,
            "private working directory required")
    require(os.environ.get("VIRTAX_API") and os.environ.get("VIRTAX_API_KEY"),
            "dedicated lab credentials required")
    binary = args.live_disposable.resolve(strict=True)
    with (root / "native.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for lost in "ab":
            work = Path(tempfile.mkdtemp(prefix="pair-"+lost+"-", dir=root))
            with (work / "diagnostics.log").open("xb", buffering=0) as diagnostics:
                try:
                    result = drill(binary, work, lost, diagnostics)
                except Exception:
                    # Preserve evidence on ambiguity. Never retry a mutation or
                    # infer ownership from an inventory difference during teardown.
                    diagnostics.write(traceback.format_exc().encode())
                    parser.exit(1, f"Pair {lost} incomplete. Inspect private {work.name} before retry.\n")
                print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
