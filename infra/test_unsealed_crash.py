"""Opt-in recovery drill after SIGKILL inside an accepted restore, before its receipt."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import traceback

if __package__:
    from .test_fork_crash import check_closed, check_cut, check_dispatches
    from .test_live_crash import cli_env, corroborate, inventory, require, unique, verify_native
    from .test_pair_crash import check_inventory, checked_id
    from .test_reject_crash import check_setup
else:
    from test_fork_crash import check_closed, check_cut, check_dispatches
    from test_live_crash import cli_env, corroborate, inventory, require, unique, verify_native
    from test_pair_crash import check_inventory, checked_id
    from test_reject_crash import check_setup


def drill(binary, work, diagnostics):
    env = cli_env()
    check_inventory(inventory(env))
    arm = subprocess.run([binary, "--arm-unsealed", "restore"], cwd=work, timeout=300,
                         stdout=diagnostics, stderr=diagnostics)
    require(arm.returncode == -signal.SIGKILL and not (work / "ready-for-kill").exists(),
            "expected an abrupt driver death without checkpoint handoff")
    check_setup(work, db_name="unsealed.sqlite")
    log = work / "lab.jsonl"
    prefix = log.read_bytes()
    armed = verify_native(work)
    rows = [json.loads(event[3], object_pairs_hook=unique) for event in armed]
    check_cut(rows, "lost_restore")
    check_dispatches(work, armed)
    details = [row["details"] for row in rows]
    require(details[13] == dict(role="a", disk=details[11]["disk"], operation=14,
                                point=details[8]["point"], restore=True), "wrong pending restore")

    # The missing ID comes from a separate CLI view. Never supply it to recovery.
    retained = corroborate(work, details, "lost_restore")
    child, = set(retained["machine"]) - {details[5]["machine"]}
    checked_id(child, "mch")
    subprocess.run(["vx", "machine", "wait", child, "running"], env=env, timeout=120,
                   check=True, stdout=diagnostics, stderr=diagnostics)
    echo = subprocess.check_output(["vx", "machine", "exec", child, "--no-terminal",
                                    "--", "sh", "-ec", "echo live"],
                                   env=env, stderr=diagnostics, timeout=30)
    require(echo == b"live\n" and inventory(env) == retained, "child or inventory changed")

    recover = [binary, "--recover-unsealed", "restore"]
    result = subprocess.run(recover, cwd=work, check=True, stderr=diagnostics,
                            stdout=subprocess.PIPE, timeout=360)
    report = json.loads(result.stdout, object_pairs_hook=unique)
    require(report == dict(schema="tomo.unsealed.v1", cut="restore", generation=2,
                           restore_dispatches=1, inventory_empty=True)
            and report["inventory_empty"] is True and type(report["generation"]) is int
            and type(report["restore_dispatches"]) is int, "unexpected recovery report")
    resumed = verify_native(work, armed)
    final = log.read_bytes()
    require(resumed[-1][2] == 2 and final.startswith(prefix), "recovery boundary changed")
    closed = [json.loads(event[3], object_pairs_hook=unique) for event in resumed]
    check_closed(closed, "lost_restore")
    require(closed[14]["details"]["machine"] == child, "recovered another machine")
    check_dispatches(work, resumed)
    check_setup(work, prefix, db_name="unsealed.sqlite")
    check_inventory(inventory(env))

    replay = subprocess.run(recover, cwd=work, stdout=diagnostics, stderr=subprocess.PIPE, timeout=40)
    diagnostics.write(replay.stderr)
    require(replay.returncode == 1 and b"setup already resolved or changed" in replay.stderr
            and verify_native(work, armed) == resumed and log.read_bytes() == final,
            "replay succeeded or modified history")
    check_dispatches(work, resumed)
    check_setup(work, prefix, db_name="unsealed.sqlite")
    check_inventory(inventory(env))
    return dict(report, sigkill=True, child_responsive=True, replay_refused=True,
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
        work = Path(tempfile.mkdtemp(prefix="unsealed-", dir=root))
        with (work / "diagnostics.log").open("xb", buffering=0) as diagnostics:
            try:
                result = drill(binary, work, diagnostics)
            except Exception:
                diagnostics.write(traceback.format_exc().encode())
                parser.exit(1, f"Restore incomplete. Inspect private {work.name} before retry.\n")
            print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
