"""Explicit destructive drill for a private, single-operator disposable Virtax lab."""
import argparse
from contextlib import closing
import fcntl
import json
import math
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import tempfile
import time


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def native_rows(work):
    """Read committed events, including any WAL left by SIGKILL."""
    uri = (work / "native.sqlite").resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        return db.execute(
            "SELECT run,seq,generation,record FROM native_events ORDER BY seq"
        ).fetchall()


def verify_native(work, prefix=None):
    """Check complete byte equality and the original arm/recovery boundary."""
    raw = (work / "lab.jsonl").read_bytes()
    require(raw.endswith(b"\n"), "unterminated native log")
    lines = raw[:-1].split(b"\n")
    rows = native_rows(work)
    require(1 <= len(rows) == len(lines) <= 1024, "native event count mismatch")
    previous = 1
    for index, (run, seq, generation, record) in enumerate(rows, 1):
        require(type(run) is int and 0 < run == rows[0][0], "mixed native runs")
        require(type(seq) is int and seq == index, "native sequence gap")
        require(type(generation) is int and generation >= previous,
                "native generation decreased")
        previous = generation
        require(type(record) is bytes and 1 <= len(record) <= 16384
                and record == lines[index - 1],
                "native event differs from JSONL")
        require(isinstance(json.loads(record), dict), "invalid native event")
    if prefix is None:
        require(all(row[2] == 1 for row in rows), "incorrect initial generation")
    else:
        # Refused attempts can advance the fence without writing any events.
        require(len(rows) > len(prefix) and rows[:len(prefix)] == prefix,
                "native arm history changed or recovery missing")
        resumed = {row[2] for row in rows[len(prefix):]}
        require(len(resumed) == 1 and min(resumed) > prefix[-1][2],
                "expected one fresh recovery generation")
    return rows


def cli_env():
    env = dict(os.environ)
    env["VIRTAX_API"] = env["VIRTAX_API"].removeprefix("http://").removesuffix(":7400")
    return env


def unique(items):
    obj = dict(items)
    require(len(obj) == len(items), "duplicate inventory field")
    return obj


def finite_number(raw):
    value = float(raw)
    require(math.isfinite(value), "nonfinite inventory number")
    return value


class Inventory(dict):
    """Keep the ID mapping for cleanup callers, which can expect stopped machines."""

    def __init__(self):
        super().__init__()
        self.machine_phases = {}


def inventory(env):
    observed = Inventory()
    for kind in ("machine", "disk", "point", "network"):
        raw = subprocess.check_output(["vx", kind, "list", "--json"], env=env,
                                      stderr=subprocess.DEVNULL, timeout=30)
        doc = json.loads(raw, object_pairs_hook=unique, parse_constant=finite_number,
                         parse_float=finite_number)
        items = doc[kind + "s"]
        require(set(doc) == {kind + "s"} and type(items) is list, "incomplete CLI inventory")
        ids = [item["id"] for item in items]
        require(all(isinstance(i, str) and i.strip() for i in ids)
                and len(set(ids)) == len(ids), "invalid inventory identity")
        if kind == "machine":
            observed.machine_phases = {item["id"]: item["phase"] for item in items if "phase" in item}
        observed[kind] = sorted(ids)
    return observed


def check_retained(initial, rows, cut):
    """Check the retained set against committed IDs, including implicit Point disks."""
    parent = rows[5]["machine"]
    frozen = rows[9]["frozen_boot"]
    disks = {rows[2]["disk"]}
    point_removed = cut == "lost_point_remove"
    if cut in ("lost_machine_remove", "lost_restore"):
        disks.add(rows[11]["disk"])
    if cut == "lost_restore":
        require(len(initial["machine"]) == 2 and parent in initial["machine"],
                "missing existing child")
    else:
        require(initial["machine"] == [parent], "unexpected machine inventory")
    # Some vx versions omit frozen disks. A removed Point must leave neither ID.
    disk_sets = (disks,) if point_removed else (disks, disks | {frozen})
    require(set(initial["disk"]) in disk_sets
            and initial["point"] == ([] if point_removed else [rows[8]["point"]])
            and not initial["network"], "unexpected fork inventory")
    if cut == "lost_machine_remove":
        require(rows[14]["machine"] not in initial["machine"], "child still present")
    elif cut == "lost_disk_remove":
        require(rows[11]["disk"] not in initial["disk"], "child disk still present")
    elif point_removed:
        require(frozen not in initial["disk"], "frozen disk still present")


def corroborate(work, rows, cut):
    env = cli_env()
    initial = inventory(env)
    check_retained(initial, rows, cut)
    repeat = inventory(env)
    require(initial == repeat, "unstable pre-recovery inventory")
    with (work / "retained.json").open("x") as output:
        json.dump([initial, repeat], output)
    return initial


def sentinel_check(work, recover, *, fork=False, retained=None):
    """Add one foreign disk and require the recovery process to leave it alone."""
    env = cli_env()

    def vx(*args):
        return json.loads(subprocess.check_output(["vx", *args, "--json"], env=env,
                          stderr=subprocess.DEVNULL, timeout=60), object_pairs_hook=unique)

    initial = inventory(env)
    if fork:
        rows = [json.loads(row[3])["details"] for row in verify_native(work)]
        check_retained(initial, rows, recover[-1])
        require(initial == retained, "inventory changed before sentinel")
        reason = b"unexpected fork recovery inventory"
    else:
        require(len(initial["machine"]) == len(initial["disk"]) == 1
                and not initial["network"] and not initial["point"], "unexpected inventory")
        reason = b"unexpected resources"
    sentinel = vx("disk", "create", "1G", "--name", "tomo-drill-sentinel")["id"]
    require(isinstance(sentinel, str) and sentinel.startswith("dsk_")
            and sentinel not in initial["disk"], "unconfirmed sentinel")
    (work / "sentinel-id").write_text(sentinel)
    before = inventory(env)
    require(before == {**initial, "disk": sorted(initial["disk"] + [sentinel])},
            "unexpected inventory after sentinel creation")
    refused = subprocess.run(recover, cwd=work, capture_output=True, timeout=90)
    require(refused.returncode == 1 and reason in refused.stderr,
            "missing foreign inventory refusal")
    require(before == inventory(env), "foreign inventory changed")
    subprocess.run(["vx", "disk", "remove", sentinel], check=True, env=env,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    require(initial == inventory(env), "unexpected inventory after sentinel removal")


def campaign(live, root, with_sentinel, lost):
    work = Path(tempfile.mkdtemp(prefix="recovery-", dir=root))
    print(f"Private state in {work}", flush=True)
    child = subprocess.Popen([live, "--arm-lost-receipt" if lost else "--arm-disposable-crash"], cwd=work)
    try:
        deadline = time.monotonic() + 150
        while not (work / "ready-for-kill").exists():
            require(child.poll() is None, "driver exited before parent confirmation")
            require(time.monotonic() < deadline, "missed crash boundary")
            time.sleep(0.05)
        child.kill()
        require(child.wait(timeout=10) == -signal.SIGKILL, "unconfirmed kill")
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()

    def states():
        with sqlite3.connect((work / "crash.sqlite").as_uri() + "?mode=ro", uri=True) as db:
            return db.execute("SELECT state FROM commands ORDER BY id").fetchall()

    require(states() == [("dispatching",)], "unexpected state at interruption")
    armed = verify_native(work)
    if lost:
        rows = [json.loads(line) for line in (work / "lab.jsonl").read_bytes().splitlines()]
        require(len(rows) == 5 and rows[-1]["stage"] == "intent"
                and rows[-1]["action"] == "boot"
                and all("machine" not in row["details"] for row in rows),
                "unexpected persisted machine receipt")
    recover = [live, "--recover-lost-receipt" if lost else "--recover-disposable-parent"]
    if with_sentinel:
        sentinel_check(work, recover)
        require(verify_native(work) == armed, "sentinel refusal changed native history")
    result = subprocess.run(recover, cwd=work, check=True, stdout=subprocess.PIPE, timeout=320)
    report = json.loads(result.stdout)
    require(report == {"schema": "tomo.lost-receipt.v1" if lost else "tomo.parent-recovery.v1", "generation": 3 if with_sentinel else 2,
                       "launch_dispatches": 1, "inventory_empty": True,
                       "reconciled": True}, "incomplete recovery")
    log = work / "lab.jsonl"
    resumed = verify_native(work, armed)
    before = log.read_bytes()
    replay = subprocess.run(recover, cwd=work, capture_output=True, timeout=40)
    require(replay.returncode == 1 and b"ambiguous receipt history" in replay.stderr,
            "expected explicit refusal of replay")
    require(log.read_bytes() == before and states() == [("completed",), ("completed",)],
            "replay changed provider operations")
    require(verify_native(work, armed) == resumed, "replay changed native events")
    print(json.dumps({**report, "sigkill": True, "replay_refused": True, "sentinel_checked": with_sentinel}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-disposable", required=True, type=Path, metavar="BINARY")
    parser.add_argument("--with-sentinel", action="store_true")
    parser.add_argument("--lost-receipt", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    root = Path.cwd()
    require(not root.stat().st_mode & 0o077, "private working directory required")
    with (root / "native.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        campaign(args.live_disposable.resolve(strict=True), root, args.with_sentinel, args.lost_receipt)
