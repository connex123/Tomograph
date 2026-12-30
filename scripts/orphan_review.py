"""Replay exclusion of competing supervisors while a writer remains alive."""
from hashlib import sha256
import json

import epoch_review
from identity_review import ROOT
from sibling_review import number, require

PIN = "847f79fe6e9fc0432fcd67635936c01b11bf4ecb65a8549e3c3b08dde437c301"
PHASES = (None, "hibernated", "running")
FIELDS = {"mode", "launch_ns", "exit_ns", "status", "confirmed", "ready_ns", "blocked_ns", "release_ns"}


def analyze(report):
    require(type(report) is dict and set(report) == {"schema", "epoch", "supervisors"}
            and report["schema"] == "tomo.orphan.v1", "invalid orphan recording")
    epoch = report["epoch"]
    result = epoch_review.analyze(epoch)
    steps = epoch["identity"]["steps"]
    writers = epoch["supervisor"]["writers"]
    supervisors = report["supervisors"]
    require(type(supervisors) is list and len(supervisors) == len(PHASES), "wrong supervisor count")

    previous = steps["resumed"]["host"]["end_ns"]
    for parent, writer, phase in zip(supervisors, writers, PHASES, strict=True):
        require(type(parent) is dict and set(parent) == FIELDS and parent["mode"] == writer["mode"]
                and type(parent["status"]) is int and parent["status"] == writer["status"],
                "unexpected supervisor outcome")
        launch, exit_ns = number(parent["launch_ns"]), number(parent["exit_ns"])
        require(previous < launch < writer["launch_ns"], "overlapping takeover or late supervisor")
        check = parent["confirmed"]
        if phase is None:
            require(check is None, "unexpected initial confirmation")
        else:
            require(type(check) is dict and set(check) == {"phase", "start_ns", "end_ns"}
                    and check["phase"] == phase, "incorrect provider confirmation")
            require(launch < number(check["start_ns"]) < number(check["end_ns"]) < writer["launch_ns"],
                    "confirmation outside recovery window")

        blocked = parent["blocked_ns"]
        if writer["status"] == -9:
            require(type(blocked) is list and len(blocked) == 2, "expected two blocked attempts")
            ready = number(parent["ready_ns"])
            if writer["mode"] == "wake":
                require(steps["hibernated"]["host"]["end_ns"] < ready, "ready before hibernation check")
            # Both refusals must occur after supervisor death, with the writer
            # still alive. The first precedes release and the second follows CLI success.
            require(writer["launch_ns"] < ready < exit_ns < number(blocked[0])
                    < number(parent["release_ns"]) < writer["marker_ns"]
                    < number(blocked[1]) < writer["exit_ns"], "invalid orphan handoff")
            previous = writer["exit_ns"]
        else:
            require(parent["ready_ns"] is None and parent["release_ns"] is None
                    and blocked == [] and writer["exit_ns"] < exit_ns, "invalid final recovery")
            previous = exit_ns
    require(previous < steps["stopped"]["host"]["start_ns"], "stop preceded final supervisor exit")
    return dict(supervisor_kills=sum(s["status"] == -9 for s in supervisors), writer_kills=result["kills"],
                blocked=sum(len(s["blocked_ns"]) for s in supervisors), progress=result["progress"])


def published():
    raw = (ROOT/"orphan.json").read_bytes()
    require(sha256(raw).hexdigest() == PIN, "changed orphan recording")
    return analyze(json.loads(raw))


if __name__ == "__main__":
    print(json.dumps(published(), indent=2))
