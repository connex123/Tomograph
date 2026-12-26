"""Run four legacy experiments or the proof/reset pair on the exclusive disposable lab via loopback HTTP."""
import argparse
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import resource
import secrets
import subprocess
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_native_ledger import require, unique
from operator_console import Manager
from operator_http import server


def manager(args):
    return Manager(args.root, args.live_disposable, worker=args.worker, vx=args.vx)


def check_empty(vx):
    # Independent CLI reads outside the operator and its saved snapshots.
    env = dict(VIRTAX_API=os.environ["VIRTAX_API"].removeprefix("http://").removesuffix(":7400"),
               VIRTAX_API_KEY=os.environ["VIRTAX_API_KEY"], PATH="/usr/bin:/bin")
    for kind in ("machine", "disk", "point", "network"):
        raw = subprocess.check_output([vx, kind, "list", "--json"], env=env, timeout=30,
                                      stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        require(len(raw) <= 16384 and json.loads(raw, object_pairs_hook=unique) == {kind+"s": []})


def exact(actual, wanted):
    require(json.dumps(actual, sort_keys=True, allow_nan=False)
            == json.dumps(wanted, sort_keys=True, allow_nan=False))


def check_proof(work, result, batch, reset, seen):
    from review_proof import read_file, review
    from run_review import identities

    doc = review(work, batch, reset)
    digest = hashlib.sha256(read_file(work / "transcript.json", 65536)).hexdigest()
    events = len(read_file(work / "lab.jsonl", 2 << 20).splitlines())
    exact(result, dict(schema="tomo.operator.proof.v1", batch=batch, reset=reset,
                       transcript=doc, events=events, build="8c7846ee18fee6db", rules=10,
                       transcript_sha256=digest))
    values = identities(doc) | {digest}
    require(len(values) == 19 and seen.isdisjoint(values))
    seen.update(values)
    # The operator checks the secret-dependent answers in memory. Recompute
    # the sums here and check all nine public answers against the witness.
    total = sum(range(1, batch + 1))
    for i, (obs, role) in enumerate(zip(doc["observations"], (0, 1, 2, 3, 2, 0, 1, 2, 4),
                                        strict=True)):
        second = i >= 5
        empty = i == 3 or (reset and i == 6)
        require(obs["machine"] == doc["machines"][role]["id"]
                and obs["nonce"] == doc["nonces"][int(second)])
        exact(obs["response"], dict(n=batch, status="empty" if empty else "ready",
                                    marker=doc["marker"] + {6: "-A", 7: "-B"}.get(i, ""),
                                    sum=None if empty else total + int(i == 6),
                                    digest=None if empty else doc["expected"][int(second)+int(i == 6)]))
    exact(doc["inventory"], dict(source="external", before=[], after=[], cleanup_complete=True))
    return dict(reset=reset, events=events, build=result["build"], rules=result["rules"],
                queries=len(doc["observations"]), transcript_sha256=digest, inventory_empty=True,
                cli_inventory_empty=True, continuity_verified=not reset)


def exercise(port, token, args):
    def call(path, expected, payload=None, auth=True):
        headers = {"Origin": f"http://127.0.0.1:{port}", "Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = "Bearer " + token
        client = HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            client.request("POST" if payload else "GET", path,
                           json.dumps(payload) if payload else None, headers)
            response = client.getresponse()
            raw = response.read()
            if response.status != expected or token.encode() in raw:
                raise RuntimeError(f"Unexpected response from {path} ({response.status})")
            return raw
        finally:
            client.close()

    call("/", 200, auth=False)
    call("/api/status", 401, auth=False)
    rows, seen = [], set()
    proof = args.worker is not None
    modes = ("proof", "reset") if proof else ("continuity", "correct", "buggy", "value")
    for mode in modes:
        batch = args.batch if proof else (17 if mode == "continuity" else 10000)
        if proof:
            check_empty(args.vx)
        payload = dict(mode=mode, batch=batch, request_id=secrets.token_hex(16))
        call("/api/run", 401, payload, auth=False)
        call("/api/run", 202, payload)
        call("/api/run", 409, dict(payload, request_id=secrets.token_hex(16)))
        counts = set()
        deadline = time.monotonic() + 800
        while True:
            state = json.loads(call("/api/status", 200), object_pairs_hook=unique)
            require(state["proof_enabled"] is proof)
            progress = state["progress"]
            if proof:
                require({"count", "status"} <= set(progress) and type(progress["count"]) is int
                        and progress["count"] >= 0 and type(progress["status"]) is str)
            if state["state"] != "running":
                break
            if proof:
                require(state["result"] is None)
            counts.add(progress["count"])
            if time.monotonic() > deadline:
                raise TimeoutError("Check private lab state before continuing")
            time.sleep(.2)
        if proof:
            check_empty(args.vx)
        if (state["state"] != "complete" or state["mode"] != mode or state["batch"] != batch
                or progress["status"] != "Final inventory empty" or len(counts) < 2):
            raise RuntimeError(f"{mode} incomplete ({state['state']}, {progress['status']})")
        call("/api/run", 409, payload)
        reopened = manager(args)
        if proof:
            exact(reopened.status(), state)
        if reopened.start(mode, batch, payload["request_id"]):
            raise RuntimeError("Replay accepted after reopening database")
        result = state["result"]
        if proof:
            exact(reopened.status(), state)
            summary = check_proof(args.root / ("job-" + payload["request_id"]), result, batch,
                                  mode == "reset", seen)
            require(progress["count"] == summary["events"])
            rows.append(dict(mode=mode, batch=batch, progress_updates=len(counts), **summary))
            continue
        rows.append(dict(mode=mode, batch=batch, progress_updates=len(counts),
                         events=progress["count"], receipts=progress["receipts"],
                         inventory_empty=result["inventory_empty"], passed=result.get("passed"),
                         reward=result.get("reward"), continuity_verified=result.get("verified")))
    print(json.dumps(dict(unauthenticated=401, concurrent=409, replay=409,
                          replay_after_reopen=False, runs=rows)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--live-disposable", type=Path, required=True)
    parser.add_argument("--worker", type=Path)
    parser.add_argument("--vx", type=Path)
    parser.add_argument("--batch", type=int, default=317)
    args = parser.parse_args()
    if (args.worker is None) != (args.vx is None):
        parser.error("--worker and --vx must be supplied together")
    if not 2 <= args.batch <= 10000:
        parser.error("--batch must be between 2 and 10000")
    if args.vx is not None:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        args.vx = args.vx.resolve(strict=True)
    if not all(os.environ.get(k) for k in ("VIRTAX_API", "VIRTAX_API_KEY")):
        parser.error("Configure the dedicated lab first")
    os.umask(0o077)
    token = secrets.token_urlsafe(32)
    with server(manager(args), token, 0) as app:
        threading.Thread(target=app.serve_forever, daemon=True).start()
        try:
            exercise(app.server_port, token, args)
        finally:
            app.shutdown()
