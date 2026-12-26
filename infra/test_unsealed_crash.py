"""Opt-in restore drills for SIGKILL, timeout, disconnected transport and storage failures."""
import argparse
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import tempfile
import traceback

if __package__:
    from .test_fork_crash import check_closed, check_cut, check_dispatches
    from .test_live_crash import cli_env, corroborate, inventory, native_rows, require, unique, verify_native
    from .test_pair_crash import check_inventory, checked_id
    from .test_reject_crash import check_setup
else:
    from test_fork_crash import check_closed, check_cut, check_dispatches
    from test_live_crash import cli_env, corroborate, inventory, native_rows, require, unique, verify_native
    from test_pair_crash import check_inventory, checked_id
    from test_reject_crash import check_setup


FAILURES = {"restore": (-signal.SIGKILL, b""),
            "hidden": (-signal.SIGKILL, b""),
            "twice": (-signal.SIGKILL, b""),
            "receipt": (-signal.SIGKILL, b""),
            "cleanup": (-signal.SIGKILL, b""),
            "timeout": (1, b"restore response deadline expired"),
            "full": (1, b"receipt projection ENOSPC"),
            "sqlite": (1, b"restore receipt SQLITE_FULL"),
            "transport": (1, b"restore response transport disconnected")}


INTERRUPTED = {"hidden": 14, "receipt": 15, "twice": 16, "cleanup": 20}


def check_databases(work, generation, prefix=None, *, replay=False, split_disposal=False):
    # A refused replay advances only the setup fence. Native ownership must
    # stay with the recovery writer and no command may be dispatched again.
    for filename, fence in (("unsealed.sqlite", generation + int(replay)), ("native.sqlite", generation)):
        uri = (work / filename).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                    and db.execute("PRAGMA foreign_key_check").fetchone() is None,
                    "damaged trial database")
            require(db.execute("SELECT generation FROM runs").fetchall() == [(fence,)],
                    "unexpected trial generation")
            pending = split_disposal and generation == 2 and filename == "unsealed.sqlite"
            if prefix is not None and not pending:
                require(db.execute("SELECT 1 FROM commands WHERE state != 'completed' "
                                   "OR reply IS NULL").fetchone() is None,
                        "unresolved operation after recovery")
    check_setup(work, prefix, db_name="unsealed.sqlite", completion_generation=generation,
                split_disposal=split_disposal)


def check_projection(work, prefix):
    """Only the final running observation can be missing from the projection."""
    records = native_rows(work)
    require(len(records) == 16, "unexpected native length")
    for index, (run, seq, generation, raw) in enumerate(records, 1):
        require(type(run) is int and 0 < run == records[0][0] and type(seq) is int
                and seq == index and generation == 1 and type(generation) is int
                and type(raw) is bytes and 1 <= len(raw) <= 16384 and b"\n" not in raw,
                "invalid native event at projection failure")
    require(prefix == b"".join(row[3] + b"\n" for row in records[:15]),
            "only the running observation may be absent")
    return records


def check_guest(env, diagnostics, machine, retained):
    subprocess.run(["vx", "machine", "wait", machine, "running"], env=env, timeout=120,
                   check=True, stdout=diagnostics, stderr=diagnostics)
    echo = subprocess.check_output(["vx", "machine", "exec", machine, "--no-terminal",
                                    "--", "sh", "-ec", "echo live"],
                                   env=env, stderr=diagnostics, timeout=30)
    require(echo == b"live\n" and inventory(env) == retained, "guest or inventory changed")


def interrupted_recovery(work, recover, diagnostics, armed, identity, prefix):
    cut = recover[-1]
    attempt = subprocess.run(recover, cwd=work, stdout=diagnostics, stderr=subprocess.PIPE, timeout=360)
    diagnostics.write(attempt.stderr)
    require(not (work / "ready-for-kill").exists(), "unexpected handoff marker")
    check_databases(work, 2, prefix if cut == "cleanup" else None, split_disposal=cut == "cleanup")
    if cut == "hidden":
        require(attempt.returncode == 1 and b"restore child not visible" in attempt.stderr
                and verify_native(work) == armed, "missing refusal or changed restore history")
        checkpoint = armed
    else:
        require(attempt.returncode == -signal.SIGKILL, "expected a second SIGKILL")
        checkpoint = verify_native(work, armed)
        require(len(checkpoint) == INTERRUPTED[cut] and checkpoint[-1][2] == 2,
                "wrong second crash boundary")
        new = [json.loads(event[3], object_pairs_hook=unique) for event in checkpoint[14:]]
        receipt = new[0]
        require((receipt["stage"], receipt["action"]) == ("receipt", "restore")
                and receipt["details"] == dict(identity, operation=14, recovered=True)
                and receipt["details"]["recovered"] is True, "wrong recovered receipt")
        if cut != "receipt":
            running = new[1]
            require((running["stage"], running["action"]) == ("observed", "running")
                    and running["details"] == dict(identity, nics=0)
                    and type(running["details"]["nics"]) is int, "wrong recovered child evidence")
        if cut == "cleanup":
            for index, action in ((2, "stop"), (4, "remove_machine")):
                for offset, stage in enumerate(("intent", "receipt")):
                    row = new[index + offset]
                    require((row["stage"], row["action"]) == (stage, action)
                            and row["details"] == dict(machine=identity["machine"], operation=15+index),
                            "unexpected partial cleanup")
    check_dispatches(work, checkpoint)
    return checkpoint


def drill(binary, work, diagnostics, cut="restore"):
    env = cli_env()
    check_inventory(inventory(env))
    code, reason = FAILURES[cut]
    arm = subprocess.run([binary, "--arm-unsealed", cut], cwd=work, timeout=300,
                         stdout=diagnostics, stderr=subprocess.PIPE)
    diagnostics.write(arm.stderr)
    require(arm.returncode == code and reason in arm.stderr and not (work / "ready-for-kill").exists(),
            "unexpected interruption boundary or checkpoint handoff")
    check_databases(work, 1)
    log = work / "lab.jsonl"
    prefix = log.read_bytes()
    boundary = "running" if cut == "full" else "lost_restore"
    armed = check_projection(work, prefix) if cut == "full" else verify_native(work)
    rows = [json.loads(event[3], object_pairs_hook=unique) for event in armed]
    check_cut(rows, boundary)
    check_dispatches(work, armed)
    details = [row["details"] for row in rows]
    require(details[13] == dict(role="a", disk=details[11]["disk"], operation=14,
                                point=details[8]["point"], restore=True), "wrong pending restore")

    # Both boundaries retain the same machines, disks and Point.
    retained = corroborate(work, details, "lost_restore")
    child, = set(retained["machine"]) - {details[5]["machine"]}
    checked_id(child, "mch")
    identity = dict(role="a", machine=child, disk=details[11]["disk"])
    if cut == "full":
        require(details[14] == dict(identity, operation=14)
                and details[15] == dict(identity, nics=0) and type(details[15]["nics"]) is int,
                "unexpected restore receipt or running observation")
    check_guest(env, diagnostics, child, retained)

    recover = [binary, "--recover-unsealed", cut]
    generation = 2
    checkpoint = armed
    if cut in INTERRUPTED:
        checkpoint = interrupted_recovery(work, recover, diagnostics, armed, identity, prefix)
        if cut == "cleanup":
            parent = checked_id(details[5]["machine"], "mch")
            remaining = dict(retained, machine=[parent])
            require(inventory(env) == remaining, "unexpected resources after child removal")
            check_guest(env, diagnostics, parent, remaining)
        else:
            check_guest(env, diagnostics, child, retained)
        generation = 3
    result = subprocess.run(recover, cwd=work, check=True, stderr=diagnostics,
                            stdout=subprocess.PIPE, timeout=360)
    report = json.loads(result.stdout, object_pairs_hook=unique)
    require(report == dict(schema="tomo.unsealed.v1", cut=cut, generation=generation,
                           restore_dispatches=1, inventory_empty=True)
            and report["inventory_empty"] is True and type(report["generation"]) is int
            and type(report["restore_dispatches"]) is int, "unexpected recovery report")
    resumed = verify_native(work, checkpoint)
    final = log.read_bytes()
    require(resumed[-1][2] == generation and final.startswith(prefix), "recovery boundary changed")
    closed = [json.loads(event[3], object_pairs_hook=unique) for event in resumed]
    check_closed(closed, boundary)
    require(closed[14]["details"]["machine"] == child, "recovered another machine")
    check_dispatches(work, resumed)
    check_databases(work, generation, prefix, split_disposal=cut == "cleanup")
    check_inventory(inventory(env))

    replay = subprocess.run(recover, cwd=work, stdout=diagnostics, stderr=subprocess.PIPE, timeout=40)
    diagnostics.write(replay.stderr)
    require(replay.returncode == 1 and b"setup already resolved or changed" in replay.stderr
            and verify_native(work, checkpoint) == resumed and log.read_bytes() == final,
            "replay succeeded or modified history")
    check_dispatches(work, resumed)
    check_databases(work, generation, prefix, replay=True, split_disposal=cut == "cleanup")
    check_inventory(inventory(env))
    if cut in ("sqlite", "transport"):
        report.update(sqlite_full=cut == "sqlite", transport_disconnected=cut == "transport")
    if cut in INTERRUPTED:
        report.update(hidden_child_refused=cut == "hidden", second_sigkill=cut != "hidden",
                      first_recovery_events=len(checkpoint), retained_unchanged=cut != "cleanup")
    if cut == "cleanup":
        report.update(parent_responsive=True, child_removed=True, disposal_dispatches=1)
    return dict(report, sigkill=code == -signal.SIGKILL, response_timeout=cut == "timeout",
                projection_repaired=cut == "full", child_responsive=True, replay_refused=True,
                armed_events=len(armed), armed_log_lines=prefix.count(b"\n"), cli_inventory_empty=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-disposable", type=Path, required=True, metavar="BINARY")
    parser.add_argument("--cut", choices=tuple(FAILURES), default="restore")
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
        work = Path(tempfile.mkdtemp(prefix="unsealed-", dir=root))
        with (work / "diagnostics.log").open("xb", buffering=0) as diagnostics:
            try:
                result = drill(binary, work, diagnostics, args.cut)
            except Exception:
                diagnostics.write(traceback.format_exc().encode())
                parser.exit(1, f"Restore incomplete. Inspect private {work.name} before retry.\n")
            print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
