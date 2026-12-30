"""Linux lab drill. Lose the supervisor while its writer still owns dispatch."""
import ctypes
import fcntl
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import time

from epoch_supervisor import MODES, check_lock
from supervisor_loss import anchor, encode, prepare, require, reserve

BUSY = 75
PR_SET_CHILD_SUBREAPER = 36


def supervisor(binary, pin, *, cli=None):
    check_lock()
    # Each contender independently opens the directory. Descendants inherit
    # this open file description. An explicit unlock would release it for all.
    lease = os.open(".", os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return BUSY
    mode, confirmation = prepare(binary, pin)
    print(encode([mode, confirmation, time.monotonic_ns()]).decode(), flush=True)
    env = os.environ.copy()
    env.pop("TOMO_ORPHAN_GATE", None)
    env.pop("TOMO_CLI_CUT", None)
    if cli is None:
        env["TOMO_ORPHAN_GATE"] = "1"
    else:
        env["TOMO_CLI_CUT"] = cli
    with open(mode+".stderr", "xb") as log:
        child = subprocess.Popen([binary, mode], pass_fds=(9, lease), stderr=log,
                                 stdout=subprocess.PIPE if mode == "recover" else None,
                                 env=env)
    if mode == "recover":
        with child.stdout:
            require(line(child.stdout, 230) == "RECOVERED", "recovery failed")
            marked = time.monotonic_ns()
    status = child.wait(timeout=10) if mode == "recover" else child.wait()
    if mode == "recover" and status == 0:
        print(marked, time.monotonic_ns(), flush=True)
    return status


def line(stream, timeout):
    deadline = time.monotonic()+timeout
    data = bytearray()
    while len(data) < 1024:
        require(select.select([stream], [], [], max(0, deadline-time.monotonic()))[0], "marker timeout")
        byte = os.read(stream.fileno(), 1)
        require(byte, "unexpected EOF")
        if byte == b"\n":
            return data.decode("ascii")
        data.extend(byte)
    raise ValueError("oversized marker")


def blocked(command, handle):
    result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, pass_fds=(9,), timeout=10)
    require(result.returncode == BUSY and not result.stdout and not result.stderr, "unexpected takeover")
    require(not select.select([handle], [], [], 0)[0], "orphan exited during contention")
    return time.monotonic_ns()


def terminate(pid, handle):
    if not select.select([handle], [], [], 0)[0]:
        signal.pidfd_send_signal(handle, signal.SIGKILL)
    require(select.select([handle], [], [], 10)[0], "writer did not exit")
    _, status = os.waitpid(pid, 0)
    require(os.waitstatus_to_exitcode(status) == -signal.SIGKILL, "writer exit mismatch")
    return time.monotonic_ns()


def interrupt(child, mode, marker, command):
    ready = time.monotonic_ns()
    label, action, raw_pid = marker.split()
    require((label, action) == ("READY", mode), "writer missed gate")
    pid = int(raw_pid)
    require(pid > 1 and os.getpgid(pid) == child.pid and pid != child.pid, "writer outside drill")
    handle = os.pidfd_open(pid)
    try:
        child.kill()
        status = child.wait(timeout=10)
        ended = time.monotonic_ns()
        require(status == -signal.SIGKILL and os.waitpid(pid, os.WNOHANG) == (0, 0),
                "orphan not adopted alive")
        try:
            denials = [blocked(command, handle)]
            release = time.monotonic_ns()
            child.stdin.write(b"G")
            child.stdin.flush()
            require(line(child.stdout, 130) == "DISPATCHED "+mode, "dispatch failed")
            marked = time.monotonic_ns()
            denials.append(blocked(command, handle))
        finally:
            finished = terminate(pid, handle)
    finally:
        os.close(handle)
    return (dict(marker_ns=marked, exit_ns=finished, status=-9),
            dict(exit_ns=ended, status=status, ready_ns=ready, release_ns=release, blocked_ns=denials))


def witness(binary, pin, expected, script, cut):
    command = [sys.executable, script, str(binary), pin]
    launch = time.monotonic_ns()
    with open(expected+".supervisor.log", "xb") as log:
        child = subprocess.Popen(command, pass_fds=(9,), start_new_session=True, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=log)
    with child.stdin, child.stdout:
        try:
            mode, confirmation, started = json.loads(line(child.stdout, 220))
            require(mode == expected, "wrong recovery step")
            marker = line(child.stdout, 240)
            if mode == "recover":
                marked, finished = map(int, marker.split())
                require(child.wait(timeout=10) == 0, "recovery supervisor failed")
                writer = dict(marker_ns=marked, exit_ns=finished, status=0)
                parent = dict(exit_ns=time.monotonic_ns(), status=0)
                if cut is interrupt:
                    parent.update(ready_ns=None, release_ns=None, blocked_ns=[])
                else:
                    parent.update(cli=None)
            else:
                writer, parent = cut(child, mode, marker, command)
            return (dict(mode=mode, launch_ns=started, **writer),
                    dict(mode=mode, launch_ns=launch, confirmed=confirmation, **parent))
        finally:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait(timeout=10)


def campaign(binary, script=__file__, cut=interrupt):
    check_lock()
    require(ctypes.CDLL(None).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) == 0, "subreaper unavailable")
    pin, _, _ = anchor(binary)
    reserve("supervisor.intent", b"tomo.supervisor.v1\n")
    results = [witness(binary, pin, mode, script, cut) for mode in MODES]
    check_lock()
    reserve("supervisor.json", encode(dict(schema="tomo.supervisor.v1", writers=[r[0] for r in results])))
    reserve("lifetimes.json", encode([r[1] for r in results]))


if __name__ == "__main__":
    os.umask(0o077)
    executable = Path(sys.argv[1])
    if len(sys.argv) == 2:
        campaign(executable)
    else:
        sys.exit(supervisor(executable, sys.argv[2]))
