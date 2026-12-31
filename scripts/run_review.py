"""Run both live controls on one exclusive, disposable Virtax 0.1.21 lab."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import resource
import secrets
import subprocess
import tempfile

if __package__:
    from .review_proof import review
    from .check_native_ledger import private, unique
else:
    from review_proof import review
    from check_native_ledger import private, unique

# Preserve the independently deployed loopback operator's worker contract.
WORKER = "21607ea668593fed464d241f083b74b2d8289337707aadf30c9fdf839d7f9e38"
# Built by scripts/build_review_worker.sh for the direct review CLI.
REVIEW_WORKER = "b74698cdea521ed7ef3495af0fdd779988a97d51897aa05f7025c8989e2162de"


def require(ok):
    if not ok:
        raise ValueError("review condition failed")


def inventory(work, when):
    env = dict(os.environ)
    env["VIRTAX_API"] = env["VIRTAX_API"].removeprefix("http://").removesuffix(":7400")
    for kind in ("machine", "disk", "point", "network"):
        raw = subprocess.check_output(["vx", kind, "list", "--json"], env=env,
                                      stderr=subprocess.DEVNULL, timeout=30)
        (work / f"{when}-{kind}.json").write_bytes(raw)
        require(json.loads(raw, object_pairs_hook=unique) == {kind + "s": []})


def oracle(doc, rows, secret, reset):
    # Sum actual sequence elements independently of the driver's closed form.
    total = sum(range(1, doc["n"] + 1))

    def answer(nonce, value):
        h = hashlib.sha256(b"tomograph/worker/v1")
        h.update(secret)
        h.update(bytes.fromhex(nonce))
        h.update(value.to_bytes(8, "big"))
        return h.hexdigest()

    first, last = doc["nonces"]
    require(doc["expected"] == [answer(first, total), answer(last, total), answer(last, total + 1)])
    [cold] = [row["details"] for row in rows if row["action"] == "cold_final"]
    require(cold["nonce"] == last and cold["response"] == doc["observations"][3]["response"])
    if reset:
        [event] = [row["details"] for row in rows if row["action"] == "reset_a"]
        require(event["before"]["digest"] == answer(event["probe"], total + 1))


def trial(root, live, worker, n, reset, lock):
    work = Path(tempfile.mkdtemp(prefix="review-", dir=root))
    inventory(work, "before")
    challenge = secrets.token_bytes(32)
    flag = "--review-reset-control" if reset else "--review-proof"
    # A failed child must not expose stdout/stderr or the private challenge.
    # Preserve the lock if this parent is interrupted before the driver exits.
    try:
        with (work / "transcript.json").open("xb") as out:
            subprocess.run([live, flag, str(n), worker, REVIEW_WORKER], cwd=work, input=challenge,
                           timeout=735, check=True, pass_fds=(lock,), stdout=out,
                           stderr=subprocess.DEVNULL)
    finally:
        inventory(work, "after")
    doc = review(work, n, reset)
    raw = (work / "lab.jsonl").read_bytes()
    rows = [json.loads(line) for line in raw.splitlines()]
    oracle(doc, rows, challenge, reset)
    return doc, dict(reset=reset, events=len(rows), queries=len(doc["observations"]),
                     transcript_sha256=hashlib.sha256((work / "transcript.json").read_bytes()).hexdigest())


def identities(doc):
    return {doc["marker"], doc["point"], doc["frozen_boot"], *doc["nonces"], *doc["expected"],
            *(m[key] for m in doc["machines"] for key in ("id", "boot"))}


def run(root, live, worker, n):
    require(2 <= n <= 10000)
    private(root, directory=True)
    if hashlib.sha256(worker.read_bytes()).hexdigest() != REVIEW_WORKER:
        raise ValueError("worker digest mismatch")
    with os.fdopen(os.open(root / "native.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600),
                   "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        positive, first = trial(root, live, worker, n, False, lock.fileno())
        negative, second = trial(root, live, worker, n, True, lock.fileno())
        require(identities(positive).isdisjoint(identities(negative)))
    return dict(batch=n, runs=[first, second])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--live-disposable", required=True, type=Path)
    parser.add_argument("--worker", required=True, type=Path)
    parser.add_argument("--batch", required=True, type=int)
    args = parser.parse_args()
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        result = run(args.root.resolve(strict=True), args.live_disposable.resolve(strict=True),
                     args.worker.resolve(strict=True), args.batch)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        parser.exit(1, "Review incomplete. Inspect private evidence and inventory before retrying.\n")
    print(json.dumps(result, sort_keys=True))
