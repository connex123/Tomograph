"""Disposable lab wrapper, installed as vx only inside the pending drill."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time


def main(args):
    real = os.environ["TOMO_REAL_VX"]
    target = os.environ["TOMO_PENDING_TARGET"]
    drop = os.environ.get("TOMO_DROP_READ")
    if len(args) < 2 or args[0] != "machine":
        sys.exit("unexpected CLI call")
    action = args[1]
    if action in ("hibernate", "wake"):
        if args[2:] != [target]:
            sys.exit("wrong mutation target")
        # Count at the CLI boundary, independently of the Rust intent files.
        event = dict(action=action, machine=1, at_ns=time.monotonic_ns())
        with open("attempts.jsonl", "a") as stream:
            print(json.dumps(event), file=stream, flush=True)
            os.fsync(stream.fileno())
        if drop:
            sys.exit("mutation during read-only recovery")
    elif drop and action == "get":
        if args[2:] != [target, "--json"]:
            sys.exit("wrong observation target")
        # Only simulate missing evidence when a real read actually succeeded.
        data = subprocess.run([real, *args], check=True, timeout=90, stdout=subprocess.PIPE).stdout
        if json.loads(data)["id"] != target:
            sys.exit("wrong provider reply")
        with Path(drop).open("x") as stream:
            print(time.monotonic_ns(), file=stream)
        sys.exit(74)
    elif action not in ("get", "wait", "exec", "list"):
        sys.exit("unexpected machine operation")
    os.execv(real, [real, *args])


if __name__ == "__main__":
    main(sys.argv[1:])
