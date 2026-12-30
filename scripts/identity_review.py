"""Check the sampled machine, guest and host transitions of two lab runs."""
from hashlib import sha256
import json
from pathlib import Path

from sibling_review import require, number

ROOT = Path(__file__).resolve().parents[1]/"docs/runs/siblings/identity"
PINS = {"restart": "7923237c508a1d386cc3fcbbfe5d5db074118fbbf9d7645bd95631898b7b00f0",
        "wake": "30d879725316913eb804e435046f83ff50e718e1479d2dd914371157142999b0"}


def analyze(report, version):
    require(version in (1, 2) and report["schema"] == f"tomo.identity.v{version}", "wrong recording")
    require(set(report) == {"schema", "steps"}, "unexpected identity fields")
    steps = report["steps"]
    setup = ["empty", "parent", "A", "B", "cold"]
    stages = ["before", "paused", "resumed"]
    if version == 2:
        stages += ["hibernated", "awake"]
    stages += ["stopped", "restarted", "absent", "replacement"]
    cleanup = ["removed-cold", "removed-B", "removed-A", "final"]
    require(list(steps) == setup + stages + cleanup, "incomplete lifecycle")
    last_end = 0
    previous = {}

    def host(snap, expected):
        nonlocal last_end
        require(last_end < number(snap["start_ns"]) < number(snap["end_ns"]), "sample order")
        last_end = snap["end_ns"]
        require(set(snap) == {"start_ns", "end_ns", "holders"}, "unexpected host fields")
        rows = snap["holders"]
        require([r["holder"] for r in rows] == sorted(expected), "wrong KVM holder")
        for row in rows:
            require(set(row) == {"holder", "vm", "vcpu", "scope", "members", "task_set", "threads",
                                 "clock_ns", "cpu_ticks", "group_us"}, "unexpected holder fields")
            for value in row.values():
                number(value)
            key = row["holder"]
            require(row["vm"] == row["vcpu"] == 1 and row["scope"] == 0 and
                    row["members"] >= len(rows) and row["threads"] > 0, "invalid KVM observation")
            if key in previous:
                for field in ("cpu_ticks", "clock_ns", "group_us"):
                    require(row[field] >= previous[key][field], "counter reset")
            previous[key] = row

    for i, stage in enumerate(setup):
        host(steps[stage], range(i))
    # Aliases are allocated on first observation. The parent, A, original B
    # and the disk-only control were created one at a time in that order.
    holder = 2
    fresh = 4
    epochs = {}
    changes = []
    for progress, stage in enumerate(stages, 1):
        step = steps[stage]
        require(set(step) == {"a", "b", "host"}, "unexpected observation fields")
        left = dict(machine=0, phase="running", worker=0, boot=0, disk="A", progress=progress)
        require(json.dumps(step["a"], sort_keys=True) == json.dumps(left, sort_keys=True), "sibling lost progress")
        if stage in ("hibernated", "stopped", "absent"):
            holder = None
        elif stage in ("awake", "restarted", "replacement"):
            holder = fresh
            fresh += 1
        host(step["host"], [0, 1, 3] + ([] if holder is None else [holder]))
        if stage == "absent":
            right = None
        elif stage in ("paused", "hibernated", "stopped"):
            right = dict(machine=1, phase=stage, worker=0 if stage == "paused" else None)
        else:
            generation = {"restarted": 1, "replacement": 2}.get(stage, 0)
            right = dict(machine=2 if stage == "replacement" else 1, phase="running", worker=0,
                         boot=generation+1, disk="B", memory=generation)
            epochs[stage] = dict(machine=right["machine"], boot=right["boot"], holder=holder)
        require(json.dumps(step["b"], sort_keys=True) == json.dumps(right, sort_keys=True), "wrong target identity")
        if holder is not None:
            changes.append(holder)
    for stage, expected in zip(cleanup, ([0, 1, holder], [0, 1], [0], []), strict=True):
        host(steps[stage], expected)
    return dict(progress=len(stages), distinct_target_holders=len(set(changes)), observations=epochs,
                enforcement=False)


def published():
    reports = {}
    for version, (name, pin) in enumerate(PINS.items(), 1):
        raw = (ROOT/f"{name}.json").read_bytes()
        require(sha256(raw).hexdigest() == pin, "changed identity recording")
        reports[name] = analyze(json.loads(raw), version)
    return reports


if __name__ == "__main__":
    print(json.dumps(published(), indent=2))
