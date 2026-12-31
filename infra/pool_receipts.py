"""Bind prepared-disk copy receipts to closed private native journals."""
import fcntl
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import check_native_ledger as ledger

ARMS = ("positive", "negative")


def _copies(work):
    path = work / "pool.jsonl"
    ledger.private(path)
    sidecar = path.read_bytes()
    ledger.require(0 < len(sidecar) <= 4096 and sidecar.endswith(b"\n"))
    receipts = [json.loads(line.decode(), object_pairs_hook=ledger.unique)
                for line in sidecar[:-1].split(b"\n")]
    return receipts, hashlib.sha256(sidecar).hexdigest()


def _disk(disk):
    ledger.require(type(disk) is str and re.fullmatch(r"dsk_[a-z0-9]{1,252}", disk))
    return disk


def _sources(sources):
    ledger.require(type(sources) is dict and set(sources) == {"busybox", "python"})
    disks = {_disk(disk) for disk in sources.values()}
    ledger.require(len(disks) == 2)
    return disks


def verify_template(work, sources, disk):
    """Check the private template copy against the verified disk before releasing boot."""
    ledger.private(work, directory=True)
    ledger.require(_disk(disk) not in _sources(sources))
    receipts, _ = _copies(work)
    ledger.require(receipts == [dict(role="gradetemplate", source=sources["python"], disk=disk)])


def _read(work):
    # Hash the same bytes checked against SQLite, including writer transitions.
    ledger.private(work, directory=True)
    db, log = work / "native.sqlite", work / "lab.jsonl"
    for path in (db, log):
        ledger.private(path)
    with db.open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        _, rows, writers, raw = ledger._snapshot(work, log.read_bytes(), False)
        receipts, copy_hash = _copies(work)
    return rows, writers, receipts, hashlib.sha256(raw).hexdigest(), copy_hash


def _verify(job, sources, names):
    ledger.private(job, directory=True)
    disks = _sources(sources)

    def fresh(disk):
        ledger.require(_disk(disk) not in disks)
        disks.add(disk)

    evidence = []
    for name in names:
        rows, writers, receipts, journal_hash, copy_hash = _read(job / name)
        if name in ARMS:
            ledger.require(len(rows) == 144 and writers == [(1, 1), (11, 2)])
            [plan] = [r["details"] for r in rows if r["action"] == "branch_plan"]
            ledger.require(plan["tamper"] is (name == "negative"))
            pin, source = ledger.IMAGE, sources["busybox"]
            schedule = ((2, "parent"), (62, "inspector"), (75, "inspector2"))
        else:
            ledger.require(len(rows) == 59 and writers == [(1, 1)])
            pin, source = ledger.GRADE_IMAGE, sources["python"]
            schedule = ((2, "gradetemplate"),)
        # Native replay validates the rest of the lifecycle within each journal.
        # Also reserve all copy and frozen IDs across jobs, including retired disks.
        expected = []
        for row in rows:
            d = row["details"]
            if row["stage"] == "receipt" and row["action"] in ("import_image", "copy_disk"):
                fresh(d["disk"])
            elif row["action"] == "point_ready":
                fresh(d["frozen_boot"])
            if row["action"] == "import_image" and row["stage"] == "intent":
                expected.append((d["operation"], d["role"]))
                ledger.require(d["source"] == pin)
        ledger.require(tuple(expected) == schedule)
        for (operation, role), receipt in zip(schedule, receipts, strict=True):
            native = rows[operation]
            ledger.require(native["stage"] == "receipt" and native["action"] == "import_image")
            disk = native["details"]["disk"]
            ledger.require(native["details"] == dict(operation=operation, role=role, disk=disk))
            ledger.require(receipt == dict(role=role, source=source, disk=disk))
        evidence.append((name, writers, journal_hash, copy_hash))
    return hashlib.sha256(json.dumps(["tomo.pool.v1", sources, evidence], sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _checked(job, sources, names):
    try:
        return _verify(job, sources, names)
    except (OSError, sqlite3.Error, ValueError, LookupError, TypeError, RecursionError, OverflowError):
        raise ValueError("pool evidence verification failed") from None


def verify_arms(job, sources):
    """Check both held recoveries before allowing grader execution."""
    return _checked(job, sources, ARMS)


def verify(job, sources):
    """Bind all seven physical copy receipts to the three closed journals."""
    return _checked(job, sources, (*ARMS, "grade"))
