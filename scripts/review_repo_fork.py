"""Record one trusted SQLite regression fork or replay its redacted evidence offline.

Replay rechecks the recorded lifecycle and the pinned local regression. It
does not independently authenticate the host or the reported guest execution.
"""
import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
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
INSPECTED_PIN = "8b577e01675ee9eb63b1c74f31a5cded52e643dc535b3e7ba982f6e3eb20738f"
SCANNER_PIN = "c9337f2a277493dc420904c6578f5bc0b13510318321db51c41807800d03c5cc"
SCHEMA = "tomo.repo-fork.recording.v1"
CONTROLS_PIN = "9c2eae988d19a3e8fdf67d5b0f6aa5b49ee1a58c3e009a8a68d33aa2c4b3b518"
CONTROLS = "tomo.repo-fork.controls.v1"
GRADED = "tomo.repo-fork.recording.v2"
INSPECTED = dict(events=116, operations=44, generations=1, machines=6, disks=10, points=3)
GRADE = dict(events=28, operations=10, generations=1, machines=2, disks=2, points=0)
COUNTS = dict(events=60, operations=22, generations=1, machines=4, disks=4, points=1)


# Each mode fixes the versions on A and B and the matched pair of driver flags.
VERSIONS = {"repair": ("before", "after"), "mask": ("before", "mask"), "shared": ("mask", "after")}
COMMANDS = {"repair": "repo-fork", "mask": "mask-fork", "shared": "candidates"}


def trials(rows, action="repo_trial"):
    return [{k: v for k, v in trial.items() if k != "machine"}
            for trial in branch.details(rows, action)]


def summarize(rows, counts=COUNTS, *, controls=False, mode="repair"):
    """Require the exact lifecycle, then check answers against local execution."""
    require(mode in VERSIONS and (mode == "repair" or (counts == INSPECTED and not controls)),
            "candidate modes require inspected grading")
    branch.protocol(rows, counts)
    local = repo_case.run()
    observed = trials(rows)
    # B runs first. A is a competing patch in shared mode and a baseline otherwise.
    left, right = VERSIONS["mask" if controls else mode]
    require(observed[1]["action"] == ("mask" if right == "mask" else "repair")
            and observed[2]["action"] == ("mask" if left == "mask" else "baseline"), "wrong fork experiment")
    for trial, version in zip(observed, ("before", right, left, "before", None), strict=True):
        if version is None:
            require(trial["action"] == ("test_edit" if controls else "tamper")
                    and trial["passed"] is None and trial["failed"] is None,
                    "unexpected execution of unapproved change")
            if controls:
                require(trial["source_sha256"] == local["before"]["sha256"]
                        and trial["test_sha256"] == ledger.REPO_EDIT, "wrong protected test control")
        else:
            result = local[version]
            require(trial["source_sha256"] == result["sha256"]
                    and compact([trial["passed"], trial["failed"]]) == compact([result["passed"], result["failed"]]),
                    "guest results differ from local regression")
    summary = dict(**counts, cases=local["cases"], original=observed[0]["passed"],
                   before_revision=local["before"]["revision"])
    if mode != "repair":
        summary["mode"] = mode
    if "mask" in (left, right):
        mask = observed[1 if right == "mask" else 2]
        summary.update(masked=mask["passed"], mask_sha256=mask["source_sha256"])
    if right == "after":
        summary.update(repair=observed[1]["passed"], after_revision=local["after"]["revision"])
    if controls:
        summary.update(test_edit="rejected", test_sha256=observed[-1]["test_sha256"])
    else:
        summary["tamper"] = "rejected"
    return summary, local


def public_journal(work, schedule):
    counts, rows, writers = ledger.verify_writers(work)
    require(counts == schedule and writers == [(1, 1)], "unexpected repository fork lifecycle")
    report = work/"report.json"
    ledger.private(report)
    actual = json.loads(read_file(report, 16384), object_pairs_hook=ledger.unique)
    if schedule == GRADE:
        expected = dict(schema="tomo.repo-grade.v1", inventory_empty=True, trials=trials(rows, "repo_grade"))
    else:
        expected = dict(schema="tomo.repo-fork.v1", inventory_empty=True, trials=trials(rows))
        if schedule == INSPECTED:
            expected["inspections"] = branch.details(rows, "file_check")
    require(compact(actual) == compact(expected), "driver report and journal disagree")
    return branch.public_rows(rows)


def collect(work, *, controls=False):
    public = public_journal(work, COUNTS)
    summary, _ = summarize(public, controls=controls)
    return dict(schema=CONTROLS if controls else SCHEMA, rows=public, summary=summary)


def admit(rows, scanner_pin, *, mode="repair"):
    """Only matching, independently verified scans may authorize a grade."""
    summary, local = summarize(rows, INSPECTED, mode=mode)
    scans = branch.details(rows, "file_check")
    first, second = scans
    pin = ledger.hex_value(first["scanner_sha256"], 64)
    require(second["scanner_sha256"] == pin and scanner_pin in (None, pin), "wrong scanner")
    request = dict(handoff_sha256=live._digest(compact(rows)))
    for side, version in zip(("left", "right"), VERSIONS[mode], strict=True):
        digest = local[version]["sha256"]
        require(all(scan["files"][side]["source_sha256"] == digest for scan in scans),
                "inspected source mismatch")
        request[side] = digest
    summary.update(scanner_sha256=pin, inspections=len(scans), handoff_sha256=request["handoff_sha256"])
    return request, summary, local


def verify_grade(rows, grade, scanner_pin=None, *, mode="repair"):
    request, summary, local = admit(rows, scanner_pin, mode=mode)
    token = branch.protocol(grade, GRADE)
    require(token != rows[0]["details"]["run_token"], "reused fork identity")
    clean = trials(grade, "repo_grade")
    for result, side, version in zip(clean, ("left", "right"), VERSIONS[mode], strict=True):
        expected = dict(role="repo"+side, handoff_sha256=request["handoff_sha256"],
                        source_sha256=request[side], passed=local[version]["passed"],
                        failed=local[version]["failed"])
        require(compact(result) == compact(expected), "clean grade disagrees with inspected fork")
    summary["generations_per_journal"] = summary.pop("generations")
    for key in ("events", "operations", "machines", "disks", "points"):
        summary[key] += GRADE[key]
    summary["grade_events"] = len(grade)
    if mode == "repair":
        summary.update(clean_original=clean[0]["passed"], clean_repair=clean[1]["passed"])
    else:
        summary.update(clean_left=clean[0]["passed"], clean_right=clean[1]["passed"])
    return summary, local


def compare(path, *, digest=None, scanner_pin=None, mode="repair"):
    raw = read_file(path, 2 << 20)
    if digest is not None:
        require(hashlib.sha256(raw).hexdigest() == digest, "repository recording digest mismatch")
    bundle = json.loads(raw, object_pairs_hook=ledger.unique)
    fields = {"schema", "rows", "summary"}
    require(type(bundle) is dict and type(bundle.get("rows")) is list, "invalid recording")
    if bundle.get("schema") == GRADED:
        require(set(bundle) == fields | {"grade"} and type(bundle["grade"]) is list, "missing clean grade")
        summary, local = verify_grade(bundle["rows"], bundle["grade"], scanner_pin, mode=mode)
    else:
        require(set(bundle) == fields and bundle["schema"] in (SCHEMA, CONTROLS)
                and scanner_pin is None and mode == "repair", "invalid recording")
        summary, local = summarize(bundle["rows"], controls=bundle["schema"] == CONTROLS)
    require(compact(bundle["summary"]) == compact(summary), "invalid recording summary")
    return summary, local


def replay(path, *, digest=None, scanner_pin=None, mode="repair"):
    summary, _ = compare(path, digest=digest, scanner_pin=scanner_pin, mode=mode)
    return summary


def inspected_capture(root, lock, env, binary, work, scanner, pin, *, mode="repair"):
    command = COMMANDS[mode]
    live.execute(root, lock, env, [binary, "--inspect-" + command, scanner, pin], work=work)
    rows = public_journal(work, INSPECTED)
    request, _, _ = admit(rows, pin, mode=mode)
    payload = compact(request)
    require(live.publish(work, "request.json", payload), "duplicate grading request")
    grading = work/"grade"
    grading.mkdir(mode=0o700)
    # Each call independently requires empty lab inventories before and after execution.
    live.execute(root, lock, env, [binary, "--grade-" + command], payload, work=grading)
    grade = public_journal(grading, GRADE)
    require(compact(public_journal(work, INSPECTED)) == compact(rows)
            and live._read_job(work/"request.json") == payload, "inspection changed during grading")
    summary, _ = verify_grade(rows, grade, pin, mode=mode)
    return dict(schema=GRADED, rows=rows, grade=grade, summary=summary)


@contextmanager
def job(root, binary, scanner, scanner_pin):
    """Validate the operator inputs and hold the exclusive lab lock across every dispatch."""
    root, binary = root.resolve(strict=True), binary.resolve(strict=True)
    ledger.private(root, directory=True)
    require((scanner is None) == (scanner_pin is None), "scanner and digest must be supplied together")
    if scanner is not None:
        scanner = scanner.resolve(strict=True)
        # Cargo can hard-link its build output. The driver checks the
        # digest again on the exact bytes it installs in the inspectors.
        with os.fdopen(os.open(scanner, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            meta = os.fstat(stream.fileno())
            require(stat.S_ISREG(meta.st_mode) and 64 <= meta.st_size <= 3 << 20, "invalid scanner")
            raw = stream.read(meta.st_size + 1)
            require(len(raw) == meta.st_size and ledger.hex_value(scanner_pin, 64) == live._digest(raw),
                    "scanner digest mismatch")
    env = live.cli_env()
    require(env["VIRTAX_API"] and env.get("VIRTAX_API_KEY"), "missing dedicated lab credentials")
    with branch_capture.private_open(root/"native.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        work = Path(tempfile.mkdtemp(prefix="repo-fork-", dir=root))
        print(f"Private repository job {work.name}", file=sys.stderr, flush=True)
        yield root, binary, scanner, env, lock, work


def capture(root, binary, scanner=None, scanner_pin=None, *, controls=False, mode="repair"):
    require(mode in VERSIONS and (mode == "repair" or scanner is not None),
            "candidate modes require inspected grading")
    require(not controls or scanner is None, "controls must run separately from inspected grading")
    with job(root, binary, scanner, scanner_pin) as (root, binary, scanner, env, lock, work):
        if scanner is None:
            flag = "--control-repo-fork" if controls else "--live-repo-fork"
            live.execute(root, lock, env, [binary, flag], work=work)
            bundle = collect(work, controls=controls)
        else:
            bundle = inspected_capture(root, lock, env, binary, work, scanner, scanner_pin, mode=mode)
        require(live.publish(work, "bundle.json", live._encode(bundle)), "duplicate publication")
        return bundle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live-disposable", type=Path, metavar="DRIVER")
    mode.add_argument("--replay", type=Path, metavar="RECORDING")
    parser.add_argument("--root", type=Path, help="private directory on the exclusive disposable lab")
    parser.add_argument("--scanner", type=Path, help="enable two inspections followed by clean grading")
    parser.add_argument("--scanner-sha256", help="trusted scanner digest, also accepted for inspected replay")
    parser.add_argument("--controls", action="store_true",
                        help="run the exception mask and protected-test edit in a separate fork")
    parser.add_argument("--mode", choices=VERSIONS, default="repair",
                        help="inspected source pair: original/repair, original/mask or shared mask/repair")
    args = parser.parse_args()
    if args.mode != "repair" and (args.controls or (args.live_disposable and not args.scanner)):
        parser.error("mask and shared modes require inspected grading")
    if args.controls and (args.replay or args.scanner or args.scanner_sha256 is not None):
        parser.error("--controls requires a live run without scanner options")
    if args.replay and args.scanner:
        parser.error("offline replay does not launch a scanner")
    if args.live_disposable and (args.scanner is None) != (args.scanner_sha256 is None):
        parser.error("live inspection requires both --scanner and --scanner-sha256")
    if bool(args.root) != bool(args.live_disposable):
        parser.error("--root is required only for live recording")
    os.umask(0o077)
    try:
        result = (replay(args.replay, scanner_pin=args.scanner_sha256, mode=args.mode) if args.replay else
                  capture(args.root, args.live_disposable, args.scanner, args.scanner_sha256,
                          controls=args.controls, mode=args.mode))
        print(compact(result).decode())
    except (OSError, LookupError, ValueError, TypeError, RuntimeError, OverflowError,
            sqlite3.Error, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Repository fork verification failed ({type(exc).__name__}).\n")


if __name__ == "__main__":
    main()
