"""Replay exclusion of competing supervisors while a Virtax command outlives both parents."""
from hashlib import sha256
import json

import epoch_review
from identity_review import ROOT
from sibling_review import number, require

PIN = "869742f69567338c6746d6390878db4e8cb000e0dd58cd86385a9d9d173978d4"
PHASES = (None, "hibernated", "running")
FIELDS = {"mode", "launch_ns", "exit_ns", "status", "confirmed", "cli"}


def check_provider(check, phase, after, before):
    require(type(check) is dict and set(check) == {"phase", "start_ns", "end_ns"}
            and check["phase"] == phase, "incorrect provider confirmation")
    require(after < number(check["start_ns"]) < number(check["end_ns"]) < before,
            "confirmation outside recovery window")


def review_supervisors(report, schema, check_cut):
    """Validate each supervisor and check that its cut ends before the next launch."""
    require(type(report) is dict and set(report) == {"schema", "epoch", "supervisors"}
            and report["schema"] == schema, "invalid supervisor recording")
    epoch = report["epoch"]
    result = epoch_review.analyze(epoch)
    steps = epoch["identity"]["steps"]
    writers = epoch["supervisor"]["writers"]
    supervisors = report["supervisors"]
    require(type(supervisors) is list and len(supervisors) == len(PHASES), "wrong supervisor count")

    previous = steps["resumed"]["host"]["end_ns"]
    for index, (parent, writer, phase) in enumerate(zip(supervisors, writers, PHASES, strict=True)):
        require(type(parent) is dict and set(parent) == FIELDS and parent["mode"] == writer["mode"]
                and type(parent["status"]) is int and parent["status"] == writer["status"],
                "unexpected supervisor outcome")
        launch, exit_ns = number(parent["launch_ns"]), number(parent["exit_ns"])
        require(previous < launch < writer["launch_ns"], "overlapping takeover or late supervisor")
        check = parent["confirmed"]
        if phase is None:
            require(check is None, "unexpected initial confirmation")
        else:
            check_provider(check, phase, launch, writer["launch_ns"])

        cli = parent["cli"]
        if writer["status"] == -9:
            previous = check_cut(cli, writer, exit_ns, PHASES[index+1])
        else:
            require(cli is None and writer["exit_ns"] < exit_ns, "invalid final recovery")
            previous = exit_ns
    require(previous < steps["stopped"]["host"]["start_ns"], "stop preceded final supervisor exit")
    commands = [parent["cli"] for parent in supervisors if parent["cli"] is not None]
    return result, commands


def check_survivor(cli, writer, exit_ns, _phase):
    require(type(cli) is dict and set(cli) == {"blocked_ns", "resume_ns", "exit_ns", "status"}
            and type(cli["status"]) is int and cli["status"] == 0, "unexpected CLI outcome")
    # The writer marker records the observed CLI stop, not a successful dispatch.
    # Both parents must be dead before the attempted takeover.
    require(writer["marker_ns"] < exit_ns < writer["exit_ns"] < number(cli["blocked_ns"])
            < number(cli["resume_ns"]) < number(cli["exit_ns"]), "invalid CLI handoff")
    return cli["exit_ns"]


def analyze(report):
    result, commands = review_supervisors(report, "tomo.cli.v1", check_survivor)
    supervisors = report["supervisors"]
    return dict(supervisor_kills=sum(s["status"] == -9 for s in supervisors), writer_kills=result["kills"],
                blocked=len(commands), completed=sum(cli["status"] == 0 for cli in commands),
                progress=result["progress"])


def published():
    raw = (ROOT/"cli.json").read_bytes()
    require(sha256(raw).hexdigest() == PIN, "changed cli recording")
    return analyze(json.loads(raw))


if __name__ == "__main__":
    print(json.dumps(published(), indent=2))
