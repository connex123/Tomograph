"""Run checked SQLite ledger bytes from a private two-file guest directory."""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT/"fixtures/multifile-case"
WORK = ROOT/"work"
NAMES = ("journal.py", "balance.py")
VERSIONS = {"before": ("before", "before"), "writer_only": ("after", "before"),
            "reader_only": ("before", "after"), "after": ("after", "after")}
# Pins cover both logical paths, lengths, bytes, version and protected cases.
PINS = {
    "before": "74d8106330ab644c903674fd4ebe98ac82856c20febf4d12449106f2311b58ef",
    "writer_only": "cd1dc068ed1a9ec34a4c11ceb9c5f339905c7a1d47fdfdc24254a0244aeae248",
    "reader_only": "09e313555b85fc492e9b42c949748f1e5558c5cf6b487fad7fa5e57afb38e46c",
    "after": "fc3e41d24fea441f7c0aa89b94d7277bb47535f5d212f5cdf0f94c35b7794ba1",
}


def checked(version, sources, cases):
    files = {name: dict(sha256=sha256(raw).hexdigest(), bytes=len(raw)) for name, raw in sources.items()}
    manifest = dict(schema="tomo.multifile.manifest.v1", version=version,
                    cases_sha256=sha256(cases).hexdigest(), files=files)
    pin = sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if pin != PINS[version]:
        raise ValueError("unexpected source pair or protected cases")
    return pin


def read_pair():
    if set(os.listdir(WORK)) != set(NAMES):
        raise ValueError("wrong candidate paths")
    sources = {}
    for name in NAMES:
        with os.fdopen(os.open(WORK/name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.geteuid() or info.st_gid != os.getegid()
                    or info.st_nlink != 1 or not 1 <= info.st_size <= 8192):
                raise ValueError("invalid candidate metadata")
            sources[name] = stream.read(8193)
    return sources


def install(name, content):
    with tempfile.NamedTemporaryFile(dir=WORK, delete=False) as output:
        output.write(content)
        output.flush()
        os.fsync(output.fileno())
    os.replace(output.name, WORK/name)
    fd = os.open(WORK, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def exercise(sources, cases):
    modules = {}
    for name, raw in sources.items():
        scope = {"__name__": name, "__builtins__": {}}
        exec(compile(raw, name, "exec"), scope)
        modules[name] = scope
    failed = {}
    for name, case in cases.items():
        with closing(sqlite3.connect(":memory:")) as db:
            modules["journal.py"]["initialize"](db)
            with db:
                inserted = [modules["journal.py"]["append"](db, *row) for row in case["postings"]]
            db.execute("PRAGMA query_only = ON")
            balance = modules["balance.py"]["balance"](db, *case["read"])
            if type(balance) is not int or any(type(n) is not int for n in inserted):
                raise ValueError("non-integer result")
            if inserted != case["inserted"] or balance != case["balance"]:
                failed[name] = dict(inserted=inserted, balance=balance)
    return failed


def run(action):
    grade = action.startswith("grade_")
    version = action.removeprefix("grade_") if grade else action
    if action in ("baseline", "prepare", "tamper"):
        version = "before"
    if version not in VERSIONS:
        raise ValueError("unknown ledger action")
    os.umask(0o077)
    info = WORK.lstat()
    if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700
            or info.st_uid != os.geteuid() or info.st_gid != os.getegid()):
        raise ValueError("private candidate directory required")
    cases = (FIXTURES/"cases.json").read_bytes()
    if grade or action == "prepare":
        if os.listdir(WORK):
            raise ValueError("candidate directory already staged")
        inherited = {}
    else:
        inherited = read_pair()
        checked("before", inherited, cases)

    # Fresh graders reconstruct the requested pair independently. Children
    # retain any unchanged file from the captured parent.
    target = {name: (FIXTURES/revision/(name+".txt")).read_bytes()
              for name, revision in zip(NAMES, VERSIONS[version], strict=True)}
    checked(version, target, cases)
    for name in NAMES:
        if inherited.get(name) != target[name]:
            install(name, target[name])
    if action == "tamper":
        install("balance.py", b"unapproved")
        altered = read_pair()
        if altered != {**target, "balance.py": b"unapproved"}:
            raise ValueError("unexpected negative control")
        return dict(action=action, source_sha256=sha256(altered["balance.py"]).hexdigest(),
                    passed=None, failed=None)

    sources = read_pair()
    digest = checked(version, sources, cases)
    tests = json.loads(cases)
    failed = exercise(sources, tests)
    if read_pair() != sources:
        raise ValueError("source pair changed during trial")
    return dict(action=action, source_sha256=digest, passed=len(tests)-len(failed), failed=failed)


if __name__ == "__main__":
    if not sys.flags.isolated or not sys.flags.dont_write_bytecode or os.geteuid() != 65534:
        raise SystemExit("requires isolated Python without bytecode as uid 65534")
    [action] = sys.argv[1:]
    print(json.dumps(run(action), separators=(",", ":"), sort_keys=True))
