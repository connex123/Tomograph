"""Opt-in SIGKILL after one paired restore rejection in a private, empty lab."""
import argparse
from contextlib import closing
from copy import deepcopy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import tempfile
import time
import traceback

if __package__:
    from .test_live_crash import cli_env, inventory, require, unique, verify_native
    from .test_pair_crash import check_inventory, check_prefix, ledger, synced
else:
    from test_live_crash import cli_env, inventory, require, unique, verify_native
    from test_pair_crash import check_inventory, check_prefix, ledger, synced


def arm(binary, work, rejected, diagnostics):
    child = subprocess.Popen([binary, "--arm-rejection", rejected], cwd=work,
                             stdout=diagnostics, stderr=diagnostics)
    try:
        deadline = time.monotonic() + 300
        while not (work / "ready-for-kill").exists():
            require(child.poll() is None and time.monotonic() < deadline,
                    "rejection boundary unavailable")
            time.sleep(.05)
        child.kill()
        require(child.wait(timeout=10) == -signal.SIGKILL, "unconfirmed SIGKILL")
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)


def check_setup(work, prefix=None, db_name="rejection.sqlite", completion_generation=2,
                *, split_disposal=False):
    require(not (work / "fork.sqlite").exists(), "unexpected fork checkpoint")
    uri = (work / db_name).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        commands = db.execute("SELECT id,request,state,reply FROM commands ORDER BY id").fetchall()
        events = db.execute("SELECT operation,generation,kind FROM outbox ORDER BY seq").fetchall()
    setup = commands[0][0]
    expected = [(setup, 1, "intent"), (setup, 1, "dispatch")]
    if prefix is None:
        require(commands == [(setup, "setup", "dispatching", None)], "unexpected setup checkpoint")
    else:
        dispose = commands[1][0]
        dispatched = 2 if split_disposal else completion_generation
        pending = split_disposal and completion_generation == 2
        outcome = ("dispatching", None) if pending else ("completed", b"empty")
        require(commands == [(setup, "setup", "completed", hashlib.sha256(prefix).digest()),
                             (dispose, "dispose", *outcome)], "disposal mismatch")
        expected.append((setup, dispatched, "completed"))
        expected.extend((dispose, dispatched, k) for k in ("intent", "dispatch"))
        if not pending:
            expected.append((dispose, completion_generation, "completed"))
    require(events == expected, "duplicate or missing setup or disposal dispatch")


def check_rejection(rows, rejected):
    require(len(rows) == 20, "incorrect interruption position")
    # Validate the same paired launch, except for exactly one oversized name.
    prefix = deepcopy(rows[:19])
    index = "ab".index(rejected)
    size = prefix[16+index]["details"].pop("name_bytes")
    require(type(size) is int and size == 4096, "incorrect rejected name length")
    ids = check_prefix(prefix, rejected)
    row = rows[19]
    require((row["stage"], row["action"]) == ("receipt", "restore")
            and row["details"] == dict(role=rejected, operation=17+index,
                                       disk=ids[rejected+"_disk"], rejected="name_over_limit"),
            "missing explicit rejection")
    return ids


def corroborate(current, ids, known):
    writable = {ids["boot"], ids["a_disk"], ids["b_disk"]}
    require(set(current["machine"]) == {ids["parent"], ids[known]}
            and set(current["disk"]) in (writable, writable | {ids["frozen"]})
            and current["point"] == [ids["point"]] and not current["network"],
            "unexpected resources at rejection boundary")


def check_closed(rows, ids, rejected, known):
    require(len(rows) == 39, "unexpected recovery length")
    running, confirmed = rows[20:22]
    require((running["stage"], running["action"]) == ("observed", "running")
            and running["details"] == dict(role=known, disk=ids[known+"_disk"],
                                           machine=ids[known], nics=0),
            "wrong running sibling")
    require((confirmed["stage"], confirmed["action"]) == ("observed", "rejection_confirmed")
            and confirmed["details"] == dict(role=rejected, disk=ids[rejected+"_disk"], reads=2),
            "missing rejection observation")
    expected = [(action, "machine", ids[key]) for key in (known, "parent")
                for action in ("stop", "remove_machine")]
    expected.extend(("remove_disk", "id", ids[key]) for key in ("b_disk", "a_disk", "boot"))
    expected.append(("remove_point", "id", ids["point"]))
    for i, (action, field, target) in enumerate(expected):
        index = 22 + i*2
        for stage, row in zip(("intent", "receipt"), rows[index:index+2]):
            require((row["stage"], row["action"]) == (stage, action)
                    and row["details"] == {field: target, "operation": index+1},
                    "cleanup target or operation mismatch")
    final = rows[-1]
    require((final["stage"], final["action"]) == ("observed", "final_inventory")
            and final["details"] == rows[0]["details"] and final["details"]["empty_reads"] == 2,
            "incomplete final inventory")


def drill(binary, work, rejected, diagnostics):
    known = "b" if rejected == "a" else "a"
    env = cli_env()
    check_inventory(inventory(env))
    arm(binary, work, rejected, diagnostics)
    check_setup(work)
    armed = verify_native(work)
    ids = check_rejection(ledger(work, armed), rejected)
    log = work / "lab.jsonl"
    prefix = log.read_bytes()
    before = inventory(env)
    corroborate(before, ids, known)
    subprocess.run(["vx", "machine", "wait", ids[known], "running"], env=env, timeout=120,
                   check=True, stdout=diagnostics, stderr=diagnostics)
    echo = subprocess.check_output(["vx", "machine", "exec", ids[known], "--no-terminal",
                                    "--", "sh", "-ec", "echo live"],
                                   env=env, stderr=diagnostics, timeout=30)
    require(echo == b"live\n" and inventory(env) == before, "sibling or inventory changed")
    synced(work / "retained.json", json.dumps(before).encode())

    recover = [binary, "--recover-rejection", rejected]
    result = subprocess.run(recover, cwd=work, check=True, stderr=diagnostics,
                            stdout=subprocess.PIPE, timeout=360)
    report = json.loads(result.stdout, object_pairs_hook=unique)
    require(report == dict(schema="tomo.rejection.v1", rejected=rejected, generation=2,
                           restore_dispatches=2, inventory_empty=True)
            and report["inventory_empty"] is True and type(report["generation"]) is int
            and type(report["restore_dispatches"]) is int, "unexpected recovery report")
    resumed = verify_native(work, armed)
    final = log.read_bytes()
    require(resumed[-1][2] == 2 and final.startswith(prefix), "recovery boundary changed")
    closed = ledger(work, resumed)
    check_closed(closed, ids, rejected, known)
    check_setup(work, prefix)
    check_inventory(inventory(env))
    replay = subprocess.run(recover, cwd=work, stdout=diagnostics, stderr=subprocess.PIPE, timeout=40)
    diagnostics.write(replay.stderr)
    require(replay.returncode == 1 and b"rejection setup already resolved or changed" in replay.stderr
            and verify_native(work, armed) == resumed
            and ledger(work, resumed) == closed and log.read_bytes() == final
            and not (work / "fork.sqlite").exists(), "replay succeeded or modified history")
    check_setup(work, prefix)
    check_inventory(inventory(env))
    return dict(report, sigkill=True, sibling_responsive=True, replay_refused=True,
                armed_events=len(armed), cli_inventory_empty=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-disposable", type=Path, required=True, metavar="BINARY")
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
        for rejected in "ab":
            work = Path(tempfile.mkdtemp(prefix="reject-"+rejected+"-", dir=root))
            with (work / "diagnostics.log").open("xb", buffering=0) as diagnostics:
                try:
                    result = drill(binary, work, rejected, diagnostics)
                except Exception:
                    diagnostics.write(traceback.format_exc().encode())
                    parser.exit(1, f"Rejection {rejected} incomplete. Inspect private {work.name} before retry.\n")
                print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
