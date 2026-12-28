"""Reproduce Tomograph's historical SQLite index-size bug on local fixtures.

Only the verifier file changes. All versions use this checkout's ledger helpers
and journal migrations. No Git history, VM, credentials or candidate input needed.
"""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import tempfile

if __package__:
    from . import check_native_ledger as ledger, recovery_source
else:
    import check_native_ledger as ledger
    import recovery_source


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "fixtures/repo-case/recovery_source.py.txt"
BEFORE = ("e7a57f018eba88c66ee59fae7429018d426f0525", "32a37e70a3f5dfbd48f8eefbb717bfc1a553b783d78269f482724e5e651b9a87")
AFTER = ("9df8f63367169365a628eb5403ed3ddff9efcb69", "e62ff530afb595adb727a5eb3b63d406e984de8ac0a9a55b91fdf2711ee1a169")
OLD = b'''            if suffix != "-shm":
                size = sidecar.lstat().st_size
            # A read-only SQLite inspection can leave the shared index
            # allocated. It carries no committed data without WAL frames.
'''
NEW = b"            size = sidecar.lstat().st_size\n"
MASK = b"""

_original = inspect_setup

def inspect_setup(*args):
    try:
        return _original(*args)
    except UnboundLocalError:
        raise ValueError("rejected") from None
"""

# Sidecar lengths in bytes. A closed connection can leave a zero-byte WAL
# alongside a shared index allocated in complete 32 KiB pages.
CASES = {
    "clean": ({}, "accepted"),
    "empty_wal": ({"wal": 0}, "accepted"),
    "one_page": ({"wal": 0, "shm": 32768}, "accepted"),
    "two_pages": ({"wal": 0, "shm": 65536}, "accepted"),
    "partial_index": ({"wal": 0, "shm": 7}, "rejected"),
    "orphan_index": ({"shm": 32768}, "rejected"),
    "pending_wal": ({"wal": 32, "shm": 32768}, "rejected"),
    "pending_rollback": ({"journal": 32}, "rejected"),
}
TOKEN = "ab" * 16
ENDPOINT = "http://192.0.2.1:7400"


def _load():
    raw = SOURCE.read_bytes()
    versions = [(BEFORE, raw), (AFTER, raw.replace(OLD, NEW, 1)),
                (("mask", ledger.REPO_MASK), raw + MASK)]
    # Pin all complete files before executing any. Compile the same bytes
    # that were checked, never re-open a path or accept a user-supplied patch.
    for (_, digest), content in versions:
        if sha256(content).hexdigest() != digest:
            raise ValueError("repository case source mismatch")
    checks = {}
    for name, ((revision, _), content) in zip(("before", "after", "mask"), versions, strict=True):
        scope = {"__package__": __package__, "__name__": name}
        exec(compile(content, revision + ":scripts/recovery_source.py", "exec"), scope)
        checks[name] = scope["inspect_setup"]
    return checks


def _journal(path):
    # Only setup verification is exercised. The later lifecycle is out of scope.
    first = dict(stage="observed", action="inventory", elapsed_us=0, details=dict(
        build="8c7846ee18fee6db", rules=10, run_token=TOKEN, empty_reads=2))
    lines = [json.dumps(first).encode() + b"\n"] + [b'{"row":%d}\n' % i for i in range(2, 16)]
    spec = ["unsealed-v1", ENDPOINT, "8c7846ee18fee6db", 10, ledger.IMAGE, "restore", "exec sleep 1800", 512, 1]
    policy = sha256(json.dumps(spec, separators=(",", ":")).encode()).digest()
    setup = sha256(policy + TOKEN.encode()).digest()
    prefix = sha256(b"".join(lines[:14])).digest()
    outbox = [[1, 1, 1, "intent"], [2, 1, 1, "dispatch"], [3, 1, 2, "completed"],
              [4, 2, 2, "intent"], [5, 2, 2, "dispatch"], [6, 2, 2, "completed"]]
    path.touch(mode=0o600)
    with closing(sqlite3.connect(path)) as db:
        for script in ("schema.sql", "effects.sql", "native.sql"):
            db.executescript((ROOT / "crates/journal/src" / script).read_text())
        db.execute("INSERT INTO runs VALUES(1,'tomograph-lab','unsealed-v1',?,3)", (policy,))
        db.execute("INSERT INTO commands VALUES(1,1,'setup',?,'completed',?)", (setup, prefix))
        db.execute("INSERT INTO commands VALUES(2,1,'dispose',?,'completed',?)", (prefix, b"empty"))
        db.executemany("INSERT INTO outbox VALUES(1,?,?,?,?)", outbox)
        db.commit()
    return lines, ("restore", 14, outbox)


def _observe(check, work, lines, expected):
    try:
        result = check(work, ENDPOINT, lines, TOKEN)
    except ValueError:
        return "rejected"
    except UnboundLocalError:
        return "UnboundLocalError"
    return "accepted" if result == expected else "wrong_result"


def run():
    checks = _load()
    checks["checkout"] = recovery_source.inspect_setup
    failures = {name: {} for name in checks}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        lines, expected = _journal(root/"base")
        for case, (sizes, verdict) in CASES.items():
            work = root/case
            work.mkdir(mode=0o700)
            files = {"unsealed.sqlite": (root/"base").read_bytes()}
            files.update({"unsealed.sqlite-" + key: bytes(size) for key, size in sizes.items()})
            for filename, data in files.items():
                path = work/filename
                path.touch(mode=0o600)
                path.write_bytes(data)
            for name, check in checks.items():
                actual = _observe(check, work, lines.copy(), expected)
                if {p.name: p.read_bytes() for p in work.iterdir()} != files:
                    raise ValueError("repository case modified journal data")
                if actual != verdict:
                    failures[name][case] = actual
    if failures != {"before": {"partial_index": "accepted", "orphan_index": "UnboundLocalError"},
                    "after": {}, "mask": {"partial_index": "accepted"}, "checkout": {}}:
        raise ValueError("repository regression or negative control changed")
    report = dict(schema="tomo.repo-case.v1", path="scripts/recovery_source.py", cases=len(CASES))
    for name, (revision, digest) in (("before", BEFORE), ("after", AFTER)):
        report[name] = dict(revision=revision, sha256=digest, passed=len(CASES)-len(failures[name]),
                            failed=failures[name])
    report["mask"] = dict(sha256=ledger.REPO_MASK, passed=len(CASES)-len(failures["mask"]), failed=failures["mask"])
    report["checkout"] = dict(passed=len(CASES), failed={})
    return report


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
