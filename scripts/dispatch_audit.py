"""Measure launch attempts by one dedicated, trusted CPython lab operator.

This observes CPython audit events, not provider-side activity, native code or
the internals of child processes. The caller checks the complete event order
and corroborates the approved dispatch with its private VM journal.
"""
from contextlib import contextmanager
import os
import sys
from threading import Lock

_INVENTORY = ("machine", "disk", "point", "network")
_FORBIDDEN = frozenset({"os.exec", "os.fork", "os.forkpty", "os.posix_spawn", "os.spawn",
                        "os.system", "socket.connect", "socket.sendto", "socket.sendmsg"})
_PROBE = "tomograph.dispatch_probe"
_lock = Lock()
_registered = False
_active = None


class _Window:
    def __init__(self, driver, flag):
        self.driver = os.fspath(driver)
        self.flag = flag
        self.events = []
        self.invalid = False
        self.probe = None

    def check(self):
        # CPython can silently decline hook installation. Prove that the
        # currently active hook saw a fresh object at each boundary.
        token = object()
        sys.audit(_PROBE, token)
        if self.probe is not token or self.invalid:
            raise RuntimeError("dispatch audit incomplete")

    def reject(self):
        self.invalid = True
        # Neither the command line nor its environment belongs in evidence.
        raise RuntimeError("unexpected dispatch during admission")

    def launch(self, executable, argv):
        if not self.invalid and isinstance(argv, (list, tuple)) and argv:
            if (len(argv) == 2 and os.fspath(executable) == os.fspath(argv[0]) == self.driver
                    and argv[1] == self.flag and "driver" not in self.events):
                self.events.append("driver")
                return
            if (len(argv) == 4 and executable == argv[0] == "vx" and argv[1] in _INVENTORY
                    and argv[2] == "list" and argv[3] == "--json"):
                self.events.append(argv[1])
                return
        self.reject()


def _hook(event, args):
    window = _active
    if window is None:
        return
    if event == _PROBE:
        window.probe = args[0]
    elif event == "subprocess.Popen":
        window.launch(args[0], args[1])
    elif event in _FORBIDDEN:
        window.reject()


@contextmanager
def observe(driver_path, flag):
    """Record a single admission attempt, including read-only inventory calls."""
    global _registered, _active
    if not _lock.acquire(blocking=False):
        raise RuntimeError("overlapping dispatch audit")
    try:
        # Python has no hook removal API. Install once, and release all
        # references to the per-attempt state even when a dispatch fails.
        if not _registered:
            sys.addaudithook(_hook)
            _registered = True
        window = _Window(driver_path, flag)
        _active = window
        window.check()
        yield window.events
        window.check()
    finally:
        _active = None
        _lock.release()
