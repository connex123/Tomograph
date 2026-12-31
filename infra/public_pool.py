"""Verify a redacted pooled recording with the local grader and no provider access."""
import argparse
import json
from pathlib import Path
import re
import subprocess

if __package__:
    from . import review_pipeline as pipeline
else:
    import review_pipeline as pipeline

branch, bench, live = pipeline.branch, pipeline.bench, pipeline.live
startup = pipeline.grade.startup
require = live.require
SCHEMA = "tomo.public-pool.v1"
TEMPLATE = dict(events=59, operations=22, generations=1, machines=4, disks=5, points=0)
STREAMS = ("positive", "negative", "grade")


def check_copies(bundle):
    """Bind the three source roles in each arm and the one unbooted grade template."""
    copies = bundle["copies"]
    require(type(copies) is dict and set(copies) == set(STREAMS), "wrong copy streams")
    for name in STREAMS:
        source = "python" if name == "grade" else "busybox"
        roles = ["gradetemplate"] if name == "grade" else ["parent", "inspector", "inspector2"]
        receipts = [r["details"] for r in bundle[name]
                    if r["action"] == "import_image" and r["stage"] == "receipt"]
        require([d["role"] for d in receipts] == roles, "wrong copy order")
        expected = [dict(role=d["role"], source=source, disk=d["disk"]) for d in receipts]
        require(copies[name] == expected, "copy receipt mismatch")


def _verify(bundle, grader):
    require(type(bundle) is dict and set(bundle) == {"schema", "seed", "copies", *STREAMS}
            and bundle["schema"] == SCHEMA, "unexpected public pool schema")
    require(all(type(bundle[k]) is list for k in STREAMS), "invalid event streams")
    require(not re.search(rb"(?:dsk|mch|pnt|net)_[a-z0-9]", bench.compact(bundle)),
            "unexpected private identifier")
    seed = bundle["seed"]
    cases = branch.ledger.seeded_cases(seed)
    arms = bundle["positive"], bundle["negative"]
    require(branch.held_pair(arms), "missing held branches")
    for rows in arms:
        require(branch.restart_indices(rows) == (10,) and rows[10]["writer_generation"] == 2,
                "wrong recovery boundary")
        branch.check_pins(rows, (pipeline.REVIEW_WORKER, pipeline.grade.SCANNER_PIN))

    # Reconstruct the handoff from the inspected bytes and both complete histories.
    # The public protocol checks session bindings, but has no private challenge keys.
    handoff, _ = branch.admit(*arms, grader, seed)
    rows = bundle["grade"]
    token = branch.protocol(rows, TEMPLATE)
    require(all(token != arm[0]["details"]["run_token"] for arm in arms), "reused run token")
    startup.intervals([r["elapsed_us"] for r in rows], True, bounded=True)
    peak = startup.capacity(rows)
    check_copies(bundle)

    trials = branch.details(rows, "grade_trial")
    require(len(trials) == 4, "missing grader trial")
    expected = [str(sum(dict(case).values())) for case in cases]
    rounds = []
    for number, pair in enumerate((trials[:2], trials[2:][::-1]), 1):
        normalized = []
        for trial in pair:
            item = trial.copy()
            require(item.pop("isolation") is True and item.pop("round") == number,
                    "wrong grader round")
            normalized.append(item)
        # Checks every answer, side, candidate hash and handoff hash as well as
        # the locally recomputed policy, functional verdict and reward.
        bench.evaluate(grader, handoff, seed, normalized)
        rounds.append(normalized)
    require(rounds[0] == rounds[1], "different results in reverse order")
    scores = [sum(a == b for a, b in zip(t["answers"], expected, strict=True)) for t in rounds[0]]
    require(scores == [1, 9], "wrong fixture scores")
    count = sum(map(len, arms))
    return dict(schema="tomo.public-pool-result.v1", seed=seed, events=count+len(rows),
                branch_events=count, grade_events=len(rows), original=scores[0], repair=scores[1],
                cases=len(cases), recovered_checkpoints=2, protected_edit="rejected",
                copy_receipts=7, fresh_vms=4, peak=peak, history_sha256=handoff["history_sha256"],
                handoff_sha256=trials[0]["handoff_sha256"], grade_sha256=live._digest(bench.compact(rows)))


def verify(bundle, grader):
    try:
        return _verify(bundle, grader)
    except (LookupError, TypeError, AttributeError, RecursionError, OverflowError) as exc:
        raise ValueError("malformed public recording") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    try:
        with args.file.open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        require(len(raw) <= 1024 * 1024, "oversize recording")
        bundle = json.loads(raw.decode(), object_pairs_hook=live.unique)
        summary = verify(bundle, pipeline.grade.ROOT / "target/debug/tomo")
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError, RecursionError) as exc:
        parser.exit(1, f"Public pool verification failed ({type(exc).__name__})\n")
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
