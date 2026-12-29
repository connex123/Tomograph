"""Interrupt a two-file grading driver after a VM removal and reconcile its original dispatch."""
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


def plan(driver, scanner):
    return dict(schema=SCHEMA, workload=op.plan(driver, scanner), mode="complete",
                pending=18, restart=19, target="reporight")


def freeze(directory, binary, scanner_pin):
    frozen = plan(repo.live._digest(binary.read_bytes()), scanner_pin)
    directory.mkdir(mode=0o700)
    op.publish(directory, "plan.json", frozen)
    return op.digest(frozen)


def read(directory, name, pin=None):
    with op.archive._directory(directory) as fd:
        return op.archive._read(fd, name, pin, compact=True)


def replay(directory, pin):
    frozen = read(directory, "plan.json")
    workload = frozen["workload"]
    scanner = workload["scanner_sha256"]
    require(op.digest(frozen) == op.digest(plan(workload["driver_sha256"], scanner)), "wrong driver plan")
    recording = read(directory, "driver.json")
    grade, rows = recording["grade"], recording["rows"]
    pair = op.verify(dict(rows=rows, grade=grade), "complete", scanner, op.case.run(), set(), restart=19)
    require(op.digest(recording) == op.digest(evidence(rows, grade)), "wrong driver interruption")
    actual = op.digest(dict(plan=op.digest(frozen), recording=op.digest(recording)))
    require(actual == pin, "driver recording digest mismatch")
    return dict(sha256=actual, pair=pair, pending=18, receipt=19, generations=2)


def published(baseline):
    report = replay(op.ROOT/"driver", "c562b554eecd4275d0f30dcb23632e2f92559ba6f930cf1af03d65eb07f374bf")
    prior = next(pair for pair in baseline["pairs"] if pair["mode"] == "complete")
    recovered = report["pair"]
    require(prior["results"] == recovered["results"]
            and prior["handoff_sha256"] != recovered["handoff_sha256"]
            and prior["operations"] == recovered["operations"], "unexpected recovered grades or work")
    return report


def evidence(rows, grade):
    return dict(schema=SCHEMA, rows=rows, grade=grade, signal=9, writers=[[1, 1], [19, 2]],
                prefix_sha256=op.digest(grade[:18]), inventory=dict(machine=1, disk=2, network=0, point=0))


def interrupt(driver, lock, job, request):
    # The fault build emits the marker after the SDK call returned and
    # before the missing receipt. Preserve all files on failure.
    with (job/"interrupt.log").open("xb") as log, (job/"interrupted.json").open("xb") as out:
        with subprocess.Popen([driver, "--interrupt-ledger-complete"], cwd=job, pass_fds=(lock.fileno(),),
                              stdin=subprocess.PIPE, stdout=out, stderr=log) as proc:
            proc.stdin.write(repo.compact(request))
            proc.stdin.close()
            deadline = time.monotonic()+660
            while proc.poll() is None and time.monotonic() < deadline:
                if b"ledger-removal-pending" in (job/"interrupt.log").read_bytes().splitlines():
                    journal = (job/"lab.jsonl").read_bytes()
                    proc.kill()
                    require(proc.wait(timeout=10) == -signal.SIGKILL and not out.tell()
                            and journal == (job/"lab.jsonl").read_bytes(), "missed removal interruption")
                    return repo.live._digest(journal)
                time.sleep(0.02)
            if proc.poll() is None:
                proc.kill()
            raise RuntimeError("driver failed to reach removal boundary")


def preflight(job, env, request, prefix):
    pending = repo.ledger.verify_ledger_pending(job, os.environ["VIRTAX_API"])
    require(repo.live._digest((job/"lab.jsonl").read_bytes()) == prefix, "changed interrupted journal")
    require(repo.live._read_job(job/"request.json") == repo.compact(request), "wrong grading request")
    for side, trial in zip(op.SIDES, repo.trials(pending, "repo_grade"), strict=True):
        require(trial["handoff_sha256"] == request["handoff_sha256"]
                and trial["source_sha256"] == request[side], "wrong interrupted grade")
    wanted = dict(machine=[pending[5]["details"]["machine"]],
                  disk=sorted(pending[i]["details"]["disk"] for i in (2, 9)), point=[], network=[])
    prior = dict(wanted, machine=sorted(wanted["machine"]+[pending[12]["details"]["machine"]]))
    check_inventory(env, wanted, prior, running=True)
    return pending


def recover(job, driver, lock, env, request, prefix):
    pending = preflight(job, env, request, prefix)
    payload = dict(request, token=pending[0]["details"]["run_token"])
    # A second uncertain failure needs separate investigation.
    op.publish(job, "cleanup.json", dict(prefix=prefix, request=op.digest(request)))
    with (job/"report.json").open("xb") as out, (job/"cleanup.log").open("xb") as log:
        subprocess.run([driver, "--recover-ledger-complete"], cwd=job, pass_fds=(lock.fileno(),),
                       input=repo.compact(payload), stdout=out, stderr=log, timeout=360, check=True)
    for _ in range(2):
        require(not any(repo.live.inventory(env).values()), "resources remain")
    counts, grade, writers = repo.ledger.verify_writers(job)
    require(counts == dict(repo.GRADE, generations=2) and writers == [(1, 1), (19, 2)]
            and op.digest(grade[:18]) == op.digest(pending), "unexpected cleanup history")
    expected = dict(schema="tomo.repo-grade.v1", inventory_empty=True, trials=repo.trials(grade, "repo_grade"))
    repo.ledger.private(job/"report.json")
    report = json.loads(repo.read_file(job/"report.json", 16384), object_pairs_hook=repo.ledger.unique)
    require(op.digest(report) == op.digest(expected), "cleanup report disagrees with journal")
    return repo.branch.public_rows(grade)


def capture(directory, root, binary, scanner, pin, *, resume=None):
    repo.ledger.private(directory, directory=True)
    op.e1_scale.check_endpoint()
    frozen = read(directory, "plan.json", pin)
    scanner_pin = frozen["workload"]["scanner_sha256"]
    require(op.digest(plan(repo.live._digest(binary.read_bytes()), scanner_pin)) == pin, "wrong driver plan")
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
        cut = read(directory, "pending.json", repo.ledger.hex_value(resume, 64))
        require(op.digest(cut) == op.digest(dict(binding, prefix=cut["prefix"])), "wrong interrupted job")
        require(not (job/"cleanup.json").exists(), "cleanup already reserved")
        grade = recover(job, driver, lock, env, request, cut["prefix"])
        require(op.digest(repo.public_journal(work, repo.INSPECTED)) == op.digest(rows), "changed inspection")
        recording = evidence(rows, grade)
        op.verify(dict(rows=rows, grade=grade), "complete", scanner_pin, local, set(), restart=19)
        op.publish(directory, "driver.json", recording)
        return replay(directory, op.digest(dict(plan=pin, recording=op.digest(recording))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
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
            sub.add_argument("--resume", help="external pending digest, only before cleanup reservation")
            sub.add_argument("--root", type=Path, required=True)
            sub.add_argument("--scanner", type=Path, required=True)
    os.umask(0o077)
    args = vars(parser.parse_args())
    command = {"freeze": freeze, "live-disposable": capture, "replay": replay}[args.pop("mode")]
    result = command(**args)
    print(result if isinstance(result, str) else op.archive.canonical(result).decode())
