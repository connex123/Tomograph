"""Replay barrier releases, lock outcomes and per-contender Virtax CLI calls."""
import argparse
from hashlib import sha256
import json

from identity_review import ROOT
from sibling_review import number, require
import witness_review

PIN = "21bb4a11d093c280ef7696106932c9dee5ac72ca00ce5dbbe18b3a77bcc09423"
RACE = {"release_ns", "loser_exit_ns", "proceed_ns", "contenders"}
CONTENDER = {"launch_ns", "ready_ns", "try_ns", "status", "calls"}


def check_calls(calls, witness, index):
    parent = witness["reply"]["supervisors"][index]
    owner = witness["owners"][index]
    previous = parent["launch_ns"]
    wakes = []
    for call in calls:
        require(type(call) is dict and set(call) == {"action", "at_ns"}
                and call["action"] in ("wait", "get", "exec", "list", "wake"), "unexpected CLI call")
        at = number(call["at_ns"])
        require(previous < at < owner["blocked_ns"], "CLI call outside ownership or out of order")
        if call["action"] == "wake":
            wakes.append(at)
        previous = at
    check = parent["confirmed"]
    require(len(calls) >= 2 and [c["action"] for c in calls[:2]] == ["wait", "get"]
            and check["start_ns"] < calls[0]["at_ns"] < calls[1]["at_ns"] < check["end_ns"],
            "missing fresh provider reads")
    if owner["mode"] == "wake":
        require(len(wakes) == 1 and witness["attempts"][1]["at_ns"] < wakes[0] < parent["cli"]["done_ns"],
                "wake does not match mutation counter")
    else:
        require(not wakes, "unexpected wake during recovery")


def analyze(report):
    require(type(report) is dict and set(report) == {"schema", "witness", "races"}
            and report["schema"] == "tomo.race.v1", "invalid race recording")
    witness, races = report["witness"], report["races"]
    result = witness_review.analyze(witness)
    require(type(races) is list and len(races) == 2, "expected two races")
    owners = witness["owners"]
    winners, losers = [], []
    for i, race in enumerate(races, 1):
        require(type(race) is dict and set(race) == RACE and type(race["contenders"]) is list
                and len(race["contenders"]) == 2, "expected two contenders")
        release, exit_ns, proceed = (number(race[key]) for key in ("release_ns", "loser_exit_ns", "proceed_ns"))
        owner = owners[i]
        pair = race["contenders"]
        for c in pair:
            require(type(c) is dict and set(c) == CONTENDER
                    and type(c["status"]) is int and type(c["calls"]) is list, "invalid contender")
            require(owners[i-1]["exit_ns"] < number(c["launch_ns"]) < number(c["ready_ns"])
                    < release < number(c["try_ns"]), "invalid race barrier")
        require(sorted(c["status"] for c in pair) == [owner["status"], 75], "expected one owner and one busy exit")
        winner, loser = sorted(pair, key=lambda c: c["status"])
        require(winner["launch_ns"] == owner["launch_ns"] != loser["launch_ns"]
                and winner["try_ns"] < owner["locked_ns"] < proceed < witness["reply"]["supervisors"][i]["launch_ns"],
                "winner does not match verified owner")
        # The loser can exit before the winner finishes checking its lock.
        require(loser["try_ns"] < exit_ns < proceed and not loser["calls"], "loser overlapped recovery or called CLI")
        check_calls(winner["calls"], witness, i)
        winners.append(winner)
        losers.append(loser)
    return dict(races=len(races), winners=len(winners), busy=len(losers),
                loser_calls=sum(len(c["calls"]) for c in losers), attempts=result["attempts"], progress=result["progress"])


def recording():
    raw = (ROOT/"race.json").read_bytes()
    require(sha256(raw).hexdigest() == PIN, "changed race recording")
    return json.loads(raw)


def published():
    return analyze(recording())


def timeline(report):
    analyze(report)
    witness = report["witness"]
    start = witness["owners"][0]["launch_ns"]
    lines = ["Elapsed ms   Two replacement processes per lock race"]
    for i, race in enumerate(report["races"], 1):
        owner = witness["owners"][i]
        check = witness["reply"]["supervisors"][i]["confirmed"]
        winner = next(j for j, c in enumerate(race["contenders"], 1) if c["status"] != 75)
        events = [(witness["owners"][i-1]["exit_ns"], f"Previous owner {i} killed"),
                  (race["release_ns"], f"Race {i} released both contenders"),
                  (owner["locked_ns"], f"Contender {winner} verified the lab lock"),
                  (race["loser_exit_ns"], f"Contender {3-winner} exited busy with zero CLI calls"),
                  (race["proceed_ns"], "Winner cleared to recover"),
                  (check["end_ns"], f"Replacement confirmed B was {check['phase']}")]
        lines.extend(f"{(ns-start)/1_000_000:10.3f}   {label}" for ns, label in sorted(events))
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeline", action="store_true", help="show events from the first witness launch")
    print(timeline(recording()) if parser.parse_args().timeline else json.dumps(published(), indent=2))
