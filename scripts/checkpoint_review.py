"""Capture a held worker or replay its redacted evidence with a reviewer challenge."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import tempfile

if __package__:
    from . import check_native_ledger as ledger
    from .review_proof import read_file, reconstruct
    from .run_review import inventory, oracle, require
else:
    import check_native_ledger as ledger
    from review_proof import read_file, reconstruct
    from run_review import inventory, oracle, require

SCHEMA = "tomo.checkpoint.v1"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def evidence(work, n, pin):
    ledger.private(work, directory=True)
    doc = json.loads(read_file(work/"transcript.json", 65536), object_pairs_hook=ledger.unique)
    counts, rows = ledger.verify_records(work)
    require(counts["events"] == 85 and counts["generations"] == 1)
    require(canonical(reconstruct(rows, n, False, doc)) == canonical(doc))
    held = rows[8]["details"]
    require(rows[8]["action"] == "checkpoint_held" and held["worker"] == pin)
    bindings = [dict(seq=i, role=r["details"]["role"], session=r["details"]["session"])
                for i, r in enumerate(rows, 1) if r["action"] == "checkpoint_bound"]
    [cold] = [r["details"] for r in rows if r["action"] == "cold_final"]
    return dict(schema=SCHEMA, continuity=doc, worker=pin, generation=held["generation"],
                capture=held["capture"], ack=held["ack"], bindings=bindings,
                cold_final=dict(nonce=cold["nonce"], response=cold["response"]))


def check_structure(bundle, pin, tomo):
    """Check the public evidence without claiming challenge verification."""
    ledger.hex_value(pin, 64)
    doc = bundle["continuity"]
    # Run the existing typed verifier on the exact redacted transcript.
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp)/"proof.json"
        path.write_bytes(canonical(doc))
        subprocess.run([tomo, "verify", path], check=True, timeout=30,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    parent, a, b, cold, late = doc["machines"]
    require([m["ready"] for m in doc["machines"]] == [7, 19, 26, 33, 46]
            and doc["point_ready"] == 12 and doc["source"] == "recorded"
            and [r["seq"] for r in doc["observations"]] == [34, 35, 36, 37, 39, 48, 49, 50, 51]
            and (doc["write_a"], doc["write_b"]) == (38, 40))
    n, marker = doc["n"], ledger.hex_value(doc["marker"])
    for identity in (doc["point"], doc["frozen_boot"], *(m[k] for m in doc["machines"] for k in ("id", "boot"))):
        ledger.hex_value(identity, 64)
    barrier = ledger.checkpoint_barrier(marker, n, parent["id"], parent["boot"], pin)
    ack = dict(status="held", barrier=barrier, n=n, marker=marker, sum=sum(range(1, n+1)), flushed=True)
    bindings = []
    for i, role, machine in ((13, "parent", parent), (20, "a", a), (27, "b", b), (47, "d", late)):
        session = ledger.checkpoint_session(barrier, doc["point"], doc["frozen_boot"], role, machine["id"])
        bindings.append(dict(seq=i, role=role, session=session))
    final = dict(nonce=doc["nonces"][1], response=doc["observations"][3]["response"])
    require(canonical(bundle) == canonical(dict(schema=SCHEMA, continuity=doc, worker=pin,
            generation=1, capture=10, ack=ack, bindings=bindings, cold_final=final)))
    return dict(batch=n, barrier=barrier, bound_workers=len(bindings))


def verify(bundle, secret, pin, tomo):
    require(len(secret) == 32)
    report = check_structure(bundle, pin, tomo)
    oracle(bundle["continuity"], [dict(action="cold_final", details=bundle["cold_final"])], secret, False)
    return dict(report, challenge_replies=8)


def capture(args, challenge):
    root, worker, live = (p.resolve(strict=True) for p in (args.root, args.worker, args.live_disposable))
    ledger.private(root, directory=True)
    require(2 <= args.batch <= 10000 and hashlib.sha256(worker.read_bytes()).hexdigest() == args.worker_sha256)
    with os.fdopen(os.open(root/"native.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        work = Path(tempfile.mkdtemp(prefix="checkpoint-", dir=root))
        print("Private checkpoint job", work.name, file=sys.stderr)
        inventory(work, "before")
        try:
            with (work/"transcript.json").open("xb") as out, (work/"driver.log").open("xb") as err:
                subprocess.run([live, "--review-checkpoint", str(args.batch), worker, args.worker_sha256],
                               cwd=work, input=challenge, check=True, timeout=735,
                               pass_fds=(lock.fileno(),), stdout=out, stderr=err)
        finally:
            inventory(work, "after")
        return evidence(work, args.batch, args.worker_sha256)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--replay", type=Path)
    group.add_argument("--live-disposable", type=Path)
    parser.add_argument("--worker-sha256", required=True)
    parser.add_argument("--tomo", type=Path, required=True)
    parser.add_argument("--batch", type=int)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--worker", type=Path)
    args = parser.parse_args()
    live_args = (args.batch, args.root, args.worker)
    if (args.replay and any(v is not None for v in live_args)) or (not args.replay and None in live_args):
        parser.error("only live capture requires --batch, --root and --worker")
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        secret = sys.stdin.buffer.read(33)
        require(len(secret) == 32)
        ledger.hex_value(args.worker_sha256, 64)
        binary = args.tomo.resolve(strict=True)
        data = (json.loads(read_file(args.replay, 65536), object_pairs_hook=ledger.unique)
                if args.replay else capture(args, secret))
        summary = verify(data, secret, args.worker_sha256, binary)
        print(canonical(summary if args.replay else data).decode())
    except (ValueError, LookupError, TypeError, RecursionError, OverflowError, OSError, subprocess.SubprocessError):
        parser.exit(1, "Checkpoint review failed. For a live job inspect private evidence and inventory before retry.\n")
