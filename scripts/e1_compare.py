"""Capture one isolated SQLite prefix trial or verify its redacted journal.

Elapsed time spans the driver clock from initialization through final inventory.
Replay checks state, lifecycle and timing consistency. It cannot attest to the host.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

import review_repo_fork as repo

branch, ledger, live = repo.branch, repo.ledger, repo.live
compact, require = repo.compact, repo.require
SCHEMA = "tomo.prefix.recording.v1"
STRATEGIES = ("cold-replay", "disk-copy", *ledger.PREFIX_PAIRS)
SIZES = (1000, 100000)
COLD = dict(events=31, operations=10, generations=1, machines=2, disks=2, points=0)
POINT = dict(events=48, operations=17, generations=1, machines=3, disks=3, points=1)


def schedule(strategy, rows):
    require(strategy in STRATEGIES and type(rows) is int and rows in SIZES, "invalid prefix request")
    pairs = ledger.PREFIX_PAIRS.get(strategy, 0)
    if pairs > 1:
        require(rows == 100000, "repeated restores require 100000 postings")
        # Each additional pair adds retirement, two copies and restores, and three checks.
        return dict(events=48 + 27*(pairs-1), operations=17 + 10*(pairs-1),
                    generations=1, machines=1 + 2*pairs, disks=1 + 2*pairs, points=1)
    return COLD if strategy == "cold-replay" else POINT


def summarize(events):
    require(type(events) is list and len(events) > 1 and events[1]["action"] == "prefix_start",
            "missing prefix declaration")
    start = events[1]["details"]
    strategy, rows = start["strategy"], start["rows"]
    counts = schedule(strategy, rows)
    # Includes the branch digests, import/copy lineage, receipt order, and cleanup.
    branch.protocol(events, counts)
    trials = branch.details(events, "prefix_trial")
    running = [e["elapsed_us"] for e in events if e["action"] == "running"]
    last_trial = next(e["elapsed_us"] for e in reversed(events) if e["action"] == "prefix_trial")
    elapsed = events[-1]["elapsed_us"]
    # The verified lifecycle requires the same two distinct digests every round.
    summary = dict(strategy=strategy, rows=rows, events=len(events), operations=counts["operations"],
                   prefix_sha256=trials[0]["sha256"], branches_sha256={
                       t["action"]: t["sha256"] for t in trials if t["action"] in ("A", "B")},
                   elapsed_us=elapsed, setup_us=running[0], cleanup_us=elapsed-last_trial)
    if ledger.PREFIX_PAIRS.get(strategy, 0) > 1:
        # Cumulative driver times. The first running event belongs to the parent.
        summary["pair_ready_us"] = running[2::2]
        summary["parent_checks_us"] = [e["elapsed_us"] for e in events
                                       if e["action"] == "prefix_trial" and e["details"]["action"] == "check"]
    return summary


def collect(work, strategy, rows):
    counts, private, writers = ledger.verify_writers(work)
    require(counts == schedule(strategy, rows) and writers == [(1, 1)], "unexpected prefix lifecycle")
    require(compact(private[1]["details"]) == compact(dict(strategy=strategy, rows=rows)),
            "wrong prefix dispatch")
    report = work/"report.json"
    ledger.private(report)
    actual = json.loads(repo.read_file(report, 16384), object_pairs_hook=ledger.unique)
    expected = dict(schema="tomo.prefix.v1", strategy=strategy, rows=rows,
                    inventory_empty=True, trials=repo.trials(private, "prefix_trial"))
    require(compact(actual) == compact(expected), "prefix report disagrees with journal")
    public = branch.public_rows(private)
    return dict(schema=SCHEMA, rows=public, summary=summarize(public))


def compare(path, *, digest=None):
    raw = repo.read_file(path, 2 << 20)
    if digest is not None:
        require(hashlib.sha256(raw).hexdigest() == digest, "prefix recording digest mismatch")
    bundle = json.loads(raw, object_pairs_hook=ledger.unique)
    require(type(bundle) is dict and set(bundle) == {"schema", "rows", "summary"}
            and bundle["schema"] == SCHEMA, "wrong prefix recording")
    summary = summarize(bundle["rows"])
    require(compact(summary) == compact(bundle["summary"]), "incorrect prefix summary")
    return summary


def capture(root, binary, strategy, rows):
    schedule(strategy, rows)
    root, binary = root.resolve(strict=True), binary.resolve(strict=True)
    ledger.private(root, directory=True)
    env = live.cli_env()
    require(env.get("VIRTAX_API") and env.get("VIRTAX_API_KEY"), "missing dedicated lab credentials")
    with repo.branch_capture.private_open(root/"native.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        work = Path(tempfile.mkdtemp(prefix="prefix-", dir=root))
        print(f"Private prefix job {work.name}", file=sys.stderr, flush=True)
        live.execute(root, lock, env, [binary, "--prefix-reuse", strategy, str(rows)], work=work)
        bundle = collect(work, strategy, rows)
        require(live.publish(work, "bundle.json", live._encode(bundle)), "duplicate publication")
        return bundle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live-disposable", type=Path, metavar="DRIVER")
    mode.add_argument("--replay", type=Path, metavar="RECORDING")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--strategy", choices=STRATEGIES)
    parser.add_argument("--rows", type=int, choices=SIZES)
    args = parser.parse_args()
    if any((v is None) != (args.live_disposable is None) for v in (args.root, args.strategy, args.rows)):
        parser.error("--root, --strategy and --rows are required only for live runs")
    os.umask(0o077)
    try:
        result = (compare(args.replay) if args.replay else
                  capture(args.root, args.live_disposable, args.strategy, args.rows))
        print(compact(result).decode())
    except (OSError, LookupError, ValueError, TypeError, RuntimeError, OverflowError,
            sqlite3.Error, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Prefix verification failed ({type(exc).__name__}).\n")


if __name__ == "__main__":
    main()
