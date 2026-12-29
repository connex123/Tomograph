"""Compare two complete candidate reviews with one shared, independently graded fork."""
import argparse
import hashlib
import os
from pathlib import Path

import e1_archive as archive
import e1_meter
import e1_repeat
import e1_scale
import review_repo_fork as repo

require, digest = repo.require, e1_repeat.digest
# Reverse the workflows and the two fresh submissions in the second block.
ORDER = (("mask", "repair"), ("shared",), ("shared",), ("repair", "mask"))
SOURCES = repo.VERSIONS
ROOT = Path(__file__).resolve().parents[1]/"docs/runs/e1/candidates"
PIN = "1f14c6321594abfac82eb180421110e7a86bbfe8a85e5c5e41510ee180e5132a"


def plan(driver, scanner):
    return dict(schema="tomo.candidates.v1", order=ORDER, sources=SOURCES,
                driver_sha256=repo.ledger.hex_value(driver, 64),
                scanner_sha256=repo.ledger.hex_value(scanner, 64),
                image=repo.ledger.GRADE_IMAGE, sampling_ns=e1_meter.INTERVAL_NS,
                before=repo.repo_case.BEFORE, mask=repo.ledger.REPO_MASK, after=repo.repo_case.AFTER)


def driver_plan(binary, scanner_pin):
    return plan(hashlib.sha256(binary.read_bytes()).hexdigest(), scanner_pin)


def freeze(directory, binary, scanner_pin):
    frozen = driver_plan(binary, scanner_pin)
    directory.mkdir(mode=0o700)
    e1_repeat.publish(directory, "plan.json", frozen)
    return digest(frozen)


def verify_run(bundle, mode, scanner_pin, tokens):
    require(set(bundle) == {"schema", "rows", "grade", "summary"} and bundle["schema"] == repo.GRADED,
            "incomplete inspected candidate")
    rows, grade = bundle["rows"], bundle["grade"]
    summary, local = repo.verify_grade(rows, grade, scanner_pin, mode=mode)
    require(digest(summary) == digest(bundle["summary"]), "incorrect grade summary")
    for journal in (rows, grade):
        token = journal[0]["details"]["run_token"]
        require(token not in tokens, "repeated candidate journal")
        tokens.add(token)
    # verify_grade binds guest trials, both scans and independent grades
    # to the same local revisions. Only report verified outcomes.
    outcomes = {version: {key: local[version][key] for key in ("sha256", "passed", "failed")}
                for version in SOURCES[mode]}
    parent = next(e for e in rows if e["action"] == "point_ready")
    return dict(mode=mode, outcomes=outcomes, events=summary["events"], operations=summary["operations"],
                machines=summary["machines"], preparation_us=parent["elapsed_us"],
                fork_us=rows[-1]["elapsed_us"], grade_us=grade[-1]["elapsed_us"])


def verify_arm(record, index, scanner_pin, tokens):
    modes = ORDER[index-1]
    require(set(record) == {"index", "runs", "meter"} and type(record["index"]) is int
            and record["index"] == index and type(record["runs"]) is list
            and len(record["runs"]) == len(modes), "wrong candidate slot")
    metrics = e1_meter.validate(record["meter"])
    runs = [verify_run(bundle, mode, scanner_pin, tokens)
            for bundle, mode in zip(record["runs"], modes, strict=True)]
    totals = {k: sum(run[k] for run in runs) for k in
              ("events", "operations", "machines", "preparation_us", "fork_us", "grade_us")}
    require(0 < totals["fork_us"] + totals["grade_us"] <= metrics["elapsed_us"],
            "driver exceeds measurement window")
    return dict(index=index, workflow="shared" if len(modes) == 1 else "fresh",
                runs=runs, **totals, **metrics)


def replay(directory, pin=None):
    tokens, hashes, arms = set(), [], []
    with archive._directory(directory) as fd:
        frozen = archive._read(fd, "plan.json", compact=True)
        scanner = frozen["scanner_sha256"]
        plan_sha = digest(frozen)
        require(plan_sha == digest(plan(frozen["driver_sha256"], scanner)), "wrong candidate plan")
        previous = 0
        for index in range(1, len(ORDER)+1):
            record = archive._read(fd, f"arm-{index}.json", compact=True)
            hashes.append(digest(record))
            arms.append(verify_arm(record, index, scanner, tokens))
            samples = record["meter"]["samples"]
            require(previous <= samples[0][1], "host CPU counter reset")
            previous = samples[-1][1]
    actual = digest(dict(plan=plan_sha, arms=hashes))
    require(pin is None or pin == actual, "candidate recording digest mismatch")
    comparisons = {}
    for metric in ("elapsed_us", "cpu_us"):
        fresh, shared = ([a[metric] for a in arms if a["workflow"] == name] for name in ("fresh", "shared"))
        require(min(fresh+shared) > 0, "missing candidate measurement")
        comparisons[metric] = dict(fresh=fresh, shared=shared,
                                   by_block_pct=[100*(a-b)/a for a, b in zip(fresh, shared)],
                                   combined_pct=100*(sum(fresh)-sum(shared))/sum(fresh))
    return dict(sha256=actual, plan_sha256=plan_sha, arms=arms, comparisons=comparisons)


def published():
    return replay(ROOT, PIN)


def capture(directory, root, binary, scanner, pin):
    repo.ledger.private(directory, directory=True)
    e1_scale.check_endpoint()
    with archive._directory(directory) as fd:
        frozen = archive._read(fd, "plan.json", pin, compact=True)
    scanner_pin = frozen["scanner_sha256"]
    require(digest(driver_plan(binary, scanner_pin)) == pin, "driver or schedule changed")
    e1_repeat.publish(directory, "started.json", dict(plan_sha256=pin))
    tokens = set()
    for index, modes in enumerate(ORDER, 1):
        with e1_meter.Meter(root) as meter:
            runs = [repo.capture(root, binary, scanner, scanner_pin, mode=mode) for mode in modes]
        record = dict(index=index, runs=runs, meter=meter.report())
        e1_repeat.publish(directory, f"arm-{index}.json", record)
        verify_arm(record, index, scanner_pin, tokens)
    return replay(directory)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(required=True, dest="mode")
    for name in ("freeze", "live-disposable", "replay"):
        sub = modes.add_parser(name)
        sub.add_argument("directory", type=Path)
        if name != "freeze":
            sub.add_argument("pin")
        else:
            sub.add_argument("--scanner-pin", required=True)
        if name != "replay":
            sub.add_argument("--binary", type=Path, required=True)
        if name == "live-disposable":
            sub.add_argument("--root", type=Path, required=True)
            sub.add_argument("--scanner", type=Path, required=True)
    os.umask(0o077)
    args = vars(parser.parse_args())
    command = {"freeze": freeze, "live-disposable": capture, "replay": replay}[args.pop("mode")]
    result = command(**args)
    print(result if isinstance(result, str) else archive.canonical(result).decode())
