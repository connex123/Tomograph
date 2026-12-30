"""Replay independent observations before and after the writer loses a CLI result."""
import argparse
from hashlib import sha256
import json

from cli_review import check_provider, review_supervisors
from identity_review import ROOT
from sibling_review import number, require

PIN = "58bb78f9e0fa7984bcc974e15713f4163baf125cbfac58f7ff12de2d30a8cdd4"


def check_result(cli, writer, exit_ns, phase):
    require(type(cli) is dict and set(cli) == {"done_ns", "observed", "reaped_ns", "status"}
            and type(cli["status"]) is int and 0 <= cli["status"] <= 255, "invalid CLI result")
    # Only the witness learns the status, after the writer has died. The observed
    # phase must agree with the independent check by the next supervisor.
    done = number(cli["done_ns"])
    reaped = number(cli["reaped_ns"])
    require(writer["marker_ns"] < done < exit_ns < writer["exit_ns"] < reaped, "invalid reply order")
    check_provider(cli["observed"], phase, done, exit_ns)
    return reaped


def analyze(report):
    result, commands = review_supervisors(report, "tomo.reply.v1", check_result)
    return dict(lost=len(commands), confirmed=sum(p["confirmed"] is not None for p in report["supervisors"]),
                errors=sum(cli["status"] != 0 for cli in commands), progress=result["progress"])


def recording():
    raw = (ROOT/"reply.json").read_bytes()
    require(sha256(raw).hexdigest() == PIN, "changed reply recording")
    return json.loads(raw)


def published():
    return analyze(recording())


def timeline(report):
    analyze(report)
    parents = report["supervisors"]
    writers = report["epoch"]["supervisor"]["writers"]
    start = parents[0]["launch_ns"]
    lines = ["Elapsed ms   Virtax command results withheld from writers"]

    def event(ns, label):
        lines.append(f"{(ns-start)/1_000_000:10.3f}   {label}")

    for parent, writer in zip(parents, writers, strict=True):
        if parent["confirmed"]:
            check = parent["confirmed"]
            event(check["end_ns"], f"Replacement confirmed B was {check['phase']}")
        result = parent["cli"]
        if result is None:
            event(writer["marker_ns"], "Recovered, stale sample rejected")
            continue
        event(writer["marker_ns"], f"Observed {writer['mode']} launch")
        event(result["done_ns"], "CLI exited with result unread")
        check = result["observed"]
        event(check["end_ns"], f"Witness observed B was {check['phase']}")
        event(parent["exit_ns"], "Supervisor killed")
        event(writer["exit_ns"], "Writer killed")
        event(result["reaped_ns"], f"Witness collected exit status {result['status']}")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeline", action="store_true", help="show events from the first supervisor launch")
    print(timeline(recording()) if parser.parse_args().timeline else json.dumps(published(), indent=2))
