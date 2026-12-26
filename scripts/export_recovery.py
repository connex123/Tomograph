"""Read closed private unsealed drills. Emit only the checked public schema."""
from contextlib import closing
import fcntl
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys

if __package__:
    from . import check_native_ledger as native
    from .check_recovery import BUILD, CUTS, RULES, SCHEMAS, THIRD_START, check
    from .recovery_source import inspect_setup
else:
    import check_native_ledger as native
    from check_recovery import BUILD, CUTS, RULES, SCHEMAS, THIRD_START, check
    from recovery_source import inspect_setup


def read_trial(work, endpoint, seen):
    counts = native.verify(work)
    lines = (work / "lab.jsonl").read_bytes().splitlines(keepends=True)
    events = [native.parse(line) for line in lines]
    details = [e["details"] for e in events]
    token = details[0]["run_token"]
    native.require(token not in seen)
    seen.add(token)
    cut, prefix, setup = inspect_setup(work, endpoint, lines, token)
    [cuts] = [profile for profile in SCHEMAS.values() if cut in profile]
    final = 3 if cut in THIRD_START else 2
    native.require(counts == dict(events=31, generations=final, machines=2,
                                  disks=2, points=1, operations=12))
    policy = json.dumps(["native-v1", endpoint, BUILD, RULES, native.IMAGE], separators=(",", ":"))
    uri = (work / "native.sqlite").as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        native.require(db.execute("SELECT name,policy FROM runs").fetchall()
                       == [(token, hashlib.sha256(policy.encode()).digest())])
        rows = db.execute("SELECT seq,generation,record FROM native_events ORDER BY seq")
        for (seq, gen, raw), event, line in zip(rows, events, lines, strict=True):
            native.require(raw + b"\n" == line)
            event.update(seq=seq, generation=gen)
        outbox = [list(row) for row in db.execute(
            "SELECT seq,operation,generation,kind FROM outbox ORDER BY seq")]

    ids = {details[2]["disk"]: "d1", details[5]["machine"]: "m1", details[8]["point"]: "p1",
           details[9]["frozen_boot"]: "d2", details[11]["disk"]: "d3", details[14]["machine"]: "m2"}
    native.require(len(ids) == 6)
    retained = work / "retained.json"
    native.private(retained)
    native.require(retained.stat().st_size <= 16384)
    snapshots = json.loads(retained.read_bytes(), object_pairs_hook=native.unique)
    native.require(type(snapshots) is list and len(snapshots) == 2 and snapshots[0] == snapshots[1])
    public = []
    for snapshot in snapshots:
        native.require(set(snapshot) == {"machine", "point", "disk", "network"})
        native.require(all(type(values) is list for values in snapshot.values()))
        public.append({key: sorted(ids[value] for value in values) for key, values in snapshot.items()})

    for d in details:
        for field in ("machine", "parent", "point", "disk", "frozen_boot", "id"):
            if d.get(field) is not None:
                d[field] = ids[d[field]]
        if "source" in d and d["source"] != native.IMAGE:
            d["source"] = ids[d["source"]]
        if "run_token" in d:
            native.require(d["run_token"] == token)
            d["run_token"] = f"trial-{cuts.index(cut)+1}"
    return dict(cut=cut, prefix_lines=prefix, events=events, native_outbox=outbox,
                setup_outbox=setup, retained=public)


def export(paths, endpoint):
    native.require(len(paths) in (2, 3) and len({p.parent for p in paths}) == 1)
    root = paths[0].parent
    native.private(root, directory=True)
    lock = root / "native.lock"
    native.private(lock)
    with lock.open("rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        seen = set()
        trials = [read_trial(path, endpoint, seen) for path in paths]
    # Only the verified setup policies determine which schema applies.
    labels = sorted(trial["cut"] for trial in trials)
    [(schema, cuts)] = [(name, profile) for name, profile in SCHEMAS.items()
                        if sorted(profile) == labels]
    bundle = dict(schema=schema, build=BUILD, rules=RULES,
                  trials=sorted(trials, key=lambda t: cuts.index(t["cut"])))
    # Nothing is emitted until every string, identity and action passes the
    # standalone consumer's allowlist. Never include diagnostics or raw paths.
    check(bundle)
    return bundle


if __name__ == "__main__":
    try:
        result = export([Path(p).absolute() for p in sys.argv[1:]], os.environ["VIRTAX_API"])
        print(json.dumps(result, separators=(",", ":"), allow_nan=False))
    except Exception:
        if len(sys.argv) == 3:
            sys.exit("Recovery export refused. Inspect the two closed trials privately.")
        sys.exit("Recovery export refused. Inspect the three closed trials privately.")
