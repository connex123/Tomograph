"""Cross-check recorded shadow outcomes, writer deaths and Virtax observations offline."""
from hashlib import sha256
import json

import identity_review
from sibling_review import number, require

PIN = "8a4a9954d5162b9f9bd707cf7d1d2e4b5a08c3a8bf88626ec5044d078ecf1c0d"
WRITERS = (("hibernate", -9, None), ("wake", -9, "hibernated"), ("recover", 0, "awake"))


def exact(value, expected, message):
    # JSON equality keeps booleans and integer counters distinct.
    require(json.dumps(value, sort_keys=True) == json.dumps(expected, sort_keys=True), message)


def analyze(report):
    require(type(report) is dict and set(report) == {"schema", "identity", "supervisor", "journal", "verdict"}
            and report["schema"] == "tomo.live-epoch.v1", "invalid epoch recording")
    identity = report["identity"]
    try:
        lifecycle = identity_review.analyze(identity, 2)
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        raise ValueError("malformed lifecycle") from exc
    steps = identity["steps"]
    supervisor = report["supervisor"]
    require(type(supervisor) is dict and set(supervisor) == {"schema", "writers"}
            and supervisor["schema"] == "tomo.supervisor.v1", "invalid supervisor")
    writers = supervisor["writers"]
    require(type(writers) is list and len(writers) == len(WRITERS), "wrong writer count")

    # All timestamps use the same Linux host monotonic clock. Each recovery
    # must collect its own observation before acknowledging the next action.
    previous = steps["resumed"]["host"]["end_ns"]
    for writer, (mode, status, stage) in zip(writers, WRITERS, strict=True):
        require(type(writer) is dict and set(writer) == {"mode", "status", "launch_ns", "marker_ns", "exit_ns"}
                and writer["mode"] == mode and type(writer["status"]) is int and writer["status"] == status,
                "unexpected writer outcome")
        launch, marker, exit_ns = (number(writer[key]) for key in ("launch_ns", "marker_ns", "exit_ns"))
        require(previous < launch < marker < exit_ns, "invalid writer sequence")
        if stage:
            sample = steps[stage]["host"]
            require(launch < sample["start_ns"] < sample["end_ns"] < marker, "observation outside writer")
        previous = exit_ns
    require(previous < steps["stopped"]["host"]["start_ns"], "stop preceded recovery exit")

    # Each row is (epoch, issuing writer, retiring writer). Writer 2 must not
    # bind a hibernated guest or retire an epoch left open by writer 1.
    journal = report["journal"]
    exact(journal, dict(generation=3, high=2, receipts=[[1, 1, 1], [2, 3, 3]]), "unexpected epoch history")
    exact(report["verdict"], dict(old="stale", duplicate="conflict", fresh="unattributed", advice=False),
          "unsafe shadow verdict")
    return dict(kills=sum(w["status"] == -9 for w in writers), writers=len(writers),
                progress=lifecycle["progress"], retired=len(journal["receipts"]))


def published():
    raw = (identity_review.ROOT/"epoch.json").read_bytes()
    require(sha256(raw).hexdigest() == PIN, "changed epoch recording")
    return analyze(json.loads(raw))


if __name__ == "__main__":
    print(json.dumps(published(), indent=2))
