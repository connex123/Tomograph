"""Explicit destructive drill for a private, single-operator disposable Virtax lab."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import tempfile
import time


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def campaign(live, root):
    work = Path(tempfile.mkdtemp(prefix="recovery-", dir=root))
    print(f"Private state in {work}", flush=True)
    child = subprocess.Popen([live, "--arm-disposable-crash"], cwd=work)
    try:
        deadline = time.monotonic() + 150
        while not (work / "ready-for-kill").exists():
            require(child.poll() is None, "driver exited before parent confirmation")
            require(time.monotonic() < deadline, "missed crash boundary")
            time.sleep(0.05)
        child.kill()
        require(child.wait(timeout=10) == -signal.SIGKILL, "unconfirmed kill")
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()

    def states():
        with sqlite3.connect((work / "crash.sqlite").as_uri() + "?mode=ro", uri=True) as db:
            return db.execute("SELECT state FROM commands ORDER BY id").fetchall()

    require(states() == [("dispatching",)], "unexpected state at interruption")
    recover = [live, "--recover-disposable-parent"]
    result = subprocess.run(recover, cwd=work, check=True, stdout=subprocess.PIPE, timeout=320)
    report = json.loads(result.stdout)
    require(report == {"schema": "tomo.parent-recovery.v1", "generation": 2,
                       "launch_dispatches": 1, "inventory_empty": True,
                       "reconciled": True}, "incomplete recovery")
    log = work / "lab.jsonl"
    before = log.read_bytes()
    replay = subprocess.run(recover, cwd=work, capture_output=True, timeout=40)
    require(replay.returncode == 1 and b"ambiguous receipt history" in replay.stderr,
            "expected explicit refusal of replay")
    require(log.read_bytes() == before and states() == [("completed",), ("completed",)],
            "replay changed provider operations")
    print(json.dumps({**report, "sigkill": True, "replay_refused": True}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-disposable", required=True, type=Path, metavar="BINARY")
    args = parser.parse_args()
    os.umask(0o077)
    root = Path.cwd()
    require(not root.stat().st_mode & 0o077, "private working directory required")
    with (root / "native.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        campaign(args.live_disposable.resolve(strict=True), root)
