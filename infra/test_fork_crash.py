"""Opt-in fork recovery drill. Requires an exclusive, empty Virtax lab."""
import argparse
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import tempfile
import time


if __package__:
    from .test_live_crash import native_rows, verify_native
else:
    from test_live_crash import native_rows, verify_native


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def snapshot(work, prefix, log):
    """Exercise refusals on isolated copies, never on the authoritative ledger."""
    copy = Path(tempfile.mkdtemp(prefix=prefix, dir=work))
    (copy / "lab.jsonl").write_bytes(log)
    for name in ("fork.sqlite", "native.sqlite"):
        uri = (work / name).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as src:
            with closing(sqlite3.connect(copy / name)) as dst:
                src.backup(dst)
            (copy / name).chmod(0o600)
    return copy


def check_native_refusal(work, recover, original, armed, env):
    copy = snapshot(work, "native-conflict-", original)
    require(verify_native(copy) == armed, "native backup mismatch")
    run, seq, generation, record = armed[-1]
    # Keep the JSON value identical. Only a byte comparison detects this change.
    changed = record + b" "

    def replace(old, new):
        with closing(sqlite3.connect(copy / "native.sqlite")) as db, db:
            result = db.execute(
                "UPDATE native_events SET record=? WHERE run=? AND seq=? "
                "AND generation=? AND record=?", (new, run, seq, generation, old))
            require(result.rowcount == 1, "expected one altered native event")

    replace(record, changed)
    try:
        result = subprocess.run(recover, cwd=copy, capture_output=True, timeout=30, env=env)
        require(result.returncode == 1 and b"native ledger" in result.stderr,
                "altered native record was not explicitly refused")
        require(native_rows(copy) == armed[:-1] + [(run, seq, generation, changed)]
                and (copy / "lab.jsonl").read_bytes() == original,
                "refusal changed provider events")
    finally:
        replace(changed, record)
    require(verify_native(copy) == armed and verify_native(work) == armed,
            "native restoration or original ledger mismatch")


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
    armed = verify_native(work)
    # Preflight must reject both conflicts before establishing any session.
    env = dict(os.environ)
    env.pop("VIRTAX_API_KEY", None)
    bad = snapshot(work, "incomplete-", original[:-1])
    result = subprocess.run(recover, cwd=bad, capture_output=True, timeout=30, env=env)
    require(result.returncode == 1 and b"receipt log changed" in result.stderr,
            "altered evidence was not explicitly refused")
    check_native_refusal(work, recover, original, armed, env)
    result = subprocess.run(recover, cwd=work, check=True, stdout=subprocess.PIPE, timeout=300)
    report = json.loads(result.stdout)
    require(report == dict(schema="tomo.fork-recovery.v1", cut=cut, generation=2,
                           setup_dispatches=1, cleanup_dispatches=1, inventory_empty=True),
            "incomplete recovery")
    resumed = verify_native(work, armed)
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
    require(verify_native(work, armed) == resumed, "replay changed native events")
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
