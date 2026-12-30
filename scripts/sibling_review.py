"""Replay the two dedicated-host KVM holder observations. No actuation."""
from hashlib import sha256
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]/"docs/runs/siblings"
PINS = {"pilot": "9d29e88e83642dfd04e48c26d59cc935121741a73518d9f10a82b270249606c9",
        "confirmation": "61bd0ede1a08d0b1fd884cead32f44bd4b3d887694aebe53da699b3a51506f37"}
ROLES = ("parent", "A", "B", "cold")
PHASES = ("idle", "quiet", "A", "B", "AB")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def number(n):
    require(type(n) is int and n >= 0, "invalid counter")
    return n


def analyze(report, version):
    require(report["schema"] == f"tomo.sibling.v{version}" and version in (1, 2), "wrong schema")
    hz = number(report["hz"])
    require(hz > 0, "missing tick rate")
    steps = report["steps"]
    require(list(steps) == ["empty", *ROLES, "phases", "removed-cold", "removed-B", "removed-A", "final"],
            "invalid lifecycle")
    last_end = 0
    previous = {}

    changes = []

    def check(sample, count, stage):
        nonlocal last_end
        require(last_end < number(sample["start_ns"]) < number(sample["end_ns"]), "unordered sample")
        last_end = sample["end_ns"]
        holders = sample["holders"]
        require(len(holders) == count, "wrong holder count")
        for i, row in enumerate(holders):
            for value in row.values():
                number(value)
            require(row["holder"] == i and row["vm"] == row["vcpu"] == 1, "ambiguous KVM holders")
            require(row["scope"] == 0 and row["members"] == count + 3, "shared scope changed")
            require(row["threads"] > 0, "empty process")
            if i in previous:
                old = previous[i]
                for key in ("cpu_ticks", "group_us") + (("clock_ns",) if version == 2 else ()):
                    require(row[key] >= old[key], "counter reset")
                if version == 2 and (row["task_set"], row["threads"]) != (old["task_set"], old["threads"]):
                    require(stage != "phases", "task membership drift inside workload")
                    changes.append(dict(stage=stage, role=ROLES[i]))
            previous[i] = row
        return holders

    for count, stage in enumerate(("empty", *ROLES)):
        check(steps[stage], count, stage)
    scores = {}
    worst = 0
    for name, phase in zip(PHASES, steps["phases"], strict=True):
        require(name == phase["phase"], "invalid phase")
        before, after = check(phase["before"], 4, "phases"), check(phase["after"], 4, "phases")
        interval = phase["after"]["start_ns"] - phase["before"]["end_ns"]
        for role in ("A", "B"):
            require(0 < number(phase["cli_overlap_ns"]) <= number(phase["cli_ns"][role]) <= interval,
                    "invalid execution interval")
        ticks = {}
        for role, a, b in zip(ROLES, before, after, strict=True):
            ticks[role] = b["cpu_ticks"] - a["cpu_ticks"]
            if version == 2:
                residual = abs(ticks[role] * 10**9 - (b["clock_ns"] - a["clock_ns"]) * hz)
                require(residual <= 2 * 10**9, "process CPU clocks disagree")
                worst = max(worst, residual)
        scores[name] = ticks
    for count, stage in enumerate(("removed-cold", "removed-B", "removed-A", "final")):
        check(steps[stage], 3-count, stage)
    result = dict(cpu_ticks=scores, hz=hz, shared_cgroup=True, enforcement=False)
    if version == 2:
        threshold = max(scores["idle"].values()) + 3
        for name in PHASES[1:]:
            active = {role for role, ticks in scores[name].items() if ticks > threshold}
            require(active == {role for role in ("A", "B") if role in name}, "activity mismatch")
        result.update(task_changes=changes, lifetime_stable=not changes,
                      threshold_ticks=threshold, max_residual_ns=(worst + hz - 1)//hz)
    return result


def published():
    results = {}
    for version, (name, pin) in enumerate(PINS.items(), 1):
        raw = (ROOT/f"{name}.json").read_bytes()
        require(sha256(raw).hexdigest() == pin, "changed sibling evidence")
        results[name] = analyze(json.loads(raw), version)
    return results


if __name__ == "__main__":
    print(json.dumps(published(), indent=2))
