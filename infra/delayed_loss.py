"""Pause one early replacement while two others compete without a winner gate."""
from contextlib import ExitStack
import os
from pathlib import Path
import signal
import sys
import time

from orphan_writer import BUSY, line
from race_loss import calls, start
from supervisor_loss import require
from witness_loss import identity, measure


def stop(proc):
    if proc.poll() is None:
        proc.kill()
    proc.wait(timeout=10)
    proc.stdin.close()
    proc.stdout.close()


def launch(stack, binary, barrier):
    item = start(binary, barrier, gated=False)
    proc, _, event = item
    stack.callback(stop, proc)
    event["ready_ns"] = int(line(proc.stdout, 10))
    return item


def outcome(item):
    proc, _, event = item
    role, stamp = line(proc.stdout, 10).split()
    event["try_ns"] = int(stamp)
    return role


def finish(item, status):
    proc, path, event = item
    raw, _ = proc.communicate(timeout=10 if status == BUSY else 600)
    end = time.monotonic_ns()
    require(proc.returncode == status, "unexpected contender exit")
    event.update(status=status, calls=calls(path, event))
    if status == BUSY:
        require(not raw and not event["calls"], "busy contender touched provider")
    else:
        require(event["calls"], "missing owner calls")
    return raw, event["launch_ns"], end, status


def delayed(binary):
    with ExitStack() as stack:
        early, resume = os.pipe()
        shared, release = os.pipe()
        for fd in (early, resume, shared, release):
            stack.callback(os.close, fd)
        late = launch(stack, binary, early)
        pair = [launch(stack, binary, shared) for _ in range(2)]
        released = time.monotonic_ns()
        require(os.write(release, b"RR") == 2, "incomplete release")
        # Neither winner receives a proceed message. This driver only
        # observes the outcomes and controls the delayed process's start.
        roles = [outcome(item) for item in pair]
        require(sorted(roles) == ["busy", "locked"], "expected a single owner")
        _, _, exited, _ = finish(pair[roles.index("busy")], BUSY)
        fast = finish(pair[roles.index("locked")], -signal.SIGKILL)
        require(fast[0] and not calls(late[1], late[2]), "premature delayed recovery")
        resumed = time.monotonic_ns()
        require(os.write(resume, b"R") == 1 and outcome(late) == "locked", "late ownership failed")
        final = finish(late, 0)
        schedule = dict(release_ns=released, loser_exit_ns=exited, resume_ns=resumed,
                        contenders=[item[2] for item in (*pair, late)])
        return (fast, final), schedule


if __name__ == "__main__":
    os.umask(0o077)
    executable = Path(sys.argv[1])
    if sys.argv[2:] == ["--check"]:
        identity(executable)
    else:
        require(len(sys.argv) == 2, "unexpected delayed option")
        measure(executable, delayed=delayed)
