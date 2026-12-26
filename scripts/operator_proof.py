"""Run one operator proof under the caller's exclusive lab lock.

Only live execution can recompute the challenge answers. Replay checks the
reviewed bytes and lifecycle, including the reset probe and final cold read.
The local digest detects edits, not a coordinated rewrite of private files.
"""
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess

if __package__:
    from . import check_native_ledger as ledger, review_proof, run_review
else:
    import check_native_ledger as ledger
    import review_proof
    import run_review


def validate_worker(path):
    try:
        worker = Path(path).resolve(strict=True)
        # Cargo may hard-link its output to a build artifact.
        with os.fdopen(os.open(worker, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as stream:
            info = os.fstat(stream.fileno())
            ledger.require(stat.S_ISREG(info.st_mode) and 64 <= info.st_size <= 3 * 1024 * 1024)
            data = stream.read(info.st_size + 1)
        ledger.require(len(data) == info.st_size and hashlib.sha256(data).hexdigest() == run_review.WORKER)
        return worker
    except (OSError, ValueError, TypeError, RuntimeError):
        raise ValueError("proof worker unavailable or changed") from None


def _save(path, data):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _read(path, limit):
    ledger.private(path)
    return review_proof.read_file(path, limit)


def _inventory(work, when, env=None):
    if env is not None:
        cli = dict(env)
        cli["VIRTAX_API"] = env["VIRTAX_API"].removeprefix("http://").removesuffix(":7400")
    for kind in ("machine", "disk", "point", "network"):
        path = work / f"{when}-{kind}.json"
        if env is None:
            data = _read(path, 16384)
        else:
            data = subprocess.check_output(["vx", kind, "list", "--json"], cwd=work, env=cli,
                                           stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                           timeout=30)
        ledger.require(len(data) <= 16384 and
                       json.loads(data.decode(), object_pairs_hook=ledger.unique) == {kind + "s": []})
        if env is not None:
            _save(path, data)


def _inputs(work, batch, reset):
    ledger.private(work, directory=True)
    ledger.require(type(batch) is int and 2 <= batch <= 10000 and type(reset) is bool)


def _checked(work, batch, reset, challenge=None):
    for when in ("before", "after"):
        _inventory(work, when)
    transcript = work / "transcript.json"
    journal = work / "lab.jsonl"
    raw = _read(transcript, 65536)
    log = _read(journal, 2 << 20)
    doc = review_proof.review(work, batch, reset)
    ledger.require(raw == _read(transcript, 65536) and log == _read(journal, 2 << 20))
    rows = [ledger.parse(line) for line in log[:-1].split(b"\n")]
    digest = hashlib.sha256(raw).digest()
    binding = hashlib.sha256(digest + hashlib.sha256(log).digest()).digest()
    seal = work / "review.sha256"
    if challenge is not None:
        run_review.oracle(doc, rows, challenge, reset)
        _save(seal, binding)
    else:
        ledger.require(_read(seal, 32) == binding)
    runtime = rows[0]["details"]
    return dict(schema="tomo.operator.proof.v1", batch=batch, reset=reset,
                transcript=doc, events=len(rows), build=runtime["build"], rules=runtime["rules"],
                transcript_sha256=digest.hex())


def execute(work, binary, worker, batch, reset, lock_fd, env):
    try:
        work = Path(work)
        _inputs(work, batch, reset)
        worker = validate_worker(worker)
        ledger.require(env["PATH"] and env["VIRTAX_API"] and env["VIRTAX_API_KEY"])
        _inventory(work, "before", env)
        flag = "--review-reset-control" if reset else "--review-proof"
        challenge = secrets.token_bytes(32)
        try:
            result = subprocess.run([binary, flag, str(batch), worker, run_review.WORKER],
                                    cwd=work, env=env, pass_fds=(lock_fd,), timeout=735,
                                    input=challenge, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    check=True)
        finally:
            _inventory(work, "after", env)
        data = result.stdout
        ledger.require(len(data) <= 65536 and challenge not in data
                       and challenge.hex().encode() not in data.lower())
        _save(work / "transcript.json", data)
        return _checked(work, batch, reset, challenge)
    except (OSError, ValueError, LookupError, TypeError, OverflowError, RecursionError, subprocess.SubprocessError):
        raise ValueError("operator proof failed") from None


def replay(work, batch, reset):
    try:
        work = Path(work)
        _inputs(work, batch, reset)
        return _checked(work, batch, reset)
    except (OSError, ValueError, LookupError, TypeError, OverflowError, RecursionError):
        raise ValueError("operator proof replay failed") from None
