"""One disposable Linux guest. Only the two frozen batch-317 fixtures may run."""
import ctypes
import hashlib
import json
import os
import re
import resource
import stat
import subprocess
import sys

UID = 65534
SENTINEL = "/tomo-grade-sentinel"
CANDIDATES = {
    "bb8be60913a7775de75450d93e8790421559885aefaae0f602a56315ef50f39b",
    "3f3a3ebb11f0e4aedffc18e811e52d59ea852195035eb40cf9a18172050f7170",
}
CASES = "9856a6497286713313c534a18928f1c97dfbb19ef899900c6f105ad5c9df1ae8"
MAX_INPUT = 16384
HARNESS = """
import json, sys
print(total(json.load(sys.stdin)))
"""


def require(condition):
    if not condition:
        raise ValueError("invalid grading request")


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def compact(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False).encode("ascii")


def seeded_tail(seed):
    """Regenerate the six bounded retry inputs independently of the host."""
    require(type(seed) is int and 1 <= seed <= 0xffffffff)
    state = seed

    def draw():
        nonlocal state
        state ^= (state << 13) & 0xffffffff
        state ^= state >> 17
        state ^= (state << 5) & 0xffffffff
        return state

    tail = []
    for n in (1, 3, 7, 13, 23, 41):
        base = [[i + 1, 1 + draw() % 1000] for i in range(n)]
        batch = base + [base[draw() % n] for _ in range(n)]
        for j in range(len(batch) - 1, 0, -1):
            k = draw() % (j + 1)
            batch[k], batch[j] = batch[j], batch[k]
        tail.append(batch)
    return tail


def decode(raw):
    require(0 < len(raw) <= MAX_INPUT)
    doc = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    fixed = {"source", "source_sha256", "cases"}
    seeded = fixed | {"seed", "cases_sha256"}
    require(type(doc) is dict and set(doc) in (fixed, seeded, seeded | {"isolation"}))
    isolation = "isolation" in doc
    require(not isolation or doc["isolation"] is True)
    source = doc["source"]
    require(type(source) is str)
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    require(digest in CANDIDATES and doc["source_sha256"] == digest)
    cases = doc["cases"]
    require(type(cases) is list and hashlib.sha256(compact(cases[:3])).hexdigest() == CASES)
    if "seed" in doc:
        require(len(cases) == 9 and hashlib.sha256(compact(cases)).hexdigest() == doc["cases_sha256"])
        # Compact bytes preserve type differences such as 1, 1.0 and true.
        require(compact(cases[3:]) == compact(seeded_tail(doc["seed"])))
    else:
        require(len(cases) == 3)
    return source, digest, cases, isolation


def mark_boot():
    # Leave the marker in place. The next fresh copy must not inherit it.
    require(os.geteuid() == 0)
    marker = os.urandom(32)
    fd = os.open(SENTINEL, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        meta = os.fstat(fd)
        require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1)
        require(os.write(fd, marker) == len(marker))
        os.fsync(fd)
        require(os.pread(fd, len(marker) + 1, 0) == marker)
        require(os.path.samestat(meta, os.lstat(SENTINEL)))
    finally:
        os.close(fd)


def drop_privileges():
    require(os.geteuid() == 0)
    os.setgroups([])
    os.setresgid(UID, UID, UID)
    os.setresuid(UID, UID, UID)
    require(os.getresuid() == os.getresgid() == (UID, UID, UID) and not os.getgroups())


def restrict():
    # Linux PR_SET_NO_NEW_PRIVS and PR_GET_NO_NEW_PRIVS, inherited across exec.
    prctl = ctypes.CDLL(None).prctl
    prctl.argtypes = [ctypes.c_int] + [ctypes.c_ulong] * 4
    prctl.restype = ctypes.c_int
    require(prctl(38, 1, 0, 0, 0) == 0 and prctl(39, 0, 0, 0, 0) == 1)
    for limit, cap in (
        (resource.RLIMIT_CORE, 0), (resource.RLIMIT_FSIZE, 0),
        (resource.RLIMIT_NOFILE, 32), (resource.RLIMIT_CPU, 2),
        (resource.RLIMIT_AS, 128 * 1024 * 1024),
    ):
        soft, hard = resource.getrlimit(limit)
        bound = min(v for v in (cap, soft, hard) if v != resource.RLIM_INFINITY)
        resource.setrlimit(limit, (bound, bound))


def run_case(source, case):
    proc = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", source + HARNESS],
        input=compact(case), capture_output=True, timeout=3, cwd="/", env={}, close_fds=True,
    )
    require(proc.returncode == 0 and not proc.stderr)
    require(re.fullmatch(rb"(?:0|[1-9][0-9]{0,9})\n", proc.stdout))
    return proc.stdout[:-1].decode("ascii")


def main():
    os.environ.clear()
    os.chdir("/")
    os.umask(0o077)
    source, digest, cases, isolation = decode(sys.stdin.buffer.read(MAX_INPUT + 1))
    if isolation:
        mark_boot()
    drop_privileges()
    restrict()
    answers = [run_case(source, case) for case in cases]
    cases_digest = hashlib.sha256(compact(cases)).hexdigest()
    result = dict(candidate_sha256=digest, cases_sha256=cases_digest, answers=answers, uid=os.getuid())
    if isolation:
        result["isolation"] = True
    sys.stdout.buffer.write(compact(result))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit(1)
