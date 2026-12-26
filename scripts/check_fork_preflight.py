"""Exercise the actual Rust recovery parser with synthetic journals and no API key."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from test_check_native_ledger import SCHEMA, TOKEN, IMAGE, trace, write_fixture

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infra"))
import test_fork_crash as drill

ENDPOINT = "http://192.0.2.1:7400"  # Documentation address, never a valid private pin.
BUILD = "8c7846ee18fee6db"
CUTS = dict(disk=4, capture=10, copy=13, lost_restore=14, running=16, removed=20, disk_removed=22,
            lost_machine_remove=19, lost_disk_remove=21, lost_point_remove=11)


def digest(values):
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).digest()


def prepare(work, cut, rows):
    write_fixture(work, rows)
    with closing(sqlite3.connect(work / "native.sqlite")) as db, db:
        policy = digest(["native-v1", ENDPOINT, BUILD, 10, IMAGE])
        db.execute("UPDATE runs SET policy=?", (policy,))
    with closing(sqlite3.connect(work / "fork.sqlite")) as db, db:
        for name in ("schema.sql", "effects.sql", "native.sql"):
            db.executescript((SCHEMA / name).read_text())
        policy = digest(["fork-v1", ENDPOINT, BUILD, IMAGE, cut, "exec sleep 1800", 512, 1])
        reply = json.dumps(dict(token=TOKEN, log=(work / "lab.jsonl").read_text())).encode()
        db.execute("INSERT INTO runs VALUES(1,'tomograph-lab','fork-v1',?,1)", (policy,))
        db.execute("INSERT INTO commands VALUES(1,1,'setup',?,'completed',?)", (policy, reply))
        for i, kind in enumerate(["intent", "dispatch", "completed"], 1):
            db.execute("INSERT INTO outbox VALUES(1,?,1,1,?)", (i, kind))


def check(binary, cut, change=None):
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        rows = trace("serial")[:CUTS[cut]]
        if cut == "lost_point_remove":
            rows[-1] = dict(stage="intent", action="remove_point", details=dict(id=rows[8]["details"]["point"]))
        if change:
            index, field, value = change
            rows[index]["details"][field] = value
        prepare(work, cut, rows)
        if not change:
            armed = drill.verify_native(work)
            drill.check_cut(rows, cut)
            drill.check_dispatches(work, armed)
        result = subprocess.run([binary, "--recover-fork", cut], cwd=work, timeout=10,
                                env={"VIRTAX_API": ENDPOINT}, capture_output=True)
        # An intact prefix must reach endpoint validation. A self-consistent
        # but impossible history must be refused before session creation.
        reasons = (b"fork history mismatch", b"missing or duplicated identity") if change else (
            b"built without TOMO_LAB_IPV4", b"explicit pinned private lab endpoint required")
        if result.returncode != 1 or result.stdout or not any(r in result.stderr for r in reasons):
            raise RuntimeError((cut, change, result.stderr))
        with closing(sqlite3.connect(work / "fork.sqlite")) as db:
            if db.execute("SELECT request FROM commands").fetchall() != [("setup",)]:
                raise RuntimeError("unexpected mutation command")


if __name__ == "__main__":
    live = Path(sys.argv[1]).resolve(strict=True)
    if CUTS != drill.CUTS:
        raise RuntimeError("live and offline checkpoint sets differ")
    for boundary in CUTS:
        check(live, boundary)
    for cut, edit in [
        ("disk", (3, "role", "a")),
        ("capture", (9, "frozen_boot", "private-d-parent")),
        ("copy", (10, "source", "private-d-parent")),
        ("lost_restore", (13, "point", "other")),
        ("lost_restore", (13, "machine", "unconfirmed")),
        ("running", (15, "nics", 1)),
        ("lost_machine_remove", (18, "machine", "private-m-parent")),
        ("lost_disk_remove", (20, "id", "private-d-parent")),
        ("lost_point_remove", (10, "id", "private-f")),
        ("lost_point_remove", (10, "recovered", True)),
        ("removed", (19, "machine", "private-m-parent")),
        ("disk_removed", (21, "id", "private-d-parent")),
    ]:
        check(live, cut, edit)
    print("All ten prefixes reached the endpoint guard. Twelve conflicting histories were refused.")
