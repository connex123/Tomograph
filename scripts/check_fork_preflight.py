"""Exercise the actual Rust recovery parser with synthetic journals and no API key."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from test_check_native_ledger import SCHEMA, TOKEN, IMAGE, trace, write_fixture, protected_pair, rejected_pair

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infra"))
import test_fork_crash as drill
import test_pair_crash as pair
import test_reject_crash as rejection
import test_unsealed_crash as unsealed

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


def cli_aliases(rows):
    raw = json.dumps(rows)
    for label, prefix in (("private-m-", "mch_"), ("private-d-", "dsk_"),
                          ("private-p", "pnt_test"), ("private-f", "dsk_frozen")):
        raw = raw.replace(label, prefix)
    return json.loads(raw)


def check_closed_rejection(role):
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        rows = cli_aliases(rejected_pair(reverse=role == "a"))
        write_fixture(work, rows, restart=21)
        records = pair.ledger(work, drill.native_rows(work))
        ids = rejection.check_rejection(records[:20], role)
        known = "b" if role == "a" else "a"
        rejection.check_closed(records, ids, role, known)
        records[22]["details"]["machine"] = ids["parent"]
        try:
            rejection.check_closed(records, ids, role, known)
        except RuntimeError:
            return
        raise RuntimeError("wrong sibling cleanup was accepted")


def check_closed_pair(lost):
    # Exercise the independent harness against the same synthetic recovery
    # fixture with CLI-shaped aliases. Neither test contacts a provider.
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        rows = cli_aliases(protected_pair(reverse=lost == "a"))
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


def full_projection(work, fault):
    # SQLite committed running. The private projection ran out of space
    # after the restore receipt, before any byte of the final observation.
    log = work / "lab.jsonl"
    lines = log.read_bytes().splitlines(keepends=True)
    prefix = b"".join(lines[:15])
    if fault == "divergent":
        prefix = b" " + prefix  # Same JSON value, different evidence bytes.
    elif fault == "truncated":
        prefix = prefix[:-1]
    elif fault == "partial":
        prefix += lines[15][:8]
    elif fault == "short":
        prefix = b"".join(lines[:14])
    elif fault == "complete":
        prefix += lines[15]
    elif fault == "late_observation":
        with closing(sqlite3.connect(work / "native.sqlite")) as db, db:
            db.execute("UPDATE native_events SET generation=2 WHERE seq=16")
    elif fault in ("timestamp", "noncanonical"):
        last = lines[15][:-1]
        if fault == "timestamp":
            event = json.loads(last)
            event["elapsed_us"] = True
            last = json.dumps(event, sort_keys=True, separators=(",", ":")).encode()
        else:
            last = b" " + last
        with closing(sqlite3.connect(work / "native.sqlite")) as db, db:
            db.execute("UPDATE native_events SET record=? WHERE seq=16", (last,))
    log.write_bytes(prefix)


def native_snapshot(work):
    with closing(sqlite3.connect(work / "native.sqlite")) as db:
        return tuple(db.execute(f"SELECT * FROM {table} ORDER BY {key}").fetchall()
                     for table, key in (("native_events", "seq"), ("commands", "id"), ("outbox", "seq")))


def aggregate_snapshot(db):
    return [db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            for table in ("commands", "outbox")]


def run_pending(binary, work, rows, mode, arg, fault, *, recorded_cut=None, resolved=False):
    """Recreate a pending aggregate setup without sealing the native prefix."""
    write_fixture(work, rows, restart=15 if resolved else None)
    with closing(sqlite3.connect(work / "native.sqlite")) as db, db:
        if resolved:
            if fault == "writer":
                db.execute("UPDATE native_events SET generation=1 WHERE seq=15")
            elif fault == "completed":
                db.execute("UPDATE outbox SET generation=1 WHERE seq=15")
            elif fault == "native_lease":
                db.execute("UPDATE runs SET generation=1")
            elif fault == "reply":
                db.execute("UPDATE commands SET reply=zeroblob(16) WHERE id=5")
        db.execute("UPDATE runs SET policy=?", (digest(["native-v1", ENDPOINT, BUILD, 10, IMAGE]),))
    path = work / f"{mode}.sqlite"
    path.touch(mode=0o600)
    scope = f"{mode}-v1"
    # The same 14 rows describe several failure modes. Bind both policy
    # and setup digest to the original cut independently of the CLI request.
    params = [arg, 4096] if mode == "rejection" else [recorded_cut or arg]
    policy = digest([scope, ENDPOINT, BUILD, 10, IMAGE, *params, "exec sleep 1800", 512, 1])
    setup = hashlib.sha256(policy + (b"wrong" if fault == "token" else TOKEN.encode())).digest()
    with closing(sqlite3.connect(path)) as db, db:
        for name in ("schema.sql", "effects.sql", "native.sql"):
            db.executescript((SCHEMA / name).read_text())
        db.execute("INSERT INTO runs VALUES(1,'tomograph-lab',?,?,1)", (scope, policy))
        db.execute("INSERT INTO commands VALUES(1,1,'setup',?,'dispatching',NULL)", (setup,))
        for i, kind in enumerate(["intent", "dispatch"], 1):
            db.execute("INSERT INTO outbox VALUES(1,?,1,1,?)", (i, kind))
        if fault == "outbox":
            db.execute("INSERT INTO outbox VALUES(1,3,1,1,'completed')")
        elif fault == "generation":
            db.execute("UPDATE outbox SET generation=2 WHERE seq=2")
        elif fault == "policy":
            db.execute("UPDATE runs SET policy=zeroblob(32)")
        if resolved and fault != "setup_lease":
            db.execute("UPDATE runs SET generation=2")
        if resolved and arg == "cleanup":
            original = b"".join((work / "lab.jsonl").read_bytes().splitlines(True)[:14])
            prefix = hashlib.sha256(original).digest()
            db.execute("UPDATE commands SET state='completed', reply=?", (prefix,))
            db.execute("INSERT INTO commands VALUES(2,1,'dispose',?,'dispatching',NULL)", (prefix,))
            for i, (op, kind) in enumerate([(1, "completed"), (2, "intent"), (2, "dispatch")], 3):
                db.execute("INSERT INTO outbox VALUES(1,?,?,2,?)", (i, op, kind))
            mutations = {
                "prefix": "UPDATE commands SET reply=zeroblob(32) WHERE id=1",
                "dispose_digest": "UPDATE commands SET digest=zeroblob(32) WHERE id=2",
                "pending": "UPDATE commands SET state='pending' WHERE id=2",
                "done": "UPDATE commands SET state='completed',reply=x'00' WHERE id=2",
                "late": "UPDATE outbox SET generation=3 WHERE seq=5",
                "absent": "DELETE FROM outbox WHERE seq=5",
                "extra": "INSERT INTO outbox VALUES(1,6,2,2,'completed')",
            }
            if fault in mutations:
                db.execute(mutations[fault])
        aggregate = aggregate_snapshot(db)
    if arg == "full":
        full_projection(work, fault)
    before = native_snapshot(work)
    projection = (work / "lab.jsonl").read_bytes()
    result = subprocess.run([binary, f"--recover-{mode}", arg], cwd=work, timeout=10,
                            env={"VIRTAX_API": ENDPOINT}, capture_output=True)
    if (work / "lab.jsonl").read_bytes() != projection or native_snapshot(work) != before:
        raise RuntimeError("preflight changed private records before inventory validation")
    with closing(sqlite3.connect(path)) as db:
        if aggregate_snapshot(db) != aggregate:
            raise RuntimeError("preflight changed aggregate records")
    return path, result


def check_resolved(binary, fault, cut="twice"):
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        base = trace()
        rows = base[:15 if cut == "receipt" else 16]
        if cut == "cleanup":
            rows += base[-21:-17]
        if fault != "marker":
            rows[14]["details"]["recovered"] = True
        if fault == "wrong_child":
            rows[-1]["details"]["machine"] = rows[5]["details"]["machine"]
        if fault == "partial":
            rows.append(dict(stage="intent", action="stop",
                             details=dict(machine=rows[14]["details"]["machine"])))
        _, result = run_pending(binary, work, rows, "unsealed", cut, fault, resolved=True)
        expected = {
            "marker": b"fork history mismatch", "wrong_child": b"missing or duplicated identity" if cut == "receipt" else b"fork history mismatch",
            "setup_lease": b"unexpected recovered prefix",
            "partial": b"unexpected receipt count",
            **dict.fromkeys(DISPOSAL_FAULTS, b"setup already resolved or changed"),
        }
        reasons = (expected.get(fault, b"native ledger unavailable or inconsistent"),) if fault else (
            b"built without TOMO_LAB_IPV4", b"explicit pinned private lab endpoint required")
        if result.returncode != 1 or result.stdout or not any(r in result.stderr for r in reasons):
            raise RuntimeError(("repeat recovery", fault, result.stderr))
        if cut != "cleanup":
            unsealed.check_setup(work, db_name="unsealed.sqlite")


DISPOSAL_FAULTS = ("prefix", "dispose_digest", "pending", "done", "late", "absent", "extra")


def check_unsealed_receipt(work, armed):
    # Complete the original restore after a restart, then simulate the
    # entire disposal sequence and a corrupted child identity.
    base = trace()
    rows = base[:16] + base[-21:-13] + base[-7:]
    rows[14]["details"]["recovered"] = True
    write_fixture(work, rows, restart=15)
    resumed = unsealed.verify_native(work, armed)
    unsealed.check_dispatches(work, resumed)
    unsealed.check_closed(rows, "lost_restore")
    rows[14]["details"]["machine"] = rows[5]["details"]["machine"]
    try:
        unsealed.check_closed(rows, "lost_restore")
    except RuntimeError:
        return
    raise RuntimeError("accepted parent in recovered child receipt")


def check_unsealed(binary, fault, cut="restore", *, recorded_cut=None):
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        count = CUTS["running" if cut == "full" else "lost_restore"]
        rows = trace("serial")[:count]
        if fault == "wrong_machine":
            rows[-1]["details"]["machine"] = rows[5]["details"]["machine"]
        elif fault == "extra":
            rows.append(dict(stage="observed", action="running", details=rows[-1]["details"].copy()))
        elif fault == "missing":
            rows.pop()
        elif fault == "point":
            rows[-1]["details"]["point"] = "other"
        elif fault == "disk":
            rows[-1]["details"]["disk"] = rows[2]["details"]["disk"]
        elif fault == "source":
            rows[10]["details"]["source"] = rows[2]["details"]["disk"]
        elif fault == "alias":
            rows[11]["details"]["disk"] = rows[9]["details"]["frozen_boot"]
        elif fault == "receipt":
            rows[-1]["details"]["machine"] = "unconfirmed"
        path, result = run_pending(binary, work, rows, "unsealed", cut, fault, recorded_cut=recorded_cut)
        journal = b"unsealed journal unavailable or inconsistent"
        resolved = b"unsealed setup already resolved or changed"
        mismatch = b"fork history mismatch"
        expected = {
            "missing": b"unexpected receipt count", "point": mismatch, "disk": mismatch,
            "source": mismatch, "alias": b"missing or duplicated identity", "receipt": mismatch,
            "token": journal, "policy": journal, "substitution": journal,
            "outbox": resolved, "generation": resolved,
        }
        if cut == "full":
            for reason in ("divergent", "missing", "extra", "truncated", "partial", "short", "complete",
                           "timestamp", "noncanonical", "late_observation"):
                expected[reason] = b"native ledger unavailable or inconsistent"
            expected["wrong_machine"] = mismatch
        reasons = (expected[fault],) if fault else (
            b"built without TOMO_LAB_IPV4", b"explicit pinned private lab endpoint required")
        if result.returncode != 1 or result.stdout or not any(r in result.stderr for r in reasons):
            raise RuntimeError(("unsealed", cut, recorded_cut, fault, result.stderr))
        with closing(sqlite3.connect(path)) as db:
            if db.execute("SELECT request,state FROM commands").fetchall() != [("setup", "dispatching")]:
                raise RuntimeError("unexpected unsealed cleanup")
            if recorded_cut is not None and db.execute("SELECT generation FROM runs").fetchall() != [(1,)]:
                raise RuntimeError("wrong cut acquired the original setup journal")
        if fault is None and cut == "restore":
            unsealed.check_setup(work, db_name=path.name)
            armed = unsealed.verify_native(work)
            unsealed.check_dispatches(work, armed)
            check_unsealed_receipt(work, armed)


def check_rejection(binary, role, fault):
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        rows = rejected_pair(reverse=role == "a")[:20]
        if fault == "transport":
            rows[19]["details"]["rejected"] = "timeout"
        elif fault == "disk":
            rows[19]["details"]["disk"] = rows[18]["details"]["disk"]
        elif fault == "sibling":
            rows[18]["details"]["machine"] = rows[5]["details"]["machine"]
        elif fault == "missing":
            rows.pop()
        path, result = run_pending(binary, work, rows, "rejection", role, fault)
        expected = {
            "transport": b"invalid rejection evidence", "disk": b"invalid rejection evidence",
            "sibling": b"conflicting pair identities", "missing": b"invalid interrupted pair boundary",
            "token": b"rejection journal unavailable", "outbox": b"rejection setup already resolved",
        }
        reasons = (expected[fault],) if fault else (
            b"built without TOMO_LAB_IPV4", b"explicit pinned private lab endpoint required")
        if result.returncode != 1 or result.stdout or not any(r in result.stderr for r in reasons):
            raise RuntimeError((role, fault, result.stderr))
        with closing(sqlite3.connect(path)) as db:
            if db.execute("SELECT request,state FROM commands").fetchall() != [("setup", "dispatching")]:
                raise RuntimeError("unexpected rejection cleanup")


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
    for role in "ab":
        check_closed_rejection(role)
        for fault in (None, "transport", "disk", "sibling", "missing", "token", "outbox"):
            check_rejection(live, role, fault)
    print("Both unsealed rejection histories reached the endpoint guard. Twelve conflicts were refused.")
    pending_cuts = ("restore", "timeout", "sqlite", "transport", "hidden", "twice", "receipt", "cleanup")
    for cut in pending_cuts:
        for fault in (None, "missing", "point", "disk", "source", "alias", "receipt",
                      "token", "policy", "outbox", "generation"):
            check_unsealed(live, fault, cut)
        for original in pending_cuts:
            if original != cut:
                check_unsealed(live, "substitution", cut, recorded_cut=original)
    print("Eight pending restores reached the endpoint guard. 80 conflicts and 56 cut substitutions were refused.")
    for fault in (None, "divergent", "wrong_machine", "missing", "extra", "truncated",
                  "partial", "short", "complete", "timestamp", "noncanonical", "late_observation",
                  "token", "policy", "outbox", "generation"):
        check_unsealed(live, fault, "full")
    print("Full recovery preserved the 15-line log at the endpoint guard. Fifteen conflicts were refused.")
    for cut in ("receipt", "twice", "cleanup"):
        for fault in (None, "writer", "completed", "native_lease", "reply", "marker",
                      "wrong_child", "setup_lease"):
            check_resolved(live, fault, cut)
    check_resolved(live, "partial")
    for fault in DISPOSAL_FAULTS:
        check_resolved(live, fault, "cleanup")
    print("Three recovered prefixes reached the endpoint guard. 29 conflicting histories were refused.")
