"""Run four real experiments on the exclusive disposable lab via loopback HTTP."""
import argparse
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import secrets
import sys
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from operator_console import Manager
from operator_http import server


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
    rows = []
    for mode in ("continuity", "correct", "buggy", "value"):
        batch = 17 if mode == "continuity" else 10000
        payload = dict(mode=mode, batch=batch, request_id=secrets.token_hex(16))
        call("/api/run", 401, payload, auth=False)
        call("/api/run", 202, payload)
        call("/api/run", 409, dict(payload, request_id=secrets.token_hex(16)))
        counts = set()
        deadline = time.monotonic() + 800
        while True:
            state = json.loads(call("/api/status", 200))
            progress = state["progress"]
            if state["state"] != "running":
                break
            counts.add(progress["count"])
            if time.monotonic() > deadline:
                raise TimeoutError("Check private lab state before continuing")
            time.sleep(.2)
        if (state["state"] != "complete" or state["mode"] != mode or state["batch"] != batch
                or progress["status"] != "Final inventory empty" or len(counts) < 2):
            raise RuntimeError(f"{mode} incomplete ({state['state']}, {progress['status']})")
        call("/api/run", 409, payload)
        if Manager(args.root, args.live_disposable).start(mode, batch, payload["request_id"]):
            raise RuntimeError("Replay accepted after reopening database")
        result = state["result"]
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
    args = parser.parse_args()
    if not all(os.environ.get(k) for k in ("VIRTAX_API", "VIRTAX_API_KEY")):
        parser.error("Configure the dedicated lab first")
    os.umask(0o077)
    token = secrets.token_urlsafe(32)
    with server(Manager(args.root, args.live_disposable), token, 0) as app:
        threading.Thread(target=app.serve_forever, daemon=True).start()
        try:
            exercise(app.server_port, token, args)
        finally:
            app.shutdown()
