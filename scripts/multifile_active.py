"""Linux supervisor for operator loss while a ledger VM is running."""
import argparse
import ctypes
import fcntl
import multiprocessing
import os
from pathlib import Path
import signal
import time

import review_multifile as op


def worker(send, args, resume):
    def reserved(phase, marker, job):
        send.send((phase, marker, job))

    def missed(phase, head):
        raise RuntimeError("missed running VM window")

    op.capture(**args, resume=resume, reserved=reserved, checkpoint=missed)


def driver_pid(operator, job):
    # Some Linux kernels omit task/*/children. Match the direct child in the
    # reserved working directory, then wait for that exact PID after adoption.
    found = []
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if (proc/"cwd").samefile(job):
                status = (proc/"status").read_text().splitlines()
                if any(line.split() == ["PPid:", str(operator)] for line in status):
                    found.append(int(proc.name))
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    op.require(len(found) == 1, "ambiguous driver")
    return found[0]


def running(job, phase, child):
    count, _ = op.boundary(phase)
    deadline = time.monotonic()+920
    path = job/"lab.jsonl"
    while child.is_alive() and time.monotonic() < deadline:
        if path.exists():
            raw = path.read_bytes()
            if raw.count(b"\n") >= count:
                op.require(raw.endswith(b"\n") and raw.count(b"\n") == count, "missed running event")
                prefix = op.active_prefix(job, phase)
                driver = driver_pid(child.pid, job)
                return driver, raw, prefix
        time.sleep(0.003)
    raise RuntimeError("running event unavailable")


def locked(root):
    with op.repo.branch_capture.private_open(root/"native.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def wait_driver(pid):
    deadline = time.monotonic()+920
    while time.monotonic() < deadline:
        found, status = os.waitpid(pid, os.WNOHANG)
        if found:
            op.require(os.waitstatus_to_exitcode(status) == 0, "surviving driver failed")
            return
        time.sleep(0.05)
    raise RuntimeError("driver still unresolved")


def interrupt(ctx, args, resume, phase):
    receive, send = ctx.Pipe(duplex=False)
    child = ctx.Process(target=worker, args=(send, args, resume))
    child.start()
    send.close()
    with receive:
        op.require(receive.poll(60), "reservation timed out")
        observed, marker, job = receive.recv()
    op.require(observed == phase, "unexpected dispatch")
    driver, raw, prefix = running(job, phase, child)
    child.kill()
    child.join()
    unchanged = (job/"lab.jsonl").read_bytes() == raw
    busy = locked(args["root"])
    wait_driver(driver)
    op.require(child.exitcode == -signal.SIGKILL and unchanged and busy, "unconfirmed active cut")
    head = op.reconcile(**args, reservation=marker, prefix=prefix)
    # Alias the closed journal before slicing. Redaction rewrites both endpoint tokens.
    schedule = op.repo.INSPECTED if phase.endswith("-inspected") else op.repo.GRADE
    rows = op.repo.public_journal(job, schedule)[:len(raw.splitlines())]
    return head, dict(phase=phase, signal=-child.exitcode, lock_busy=busy, driver_exit=0,
                      events=len(rows), running_sha256=op.digest(rows), checkpoint=head)


def verify(directory, pin):
    result = op.replay(directory, None)
    local = op.case.run()
    with op.archive._directory(directory) as fd:
        trace = op.archive._read(fd, "active.json", compact=True)
        frozen = op.archive._read(fd, "plan.json", compact=True)
        head = op.repo.ledger.hex_value(trace["initial"], 64)
        cuts = []
        for mode in op.PAIRS:
            bundle = op.archive._read(fd, mode+".json", compact=True)
            rows = bundle["rows"]
            request = op.admit(rows, mode, frozen["scanner_sha256"], local)
            for stage, record, journal in (("inspected", dict(rows=rows, request=request), rows),
                                           ("graded", bundle, bundle["grade"])):
                phase = mode+"-"+stage
                n, role = op.boundary(phase)
                event = journal[n-1]
                op.require(event["action"] == "running" and event["details"]["role"] == role,
                           "wrong VM at interruption")
                head = op.advance(head, phase, record)
                cuts.append(dict(phase=phase, signal=9, lock_busy=True, driver_exit=0, events=n,
                                 running_sha256=op.digest(journal[:n]), checkpoint=head))
    expected = dict(schema="tomo.ledger-active.v1", initial=trace["initial"], cuts=cuts,
                    recording=result["sha256"])
    op.require(op.digest(trace) == op.digest(expected) == pin, "wrong active transcript")
    return dict(sha256=pin, phases=[cut["phase"] for cut in cuts], recording=result)


def published(baseline):
    report = verify(op.ROOT/"active", "3ac7e9e876951d0e86c46b649c4bd3e9ec36b0ee067015c8ed8516e0d60e25d9")
    for prior, recovered in zip(baseline["pairs"], report["recording"]["pairs"], strict=True):
        op.require(prior["results"] == recovered["results"]
                   and prior["handoff_sha256"] != recovered["handoff_sha256"],
                   "expected matching grades from independent forks")
    return report


def drill(directory, **kwargs):
    # Dedicated, single-threaded supervisor adopts the orphaned Rust process.
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "cannot adopt driver")
    ctx = multiprocessing.get_context("fork")
    args = dict(directory=directory, **kwargs)
    head, cuts = None, []
    for mode, stage in op.PHASES:
        phase = mode+"-"+stage
        head, cut = interrupt(ctx, args, head, phase)
        cuts.append(cut)
        op.receipt(phase, head)
    result = op.capture(**args, resume=head)
    with op.archive._directory(directory) as fd:
        initial = op.digest(op.archive._read(fd, "started.json", compact=True))
        op.archive._read(fd, "done.json", op.digest(dict(checkpoint=head, recording=result["sha256"])),
                         compact=True)
    trace = dict(schema="tomo.ledger-active.v1", initial=initial, cuts=cuts, recording=result["sha256"])
    op.publish(directory, "active.json", trace)
    return verify(directory, op.digest(trace))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(required=True, dest="mode")
    for name in ("live-disposable", "replay"):
        sub = modes.add_parser(name)
        sub.add_argument("directory", type=Path)
        sub.add_argument("pin")
        if name == "live-disposable":
            for option in ("--root", "--binary", "--scanner"):
                sub.add_argument(option, type=Path, required=True)
    args = vars(parser.parse_args())
    command = drill if args.pop("mode") == "live-disposable" else verify
    print(op.archive.canonical(command(**args)).decode())
