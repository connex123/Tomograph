"""Freeze one E1 comparison stratum or check its recorded trial order and coverage.

The profile hash covers the host, CPU allocation, image, workload, offered load,
warmup and timeout policy. The expected hash covers ordered branch states and
verdicts for this input. Hashes identify externally archived artifacts. This
offline checker cannot attest to their contents or to a live run.

A collector copies each scheduled trial into results.json in execution order,
adding status, completed, clean, outcome_sha256, evidence_sha256 and metrics.
The result envelope has exactly plan_sha256 and trials. Each evidence digest
identifies a distinct raw trial log, including for failures. elapsed_us and
cpu_us include setup, prefix, capture, copies, work, grading and cleanup.
setup_us and cleanup_us are disjoint wall-time components. Missing metrics
on unsuccessful trials are explicit nulls.
"""
import argparse
from collections import Counter
import hashlib
import itertools
import json
from pathlib import Path
import re
import sys

STRATEGIES = ("cold-replay", "direct-virtax", "tomograph")
METRICS = ("elapsed_us", "cpu_us", "setup_us", "cleanup_us", "peak_memory_bytes", "peak_storage_bytes")
FIELDS = {"status", "completed", "clean", "outcome_sha256", "evidence_sha256", "metrics"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(raw).hexdigest()


def check_hash(value):
    require(type(value) is str and re.fullmatch("[0-9a-f]{64}", value), "invalid SHA-256")


def number(value, low=0, high=2**63 - 1):
    return type(value) is int and low <= value <= high


def plan(*, seed, branches, prefix_steps, start, profile_sha256, expected_sha256, cycles=1):
    require(number(seed, 1, 2**32 - 1) and number(cycles, 1, 100), "invalid seed or cycle count")
    require(number(branches, 1) and number(prefix_steps, 1), "invalid branch count or prefix")
    require(start in ("cold", "warm"), "invalid start")
    check_hash(profile_sha256)
    check_hash(expected_sha256)
    config = dict(seed=seed, cycles=cycles, branches=branches, prefix_steps=prefix_steps,
                  start=start, profile_sha256=profile_sha256, expected_sha256=expected_sha256)
    trials = []
    for cycle in range(cycles):
        # Sorting by a seeded digest keeps the order reproducible across Python versions.
        orders = sorted(itertools.permutations(STRATEGIES),
                        key=lambda order: digest([seed, cycle, order]))
        for block, order in enumerate(orders, 6 * cycle + 1):
            for strategy in order:
                trials.append(dict(block=block, strategy=strategy, **config))
    body = dict(schema="tomo.e1.plan.v1", config=config, trials=trials)
    return dict(body, plan_sha256=digest(body))


def check_trial(row, scheduled):
    require(type(row) is dict and set(row) == set(scheduled) | FIELDS, "invalid trial fields")
    require(digest({key: row[key] for key in scheduled}) == digest(scheduled),
            "changed profile, workload or execution order")
    check_hash(row["evidence_sha256"])
    status, outcome, metrics = row["status"], row["outcome_sha256"], row["metrics"]
    require(status in ("ok", "failed", "partial", "timeout"), "unknown status")
    require(type(row["clean"]) is bool and number(row["completed"], 0, row["branches"]),
            "invalid cleanup or completion count")
    if outcome is not None:
        check_hash(outcome)
    require(type(metrics) is dict and set(metrics) == set(METRICS), "invalid metric fields")
    for name, value in metrics.items():
        require((value is None and status != "ok") or number(value), f"invalid {name}")
    elapsed, setup, cleanup = (metrics[key] for key in ("elapsed_us", "setup_us", "cleanup_us"))
    if elapsed is not None:
        require((setup or 0) + (cleanup or 0) <= elapsed, "invalid wall-time accounting")
    if status == "ok":
        require(row["completed"] == row["branches"] and row["clean"]
                and outcome == scheduled["expected_sha256"], "incomplete or incorrect result")
        require(all(metrics[k] > 0 for k in ("elapsed_us", "cpu_us", "peak_memory_bytes")),
                "missing measurement")
    elif status == "partial":
        require(0 < row["completed"] < row["branches"], "invalid partial completion")


def check(frozen, results):
    require(type(frozen) is dict and type(frozen.get("config")) is dict, "invalid plan")
    require(digest(frozen) == digest(plan(**frozen["config"])), "plan changed")
    require(type(results) is dict and set(results) == {"plan_sha256", "trials"}
            and results["plan_sha256"] == frozen["plan_sha256"], "wrong plan")
    rows = results["trials"]
    require(type(rows) is list and len(rows) == len(frozen["trials"]), "missing or extra trial")
    seen, incomplete = set(), set()
    counts = {s: Counter() for s in STRATEGIES}
    for i, (row, scheduled) in enumerate(zip(rows, frozen["trials"], strict=True), 1):
        try:
            check_trial(row, scheduled)
            require(row["evidence_sha256"] not in seen, "duplicate evidence")
        except ValueError as exc:
            raise ValueError(f"trial {i} failed validation ({exc})") from exc
        seen.add(row["evidence_sha256"])
        counts[row["strategy"]][row["status"]] += 1
        if row["status"] != "ok":
            incomplete.add(row["block"])
    blocks = len(rows) // 3
    return dict(schema="tomo.e1.coverage.v1", plan_sha256=frozen["plan_sha256"],
                trials=len(rows), blocks=blocks, complete_blocks=blocks - len(incomplete),
                incomplete_blocks=sorted(incomplete), counts=counts,
                unclean_trials=sum(not row["clean"] for row in rows))


def unique(items):
    obj = dict(items)
    require(len(obj) == len(items), "duplicate JSON key")
    return obj


def load(path):
    limit = 8 << 20
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    require(len(raw) <= limit, "oversized input")
    return json.loads(raw, object_pairs_hook=unique)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True, dest="command")
    generate = commands.add_parser("plan")
    for key in ("seed", "branches", "prefix-steps"):
        generate.add_argument("--" + key, type=int, required=True)
    generate.add_argument("--cycles", type=int, default=1)
    generate.add_argument("--start", choices=("cold", "warm"), required=True)
    generate.add_argument("--profile-sha256", required=True)
    generate.add_argument("--expected-sha256", required=True)
    validate = commands.add_parser("check")
    validate.add_argument("manifest", type=Path)
    validate.add_argument("results", type=Path)
    args = vars(parser.parse_args())
    try:
        if args.pop("command") == "plan":
            report = plan(**args)
        else:
            report = check(load(args["manifest"]), load(args["results"]))
    except (ValueError, OSError, TypeError, RecursionError) as exc:
        parser.error(str(exc))
    json.dump(report, sys.stdout, indent=2, sort_keys=True)
    print()


if __name__ == "__main__":
    main()
