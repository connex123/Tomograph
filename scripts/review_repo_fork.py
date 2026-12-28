"""Record one trusted SQLite regression fork or replay its redacted evidence offline.

Replay rechecks the recorded lifecycle and the pinned local regression. It
does not independently authenticate the host or the reported guest execution.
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from infra import branch_capture, test_branch_grade as branch
if __package__:
    from . import repo_case
    from .review_proof import read_file
else:
    import repo_case
    from review_proof import read_file

ledger, live = branch.ledger, branch.live
compact, require = branch.bench.compact, branch.require
PIN = "3daaca401c9dd70a96cc044f070487239b989155b66ace80cffd2c408954d86d"
SCHEMA = "tomo.repo-fork.recording.v1"
COUNTS = dict(events=60, operations=22, generations=1, machines=4, disks=4, points=1)


def trials(rows):
    return [{k: v for k, v in trial.items() if k != "machine"}
            for trial in branch.details(rows, "repo_trial")]


def summarize(rows):
    """Require the exact lifecycle, then check answers against local execution."""
    branch.protocol(rows, COUNTS)
    local = repo_case.run()
    observed = trials(rows)
    for trial, version in zip(observed, ("before", "after", "before", "before", None), strict=True):
        if version is None:
            require(trial["action"] == "tamper" and trial["passed"] is None and trial["failed"] is None,
                    "unexpected execution of unapproved source")
        else:
            result = local[version]
            require(trial["source_sha256"] == result["sha256"]
                    and compact([trial["passed"], trial["failed"]]) == compact([result["passed"], result["failed"]]),
                    "guest results differ from local regression")
    return dict(**COUNTS, cases=local["cases"], original=observed[0]["passed"],
                repair=observed[1]["passed"], tamper="rejected",
                before_revision=local["before"]["revision"], after_revision=local["after"]["revision"]), local


def collect(work):
    counts, rows, writers = ledger.verify_writers(work)
    require(counts == COUNTS and writers == [(1, 1)], "unexpected repository fork lifecycle")
    report = work/"report.json"
    ledger.private(report)
    actual = json.loads(read_file(report, 16384), object_pairs_hook=ledger.unique)
    expected = dict(schema="tomo.repo-fork.v1", inventory_empty=True, trials=trials(rows))
    require(compact(actual) == compact(expected), "driver report and journal disagree")
    public = branch.public_rows(rows)
    summary, _ = summarize(public)
    return dict(schema=SCHEMA, rows=public, summary=summary)


def compare(path, *, digest=None):
    raw = read_file(path, 2 << 20)
    if digest is not None:
        require(hashlib.sha256(raw).hexdigest() == digest, "repository recording digest mismatch")
    bundle = json.loads(raw, object_pairs_hook=ledger.unique)
    require(type(bundle) is dict and set(bundle) == {"schema", "rows", "summary"}
            and bundle["schema"] == SCHEMA and type(bundle["rows"]) is list, "invalid recording")
    summary, local = summarize(bundle["rows"])
    require(compact(bundle["summary"]) == compact(summary), "invalid recording summary")
    return summary, local


def replay(path, *, digest=None):
    summary, _ = compare(path, digest=digest)
    return summary


def capture(root, binary):
    root, binary = root.resolve(strict=True), binary.resolve(strict=True)
    ledger.private(root, directory=True)
    env = live.cli_env()
    require(env["VIRTAX_API"] and env.get("VIRTAX_API_KEY"), "missing dedicated lab credentials")
    with branch_capture.private_open(root/"native.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        work = Path(tempfile.mkdtemp(prefix="repo-fork-", dir=root))
        print(f"Private repository job {work.name}", file=sys.stderr, flush=True)
        live.execute(root, lock, env, [binary, "--live-repo-fork"], work=work)
        bundle = collect(work)
        require(live.publish(work, "bundle.json", live._encode(bundle)), "duplicate publication")
        return bundle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live-disposable", type=Path, metavar="DRIVER")
    mode.add_argument("--replay", type=Path, metavar="RECORDING")
    parser.add_argument("--root", type=Path, help="private directory on the exclusive disposable lab")
    args = parser.parse_args()
    if bool(args.root) != bool(args.live_disposable):
        parser.error("--root is required only for live recording")
    os.umask(0o077)
    try:
        result = replay(args.replay) if args.replay else capture(args.root, args.live_disposable)
        print(compact(result).decode())
    except (OSError, LookupError, ValueError, TypeError, RuntimeError, OverflowError,
            sqlite3.Error, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Repository fork verification failed ({type(exc).__name__}).\n")


if __name__ == "__main__":
    main()
