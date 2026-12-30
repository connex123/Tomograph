"""Interrupt a two-file grading driver after one or both VM removals and reconcile the original dispatches."""
import argparse
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

import review_multifile as op
from infra.test_active_grade import check_inventory

repo, require = op.repo, op.require
SCHEMA = "tomo.ledger-driver.v1"
TWICE_PIN = "54eec1059d6ceb28623070de89196da0371a636e343a6e3b4af33fe40758cc86"
DOUBLE = "tomo.ledger-driver.v2"


def plan(driver, scanner, *, twice=False):
    if twice:
        return dict(schema=DOUBLE, workload=op.plan(driver, scanner), mode="complete",
                    pending=[18, 22], restart=[19, 23], target=["reporight", "repoleft"])
    return dict(schema=SCHEMA, workload=op.plan(driver, scanner), mode="complete",
                pending=18, restart=19, target="reporight")


def freeze(directory, binary, scanner_pin, *, twice=False):
    frozen = plan(repo.live._digest(binary.read_bytes()), scanner_pin, twice=twice)
    directory.mkdir(mode=0o700)
    op.publish(directory, "plan.json", frozen)
    return op.digest(frozen)


def read(directory, name, pin=None):
    with op.archive._directory(directory) as fd:
        return op.archive._read(fd, name, pin, compact=True)


def replay(directory, pin):
    return verify_recording(read(directory, "plan.json"), read(directory, "driver.json"), pin, op.case.run())


def verify_recording(frozen, recording, pin, local):
    """Run the same replay rules for archived data and in-memory challenges."""
    twice = frozen["schema"] == DOUBLE
    workload = frozen["workload"]
    scanner = workload["scanner_sha256"]
    require(op.digest(frozen) == op.digest(plan(workload["driver_sha256"], scanner, twice=twice)), "wrong driver plan")
    grade, rows = recording["grade"], recording["rows"]
    pair = op.verify(dict(rows=rows, grade=grade), "complete", scanner, local, set(), restart=19, again=23 if twice else None)
    require(op.digest(recording) == op.digest(evidence(rows, grade, twice=twice)), "wrong driver interruption")
    actual = op.digest(dict(plan=op.digest(frozen), recording=op.digest(recording)))
    require(actual == pin, "driver recording digest mismatch")
    return dict(sha256=actual, pair=pair, pending=frozen["pending"], receipt=frozen["restart"],
                generations=3 if twice else 2)


def published(baseline, *, twice=False):
    if twice:
        report = replay(op.ROOT/"twice", TWICE_PIN)
    else:
        report = replay(op.ROOT/"driver", "c562b554eecd4275d0f30dcb23632e2f92559ba6f930cf1af03d65eb07f374bf")
    require(report["generations"] == (3 if twice else 2), "wrong driver schedule")
    prior = next(pair for pair in baseline["pairs"] if pair["mode"] == "complete")
    recovered = report["pair"]
    require(prior["results"] == recovered["results"]
            and prior["handoff_sha256"] != recovered["handoff_sha256"]
            and prior["operations"] == recovered["operations"], "unexpected recovered grades or work")
    return report


def evidence(rows, grade, *, twice=False):
    if twice:
        return dict(schema=DOUBLE, rows=rows, grade=grade, signals=[9, 9], writers=[[1, 1], [19, 2], [23, 3]],
                    cuts=[dict(operation=n, prefix_sha256=op.digest(grade[:n]),
                               inventory=dict(machine=count, disk=2, network=0, point=0))
                          for n, count in ((18, 1), (22, 0))])
    return dict(schema=SCHEMA, rows=rows, grade=grade, signal=9, writers=[[1, 1], [19, 2]],
                prefix_sha256=op.digest(grade[:18]), inventory=dict(machine=1, disk=2, network=0, point=0))


def private_output(path):
    # Library callers may have a more permissive umask than the CLI.
    return open(path, "xb", opener=lambda name, flags: os.open(name, flags, 0o600))


def interrupt(driver, lock, job, request, *, second=False):
    flag = "--interrupt-ledger-recovery" if second else "--interrupt-ledger-complete"
    marker = b"ledger-second-pending" if second else b"ledger-removal-pending"
    log_path = job/("replacement.log" if second else "interrupt.log")
    out_path = job/("replacement.json" if second else "interrupted.json")
    # The fault build emits the marker after the SDK call returned and
    # before the missing receipt. Preserve all files on failure.
    with private_output(log_path) as log, private_output(out_path) as out:
        with subprocess.Popen([driver, flag], cwd=job, pass_fds=(lock.fileno(),),
                              stdin=subprocess.PIPE, stdout=out, stderr=log) as proc:
            proc.stdin.write(repo.compact(request))
            proc.stdin.close()
            deadline = time.monotonic()+660
            while proc.poll() is None and time.monotonic() < deadline:
                if marker in log_path.read_bytes().splitlines():
                    journal = (job/"lab.jsonl").read_bytes()
                    proc.kill()
                    require(proc.wait(timeout=10) == -signal.SIGKILL and not out.tell()
                            and journal == (job/"lab.jsonl").read_bytes(), "missed removal interruption")
                    return repo.live._digest(journal)
                time.sleep(0.02)
            if proc.poll() is None:
                proc.kill()
            raise RuntimeError("driver failed to reach removal boundary")


def preflight(job, env, request, prefix, *, first=None):
    if first is None:
        pending = repo.ledger.verify_ledger_pending(job, os.environ["VIRTAX_API"])
    else:
        pending = repo.ledger.verify_ledger_second(job, os.environ["VIRTAX_API"])
        original = b"".join((job/"lab.jsonl").read_bytes().splitlines(keepends=True)[:18])
        require(repo.live._digest(original) == first, "first journal prefix changed")
        read(job, "cleanup.json", op.digest(dict(prefix=first, request=op.digest(request))))
    require(repo.live._digest((job/"lab.jsonl").read_bytes()) == prefix, "changed interrupted journal")
    require(repo.live._read_job(job/"request.json") == repo.compact(request), "wrong grading request")
    for side, trial in zip(op.SIDES, repo.trials(pending, "repo_grade"), strict=True):
        require(trial["handoff_sha256"] == request["handoff_sha256"]
                and trial["source_sha256"] == request[side], "wrong interrupted grade")
    wanted = dict(machine=[pending[5]["details"]["machine"]],
                  disk=sorted(pending[i]["details"]["disk"] for i in (2, 9)), point=[], network=[])
    prior = dict(wanted, machine=sorted(wanted["machine"]+[pending[12]["details"]["machine"]]))
    if first is not None:
        # The first target must remain absent even during propagation of the second removal.
        prior, wanted = wanted, dict(wanted, machine=[])
    check_inventory(env, wanted, prior, running=True)
    return pending


def recover(job, driver, lock, env, request, prefix, *, first=None):
    pending = preflight(job, env, request, prefix, first=first)
    flag = "--recover-ledger-complete" if first is None else "--recover-ledger-second"
    expected_writers = [(1, 1), (19, 2)] if first is None else [(1, 1), (19, 2), (23, 3)]
    payload = dict(request, token=pending[0]["details"]["run_token"])
    op.publish(job, "cleanup.json" if first is None else "finish.json", dict(prefix=prefix, request=op.digest(request)))
    with private_output(job/"report.json") as out, private_output(job/"cleanup.log") as log:
        subprocess.run([driver, flag], cwd=job, pass_fds=(lock.fileno(),),
                       input=repo.compact(payload), stdout=out, stderr=log, timeout=360, check=True)
    for _ in range(2):
        require(not any(repo.live.inventory(env).values()), "resources remain")
    counts, grade, writers = repo.ledger.verify_writers(job)
    require(counts == dict(repo.GRADE, generations=len(expected_writers)) and writers == expected_writers
            and op.digest(grade[:len(pending)]) == op.digest(pending), "unexpected cleanup history")
    expected = dict(schema="tomo.repo-grade.v1", inventory_empty=True, trials=repo.trials(grade, "repo_grade"))
    repo.ledger.private(job/"report.json")
    report = json.loads(repo.read_file(job/"report.json", 16384), object_pairs_hook=repo.ledger.unique)
    require(op.digest(report) == op.digest(expected), "cleanup report disagrees with journal")
    return repo.branch.public_rows(grade)


def capture(directory, root, binary, scanner, pin, *, resume=None):
    repo.ledger.private(directory, directory=True)
    op.e1_scale.check_endpoint()
    frozen = read(directory, "plan.json", pin)
    twice = frozen["schema"] == DOUBLE
    scanner_pin = frozen["workload"]["scanner_sha256"]
    require(op.digest(plan(repo.live._digest(binary.read_bytes()), scanner_pin, twice=twice)) == pin, "wrong driver plan")
    local = op.case.run()
    with repo.job(root, binary, scanner, scanner_pin) as (lab, driver, tool, env, lock, work):
        start = dict(plan=pin, lab=op.identity(lab), directory=op.identity(directory))
        if resume is None:
            require(not (directory/"started.json").exists(), "duplicate experiment")
            op.publish(directory, "started.json", dict(start, work=work.name))
            repo.live.execute(lab, lock, env, [driver, "--inspect-ledger-complete", tool, scanner_pin], work=work)
        else:
            name = read(directory, "started.json")["work"]
            require(re.fullmatch(r"repo-fork-[a-z0-9_]+", name), "invalid work directory")
            work = lab/name
        read(directory, "started.json", op.digest(dict(start, work=work.name)))
        rows = repo.public_journal(work, repo.INSPECTED)
        request = op.admit(rows, "complete", scanner_pin, local)
        job = work/"grade"
        binding = dict(start, work=work.name, request=request, inspection=op.digest(rows))
        if resume is None:
            job.mkdir(mode=0o700)
            op.publish(job, "request.json", request)
            require(not any(repo.live.inventory(env).values()), "lab occupied")
            prefix = interrupt(driver, lock, job, request)
            cut = dict(binding, prefix=prefix)
            op.publish(directory, "pending.json", cut)
            resume = op.digest(cut)
            print("pending", resume, file=sys.stderr, flush=True)
        cut = read(directory, "pending.json")
        require(op.digest(cut) == op.digest(dict(binding, prefix=cut["prefix"])), "wrong interrupted job")
        first = None
        prefix = cut["prefix"]
        if twice and not (directory/"second.json").exists():
            require(resume == op.digest(cut), "wrong first checkpoint")
            pending = preflight(job, env, request, prefix)
            op.publish(job, "cleanup.json", dict(prefix=prefix, request=op.digest(request)))
            payload = dict(request, token=pending[0]["details"]["run_token"])
            second = dict(previous=resume, prefix=interrupt(driver, lock, job, payload, second=True))
            op.publish(directory, "second.json", second)
            resume = op.digest(second)
            print("second", resume, file=sys.stderr, flush=True)
        if twice:
            second = read(directory, "second.json", repo.ledger.hex_value(resume, 64))
            require(second == dict(previous=op.digest(cut), prefix=second["prefix"]), "wrong second checkpoint")
            first, prefix = prefix, second["prefix"]
        else:
            require(resume == op.digest(cut), "wrong first checkpoint")
        reservation = "finish.json" if twice else "cleanup.json"
        require(not (job/reservation).exists(), "duplicate cleanup reservation")
        grade = recover(job, driver, lock, env, request, prefix, first=first)
        require(op.digest(repo.public_journal(work, repo.INSPECTED)) == op.digest(rows), "changed inspection")
        recording = evidence(rows, grade, twice=twice)
        op.verify(dict(rows=rows, grade=grade), "complete", scanner_pin, local, set(), restart=19, again=23 if twice else None)
        op.publish(directory, "driver.json", recording)
        return replay(directory, op.digest(dict(plan=pin, recording=op.digest(recording))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(required=True, dest="mode")
    for name in ("freeze", "live-disposable", "replay"):
        sub = modes.add_parser(name)
        sub.add_argument("directory", type=Path)
        if name == "freeze":
            sub.add_argument("--twice", action="store_true", help="also interrupt the first replacement")
            sub.add_argument("--scanner-pin", required=True)
        else:
            sub.add_argument("pin")
        if name != "replay":
            sub.add_argument("--binary", type=Path, required=True)
        if name == "live-disposable":
            sub.add_argument("--resume", help="latest external digest, only before the next reservation")
            sub.add_argument("--root", type=Path, required=True)
            sub.add_argument("--scanner", type=Path, required=True)
    os.umask(0o077)
    args = vars(parser.parse_args())
    command = {"freeze": freeze, "live-disposable": capture, "replay": replay}[args.pop("mode")]
    result = command(**args)
    print(result if isinstance(result, str) else op.archive.canonical(result).decode())
