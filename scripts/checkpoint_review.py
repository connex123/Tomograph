"""Capture a held worker or replay its redacted evidence with a reviewer challenge."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import signal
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from infra.test_live_crash import cli_env, inventory as retained

RECOVERED = "tomo.checkpoint.v2"
SCHEMA = "tomo.checkpoint.v1"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def recovery(doc, generation):
    require(type(generation) is int and 2 <= generation < 2**63)
    return dict(first_event=11, generation=generation, operation=10, inventory_reads=2,
                point=doc["point"], frozen_boot=doc["frozen_boot"], parent=doc["machines"][0]["id"])


def evidence(work, n, pin, pending=None):
    ledger.private(work, directory=True)
    doc = json.loads(read_file(work/"transcript.json", 65536), object_pairs_hook=ledger.unique)
    counts, rows, writers = ledger.verify_writers(work)
    require(counts["events"] == 85)
    extra = {}
    if pending:
        prefix, fence = pending
        require(rows[:10] == prefix and writers == [(1, 1), (11, fence + 1)])
        extra["recovery"] = recovery(doc, fence + 1)
    else:
        require(counts["generations"] == 1)
    require(canonical(reconstruct(rows, n, False, doc)) == canonical(doc))
    held = rows[8]["details"]
    require(rows[8]["action"] == "checkpoint_held" and held["worker"] == pin)
    bindings = [dict(seq=i, role=r["details"]["role"], session=r["details"]["session"])
                for i, r in enumerate(rows, 1) if r["action"] == "checkpoint_bound"]
    [cold] = [r["details"] for r in rows if r["action"] == "cold_final"]
    return dict(**extra, schema=RECOVERED if pending else SCHEMA, continuity=doc, worker=pin, generation=held["generation"],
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
    extra = {}
    if bundle["schema"] == RECOVERED:
        extra["recovery"] = recovery(doc, bundle["recovery"]["generation"])
    require(canonical(bundle) == canonical(dict(**extra, schema=RECOVERED if extra else SCHEMA, continuity=doc, worker=pin,
            generation=1, capture=10, ack=ack, bindings=bindings, cold_final=final)))
    return dict(batch=n, barrier=barrier, bound_workers=len(bindings))


def verify(bundle, secret, pin, tomo):
    require(len(secret) == 32)
    report = check_structure(bundle, pin, tomo)
    oracle(bundle["continuity"], [dict(action="cold_final", details=bundle["cold_final"])], secret, False)
    return dict(report, challenge_replies=8)


def inspect(work, endpoint, n, pin, challenge, *, inventory_reader=None):
    prefix, fence = ledger.checkpoint_snapshot(work, endpoint)
    token = prefix[0]["details"]["run_token"].encode()
    marker = hashlib.sha256(b"tomo-held-recovery-v1/" + token + challenge).hexdigest()[:32]
    held = prefix[8]["details"]
    require(held["worker"] == pin and held["ack"]["marker"] == marker and held["ack"]["n"] == n)
    read = retained if inventory_reader is None else inventory_reader
    first, second = read(cli_env()), read(cli_env())
    require(first == second and first.machine_phases == second.machine_phases)
    require(first["machine"] == [held["machine"]] and not first["network"]
            and first.machine_phases.get(held["machine"], "running") == "running"
            and len(first["point"]) == 1 and held["boot"] in first["disk"]
            and len(first["disk"]) in (1, 2))
    require(ledger.checkpoint_snapshot(work, endpoint) == (prefix, fence))
    return prefix, fence


def manifest(work, identity, create):
    path = work/"identity.json"
    raw = canonical(identity)
    if create:
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        fd = os.open(work, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    ledger.private(path)
    require(read_file(path, 4096) == raw)


def capture(args, challenge):
    root, worker, live = (p.resolve(strict=True) for p in (args.root, args.worker, args.live_disposable))
    ledger.private(root, directory=True)
    pin, n = args.worker_sha256, args.batch
    require(2 <= n <= 10000 and hashlib.sha256(worker.read_bytes()).hexdigest() == pin)
    resume, cut = args.resume_capture, args.disconnect_capture
    endpoint = os.environ["VIRTAX_API"]
    with os.fdopen(os.open(root/"native.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), "r+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if resume is not None:
            require(re.fullmatch(r"checkpoint-[a-z0-9_]{8}", resume))
            work = root/resume
            ledger.private(work, directory=True)
        else:
            work = Path(tempfile.mkdtemp(prefix="checkpoint-", dir=root))
            inventory(work, "before")
        print("Private checkpoint job", work.name, file=sys.stderr)
        output, log = work/"transcript.json", work/"driver.log"
        if cut or resume:
            with live.open("rb") as binary:
                hasher = hashlib.sha256()
                for block in iter(lambda: binary.read(1 << 20), b""):
                    hasher.update(block)
                digest = hasher.hexdigest()
            manifest(work, dict(job=work.name, endpoint=endpoint, driver=digest, worker=pin,
                                batch=n, challenge=hashlib.sha256(challenge).hexdigest()), cut)
        pending = None
        if resume:
            ledger.private(output)
            ledger.private(log)
            require(output.stat().st_size == 0)
            pending = inspect(work, endpoint, n, pin, challenge)
        if not args.check_only:
            flag = "--resume-checkpoint" if resume else "--disconnect-checkpoint" if cut else "--review-checkpoint"

            def stream(path):
                flags = os.O_WRONLY | os.O_NOFOLLOW | (os.O_APPEND if resume else os.O_CREAT | os.O_EXCL)
                return os.fdopen(os.open(path, flags, 0o600), "ab")

            with stream(output) as out, stream(log) as err:
                result = subprocess.run([live, flag, str(n), worker, pin], cwd=work, input=challenge,
                                        timeout=735, pass_fds=(lock.fileno(),), stdout=out, stderr=err)
            if not cut:
                inventory(work, "after")
                result.check_returncode()
                return evidence(work, n, pin, pending)
            require(result.returncode == -signal.SIGKILL and output.stat().st_size == 0)
            pending = inspect(work, endpoint, n, pin, challenge)
        return dict(schema="tomo.checkpoint-pending.v1", job=work.name, events=10,
                    generation=pending[1], published=False)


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
    fault = parser.add_mutually_exclusive_group()
    fault.add_argument("--disconnect-capture", action="store_true")
    fault.add_argument("--resume-capture")
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    if (args.check_only and not args.resume_capture) or (args.replay and
            (args.disconnect_capture or args.resume_capture is not None)):
        parser.error("capture recovery requires live mode and check-only requires a resume job")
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
        if not (args.disconnect_capture or args.check_only):
            summary = verify(data, secret, args.worker_sha256, binary)
        print(canonical(summary if args.replay else data).decode())
    except (ValueError, LookupError, TypeError, RuntimeError, OverflowError, OSError, subprocess.SubprocessError):
        parser.exit(1, "Checkpoint review failed. For a live job inspect private evidence and inventory before retry.\n")
