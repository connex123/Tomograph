"""Replay the three SQLite states and check the reported single-host placement.
The file alone cannot establish where the workload ran or verify a VM process.
"""
import argparse
import json
from pathlib import Path
import sqlite3

import e1_prefix

RUN = dict(schema="tomo.placement-demo.v1", build="8c7846ee18fee6db", rules=10,
           sdk="0.1.21", strategy="paired-restore", rows=1000, inventory_empty=True)
PLACEMENT = dict(machines=3, workers=1, machine_reads=4, worker_reads=2,
                 process_binding_verified=False, automatic_enforcement=False)
STEPS = (("prepare", "repo"), ("A", "a"), ("B", "b"), ("check", "repo"))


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


def analyze(report):
    check_fields(report, RUN, ("placement", "trials"))
    check_fields(report["placement"], PLACEMENT)
    trials = report["trials"]
    if type(trials) is not list or len(trials) != len(STEPS):
        raise ValueError("expected four ordered trials")
    for trial, (action, role) in zip(trials, STEPS, strict=True):
        check_fields(trial, dict(action=action, role=role), ("sha256",))

    # The local workload verifies exact rows and compares replay against backup.
    local = e1_prefix.run(1000)
    parent = local["prefix_sha256"]
    branches = local["branches_sha256"]["replay"]
    expected = [parent, branches["A"], branches["B"], parent]
    if len(set(expected)) != 3 or [t["sha256"] for t in trials] != expected:
        raise ValueError("branch or parent digest diverged from SQLite replay")
    return dict(rows=local["rows"], verified_digests=len(expected), distinct_states=3,
                placement_reported=True, inventory_empty_reported=True,
                process_binding_verified=False, automatic_enforcement=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("filename", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(analyze(load(args.filename)), indent=2))
    except (OSError, ValueError, RecursionError, sqlite3.Error) as exc:
        parser.error(str(exc))
