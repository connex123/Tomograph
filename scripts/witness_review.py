"""Replay independent lab lock acquisition after the original witnesses die."""
import argparse
from hashlib import sha256
import json

from identity_review import ROOT
from pending_review import counted_reply
from sibling_review import number, require

PIN = "38223cf18286ada06643dbc5c57ae8c46e8b227070baa57f325e9c44137989a6"
FIELDS = {"mode", "launch_ns", "locked_ns", "source", "blocked_ns", "exit_ns", "status"}


def analyze(report):
    return check_owners(report, delayed=False)


def check_owners(report, *, delayed):
    require(type(report) is dict and set(report) == {"schema", "reply", "attempts", "owners"}
            and report["schema"] == "tomo.witness.v1", "invalid witness recording")
    reply, owners = report["reply"], report["owners"]
    result = counted_reply(reply, report["attempts"])
    require(type(owners) is list and len(owners) == 3, "expected three witnesses")
    steps = reply["epoch"]["identity"]["steps"]
    writers = reply["epoch"]["supervisor"]["writers"]
    previous = steps["resumed"]["host"]["end_ns"]
    for i, (owner, parent, writer) in enumerate(zip(owners, reply["supervisors"], writers, strict=True)):
        require(type(owner) is dict and set(owner) == FIELDS and owner["mode"] == parent["mode"]
                and owner["source"] == ("inherited" if i == 0 else "reopened")
                and type(owner["status"]) is int and owner["status"] == parent["status"],
                "unexpected witness outcome")
        launch, locked = number(owner["launch_ns"]), number(owner["locked_ns"])
        # Only the delayed trial starts the final process before the wake owner.
        # Ownership itself must always begin after the previous owner exits.
        if delayed and i == 2:
            require(owners[0]["exit_ns"] < launch < owners[1]["launch_ns"], "wrong delayed launch")
        else:
            require(previous < launch, "overlapping witness or late lock acquisition")
        require(max(previous, launch) < locked < parent["launch_ns"], "overlapping witness or late lock acquisition")
        # The contender must fail after every possible descendant has exited.
        last = max(parent["exit_ns"], writer["exit_ns"])
        if parent["cli"] is not None:
            last = max(last, parent["cli"]["reaped_ns"])
        require(last < number(owner["blocked_ns"]) < number(owner["exit_ns"]), "invalid contention window")
        previous = owner["exit_ns"]
    require(previous < steps["stopped"]["host"]["start_ns"], "stop preceded final witness exit")
    return dict(kills=sum(o["status"] == -9 for o in owners), reopened=sum(o["source"] == "reopened" for o in owners),
                blocked=len(owners), attempts=len(report["attempts"]), confirmed=result["confirmed"],
                progress=result["progress"])


def recording():
    raw = (ROOT/"witness.json").read_bytes()
    require(sha256(raw).hexdigest() == PIN, "changed witness recording")
    return json.loads(raw)


def published():
    return analyze(recording())


def timeline(report):
    analyze(report)
    start = report["owners"][0]["launch_ns"]
    lines = ["Elapsed ms   Lab ownership across witness deaths"]

    def event(ns, label):
        lines.append(f"{(ns-start)/1_000_000:10.3f}   {label}")

    for i, (owner, parent) in enumerate(zip(report["owners"], report["reply"]["supervisors"], strict=True)):
        event(owner["launch_ns"], f"Witness {i+1} launched")
        event(owner["locked_ns"], f"Lab lock {owner['source']} and verified")
        check = parent["confirmed"]
        if check:
            event(check["end_ns"], f"Replacement confirmed B was {check['phase']}")
        if parent["cli"] is not None:
            event(report["attempts"][i]["at_ns"], f"CLI attempt to {owner['mode']} B")
            event(parent["cli"]["reaped_ns"], "Witness collected result after writer death")
        event(owner["blocked_ns"], "Contender refused after descendants exited")
        event(owner["exit_ns"], "Witness killed" if owner["status"] == -9 else "Witness exited")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeline", action="store_true", help="show events from the first witness launch")
    print(timeline(recording()) if parser.parse_args().timeline else json.dumps(published(), indent=2))
