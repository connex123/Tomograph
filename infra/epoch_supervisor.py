"""One-shot SIGKILL drill under the disposable Virtax lab's inherited lock."""
import json
import os
from pathlib import Path
import select
import signal
import stat
import subprocess
import sys
import time

from grade_store import publish

MODES = ("hibernate", "wake", "recover")


def check_lock():
    lock = os.fstat(9)
    if (not stat.S_ISREG(lock.st_mode) or lock.st_nlink != 1 or lock.st_uid != os.geteuid()
            or not os.path.samestat(lock, (Path(os.environ["LAB_ROOT"])/"native.lock").lstat())):
        raise ValueError("wrong lab lock")
    # Verify the *inherited* exclusive flock. Never acquire a missing lock here.
    lines = Path("/proc/self/fdinfo/9").read_text().splitlines()
    if not any(line.startswith("lock:") and line.split()[2:5] == ["FLOCK", "ADVISORY", "WRITE"]
               for line in lines):
        raise ValueError("exclusive lab lock required")


def receive(stream, expected, deadline):
    data = b""
    while data != expected:
        timeout = max(0, deadline - time.monotonic())
        if not timeout or not select.select([stream], [], [], timeout)[0]:
            raise TimeoutError("writer marker timed out")
        chunk = os.read(stream.fileno(), len(expected) + 1 - len(data))
        data += chunk
        if not chunk or not expected.startswith(data):
            raise RuntimeError("missing or unexpected writer marker")


def writer(binary, mode, timeout):
    check_lock()
    deadline = time.monotonic() + timeout
    launch = time.monotonic_ns()
    with open(f"{mode}.stderr", "xb") as diagnostics:
        child = subprocess.Popen([binary, mode], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=diagnostics, pass_fds=(9,))
    with child.stdout:
        try:
            cut = mode != "recover"
            expected = f"DISPATCHED {mode}\n".encode() if cut else b"RECOVERED\n"
            receive(child.stdout, expected, deadline)
            marker = time.monotonic_ns()
            if cut:
                child.kill()
            status = child.wait(timeout=max(0, deadline - time.monotonic()))
            exited = time.monotonic_ns()
            if status != (-signal.SIGKILL if cut else 0):
                raise RuntimeError("unexpected writer exit")
            # A descendant holding the marker pipe open also invalidates the trial.
            os.set_blocking(child.stdout.fileno(), False)
            if child.stdout.read(1) != b"":
                raise RuntimeError("unexpected writer output or open pipe")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
    return dict(mode=mode, launch_ns=launch, marker_ns=marker, exit_ns=exited, status=status)


def supervise(binary, timeout=240):
    if not binary.is_absolute() or not binary.is_file() or not os.access(binary, os.X_OK):
        raise ValueError("expected absolute writer executable")
    check_lock()
    work = Path.cwd()
    if (os.path.lexists("supervisor.json")
            or not publish(work, "supervisor.intent", b"tomo.supervisor.v1\n")):
        raise ValueError("supervisor already reserved")
    writers = [writer(binary, mode, timeout) for mode in MODES]
    check_lock()
    evidence = dict(schema="tomo.supervisor.v1", writers=writers)
    if not publish(work, "supervisor.json", json.dumps(evidence, separators=(",", ":")).encode()):
        raise ValueError("duplicate supervisor publication")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        [executable] = sys.argv[1:]
        supervise(Path(executable))
    except (KeyError, ValueError, RuntimeError, OSError, subprocess.SubprocessError):
        sys.exit("Identity drill stopped. Reconcile private receipts before any further transition.")
