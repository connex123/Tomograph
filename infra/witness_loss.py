"""Fresh witnesses recover from disk after the previous lab lock holder dies."""
import ctypes
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from epoch_supervisor import MODES, check_lock
from orphan_writer import BUSY, PR_SET_CHILD_SUBREAPER, witness
from pending_loss import counter
from reply_loss import interrupt
from supervisor_loss import anchor, encode, pending, require, reserve


def acquire():
    # Never create a missing lock or wait behind a different lab campaign.
    fd = os.open(Path(os.environ["LAB_ROOT"])/"native.lock", os.O_RDWR | os.O_NOFOLLOW)
    if fd != 9:
        os.dup2(fd, 9)
        os.close(fd)
    try:
        fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(BUSY)
    check_lock()


def identity(binary, initial=False):
    check_lock()
    lock = os.fstat(9)
    pin, target, _ = anchor(binary)
    data = encode([pin, lock.st_dev, lock.st_ino, Path("/proc/sys/kernel/random/boot_id").read_text()])
    if initial:
        reserve("owner.pin", data)
        Path("attempts.jsonl").touch(exist_ok=False)
        reserve("supervisor.intent", b"tomo.supervisor.v1\n")
    require(Path("owner.pin").read_bytes() == data, "changed lab identity")
    return pin, target


def owner(binary, initial, gate=None):
    if not initial:
        acquire()
    check_lock()
    locked = time.monotonic_ns()
    if gate:
        gate()
    pin, target = identity(binary, initial)
    mode = pending(pin, target)
    require(initial == (mode == "hibernate"), "unexpected initial reservation")
    attempts = [json.loads(row) for row in Path("attempts.jsonl").read_bytes().splitlines()]
    require([a["action"] for a in attempts] == list(MODES[:MODES.index(mode)])
            and all(a["machine"] == 1 for a in attempts), "dispatch history disagrees with reservations")
    counter(target, mode+".counter")
    require(ctypes.CDLL(None).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) == 0, "subreaper unavailable")
    script = str(Path(__file__).with_name("reply_loss.py"))
    writer, parent = witness(binary, pin, mode, script, interrupt)
    check_lock()
    # Test another independent open after all descendants have exited.
    probe = subprocess.run([sys.executable, __file__, str(binary), "--probe"],
                           stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    require(probe.returncode == BUSY and not probe.stdout and not probe.stderr, "lock not exclusive")
    event = dict(mode=mode, locked_ns=locked, source="inherited" if initial else "reopened",
                 blocked_ns=time.monotonic_ns())
    print(encode([writer, parent, event]).decode(), flush=True)
    if mode != "recover":
        os.kill(os.getpid(), signal.SIGKILL)


def single(binary, first):
    command = [sys.executable, __file__, str(binary), "--initial" if first else "--owner"]
    launch = time.monotonic_ns()
    # No phase, CLI status, pin, or measurement is passed to replacements.
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          pass_fds=(9,) if first else ()) as process:
        if first:
            os.close(9)
        try:
            raw, _ = process.communicate(timeout=600)
        except subprocess.TimeoutExpired:
            process.kill()
            raise
        end = time.monotonic_ns()
        return raw, launch, end, process.returncode


def measure(binary, race=None, *, delayed=None):
    check_lock()
    writers, parents, owners, races = [], [], [], []
    schedule = None
    for index, expected in enumerate(MODES):
        if index and delayed:
            if index == 1:
                replacements, schedule = delayed(binary)
            raw, launch, end, status = replacements[index-1]
        elif index and race:
            raw, launch, end, status, evidence = race(binary)
            races.append(evidence)
        else:
            raw, launch, end, status = single(binary, index == 0)
        require(status == (0 if expected == "recover" else -signal.SIGKILL), "unexpected witness exit")
        writer, parent, event = json.loads(raw)
        require(event["mode"] == expected, "wrong reconstructed operation")
        owners.append(dict(event, launch_ns=launch, exit_ns=end, status=status))
        writers.append(writer)
        parents.append(parent)
    acquire()
    identity(binary)
    reserve("supervisor.json", encode(dict(schema="tomo.supervisor.v1", writers=writers)))
    reserve("lifetimes.json", encode(parents))
    reserve("owners.json", encode(owners))
    if race:
        reserve("races.json", encode(races))
    if schedule is not None:
        reserve("schedule.json", encode(schedule))


if __name__ == "__main__":
    os.umask(0o077)
    executable = Path(sys.argv[1])
    args = sys.argv[2:]
    if not args:
        measure(executable)
    elif args == ["--check"]:
        identity(executable)
    elif args == ["--probe"]:
        acquire()
    else:
        require(args in (["--initial"], ["--owner"]), "unknown witness option")
        owner(executable, args == ["--initial"])
