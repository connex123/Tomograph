"""Opt-in fork recovery drill. Requires an exclusive, empty Virtax lab."""
import argparse
from contextlib import closing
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


if __package__:
    from .test_live_crash import corroborate, native_rows, sentinel_check, verify_native
else:
    from test_live_crash import corroborate, native_rows, sentinel_check, verify_native


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def snapshot(work, prefix, log):
    """Exercise refusals on isolated copies, never on the authoritative ledger."""
    copy = Path(tempfile.mkdtemp(prefix=prefix, dir=work))
    (copy / "lab.jsonl").write_bytes(log)
    for name in ("fork.sqlite", "native.sqlite"):
        uri = (work / name).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as src:
            with closing(sqlite3.connect(copy / name)) as dst:
                src.backup(dst)
            (copy / name).chmod(0o600)
    return copy


def check_native_refusal(work, recover, original, armed, env):
    copy = snapshot(work, "native-conflict-", original)
    require(verify_native(copy) == armed, "native backup mismatch")
    run, seq, generation, record = armed[-1]
    # Keep the JSON value identical. Only a byte comparison detects this change.
    changed = record + b" "

    def replace(old, new):
        with closing(sqlite3.connect(copy / "native.sqlite")) as db, db:
            result = db.execute(
                "UPDATE native_events SET record=? WHERE run=? AND seq=? "
                "AND generation=? AND record=?", (new, run, seq, generation, old))
            require(result.rowcount == 1, "expected one altered native event")

    replace(record, changed)
    try:
        result = subprocess.run(recover, cwd=copy, capture_output=True, timeout=30, env=env)
        require(result.returncode == 1 and b"native ledger" in result.stderr,
                "altered native record was not explicitly refused")
        require(native_rows(copy) == armed[:-1] + [(run, seq, generation, changed)]
                and (copy / "lab.jsonl").read_bytes() == original,
                "refusal changed provider events")
    finally:
        replace(changed, record)
    require(verify_native(copy) == armed and verify_native(work) == armed,
            "native restoration or original ledger mismatch")


CUTS = {"disk": 4, "capture": 10, "copy": 13, "lost_restore": 14,
        "running": 16, "removed": 20, "disk_removed": 22,
        "lost_machine_remove": 19, "lost_disk_remove": 21, "lost_point_remove": 11}
LOST = {"lost_restore", "lost_machine_remove", "lost_disk_remove", "lost_point_remove"}


def unique(items):
    obj = dict(items)
    require(len(obj) == len(items), "duplicate JSON field")
    return obj


def inventory(work, when):
    env = dict(os.environ)
    env["VIRTAX_API"] = env["VIRTAX_API"].removeprefix("http://").removesuffix(":7400")
    for kind in ("machine", "disk", "point", "network"):
        raw = subprocess.check_output(["vx", kind, "list", "--json"], env=env,
                                      stderr=subprocess.DEVNULL, timeout=30)
        with (work / f"{when}-{kind}.json").open("xb") as output:
            output.write(raw)
        require(json.loads(raw, object_pairs_hook=unique) == {kind + "s": []},
                f"{when} {kind} inventory not empty")


def pair(action):
    return [("intent", action), ("receipt", action)]


ARM = ([("observed", "inventory")] + pair("import_image") + [("observed", "disk_ready")]
       + pair("boot") + [("observed", "running")] + pair("capture")
       + [("observed", "point_ready")] + pair("copy_disk") + [("observed", "disk_ready")]
       + pair("restore") + [("observed", "running")] + pair("stop")
       + pair("remove_machine") + pair("remove_disk"))


def check_cut(rows, cut):
    prefix = ARM[:10] + [("intent", "remove_point")] if cut == "lost_point_remove" else ARM[:CUTS[cut]]
    require([(r["stage"], r["action"]) for r in rows] == prefix,
            "unexpected position at SIGKILL")
    require(all("recovered" not in r["details"] for r in rows),
            "recovery flag before interruption")
    if cut == "lost_restore":
        require(rows[-1]["details"]["role"] == "a"
                and rows[-1]["details"]["disk"] == rows[11]["details"]["disk"]
                and "machine" not in rows[-1]["details"], "unexpected lost restore intent")
    if cut.startswith("lost_") and cut != "lost_restore":
        source, field, target = {
            "lost_machine_remove": (14, "machine", "machine"),
            "lost_disk_remove": (11, "disk", "id"),
            "lost_point_remove": (8, "point", "id"),
        }[cut]
        require(rows[-1]["details"] == {target: rows[source]["details"][field],
                                        "operation": CUTS[cut]}, "wrong pending removal")
    if cut in ("removed", "disk_removed", "lost_disk_remove"):
        require(rows[19]["details"]["machine"] == rows[14]["details"]["machine"],
                "wrong machine removed before interruption")
    if cut == "disk_removed":
        require(rows[21]["details"]["id"] == rows[11]["details"]["disk"],
                "wrong disk removed before interruption")


def check_closed(rows, cut):
    count = CUTS[cut]
    check_cut(rows[:count], cut)
    recovered = [i for i, r in enumerate(rows, 1) if "recovered" in r["details"]]
    require(recovered == ([count + 1] if cut in LOST else []),
            "unexpected recovered receipt position")
    absence = [i for i, r in enumerate(rows, 1) if "absent_reads" in r["details"]]
    removal = cut in LOST and cut != "lost_restore"
    require(absence == ([count + 1] if removal else []), "unexpected absence evidence")
    if removal:
        receipt = rows[count]["details"]
        require(receipt == {**rows[count-1]["details"], "recovered": True, "absent_reads": 2}
                and receipt["recovered"] is True and type(receipt["absent_reads"]) is int,
                "wrong recovered removal")
    if cut == "lost_restore":
        receipt = rows[14]["details"]
        running = rows[15]["details"]
        require(receipt["recovered"] is True and receipt["role"] == running["role"] == "a"
                and receipt["disk"] == running["disk"] == rows[11]["details"]["disk"]
                and receipt["machine"] == running["machine"] and running["nics"] == 0,
                "wrong recovered restore")
    # The full trace must contain each creation and its cleanup exactly once,
    # including removals already committed before the kill.
    stages = [(r["stage"], r["action"]) for r in rows]
    end = min(count, 16)
    if cut == "lost_restore":
        end = 16
    elif cut == "lost_point_remove":
        end = 10
    expected = ARM[:end]
    machines = [rows[5]["details"]["machine"]] if end >= 7 else []
    disks = [rows[2]["details"]["disk"]]
    points = [rows[8]["details"]["point"]] if end >= 10 else []
    if end >= 13:
        disks.append(rows[11]["details"]["disk"])
    if end >= 15:
        machines.append(rows[14]["details"]["machine"])
    ids = machines + disks + points
    require(all(isinstance(x, str) and x.strip() for x in ids) and len(set(ids)) == len(ids),
            "empty or reused creation ID")
    cleanup = [(action, "machine", machine) for machine in reversed(machines)
               for action in ("stop", "remove_machine")]
    # A child retired before SIGKILL also loses its disk before parent disposal.
    if cut == "lost_point_remove":
        cleanup.insert(0, ("remove_point", "id", points.pop()))
    if cut in ("disk_removed", "lost_disk_remove"):
        cleanup.insert(2, ("remove_disk", "id", disks.pop()))
    cleanup.extend(("remove_disk", "id", d) for d in reversed(disks))
    cleanup.extend(("remove_point", "id", p) for p in points)
    for action, field, target in cleanup:
        start = len(expected)
        expected.extend(pair(action))
        require(len(rows) >= len(expected)
                and all(r["details"][field] == target for r in rows[start:start + 2]),
                "cleanup target mismatch")
    expected.append(("observed", "final_inventory"))
    require(stages == expected and rows[0]["details"] == rows[-1]["details"]
            and rows[-1]["details"]["empty_reads"] == 2, "unexpected cleanup or inventory")
    for seq, (stage, _) in enumerate(stages, 1):
        if stage != "observed":
            op = rows[seq - 1]["details"]["operation"]
            require(type(op) is int and op == seq - int(stage == "receipt"),
                    "intent and receipt operation mismatch")


def check_dispatches(work, records):
    """A recovered receipt completes the original operation without redispatch."""
    uri = (work / "native.sqlite").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        commands = db.execute(
            "SELECT id,request,digest,state,reply FROM commands ORDER BY id").fetchall()
        events = db.execute(
            "SELECT operation,generation,kind FROM outbox ORDER BY seq").fetchall()
    expected = []
    index = 0
    for pos, (_, seq, generation, raw) in enumerate(records):
        event = json.loads(raw)
        if event["stage"] != "intent":
            continue
        require(index < len(commands), "missing native command")
        op, request, digest, state, reply = commands[index]
        index += 1
        require(request == f"native/{seq}/{event['action']}"
                and digest == hashlib.sha256(raw).digest(), "unknown native intent")
        expected.extend([(op, generation, "intent"), (op, generation, "dispatch")])
        if pos + 1 == len(records):
            require(state == "dispatching" and reply is None, "missing unresolved dispatch")
        else:
            next_record = records[pos + 1]
            require(state == "completed" and reply == next_record[3], "native reply mismatch")
            expected.append((op, next_record[2], "completed"))
    require(index == len(commands) and events == expected, "duplicate or missing native dispatch")


def drill(binary, root, cut, sentinel=False):
    require(cut in CUTS, "unsupported cut")
    work = Path(tempfile.mkdtemp(prefix="fork-", dir=root))
    print(f"Private state in {work}", flush=True)
    inventory(work, "before")
    try:
        report = exercise(binary, work, cut, sentinel)
    finally:
        inventory(work, "after")
    print(json.dumps(dict(report, sigkill=True, paired=True, replay_refused=True,
                          altered_log_refused=True, cli_inventory_empty=True,
                          armed_events=CUTS[cut], sentinel_checked=sentinel,
                          recovered_restore=cut == "lost_restore",
                          recovered_removal=cut in LOST and cut != "lost_restore",
                          retained_reads=2 if cut in LOST else 0)),
          flush=True)


def exercise(binary, work, cut, sentinel):
    p = subprocess.Popen([binary, "--arm-fork", cut], cwd=work,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 240
        while not (work / "ready-for-kill").exists():
            require(p.poll() is None, "driver exited before checkpoint")
            require(time.monotonic() < deadline, "checkpoint deadline")
            time.sleep(0.05)
        p.kill()
        require(p.wait(timeout=10) == -signal.SIGKILL, "kill unconfirmed")
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()

    recover = [binary, "--recover-fork", cut]
    log = work / "lab.jsonl"
    original = log.read_bytes()
    armed = verify_native(work)
    prefix = [json.loads(r[3], object_pairs_hook=unique) for r in armed]
    check_cut(prefix, cut)
    check_dispatches(work, armed)
    # Preflight must reject both conflicts before establishing any session.
    env = dict(os.environ)
    env.pop("VIRTAX_API_KEY", None)
    bad = snapshot(work, "incomplete-", original[:-1])
    result = subprocess.run(recover, cwd=bad, capture_output=True, timeout=30, env=env)
    require(result.returncode == 1 and b"receipt log changed" in result.stderr,
            "altered evidence was not explicitly refused")
    check_native_refusal(work, recover, original, armed, env)
    retained = corroborate(work, [r["details"] for r in prefix], cut) if cut in LOST else None
    if sentinel:
        sentinel_check(work, recover, fork=True, retained=retained)
        require(verify_native(work) == armed, "foreign inventory refusal changed native events")
        check_dispatches(work, armed)
    result = subprocess.run(recover, cwd=work, check=True, capture_output=True, timeout=300)
    report = json.loads(result.stdout, object_pairs_hook=unique)
    require(report == dict(schema="tomo.fork-recovery.v1", cut=cut, generation=3 if sentinel else 2,
                           setup_dispatches=1, cleanup_dispatches=1, inventory_empty=True),
            "incomplete recovery")
    resumed = verify_native(work, armed)
    require(resumed[-1][2] == report["generation"], "wrong native recovery generation")
    check_dispatches(work, resumed)
    final = log.read_bytes()
    require(final.startswith(original), "original log changed")
    closed = [json.loads(line, object_pairs_hook=unique) for line in final.splitlines()]
    check_closed(closed, cut)
    if cut == "lost_restore":
        require(retained["machine"] == sorted([closed[5]["details"]["machine"],
                                               closed[14]["details"]["machine"]]),
                "recovered child not in pre-recovery CLI inventory")
    replay = subprocess.run(recover, cwd=work, capture_output=True, timeout=30)
    require(replay.returncode == 1 and b"receipt log changed" in replay.stderr
            and log.read_bytes() == final, "expected replay refusal")
    require(verify_native(work, armed) == resumed, "replay changed native events")
    check_dispatches(work, resumed)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-disposable", type=Path, required=True)
    parser.add_argument("--cuts", nargs="+", choices=tuple(CUTS), default=list(CUTS),
                        help="One or more interruption boundaries, default all ten")
    parser.add_argument("--with-sentinel", action="store_true",
                        help="Exercise an extra foreign disk during each lost receipt drill")
    args = parser.parse_args()
    if args.with_sentinel and LOST.isdisjoint(args.cuts):
        parser.error("--with-sentinel requires at least one lost receipt cut")
    if len(args.cuts) != len(set(args.cuts)):
        parser.error("duplicate cut")
    os.umask(0o077)
    root = Path.cwd()
    require(root.stat().st_mode & 0o077 == 0, "private lab root required")
    with (root / "native.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for boundary in args.cuts:
            try:
                drill(args.live_disposable.resolve(strict=True), root, boundary, args.with_sentinel and boundary in LOST)
            except (RuntimeError, OSError, KeyError, TypeError, ValueError, IndexError,
                    sqlite3.Error, subprocess.SubprocessError):
                parser.exit(1, f"{boundary} drill incomplete. Review private evidence and inventory.\n")
