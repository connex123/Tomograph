"""Replay the three SQLite states and check the reported single-host placement.
The file alone cannot establish where the workload ran or verify a VM process.
Version 1 reports each write and the parent check. Version 2 also reports
both siblings' final states after the writes.
"""
import argparse
import json
from pathlib import Path
import sqlite3

import e1_prefix

V1 = "tomo.placement-demo.v1"
V2 = "tomo.placement-demo.v2"
RUN = dict(build="8c7846ee18fee6db", rules=10,
           sdk="0.1.21", strategy="paired-restore", rows=1000, inventory_empty=True)
PLACEMENT = dict(machines=3, workers=1, machine_reads=4, worker_reads=2,
                 process_binding_verified=False, automatic_enforcement=False)
WRITES = (("prepare", "repo"), ("A", "a"), ("B", "b"))
FINAL_READS = (("verify-A", "a"), ("verify-B", "b"))
PARENT_CHECK = (("check", "repo"),)


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def load(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(16_385)
    if len(raw) > 16_384:
        raise ValueError("oversized placement report")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique)


def check_fields(record, fields, extra=()):
    # JSON true, 1.0 and 1 must not compare as interchangeable observations.
    if (type(record) is not dict or set(record) != fields.keys() | set(extra)
            or any(type(record[k]) is not type(v) or record[k] != v for k, v in fields.items())):
        raise ValueError("missing, unexpected or invalid placement report fields")


def analyze(report, *, require_final_reads=False):
    check_fields(report, RUN, ("schema", "placement", "trials"))
    schema = report["schema"]
    if schema not in (V1, V2):
        raise ValueError("unsupported placement schema")
    final_reads = schema == V2
    if require_final_reads and not final_reads:
        raise ValueError("legacy placement report lacks final sibling reads")
    check_fields(report["placement"], PLACEMENT)
    steps = WRITES + (FINAL_READS if final_reads else ()) + PARENT_CHECK
    trials = report["trials"]
    if type(trials) is not list or len(trials) != len(steps):
        raise ValueError(f"expected {len(steps)} ordered trials")
    for trial, (action, role) in zip(trials, steps, strict=True):
        check_fields(trial, dict(action=action, role=role), ("sha256",))

    # The local workload verifies exact rows and compares replay against backup.
    local = e1_prefix.run(1000)
    parent = local["prefix_sha256"]
    branches = local["branches_sha256"]["replay"]
    digest_by_role = {"repo": parent, "a": branches["A"], "b": branches["B"]}
    expected = [digest_by_role[role] for _, role in steps]
    if len(set(expected)) != 3 or [t["sha256"] for t in trials] != expected:
        raise ValueError("branch or parent digest diverged from SQLite replay")
    return dict(rows=local["rows"], verified_digests=len(expected), distinct_states=3,
                final_sibling_reads=final_reads, placement_reported=True, inventory_empty_reported=True,
                process_binding_verified=False, automatic_enforcement=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("filename", type=Path)
    parser.add_argument("--require-final-reads", action="store_true",
                        help="reject legacy reports that omit the post-write checks of A and B")
    args = parser.parse_args()
    try:
        summary = analyze(load(args.filename), require_final_reads=args.require_final_reads)
        print(json.dumps(summary, indent=2))
    except (OSError, ValueError, RecursionError, sqlite3.Error) as exc:
        parser.error(str(exc))
