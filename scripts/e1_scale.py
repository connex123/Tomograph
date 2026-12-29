"""Compare three and six pairs in two isolated operator processes on one lab."""
import hashlib
import ipaddress
import multiprocessing
import os
from pathlib import Path

import e1_repeat as repeat

archive, op, require = repeat.archive, repeat.op, repeat.require
FRESH, THREE, SIX = repeat.FRESH, repeat.REUSE, "repeat-six"
ROOT = Path(__file__).resolve().parents[1]/"docs/runs/e1/scale"
PIN = "fe275c237a4a13efe0013cd9851c4f14dce38d25136a04bdfceeb48f87336c84"
FIRST = ((3, FRESH), (3, THREE), (6, FRESH), (6, SIX))
SESSIONS = (FIRST, FIRST[::-1])


def plan(driver):
    base = repeat.plan(driver)
    del base["order"], base["pairs"]
    return {**base, "schema": "tomo.scale.v1", "sessions": SESSIONS}


def replay(directory, pin=None):
    arms, hashes, tokens = [], [], set()
    with archive._directory(directory) as fd:
        frozen = archive._read(fd, "plan.json", compact=True)
        plan_sha = repeat.digest(frozen)
        require(plan_sha == repeat.digest(plan(frozen["driver_sha256"])), "unexpected scale plan")
        for session, order in enumerate(SESSIONS, 1):
            for slot, (pairs, strategy) in enumerate(order, 1):
                record = archive._read(fd, f"session-{session}-{slot}.json", compact=True)
                hashes.append(repeat.digest(record))
                arms.append(dict(pairs=pairs, **repeat.arm(record, session, strategy, tokens, pairs)))
    actual = repeat.digest(dict(plan=plan_sha, arms=hashes))
    require(pin is None or pin == actual, "recording digest mismatch")
    comparisons = []
    for pairs in (3, 6):
        rows = [a for a in arms if a["pairs"] == pairs]
        for metric in ("elapsed_us", "cpu_us"):
            fresh = [a[metric] for a in rows if a["strategy"] == FRESH]
            reuse = [a[metric] for a in rows if a["strategy"] != FRESH]
            require(min(fresh) > 0, "missing reference measurement")
            savings = [100*(a-b)/a for a, b in zip(fresh, reuse, strict=True)]
            comparisons.append(dict(pairs=pairs, metric=metric, fresh=fresh, reuse=reuse,
                                    savings_pct=savings, combined_pct=100*(sum(fresh)-sum(reuse))/sum(fresh)))
    return dict(sha256=actual, plan_sha256=plan_sha, arms=arms, comparisons=comparisons)


def driver_plan(binary):
    return plan(hashlib.sha256(binary.read_bytes()).hexdigest())


def freeze(directory, binary):
    frozen = driver_plan(binary)
    directory.mkdir(mode=0o700)
    repeat.publish(directory, "plan.json", frozen)
    return repeat.digest(frozen)


def session_run(directory, root, binary, pin, session):
    require(repeat.digest(driver_plan(binary)) == pin, "driver changed")
    tokens = set()
    for slot, (pairs, strategy) in enumerate(SESSIONS[session-1], 1):
        with repeat.e1_meter.Meter(root) as meter:
            runs = [op.capture(root, binary, strategy, repeat.ROWS)
                    for _ in range(pairs if strategy == FRESH else 1)]
        record = dict(block=session, strategy=strategy, runs=runs, meter=meter.report())
        repeat.publish(directory, f"session-{session}-{slot}.json", record)
        repeat.arm(record, session, strategy, tokens, pairs)


def check_endpoint():
    # The CLI accepts a bare address. The live driver requires the full URL
    # and independently checks it against its compile-time private IP pin.
    endpoint = os.environ.get("VIRTAX_API", "")
    message = "set VIRTAX_API to http://<private IPv4>:7400"
    try:
        address = ipaddress.IPv4Address(endpoint.removeprefix("http://").removesuffix(":7400"))
    except ValueError:
        raise RuntimeError(message) from None
    require(endpoint == f"http://{address}:7400" and any(
        address in ipaddress.IPv4Network(net)
        for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")), message)
    require(os.environ.get("VIRTAX_API_KEY"), "missing dedicated lab credentials")


def capture(directory, root, binary, pin):
    op.ledger.private(directory, directory=True)
    require(repeat.digest(driver_plan(binary)) == pin, "driver changed")
    with archive._directory(directory) as fd:
        archive._read(fd, "plan.json", pin, compact=True)
    check_endpoint()
    repeat.publish(directory, "started.json", dict(plan_sha256=pin))
    for session in range(1, len(SESSIONS)+1):
        worker = multiprocessing.get_context("spawn").Process(
            target=session_run, args=(directory, root, binary, pin, session))
        worker.start()
        worker.join()
        require(worker.exitcode == 0, "incomplete session, inspect private journals")
    return replay(directory)


if __name__ == "__main__":
    repeat.cli(__doc__, freeze, capture, replay)
