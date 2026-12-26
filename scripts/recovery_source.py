"""Cross-check a closed unsealed setup journal against its original JSONL prefix.

The caller separately verifies the complete native lifecycle. The policy
identifies the requested cut, not the physical cause of the interruption.
"""
from contextlib import closing
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3

if __package__:
    from .check_native_ledger import IMAGE, RULES, hex_value, parse, private, require
else:
    from check_native_ledger import IMAGE, RULES, hex_value, parse, private, require


def _check(db, endpoint, lines, token):
    db.execute("PRAGMA trusted_schema=OFF")
    require(db.execute("PRAGMA user_version").fetchone() == (3,))
    require(db.execute("SELECT 1 FROM sqlite_schema WHERE type IN ('view','trigger')").fetchone() is None)
    require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)])
    require(db.execute("PRAGMA foreign_key_check").fetchone() is None)
    require(db.execute("SELECT 1 FROM effects UNION ALL SELECT 1 FROM observed_ids "
                       "UNION ALL SELECT 1 FROM native_events").fetchone() is None)

    [(run, deployment, name, policy, generation)] = db.execute(
        "SELECT id,deployment,name,policy,generation FROM runs")
    require((run, deployment, name) == (1, "tomograph-lab", "unsealed-v1"))
    require(isinstance(endpoint, str) and endpoint and 15 <= len(lines) <= 1024)
    require(all(type(line) is bytes and 1 < len(line) <= 16385 and line.endswith(b"\n")
                and b"\n" not in line[:-1] and b"\r" not in line for line in lines))
    first = parse(lines[0])
    details = first["details"]
    build, rules = details["build"], details["rules"]
    require(type(rules) is int and rules == RULES[build])
    require(first["stage"] == "observed" and first["action"] == "inventory"
            and type(details["empty_reads"]) is int and details == dict(
                build=build, rules=rules, run_token=hex_value(token), empty_reads=2))

    def digest(cut):
        spec = [name, endpoint, build, rules, IMAGE, cut, "exec sleep 1800", 512, 1]
        return sha256(json.dumps(spec, ensure_ascii=False, separators=(",", ":")).encode()).digest()

    repeated = ("hidden", "twice", "receipt", "cleanup")
    candidates = ("timeout", "full", "restore", "sqlite", "transport", *repeated)
    [cut] = [candidate for candidate in candidates if digest(candidate) == policy]
    # Refused replay still acquires the lease after successful disposal.
    completed = 3 if cut in repeated else 2
    require(type(generation) is int and generation == completed + 1)
    # ENOSPC left running in SQLite but only the receipt made it to JSONL.
    count = 15 if cut == "full" else 14
    raw = b"".join(lines[:count])
    require(len(raw) <= 32768)
    prefix = sha256(raw).digest()
    setup = sha256(policy + token.encode()).digest()
    require(db.execute("SELECT id,run,request,digest,state,reply FROM commands ORDER BY id LIMIT 3")
            .fetchall() == [(1, 1, "setup", setup, "completed", prefix),
                            (2, 1, "dispose", prefix, "completed", b"empty")])
    rows = db.execute("SELECT run,seq,operation,generation,kind FROM outbox ORDER BY seq LIMIT 7")
    result = []
    for i, (row, kind) in enumerate(zip(rows, ("intent", "dispatch", "completed") * 2,
                                         strict=True), 1):
        expected = 1 if i <= 2 else completed
        if cut == "cleanup" and 3 <= i <= 5:
            expected = 2
        require(row == (1, i, 1 if i <= 3 else 2, expected, kind))
        result.append(list(row[1:]))
    return cut, count, result


def _closed(path):
    private(path)
    meta = path.lstat()
    require(meta.st_size > 0)
    for suffix in ("-wal", "-journal", "-shm"):
        sidecar = path.with_name(path.name + suffix)
        if os.path.lexists(sidecar):
            private(sidecar)
            # A closed read-only SQLite connection can leave a 32 KiB WAL
            # index alongside a zero-byte WAL. Only the WAL carries frames.
            size = sidecar.lstat().st_size
            require(size == 0 or (suffix == "-shm" and size % 32768 == 0
                                  and path.with_name(path.name + "-wal").is_file()))
    return meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns


def inspect_setup(work: Path, endpoint: str, lines: list[bytes], token: str) -> tuple[str, int, list]:
    """Read only private checkpointed evidence, never replay a WAL or create sidecars."""
    try:
        private(work, directory=True)
        path = work / "unsealed.sqlite"
        require(not os.path.lexists(work / "fork.sqlite"))
        before = _closed(path)
        with path.open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            meta = os.fstat(lock.fileno())
            require((meta.st_dev, meta.st_ino) == before[:2])
            uri = path.absolute().as_uri() + "?mode=ro&immutable=1"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                result = _check(db, endpoint, lines, token)
            require(_closed(path) == before)
            return result
    except (OSError, sqlite3.Error, LookupError, TypeError, ValueError, RecursionError, OverflowError):
        raise ValueError("unsealed setup verification failed") from None
