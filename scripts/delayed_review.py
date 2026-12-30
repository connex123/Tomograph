"""Replay a contender launched before the wake race but acquiring ownership after it."""
import argparse
from copy import deepcopy
from hashlib import sha256
import json

from identity_review import ROOT
from race_review import CONTENDER, check_calls
from sibling_review import number, require
from witness_review import check_owners

PIN = "3ad4c5da10f4e1b29f769697e83d5d0f5db1f5b18b8d5b2b3dcd20052647fed6"
SCHEDULE = {"release_ns", "loser_exit_ns", "resume_ns", "contenders"}


def analyze(report):
    require(type(report) is dict and set(report) == {"schema", "witness", "schedule"}
            and report["schema"] == "tomo.delayed.v1", "invalid delayed recording")
    witness, schedule = report["witness"], report["schedule"]
    result = check_owners(witness, delayed=True)
    _, wake, recover = witness["owners"]
    require(type(schedule) is dict and set(schedule) == SCHEDULE and type(schedule["contenders"]) is list
            and len(schedule["contenders"]) == 3, "expected three contenders")
    release, exit_ns, resume = (number(schedule[k]) for k in ("release_ns", "loser_exit_ns", "resume_ns"))
    contenders = schedule["contenders"]
    for c in contenders:
        require(type(c) is dict and set(c) == CONTENDER and type(c["status"]) is int
                and type(c["calls"]) is list, "invalid contender")
        require(number(c["launch_ns"]) < number(c["ready_ns"]) < release < number(c["try_ns"]),
                "invalid release order")

    winner, loser = sorted(contenders[:2], key=lambda c: c["status"])
    delayed = contenders[2]
    require(winner["status"] == wake["status"] and loser["status"] == 75
            and winner["launch_ns"] == wake["launch_ns"] != loser["launch_ns"]
            and winner["try_ns"] < wake["locked_ns"], "invalid wake owner")
    require(max(winner["try_ns"], loser["try_ns"]) < exit_ns < wake["exit_ns"] and not loser["calls"],
            "invalid busy exit or loser called CLI")
    require(delayed["status"] == recover["status"] and delayed["launch_ns"] == recover["launch_ns"]
            and delayed["launch_ns"] < loser["launch_ns"]
            and wake["exit_ns"] < resume < delayed["try_ns"] < recover["locked_ns"],
            "invalid delayed handoff")
    check_calls(winner["calls"], witness, 1)
    check_calls(delayed["calls"], witness, 2)
    return dict(busy=int(loser["status"] == 75), loser_calls=len(loser["calls"]),
                delayed_mutations=sum(c["action"] in ("wake", "hibernate") for c in delayed["calls"]),
                attempts=result["attempts"], progress=result["progress"])


def recording():
    raw = (ROOT/"delayed.json").read_bytes()
    require(sha256(raw).hexdigest() == PIN, "changed delayed recording")
    return json.loads(raw)


def published():
    return analyze(recording())


def timeline(report):
    analyze(report)
    witness, schedule = report["witness"], report["schedule"]
    original, wake, recover = witness["owners"]
    parents = witness["reply"]["supervisors"]
    delayed = schedule["contenders"][2]
    events = [(original["exit_ns"], "Original owner killed"),
              (delayed["launch_ns"], "Delayed contender launched"),
              (schedule["release_ns"], "Two other contenders released"),
              (wake["locked_ns"], "Wake owner verified the lab lock"),
              (schedule["loser_exit_ns"], "Busy contender exited without calling the CLI"),
              (parents[1]["confirmed"]["end_ns"], "Wake owner confirmed B was hibernated"),
              (witness["attempts"][1]["at_ns"], "Single wake attempt"),
              (parents[1]["cli"]["observed"]["end_ns"], "Witness observed B running"),
              (wake["exit_ns"], "Wake owner killed"),
              (schedule["resume_ns"], "Delayed contender released"),
              (delayed["try_ns"], "Delayed contender attempted ownership"),
              (recover["locked_ns"], "Delayed contender verified the lab lock"),
              (parents[2]["confirmed"]["end_ns"], "Fresh reads confirmed B running"),
              (recover["exit_ns"], "Recovery finished without another mutation")]
    lines = ["Elapsed ms   Recovery by a delayed contender"]
    start = original["launch_ns"]
    lines.extend(f"{(ns-start)/1_000_000:10.3f}   {label}" for ns, label in sorted(events))
    return "\n".join(lines)


CHALLENGES = ("duplicate-wake", "busy-read", "early-release")


def challenge(report, case):
    """Change one fact in memory and rerun semantic checks without a digest shortcut."""
    analyze(report)
    altered = deepcopy(report)
    schedule = altered["schedule"]
    first, second, delayed = schedule["contenders"]
    if case == "duplicate-wake":
        # Preserve the recorded timestamps and the two fresh confirmation reads.
        delayed["calls"][-1]["action"] = "wake"
    elif case == "busy-read":
        loser = first if first["status"] == 75 else second
        loser["calls"].append(dict(action="get", at_ns=loser["try_ns"]+1))
    elif case == "early-release":
        schedule["resume_ns"] = altered["witness"]["owners"][1]["exit_ns"]-1
    else:
        raise ValueError("unknown challenge")
    try:
        analyze(altered)
    except ValueError as exc:
        return dict(source="offline edit of verified recording", change=case, rejected=True, reason=str(exc))
    raise ValueError("verifier accepted the altered recording")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--timeline", action="store_true", help="show events from the first witness launch")
    options.add_argument("--challenge", choices=CHALLENGES, help="test a contradiction on an in-memory copy")
    args = parser.parse_args()
    if args.challenge:
        print(json.dumps(challenge(recording(), args.challenge), indent=2))
    elif args.timeline:
        print(timeline(recording()))
    else:
        print(json.dumps(published(), indent=2))
