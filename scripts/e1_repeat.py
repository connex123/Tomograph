"""Compare three separately prepared pairs with three pairs from one Point.

A block runs both paths, reversing their order in block two. This is a
single-host qualification. One sample window covers a complete three-pair arm.
"""
import argparse
import hashlib
import os
from pathlib import Path

import e1_archive as archive
import e1_compare as op
import e1_meter

FRESH = "paired-restore"
REUSE = "repeat-restore"
ORDER = ((1, FRESH), (1, REUSE), (2, REUSE), (2, FRESH))
ROOT = Path(__file__).resolve().parents[1]/"docs/runs/e1/repeat"
PIN = "81ca5a8e33671a339d2c97547fe109de1e08e43abc8fafeff18e5d5a4c20a9c2"
ROWS = 100000
SCHEMA = "tomo.repeat.v1"
require = op.require


def plan(driver):
    op.ledger.hex_value(driver, 64)
    return dict(schema=SCHEMA, driver_sha256=driver, order=[list(step) for step in ORDER],
                rows=ROWS, pairs=3, image=op.ledger.GRADE_IMAGE,
                expected=op.ledger.PREFIX_DIGESTS[ROWS], sampling_ns=e1_meter.INTERVAL_NS)


def digest(value):
    return hashlib.sha256(archive.canonical(value)).hexdigest()


def publish(directory, name, data):
    require(op.live.publish(directory, name, archive.canonical(data)), "duplicate evidence")


def arm(record, block, strategy, tokens, pairs=3):
    require(set(record) == {"block", "strategy", "runs", "meter"}
            and type(record["block"]) is int and record["block"] == block
            and record["strategy"] == strategy, "wrong experiment slot")
    runs = record["runs"]
    require(type(runs) is list and len(runs) == (pairs if strategy == FRESH else 1), "missing journal")
    metrics = e1_meter.validate(record["meter"])
    events = operations = elapsed = 0
    cycles = []
    preparation = 0
    for bundle in runs:
        require(set(bundle) == {"schema", "rows", "summary"} and bundle["schema"] == op.SCHEMA,
                "invalid trial")
        rows = bundle["rows"]
        summary = op.summarize(rows)
        require(summary["strategy"] == strategy and summary["rows"] == ROWS
                and digest(summary) == digest(bundle["summary"]), "substituted trial")
        token = rows[0]["details"]["run_token"]
        require(token not in tokens, "repeated journal")
        tokens.add(token)
        events += summary["events"]
        operations += summary["operations"]
        elapsed += summary["elapsed_us"]
        # Report each pair from first disk copy through the parent check,
        # separating the initial import, capture and subsequent retirement.
        starts = [r["elapsed_us"] for r in rows if r["stage"] == "intent" and
                  r["action"] == "copy_disk" and r["details"]["role"] == "a"]
        ends = [r["elapsed_us"] for r in rows if r["action"] == "prefix_trial"
                and r["details"]["action"] == "check"]
        preparation += starts[0]
        cycles.extend(b-a for a, b in zip(starts, ends, strict=True))
    require(len(cycles) == pairs and min(cycles) > 0 and 0 < elapsed <= metrics["elapsed_us"],
            "invalid pair timing")
    return dict(block=block, strategy=strategy, events=events, operations=operations,
                driver_us=elapsed, preparation_us=preparation, copy_to_check_us=cycles, **metrics)


def replay(directory, pin=None):
    tokens, arms, hashes = set(), [], []
    with archive._directory(directory) as fd:
        frozen = archive._read(fd, "plan.json", compact=True)
        plan_hash = digest(frozen)
        require(plan_hash == digest(plan(frozen["driver_sha256"])), "unexpected experiment plan")
        for i, (block, strategy) in enumerate(ORDER, 1):
            record = archive._read(fd, f"arm-{i}.json", compact=True)
            hashes.append(digest(record))
            arms.append(arm(record, block, strategy, tokens))
    actual = digest(dict(plan=plan_hash, arms=hashes))
    require(pin is None or pin == actual, "recording digest mismatch")
    return dict(sha256=actual, plan_sha256=plan_hash, arms=arms)


def published():
    report = replay(ROOT, PIN)
    totals = {}
    for strategy in (FRESH, REUSE):
        group = [a for a in report["arms"] if a["strategy"] == strategy]
        totals[strategy] = {k: sum(a[k] for a in group) for k in
                            ("elapsed_us", "cpu_us", "preparation_us", "operations", "events")}
    report["totals"] = totals
    return report


def freeze(directory, binary):
    frozen = plan(hashlib.sha256(binary.read_bytes()).hexdigest())
    directory.mkdir(mode=0o700)
    publish(directory, "plan.json", frozen)
    return digest(frozen)


def capture(directory, root, binary, pin):
    op.ledger.private(directory, directory=True)
    require(digest(plan(hashlib.sha256(binary.read_bytes()).hexdigest())) == pin, "driver changed")
    with archive._directory(directory) as fd:
        archive._read(fd, "plan.json", pin, compact=True)
    # A failed attempt must stay incomplete. Never resume or overwrite it.
    publish(directory, "started.json", dict(plan_sha256=pin))
    tokens = set()
    for i, (block, strategy) in enumerate(ORDER, 1):
        with e1_meter.Meter(root) as meter:
            runs = [op.capture(root, binary, strategy, ROWS) for _ in range(3 if strategy == FRESH else 1)]
        record = dict(block=block, strategy=strategy, runs=runs, meter=meter.report())
        publish(directory, f"arm-{i}.json", record)
        arm(record, block, strategy, tokens)
    return replay(directory)


def cli(description, freeze, capture, replay):
    parser = argparse.ArgumentParser(description=description)
    modes = parser.add_subparsers(required=True, dest="mode")
    for mode in ("freeze", "live-disposable", "replay"):
        sub = modes.add_parser(mode)
        sub.add_argument("directory", type=Path)
        if mode != "freeze":
            sub.add_argument("pin")
        if mode != "replay":
            sub.add_argument("--binary", type=Path, required=True)
        if mode == "live-disposable":
            sub.add_argument("--root", type=Path, required=True)
    os.umask(0o077)
    args = vars(parser.parse_args())
    command = {"freeze": freeze, "live-disposable": capture, "replay": replay}[args.pop("mode")]
    result = command(**args)
    print(result if isinstance(result, str) else archive.canonical(result).decode())


if __name__ == "__main__":
    cli(__doc__, freeze, capture, replay)
