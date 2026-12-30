"""Verify the outer supervisor lifetimes around the live epoch drill."""
import argparse
from hashlib import sha256
import json

import epoch_review
from identity_review import ROOT
from sibling_review import number, require

PIN = "85024b62ed382c233f3153e6de89f304a4f8c9cc4e6cca51857f7139ff602a89"
PHASES = (None, "hibernated", "running")


def analyze(report):
    require(type(report) is dict and set(report) == {"schema", "epoch", "supervisors"}
            and report["schema"] == "tomo.supervisor-loss.v1", "invalid supervisor recording")
    epoch = report["epoch"]
    result = epoch_review.analyze(epoch)
    steps = epoch["identity"]["steps"]
    writers = epoch["supervisor"]["writers"]
    supervisors = report["supervisors"]
    require(type(supervisors) is list and len(supervisors) == len(PHASES), "wrong supervisor count")

    # Writer mode, status and inner marker ordering were checked by epoch_review.
    # Every replacement must observe its predecessor's outcome before dispatch.
    previous = steps["resumed"]["host"]["end_ns"]
    for parent, writer, phase in zip(supervisors, writers, PHASES, strict=True):
        require(type(parent) is dict and set(parent) == {"mode", "launch_ns", "exit_ns", "status", "confirmed"}
                and parent["mode"] == writer["mode"] and type(parent["status"]) is int
                and parent["status"] == writer["status"], "unexpected supervisor outcome")
        launch, exit_ns = number(parent["launch_ns"]), number(parent["exit_ns"])
        require(previous < launch < writer["launch_ns"] < writer["exit_ns"] < exit_ns,
                "writer outside supervisor or overlapping supervisors")
        confirmed = parent["confirmed"]
        if phase is None:
            require(confirmed is None, "unexpected initial confirmation")
        else:
            require(type(confirmed) is dict and set(confirmed) == {"phase", "start_ns", "end_ns"}
                    and confirmed["phase"] == phase, "incorrect provider confirmation")
            require(launch < number(confirmed["start_ns"]) < number(confirmed["end_ns"]) < writer["launch_ns"],
                    "confirmation outside recovery window")
        previous = exit_ns
    require(previous < steps["stopped"]["host"]["start_ns"], "stop preceded final supervisor exit")
    return dict(supervisor_kills=sum(s["status"] == -9 for s in supervisors), writer_kills=result["kills"],
                checks=sum(s["confirmed"] is not None for s in supervisors), progress=result["progress"])


def recording():
    raw = (ROOT/"supervisor.json").read_bytes()
    require(sha256(raw).hexdigest() == PIN, "changed supervisor recording")
    return json.loads(raw)


def published():
    return analyze(recording())


def timeline(report):
    analyze(report)
    supervisors = report["supervisors"]
    writers = report["epoch"]["supervisor"]["writers"]
    start = supervisors[0]["launch_ns"]
    lines = ["Elapsed ms   Live Virtax supervisor drill"]

    def event(ns, label):
        lines.append(f"{(ns-start)/1_000_000:10.3f}   {label}")

    for i, (supervisor, writer) in enumerate(zip(supervisors, writers, strict=True), 1):
        event(supervisor["launch_ns"], f"Supervisor {i} launched")
        check = supervisor["confirmed"]
        if check:
            event(check["end_ns"], f"Provider confirmed B was {check['phase']}")
        event(writer["launch_ns"], f"Writer {i} launched")
        if writer["status"] == -9:
            event(writer["marker_ns"], f"CLI accepted {writer['mode']}")
            event(writer["exit_ns"], f"Writer {i} killed")
            event(supervisor["exit_ns"], f"Supervisor {i} killed")
        else:
            event(writer["marker_ns"], "Recovery confirmed, stale sample rejected")
            event(writer["exit_ns"], "Writer exited without pause advice")
            event(supervisor["exit_ns"], "Supervisor exited")
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeline", action="store_true", help="show elapsed time from the first supervisor launch")
    print(timeline(recording()) if parser.parse_args().timeline else json.dumps(published(), indent=2))
