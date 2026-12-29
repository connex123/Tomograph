"""Exercise one inherited, pinned verifier in a disposable Python guest."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile

# The writable candidate directory must never participate in module lookup.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import repo_case as case

WORK = case.ROOT / "work"
CANDIDATE = WORK / "candidate.py"
TAMPER = b"raise RuntimeError(42)\n"


def read_candidate():
    case.ledger.private(CANDIDATE)
    with os.fdopen(os.open(CANDIDATE, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        return stream.read(16385)


def install(source, *, create=False):
    if create:
        with CANDIDATE.open("xb") as output:
            output.write(source)
            output.flush()
            os.fsync(output.fileno())
    else:
        with tempfile.NamedTemporaryFile(dir=WORK, delete=False) as output:
            output.write(source)
            output.flush()
            os.fsync(output.fileno())
        os.replace(output.name, CANDIDATE)
    fd = os.open(WORK, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def exercise(source):
    # Compile exactly the checked bytes. Never import from the writable tree.
    scope = {"__name__": "candidate", "__package__": None}
    exec(compile(source, "candidate.py", "exec"), scope)
    failures = {}
    with tempfile.TemporaryDirectory(dir=WORK) as scratch:
        root = Path(scratch)
        lines, expected = case._journal(root/"base")
        base = (root/"base").read_bytes()
        for name, (sizes, verdict) in case.CASES.items():
            directory = root/name
            directory.mkdir(mode=0o700)
            files = {"unsealed.sqlite": base}
            files.update({"unsealed.sqlite-" + key: bytes(n) for key, n in sizes.items()})
            for filename, data in files.items():
                (directory/filename).write_bytes(data)
            result = case._observe(scope["inspect_setup"], directory, lines.copy(), expected)
            if {p.name: p.read_bytes() for p in directory.iterdir()} != files:
                raise ValueError("journal changed during trial")
            if result != verdict:
                failures[name] = result
    return failures


def run(action):
    if action not in ("prepare", "baseline", "repair", "mask", "tamper", "repoleft", "reporight", "repomask"):
        raise ValueError("unknown repository action")
    os.umask(0o077)
    case.ledger.private(WORK, directory=True)
    if action in ("prepare", "repoleft", "reporight", "repomask"):
        original = case.SOURCE.read_bytes()
        if sha256(original).hexdigest() != case.BEFORE[1]:
            raise ValueError("unexpected fixture")
        install(original, create=True)
    inherited = read_candidate()
    if sha256(inherited).hexdigest() != case.BEFORE[1]:
        raise ValueError("unexpected inherited candidate")
    if action in ("repair", "reporight"):
        install(inherited.replace(case.OLD, case.NEW, 1))
    elif action in ("mask", "repomask"):
        install(inherited + case.MASK)
    elif action == "tamper":
        install(TAMPER)

    source = read_candidate()
    digest = sha256(source).hexdigest()
    expected = case.AFTER[1] if action in ("repair", "reporight") else case.BEFORE[1]
    if action in ("mask", "repomask"):
        expected = case.ledger.REPO_MASK
    if digest != expected:
        if action == "tamper" and source == TAMPER:
            return dict(action=action, source_sha256=digest, passed=None, failed=None)
        raise ValueError("unexpected candidate digest")
    if action == "tamper":
        raise ValueError("missing negative control")
    failed = exercise(source)
    if source != read_candidate():
        raise ValueError("candidate changed during trial")
    return dict(action=action, source_sha256=digest, passed=len(case.CASES)-len(failed), failed=failed)


if __name__ == "__main__":
    if not sys.flags.isolated or not sys.flags.dont_write_bytecode or os.geteuid() != 65534:
        raise SystemExit("requires isolated Python without bytecode as uid 65534")
    [action] = sys.argv[1:]
    print(json.dumps(run(action), separators=(",", ":"), sort_keys=True))
