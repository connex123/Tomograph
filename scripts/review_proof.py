"""Reconstruct a recorded public continuity transcript from a closed private run.

The ledger verifier checks the private protocol, including sequence, inventory,
challenge responses, and cleanup. This module independently reproduces the
export and requires exact typed JSON agreement. Neither check authenticates
the provider or has access to the guest's secret.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat

if __package__:
    from . import check_native_ledger as ledger
else:
    import check_native_ledger as ledger


def require(condition):
    if not condition:
        raise ValueError


def read_file(path, limit):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
        info = os.fstat(f.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= limit)
        data = f.read(limit + 1)
        require(0 < len(data) == info.st_size)
        return data


def reconstruct(rows, n, reset, public):
    def one(stage, action, role=None):
        [match] = [(seq, row["details"]) for seq, row in enumerate(rows, 1)
                   if row["stage"] == stage and row["action"] == action
                   and (role is None or row["details"].get("role") == role)]
        return match

    _, runtime = one("observed", "inventory")
    require((runtime["build"], runtime["rules"]) == ("8c7846ee18fee6db", 10))
    prepared, setup = one("observed", "prepared")
    require(setup["n"] == n)
    marker = setup["marker"]

    def alias(identity):
        return hashlib.sha256(f"{marker}/{identity}".encode("utf-8")).hexdigest()

    point_ready, point = one("observed", "point_ready")
    capture, origin = one("intent", "capture")
    require(origin["parent"] == setup["machine"] and prepared < capture < point_ready)
    machines = []
    for role, label in zip(("parent", "a", "b", "cold", "d"), ("parent", "A", "B", "C", "D")):
        restored = role in ("a", "b", "d")
        action = "restore" if restored else "boot"
        start, intent = one("intent", action, role)
        created, receipt = one("receipt", action, role)
        ready, running = one("observed", "running", role)
        require(start < created < ready and running["machine"] == receipt["machine"])
        require(intent["disk"] == receipt["disk"] == running["disk"])
        source = None
        if role == "parent":
            require(ready < prepared and receipt["machine"] == setup["machine"])
        else:
            copied, copy = one("intent", "copy_disk", role)
            require(point_ready < copied < start and copy["source"] == point["frozen_boot"])
            require(intent["point"] == point["point"])
            source = alias(copy["source"])
        machines.append(dict(role=label, created=created, ready=ready, boot=alias(receipt["disk"]),
                             id=alias(receipt["machine"]), copied_from=source,
                             point=alias(intent["point"]) if restored else None))

    write_a, a = one("observed", "write_a")
    write_b, b = one("observed", "write_b")
    require(alias(a["machine"]) == machines[1]["id"] and alias(b["machine"]) == machines[2]["id"])
    obs = []
    for seq, row in enumerate(rows, 1):
        if row["stage"] == "observed" and row["action"] == "query":
            d = row["details"]
            obs.append(dict(seq=seq, machine=alias(d["machine"]), nonce=d["nonce"], response=d["response"]))
    require(len(obs) == 9 and obs[3]["seq"] < write_a < obs[4]["seq"] < write_b
            < machines[4]["created"] < machines[4]["ready"] < obs[5]["seq"])
    require(sum(row["action"] == "reset_a" for row in rows) == int(reset))
    if reset:
        position, control = one("observed", "reset_a")
        require(machines[4]["ready"] < position < obs[5]["seq"]
                and control["machine"] == a["machine"] and control["prior_state_checked"] is True)

    nonces = [obs[i]["nonce"] for i in (0, 5)]
    answers = [obs[i]["response"]["digest"] for i in (0, 5, 6)]
    if reset:
        # The incremented answer is unobserved in a reset run.
        answers[2] = ledger.hex_value(public["expected"][2], 64)
    # Compare across all exported identifier and witness namespaces.
    values = [alias(point["point"]), alias(point["frozen_boot"]), *nonces, *answers,
              *(machine[key] for machine in machines for key in ("id", "boot"))]
    require(len(set(values)) == len(values))
    return dict(schema="tomograph/continuity/v1", source="recorded", n=n, marker=marker,
                expired_waits=0, point=alias(point["point"]), frozen_boot=alias(point["frozen_boot"]),
                point_ready=point_ready, machines=machines, write_a=write_a, write_b=write_b,
                nonces=nonces, expected=answers, observations=obs,
                inventory=dict(source="external", before=[], after=[], cleanup_complete=True))


def review(work: Path, n: int, reset: bool) -> dict:
    """Return only the checked public document. Keep failure messages private."""
    try:
        require(type(n) is int and 1 <= n <= 10000 and type(reset) is bool)
        work = Path(work)
        ledger.private(work, directory=True)
        log = work / "lab.jsonl"
        ledger.private(log)
        raw = read_file(log, 2 << 20)
        counts = ledger.verify(work)
        require(counts["generations"] == 1 and raw == read_file(log, 2 << 20))
        rows = [ledger.parse(line) for line in raw[:-1].split(b"\n")]
        public = json.loads(read_file(work / "transcript.json", 1 << 16).decode("utf-8"),
                            object_pairs_hook=ledger.unique)
        wanted = reconstruct(rows, n, reset, public)
        # Plain dict equality conflates JSON true with 1 and 0.0 with 0.
        require(json.dumps(public, sort_keys=True, allow_nan=False) ==
                json.dumps(wanted, sort_keys=True, allow_nan=False))
        return public
    except (ValueError, LookupError, TypeError, RecursionError, OSError, OverflowError):
        raise ValueError("proof review failed") from None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Verify a private run against its public transcript.")
    parser.add_argument("work", type=Path)
    parser.add_argument("n", type=int)
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()
    try:
        review(args.work, args.n, args.reset)
    except ValueError:
        parser.exit(1, "proof review failed\n")
    print("reset control verified" if args.reset else "continuity verified")
