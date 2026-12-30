"""Replay counted Virtax CLI attempts while recovery reads are withheld."""
import argparse
from hashlib import sha256
import json

import reply_review
from identity_review import ROOT
from sibling_review import number, require

PIN = "384a56f2f53c6ff568010e4e8b4afb3a08edc0daa48c66333a9858d274822a12"
ACTIONS = ("hibernate", "wake")


def counted_reply(reply, attempts):
    result = reply_review.analyze(reply)
    require(type(attempts) is list and len(attempts) == 2, "expected two mutation attempts")
    for i, action in enumerate(ACTIONS):
        parent = reply["supervisors"][i]
        writer = reply["epoch"]["supervisor"]["writers"][i]
        cli = parent["cli"]
        attempt = attempts[i]
        require(type(attempt) is dict and set(attempt) == {"action", "machine", "at_ns"}
                and attempt["action"] == action and number(attempt["machine"]) == 1, "wrong mutation target")
        after = writer["launch_ns"]
        if action == "wake":
            after = reply["epoch"]["identity"]["steps"]["hibernated"]["host"]["end_ns"]
        # The CLI observer can run before or after the writer's spawn marker.
        require(after < number(attempt["at_ns"]) < cli["done_ns"], "mutation outside dispatch window")
    return result


def analyze(report):
    require(type(report) is dict and set(report) == {"schema", "reply", "attempts", "refusals"}
            and report["schema"] == "tomo.pending.v1", "invalid pending recording")
    reply = report["reply"]
    attempts, refusals = report["attempts"], report["refusals"]
    result = counted_reply(reply, attempts)
    require(type(refusals) is list and len(refusals) == 4, "expected four refused recoveries")
    for i, action in enumerate(ACTIONS):
        parent, replacement = reply["supervisors"][i:i+2]
        cli = parent["cli"]
        previous = cli["reaped_ns"]
        for refusal in refusals[2*i:2*i+2]:
            require(type(refusal) is dict and set(refusal) == {"pending", "start_ns", "drop_ns", "end_ns", "status"}
                    and refusal["pending"] == action and number(refusal["status"]) == 76, "invalid refusal")
            require(previous < number(refusal["start_ns"]) < number(refusal["drop_ns"])
                    < number(refusal["end_ns"]) < replacement["launch_ns"], "invalid refusal window")
            previous = refusal["end_ns"]
    return dict(attempts=len(attempts), refusals=len(refusals), confirmed=result["confirmed"],
                progress=result["progress"])


def recording():
    raw = (ROOT/"pending.json").read_bytes()
    require(sha256(raw).hexdigest() == PIN, "changed pending recording")
    return json.loads(raw)


def published():
    return analyze(recording())


def timeline(report):
    analyze(report)
    parents = report["reply"]["supervisors"]
    start = parents[0]["launch_ns"]
    lines = ["Elapsed ms   Counted Virtax CLI attempts on B"]

    def event(ns, label):
        lines.append(f"{(ns-start)/1_000_000:10.3f}   {label}")

    for i, attempt in enumerate(report["attempts"]):
        action = attempt["action"]
        event(attempt["at_ns"], f"CLI attempt {i+1} to {action} B")
        cli = parents[i]["cli"]
        event(cli["observed"]["end_ns"], f"Witness observed B was {cli['observed']['phase']}")
        event(cli["reaped_ns"], "Witness collected result after writer death")
        for refusal in report["refusals"][2*i:2*i+2]:
            event(refusal["drop_ns"], "Recovery read withheld")
            event(refusal["end_ns"], f"Recovery refused, {action} still pending")
        check = parents[i+1]["confirmed"]
        event(check["end_ns"], f"Replacement confirmed B was {check['phase']}")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeline", action="store_true", help="show events from the first supervisor launch")
    print(timeline(recording()) if parser.parse_args().timeline else json.dumps(published(), indent=2))
