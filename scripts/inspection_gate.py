"""Exercise the production grading boundary on a fresh pair of Virtax inspection reports."""
import argparse
import os
from pathlib import Path

import dispatch_audit
import inspection_challenge as challenge
import review_multifile as op

repo, require = op.repo, op.require
SCHEMA = "tomo.inspection-gate.v1"
INVENTORY = ["machine", "disk", "point", "network"]
SCHEDULE = [(version, scan) for version in ("before", "writer_only", "reader_only")
            for scan in challenge.SCANS] + [("after", "both")]


def plan(driver, scanner):
    return dict(schema=SCHEMA, workload=op.plan(driver, scanner), schedule=SCHEDULE,
                grading_flag="--grade-ledger-complete")


def freeze(directory, binary, scanner_pin):
    frozen = plan(repo.live._digest(binary.read_bytes()), scanner_pin)
    directory.mkdir(mode=0o700)
    op.publish(directory, "plan.json", frozen)
    return op.digest(frozen)


def read(directory, name, pin=None):
    with op.archive._directory(directory) as fd:
        return op.archive._read(fd, name, pin, compact=True)


def candidate(rows, manifests, version, scan):
    edited, reports, changed = challenge.substitute(
        rows, scan, manifests["after"]["files"], manifests[version]["files"])
    expected = [] if version == "after" else {"1": [52], "2": [65], "both": [52, 65]}[scan]
    require(changed == expected, "wrong inspection substitution")
    return edited, dict(version=version, scan=scan, changed_events=changed, fork_sha256=op.digest(edited),
                        agree=reports[0]["files"] == reports[1]["files"])


def validate_attempt(version, scan, rejected, events):
    approved = version == "after"
    expected = None if approved else (2 if scan == "2" else 1)
    require(rejected == expected, "wrong inspection decision")
    # Every attempt is bracketed by two complete inventory sweeps. The live
    # executor itself adds one sweep before launch and two after completion.
    validate_trace(approved, events)


def validate_trace(approved, events):
    trace = INVENTORY*2
    if approved:
        trace += ["driver"]+INVENTORY*3
    require(events == trace, "unexpected dispatch trace")


def replay(directory, pin):
    frozen = read(directory, "plan.json")
    workload = frozen["workload"]
    scanner = workload["scanner_sha256"]
    require(op.digest(frozen) == op.digest(plan(workload["driver_sha256"], scanner)), "wrong gate plan")
    recording = read(directory, "gate.json")
    require(set(recording) == {"schema", "attempts", "bundle"} and recording["schema"] == SCHEMA,
            "wrong gate recording")
    bundle = recording["bundle"]
    local = op.case.run()
    pair = op.verify(bundle, "complete", scanner, local, set())
    attempts = recording["attempts"]
    require(type(attempts) is list and len(attempts) == len(SCHEDULE), "incomplete gate challenge")
    for (version, scan), attempt in zip(SCHEDULE, attempts, strict=True):
        rows, trial = candidate(bundle["rows"], workload["manifests"], version, scan)
        rejected = None
        try:
            request = op.admit(rows, "complete", scanner, local)
            require(request["handoff_sha256"] == pair["handoff_sha256"], "unbound grade")
        except repo.ledger.ManifestMismatch as exc:
            require(exc.side == "right", "wrong inspection side")
            rejected = exc.number
        events = attempt["events"]
        validate_attempt(version, scan, rejected, events)
        require(op.digest(attempt) == op.digest(dict(trial, rejected_scan=rejected, events=events,
                                                     request_published=rejected is None)), "gate evidence changed")
    actual = op.digest(dict(plan=op.digest(frozen), recording=op.digest(recording)))
    require(actual == pin, "gate recording digest mismatch")
    blocked = [a for a in attempts if a["rejected_scan"] is not None]
    boots = [r for r in bundle["grade"] if r["action"] == "boot" and r["stage"] == "receipt"]
    return dict(sha256=actual, blocked=len(blocked), agreeing_blocked=sum(a["agree"] for a in blocked),
                blocked_launches=sum(a["events"].count("driver") for a in blocked),
                approved_launches=attempts[-1]["events"].count("driver"), approved_boots=len(boots), pair=pair)


def capture(directory, root, binary, scanner, pin):
    repo.ledger.private(directory, directory=True)
    op.e1_scale.check_endpoint()
    frozen = read(directory, "plan.json", pin)
    workload = frozen["workload"]
    scanner_pin = workload["scanner_sha256"]
    require(op.digest(plan(repo.live._digest(binary.read_bytes()), scanner_pin)) == pin, "driver or plan changed")
    local = op.case.run()
    with repo.job(root, binary, scanner, scanner_pin) as (lab, driver, tool, env, lock, work):
        op.publish(directory, "started.json", dict(plan=pin))
        repo.live.execute(lab, lock, env, [driver, "--inspect-ledger-complete", tool, scanner_pin], work=work)
        rows = repo.public_journal(work, repo.INSPECTED)
        request = op.admit(rows, "complete", scanner_pin, local)
        attempts = []
        for index, (version, scan) in enumerate(SCHEDULE):
            edited, trial = candidate(rows, workload["manifests"], version, scan)
            job = work/f"grade-{index}"
            job.mkdir(mode=0o700)
            op.publish(work, f"attempt-{index}.json", trial)
            rejected = None
            with dispatch_audit.observe(driver, frozen["grading_flag"]) as events:
                require(not any(repo.live.inventory(env).values()), "lab occupied")
                try:
                    op.dispatch_grade(lab, lock, env, driver, job, dict(rows=edited, request=request),
                                      "complete", scanner_pin, local)
                except repo.ledger.ManifestMismatch as exc:
                    require(exc.side == "right", "wrong inspection side")
                    rejected = exc.number
                require(not any(repo.live.inventory(env).values()), "resources remain")
            validate_attempt(version, scan, rejected, events)
            published = (job/"request.json").exists()
            if rejected is not None:
                require(not any(job.iterdir()), "rejected attempt wrote grading files")
            else:
                require(repo.live._read_job(job/"request.json") == repo.compact(request), "changed request")
                grade = repo.public_journal(job, repo.GRADE)
            attempts.append(dict(trial, rejected_scan=rejected, events=events, request_published=published))
        require(op.digest(repo.public_journal(work, repo.INSPECTED)) == op.digest(rows), "changed inspection")
        bundle = dict(rows=rows, grade=grade)
        op.verify(bundle, "complete", scanner_pin, local, set())
        recording = dict(schema=SCHEMA, attempts=attempts, bundle=bundle)
        op.publish(directory, "gate.json", recording)
    return replay(directory, op.digest(dict(plan=pin, recording=op.digest(recording))))


def published():
    return replay(op.ROOT/"gate", "98b1952006e81932ce01f872c2daebead20b63350dca9540f647cb1018e4ec2a")


def cli(description, freeze, capture, replay):
    parser = argparse.ArgumentParser(description=description)
    modes = parser.add_subparsers(required=True, dest="mode")
    for name in ("freeze", "live-disposable", "replay"):
        sub = modes.add_parser(name)
        sub.add_argument("directory", type=Path)
        if name == "freeze":
            sub.add_argument("--scanner-pin", required=True)
        else:
            sub.add_argument("pin")
        if name != "replay":
            sub.add_argument("--binary", type=Path, required=True)
        if name == "live-disposable":
            sub.add_argument("--root", type=Path, required=True)
            sub.add_argument("--scanner", type=Path, required=True)
    os.umask(0o077)
    args = vars(parser.parse_args())
    command = {"freeze": freeze, "live-disposable": capture, "replay": replay}[args.pop("mode")]
    result = command(**args)
    print(result if isinstance(result, str) else op.archive.canonical(result).decode())


if __name__ == "__main__":
    cli(__doc__, freeze, capture, replay)
