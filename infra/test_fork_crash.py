"""Opt-in fork recovery drill. Requires an exclusive, empty Virtax lab."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def drill(binary, root, cut):
    work = Path(tempfile.mkdtemp(prefix="fork-", dir=root))
    print(f"Private state in {work}", flush=True)
    p = subprocess.Popen([binary, "--arm-fork", cut], cwd=work)
    try:
        deadline = time.monotonic() + 240
        while not (work / "ready-for-kill").exists():
            require(p.poll() is None, "driver exited before checkpoint")
            require(time.monotonic() < deadline, "checkpoint deadline")
            time.sleep(0.05)
        p.kill()
        require(p.wait(timeout=10) == -signal.SIGKILL, "kill unconfirmed")
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()

    recover = [binary, "--recover-fork", cut]
    log = work / "lab.jsonl"
    original = log.read_bytes()
    # Test an incomplete copy without corrupting the original log.
    bad = Path(tempfile.mkdtemp(prefix="incomplete-", dir=work))
    (bad / "lab.jsonl").write_bytes(original[:-1])
    import sqlite3
    with sqlite3.connect((work / "fork.sqlite").as_uri() + "?mode=ro", uri=True) as src:
        with sqlite3.connect(bad / "fork.sqlite") as dest:
            src.backup(dest)
    result = subprocess.run(recover, cwd=bad, capture_output=True, timeout=30)
    require(result.returncode == 1 and b"receipt log changed" in result.stderr,
            "altered evidence was not explicitly refused")
    result = subprocess.run(recover, cwd=work, check=True, stdout=subprocess.PIPE, timeout=300)
    report = json.loads(result.stdout)
    require(report == dict(schema="tomo.fork-recovery.v1", cut=cut, generation=2,
                           setup_dispatches=1, cleanup_dispatches=1, inventory_empty=True),
            "incomplete recovery")
    final = log.read_bytes()
    require(final.startswith(original), "original log changed")
    rows = [json.loads(line) for line in final.splitlines()]
    require(rows[-1]["action"] == "final_inventory", "missing inventory check")
    receipts = [r for r in rows if r["stage"] == "receipt"]
    for creates, remove, source, target in [
        ({"import_image", "copy_disk"}, "remove_disk", "disk", "id"),
        ({"boot", "restore"}, "remove_machine", "machine", "machine"),
        ({"capture"}, "remove_point", "point", "id"),
    ]:
        created = [r["details"][source] for r in receipts if r["action"] in creates]
        removed = [r["details"][target] for r in receipts if r["action"] == remove]
        require(created and len(set(created)) == len(created) and sorted(created) == sorted(removed),
                "unpaired or duplicate removal")
    replay = subprocess.run(recover, cwd=work, capture_output=True, timeout=30)
    require(replay.returncode == 1 and b"receipt log changed" in replay.stderr
            and log.read_bytes() == final, "expected replay refusal")
    print(json.dumps(dict(report, sigkill=True, paired=True, replay_refused=True,
                          altered_log_refused=True)), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-disposable", type=Path, required=True)
    args = parser.parse_args()
    os.umask(0o077)
    root = Path.cwd()
    require(root.stat().st_mode & 0o077 == 0, "private lab root required")
    with (root / "native.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for boundary in ("copy", "running", "removed"):
            drill(args.live_disposable.resolve(strict=True), root, boundary)
