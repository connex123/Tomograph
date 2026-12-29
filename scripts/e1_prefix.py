"""Check SQLite prefix equivalence locally with replay and SQLite backups.

One prefix step posts one account entry. A and B append different adjustments
at the same next sequence number. This exercises durable logical state only.
"""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import struct
import tempfile

SIZES = (1000, 100000)
SCHEMA = (
    "CREATE TABLE postings (seq INTEGER PRIMARY KEY, account INTEGER NOT NULL, cents INTEGER NOT NULL)",
    "CREATE INDEX by_account ON postings(account, seq)",
)
ADJUSTMENTS = {"A": 700, "B": -300}


def entries(rows):
    for seq in range(1, rows + 1):
        yield seq, (seq * 17) % 97, (seq * 7919) % 10001 - 5000


def prepare(path, rows, parent=None):
    path.parent.mkdir(mode=0o700)
    path.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA synchronous=FULL")
        if parent is None:
            with db:
                db.execute("BEGIN")
                db.execute(SCHEMA[0])
                db.executemany("INSERT INTO postings VALUES (?, ?, ?)", entries(rows))
                db.execute(SCHEMA[1])
        else:
            with closing(sqlite3.connect(parent.as_uri() + "?mode=ro", uri=True)) as source:
                source.backup(db)


def verify(path, rows, branch=None):
    """Check the exact committed rows and index, independent of SQLite page layout."""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        if tuple(sql for sql, in db.execute("SELECT sql FROM sqlite_master ORDER BY rowid")) != SCHEMA:
            raise ValueError("unexpected posting schema")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("invalid posting database")
        records = db.execute("SELECT seq, account, cents FROM postings ORDER BY seq")
        state = sha256()
        for expected in entries(rows):
            if next(records, None) != expected:
                raise ValueError("prefix diverged")
            state.update(struct.pack(">qqq", *expected))
        if branch is not None:
            adjustment = (rows + 1, 42, ADJUSTMENTS[branch])
            if next(records, None) != adjustment:
                raise ValueError("wrong branch adjustment")
            state.update(struct.pack(">qqq", *adjustment))
        if next(records, None) is not None:
            raise ValueError("extra posting")
        return state.hexdigest()


def run(rows):
    if type(rows) is not int or rows not in SIZES:
        raise ValueError("unsupported prefix size")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        parent = root/"parent"/"ledger.db"
        prepare(parent, rows)
        prefix = verify(parent, rows)
        outcomes = {}
        for strategy, source in (("replay", None), ("backup", parent)):
            children = {name: root/f"{strategy}-{name}"/"ledger.db" for name in ADJUSTMENTS}
            for path in children.values():
                prepare(path, rows, source)
                if verify(path, rows) != prefix:
                    raise ValueError("different starting state")
            for name, path in children.items():
                # A write to the first child must leave the second untouched.
                verify(path, rows)
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("INSERT INTO postings VALUES (?, 42, ?)", (rows + 1, ADJUSTMENTS[name]))
                verify(parent, rows)
            outcomes[strategy] = {name: verify(path, rows, name) for name, path in children.items()}
        if outcomes["replay"] != outcomes["backup"]:
            raise ValueError("branch outcomes differ")
        return dict(rows=rows, prefix_sha256=prefix, branches_sha256=outcomes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, choices=SIZES)
    args = parser.parse_args()
    sizes = SIZES if args.rows is None else [args.rows]
    print(json.dumps(dict(schema="tomo.e1.local-prefix.v1", live=False,
                          checks=[run(n) for n in sizes]), sort_keys=True))
