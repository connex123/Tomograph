"""Compare two complete candidate reviews with one shared, independently graded fork."""
import argparse
import hashlib
import os
import platform
from pathlib import Path

import e1_archive as archive
import e1_meter
import e1_repeat
import e1_scale
import matched_operator
import matched_verify
import review_repo_fork as repo

require, digest = repo.require, e1_repeat.digest
# Reverse the workflows and the two fresh submissions in the second block.
ORDER = (("mask", "repair"), ("shared",), ("shared",), ("repair", "mask"))
# Cross both grade orders with both workflow orders. The final two
# blocks swap grade order relative to the first two, keeping ABBA twice.
BALANCED_ORDER = ORDER + (("repair", "mask"), ("shared",), ("shared",), ("mask", "repair"))
SOURCES = repo.VERSIONS
ROOT = Path(__file__).resolve().parents[1]/"docs/runs/e1/candidates"
PIN = "1f14c6321594abfac82eb180421110e7a86bbfe8a85e5c5e41510ee180e5132a"


MATCHED_ROOT = ROOT.parent/"matched"
MATCHED_PIN = "eaedba6bf12bfa631c82495bc1649b670d048f46a0dec09ac764a11b96fad9d9"


def schedule(balanced):
    return BALANCED_ORDER if balanced else ORDER


def grade_order(index, mode, *, balanced=False):
    if mode != "shared":
        return (mode,)
    # The other arm in this block defines the order of both clean jobs.
    start = 2 * ((index-1)//2)
    return next(modes for modes in schedule(balanced)[start:start+2] if len(modes) == 2)


def host_profile():
    return dict(architecture=platform.machine(), kernel=platform.release(),
                cpus=os.cpu_count(), ticks_per_second=os.sysconf("SC_CLK_TCK"))


def plan(driver, scanner, *, matched=False, balanced=False, host=None):
    order = schedule(balanced)
    frozen = dict(schema="tomo.candidates.v1", order=order, sources=SOURCES,
                driver_sha256=repo.ledger.hex_value(driver, 64),
                scanner_sha256=repo.ledger.hex_value(scanner, 64),
                image=repo.ledger.GRADE_IMAGE, sampling_ns=e1_meter.INTERVAL_NS,
                before=repo.repo_case.BEFORE, mask=repo.ledger.REPO_MASK, after=repo.repo_case.AFTER)
    if matched or balanced:
        frozen.update(schema="tomo.candidates.matched.v1",
                      grades=[[grade_order(i, mode, balanced=balanced) for mode in modes]
                              for i, modes in enumerate(order, 1)])
    if balanced:
        require(type(host) is dict and set(host) == {"architecture", "kernel", "cpus", "ticks_per_second"}
                and all(type(host[k]) is int and host[k] > 0 for k in ("cpus", "ticks_per_second"))
                and all(type(host[k]) is str and host[k] for k in ("architecture", "kernel")),
                "invalid host profile")
        frozen.update(schema="tomo.candidates.balanced.v1", host=host,
                      primary="elapsed_us", secondary="cpu_us", required_blocks=4)
    return frozen


def driver_plan(binary, scanner_pin, *, matched=False, balanced=False):
    return plan(hashlib.sha256(binary.read_bytes()).hexdigest(), scanner_pin, matched=matched,
                balanced=balanced, host=host_profile() if balanced else None)


def freeze(directory, binary, scanner_pin, *, matched=False, balanced=False):
    frozen = driver_plan(binary, scanner_pin, matched=matched, balanced=balanced)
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


def verify_matched(bundle, mode, scanner_pin, tokens, order):
    require(set(bundle) == {"rows", "grades"}, "incomplete matched review")
    rows, grades = bundle["rows"], bundle["grades"]
    result = matched_verify.check(rows, grades, scanner_pin, mode, order)
    for journal in (rows, *grades):
        token = journal[0]["details"]["run_token"]
        require(token not in tokens, "repeated candidate journal")
        tokens.add(token)
    return result


def verify_arm(record, index, scanner_pin, tokens, *, matched=False, balanced=False):
    modes = schedule(balanced)[index-1]
    require(set(record) == {"index", "runs", "meter"} and type(record["index"]) is int
            and record["index"] == index and type(record["runs"]) is list
            and len(record["runs"]) == len(modes), "wrong candidate slot")
    metrics = e1_meter.validate(record["meter"])
    runs = []
    for bundle, mode in zip(record["runs"], modes, strict=True):
        if matched or balanced:
            order = grade_order(index, mode, balanced=balanced)
            runs.append(verify_matched(bundle, mode, scanner_pin, tokens, order))
        else:
            runs.append(verify_run(bundle, mode, scanner_pin, tokens))
    totals = {k: sum(run[k] for run in runs) for k in
              ("events", "operations", "machines", "preparation_us", "fork_us", "grade_us")}
    require(0 < totals["fork_us"] + totals["grade_us"] <= metrics["elapsed_us"],
            "driver exceeds measurement window")
    return dict(index=index, workflow="shared" if len(modes) == 1 else "fresh",
                runs=runs, **totals, **metrics)


def check_meter(record, previous, host):
    meter = record["meter"]
    samples = meter["samples"]
    require(previous <= samples[0][1], "host CPU counter reset")
    if host is not None:
        require(meter["ticks_per_second"] == host["ticks_per_second"], "host tick rate changed")
        require(meter["cpu_us"] > 0, "missing candidate measurement")
    return samples[-1][1]


def paired_blocks(arms):
    blocks = []
    for i in range(0, len(arms), 2):
        pair = arms[i:i+2]
        fresh, shared = sorted(pair, key=lambda a: a["workflow"])
        names = [outcome["candidate"] for run in fresh["runs"] for outcome in run["outcomes"]]
        require(names == [o["candidate"] for o in shared["runs"][0]["outcomes"]],
                "grade order differs within block")
        blocks.append(dict(block=i//2+1, first=pair[0]["workflow"], candidates=names,
                           elapsed_saved_us=fresh["elapsed_us"]-shared["elapsed_us"],
                           cpu_saved_us=fresh["cpu_us"]-shared["cpu_us"]))
    require(len(blocks) == len({(b["first"], b["candidates"][0]) for b in blocks}) == 4,
            "incomplete order crossing")
    return blocks


def replay(directory, pin=None, *, matched=False, balanced=False):
    tokens, hashes, arms = set(), [], []
    with archive._directory(directory) as fd:
        frozen = archive._read(fd, "plan.json", compact=True)
        scanner = frozen["scanner_sha256"]
        plan_sha = digest(frozen)
        host = frozen.get("host") if balanced else None
        expected = plan(frozen["driver_sha256"], scanner, matched=matched, balanced=balanced, host=host)
        require(plan_sha == digest(expected), "wrong candidate plan")
        if balanced:
            started = archive._read(fd, "started.json", compact=True)
            require(started == {"plan_sha256": plan_sha}, "wrong start receipt")
            files = {"plan.json", "started.json"}
            for index in range(1, len(BALANCED_ORDER)+1):
                intent = f"intent-{index}.json"
                files.update((intent, f"arm-{index}.json"))
                receipt = archive._read(fd, intent, compact=True)
                require(digest(receipt) == digest(dict(plan_sha256=plan_sha, index=index)),
                        "wrong arm intent")
            require(set(os.listdir(fd)) == files, "incomplete or unexpected balanced evidence")
        previous = 0
        for index in range(1, len(schedule(balanced))+1):
            record = archive._read(fd, f"arm-{index}.json", compact=True)
            hashes.append(digest(record))
            arms.append(verify_arm(record, index, scanner, tokens, matched=matched, balanced=balanced))
            previous = check_meter(record, previous, host)
    actual = digest(dict(plan=plan_sha, arms=hashes))
    require(pin is None or pin == actual, "candidate recording digest mismatch")
    comparisons = {}
    for metric in ("elapsed_us", "cpu_us"):
        fresh, shared = ([a[metric] for a in arms if a["workflow"] == name] for name in ("fresh", "shared"))
        require(min(fresh+shared) > 0, "missing candidate measurement")
        comparisons[metric] = dict(fresh=fresh, shared=shared,
                                   by_block_pct=[100*(a-b)/a for a, b in zip(fresh, shared)],
                                   combined_pct=100*(sum(fresh)-sum(shared))/sum(fresh))
    report = dict(sha256=actual, plan_sha256=plan_sha, arms=arms, comparisons=comparisons)
    if balanced:
        report["blocks"] = paired_blocks(arms)
    return report


def published_matched():
    return replay(MATCHED_ROOT, MATCHED_PIN, matched=True)


def published():
    return replay(ROOT, PIN)


def capture(directory, root, binary, scanner, pin, *, matched=False, balanced=False):
    repo.ledger.private(directory, directory=True)
    e1_scale.check_endpoint()
    with archive._directory(directory) as fd:
        frozen = archive._read(fd, "plan.json", pin, compact=True)
        if balanced:
            require(set(os.listdir(fd)) == {"plan.json"}, "duplicate or unexpected pilot files")
    scanner_pin = frozen["scanner_sha256"]

    def check_inputs():
        current = driver_plan(binary, scanner_pin, matched=matched, balanced=balanced)
        require(digest(current) == pin, "driver, host profile or schedule changed")

    check_inputs()
    e1_repeat.publish(directory, "started.json", dict(plan_sha256=pin))
    tokens = set()
    previous = 0
    host = frozen.get("host")
    for index, modes in enumerate(schedule(balanced), 1):
        if balanced:
            if index > 1:
                check_inputs()
            e1_repeat.publish(directory, f"intent-{index}.json", dict(plan_sha256=pin, index=index))
        with e1_meter.Meter(root) as meter:
            if matched or balanced:
                runs = [matched_operator.capture(root, binary, scanner, scanner_pin, mode=mode,
                                                 order=grade_order(index, mode, balanced=balanced))
                        for mode in modes]
            else:
                runs = [repo.capture(root, binary, scanner, scanner_pin, mode=mode) for mode in modes]
        if balanced:
            check_inputs()
        record = dict(index=index, runs=runs, meter=meter.report())
        e1_repeat.publish(directory, f"arm-{index}.json", record)
        verify_arm(record, index, scanner_pin, tokens, matched=matched, balanced=balanced)
        previous = check_meter(record, previous, host)
    return replay(directory, matched=matched, balanced=balanced)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(required=True, dest="mode")
    for name in ("freeze", "live-disposable", "replay"):
        sub = modes.add_parser(name)
        sub.add_argument("directory", type=Path)
        design = sub.add_mutually_exclusive_group()
        design.add_argument("--balanced", action="store_true",
                            help="cross workflow and grade order in four matched blocks")
        design.add_argument("--matched", action="store_true",
                            help="grade a clean baseline alongside each candidate in both workflows")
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
