"""Exercise the actual Rust recovery parser with synthetic journals and no API key."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from test_check_native_ledger import SCHEMA, TOKEN, IMAGE, trace, write_fixture, protected_pair

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infra"))
import test_fork_crash as drill
import test_pair_crash as pair

ENDPOINT = "http://192.0.2.1:7400"  # Documentation address, never a valid private pin.
BUILD = "8c7846ee18fee6db"
CUTS = dict(disk=4, capture=10, copy=13, lost_restore=14, running=16, removed=20, disk_removed=22,
            lost_machine_remove=19, lost_disk_remove=21, lost_point_remove=11)


def digest(values):
    return hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).digest()


def prepare(work, cut, rows, scope="fork-v1"):
    write_fixture(work, rows)
    with closing(sqlite3.connect(work / "native.sqlite")) as db, db:
        policy = digest(["native-v1", ENDPOINT, BUILD, 10, IMAGE])
        db.execute("UPDATE runs SET policy=?", (policy,))
    with closing(sqlite3.connect(work / "fork.sqlite")) as db, db:
        for name in ("schema.sql", "effects.sql", "native.sql"):
            db.executescript((SCHEMA / name).read_text())
        policy = digest([scope, ENDPOINT, BUILD, IMAGE, cut, "exec sleep 1800", 512, 1])
        reply = json.dumps(dict(token=TOKEN, log=(work / "lab.jsonl").read_text())).encode()
        db.execute("INSERT INTO runs VALUES(1,'tomograph-lab',?,?,1)", (scope, policy))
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


def check_pair(binary, lost, fault=None):
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        rows = protected_pair(reverse=lost == "a")[:19]
        guard = dict(machine="guard", boot="guard-boot", point="guard-point", frozen="guard-frozen")
        if fault == "disk":
            rows[16]["details"]["disk"] = rows[17]["details"]["disk"]
        elif fault == "source":
            rows[13]["details"]["source"] = "other"
        elif fault == "receipt":
            rows[18]["details"]["machine"] = rows[5]["details"]["machine"]
        elif fault == "guard":
            guard["extra"] = True
        elif fault == "alias":
            guard["machine"] = rows[5]["details"]["machine"]
        path = work / "guard.json"
        path.touch(mode=0o600)
        path.write_text(json.dumps(guard))
        prepare(work, lost, rows, "pair-v1")
        if fault is None:
            pair.ledger(work, drill.verify_native(work))
        result = subprocess.run([binary, "--recover-pair", lost], cwd=work, timeout=10,
                                env={"VIRTAX_API": ENDPOINT}, capture_output=True)
        expected = {
            "disk": b"pair lineage mismatch", "source": b"pair lineage mismatch",
            "guard": b"invalid protected inventory", "receipt": b"conflicting pair identities",
            "alias": b"invalid or aliased pair receipt",
        }
        reasons = (expected[fault],) if fault else (
            b"built without TOMO_LAB_IPV4", b"explicit pinned private lab endpoint required")
        if result.returncode != 1 or result.stdout or not any(r in result.stderr for r in reasons):
            raise RuntimeError((lost, fault, result.stderr))
        with closing(sqlite3.connect(work / "fork.sqlite")) as db:
            if db.execute("SELECT request FROM commands").fetchall() != [("setup",)]:
                raise RuntimeError("unexpected pair cleanup")


def check_closed_pair(lost):
    # Exercise the independent harness against the same synthetic recovery
    # fixture with CLI-shaped aliases. Neither test contacts a provider.
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        raw = json.dumps(protected_pair(reverse=lost == "a"))
        for label, prefix in (("private-m-", "mch_"), ("private-d-", "dsk_"),
                              ("private-p", "pnt_test"), ("private-f", "dsk_frozen")):
            raw = raw.replace(label, prefix)
        rows = json.loads(raw)
        write_fixture(work, rows, restart=20)
        records = pair.ledger(work, drill.native_rows(work))
        ids = pair.check_prefix(records[:19], lost)
        ids[lost] = "mch_" + lost
        guard = dict(records[22]["details"])
        del guard["reads"]
        pair.check_closed(records, ids, guard, lost)
        records[19]["details"]["disk"] = ids["boot"]
        try:
            pair.check_closed(records, ids, guard, lost)
        except RuntimeError:
            return
        raise RuntimeError("wrong recovered boot was accepted")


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

    for lost in "ab":
        check_closed_pair(lost)
        for fault in (None, "disk", "source", "guard", "alias", "receipt"):
            check_pair(live, lost, fault)
    print("Both pair histories reached the endpoint guard. Ten conflicts were refused.")
