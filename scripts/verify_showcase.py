"""Verify this release's public showcase snapshots before rendering any of them.

The pins cover canonical JSON, including measurements that cannot be independently
recomputed. They detect changes since review, not the authenticity of a VM run.
Update only after reviewing new sanitized evidence and its collection methodology.
"""
import hashlib
import json
from pathlib import Path
import random

FILES = {
    "schedule": ("admission/results", "54b1e3c4b35996b6da5195b96fd92fd6b0d3cfa19af8d598462ba3008d8d09ca"),
    "native": ("native/reports", "659dddbf914c5a42b106216b9d425e8e8b84a543ac7d3f147a3900143a5c4bae"),
    "samples": ("recovery/samples", "6bbbc9894d6e197617824d17fb6b05044c6bbb508c833802be2993249e643ad3"),
    "drills": ("recovery/drills", "f65afcbeac64fad39a0777628689c9cbb672f5bb8b823110502eefb562d0a3d2"),
    "forks": ("forks/observations", "89afbf1a8086d38768f856f6774bbe1d2d6124684b044769c74c9a0a81f7e3ec"),
    "submissions": ("submissions/results", "d7cf44b083adc9a5f6beda3fb932ef6ac699cd5cf3b167a708dd5bc5917b6c55"),
}
BUILD = "d9ad17fef3331ffd"
LIVE = dict(build=BUILD, inventory_empty=True, verified=True, sdk="0.1.15")
SOURCES = {
    "correct": "a9a5327783f34890322563e8c416a95f690027fd5a17a8ff1b506b69ee3fbbdc",
    "buggy": "3aedf68ceeb4d40dd0ec2934f6cc3de5bb9eec6c10b2c240ad36e9d5af912da3",
    "value": "fbb7f13b6423738cb549d81586e545f85bd2a80a18f0865fdcf5402c9747e925",
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def exact(value, expected, reason):
    # Python equality permits True == 1 and 1 == 1.0.
    require(encode(value) == encode(expected), reason)


def number(value, low=0, high=2**63-1, kinds=(int,)):
    require(type(value) in kinds and low <= value <= high, "invalid measurement")
    return value


def report(r, n):
    t = r["timings_ms"]
    phases = {"parent", "capture", "A", "B", "cold", "D", "cleanup"}
    require(set(t) == phases | {"total"}, "unexpected timing fields")
    require(number(t["total"], 1) >= sum(number(t[k], 1) for k in phases),
            "sequential phases exceed elapsed time")
    total = n * (n + 1) // 2
    witness = dict(batch_size=n, shared_origin=True, volatile_continuity=True,
                   branch_isolation=True, cold_distinct=True, late_restore=True,
                   expected_sum=total, grades={"A": dict(observed=total+1, reward=0),
                                               "B": dict(observed=total, reward=1)})
    exact(r, dict(**LIVE, schema="tomo.live.v1", timings_ms=t, witness=witness),
          "invalid continuity or retry control")


def parent_drill(generation, schema="tomo.parent-recovery.v1"):
    drill = dict(schema=schema, generation=generation, launch_dispatches=1, sigkill=True,
                 reconciled=True, inventory_empty=True, replay_refused=True)
    if generation == 3:
        drill["sentinel_checked"] = True
    return drill


def trace_shape(schedule="continuity", *, first="Fork A", stopped=None):
    """Expected transitions of one successful native driver execution."""
    shape = [["Inventory", "Inventory", "observed"]]

    def step(role, action):
        shape.extend([[role, action, stage] for stage in ("intent", "receipt")])

    def prepare(role):
        step(role, "Import image" if role == "Parent" else "Copy disk")
        shape.append([role, "Disk ready", "observed"])

    def launch(role):
        prepare(role)
        step(role, "Boot" if role in ("Parent", "Cold C") else "Restore")
        shape.append([role, "Running", "observed"])

    def remove(role):
        # The driver skips stop if the provider already reports Stopped.
        if stopped is None or role in stopped:
            step(role, "Stop")
        step(role, "Remove machine")

    launch("Parent")
    step("Point", "Capture")
    shape.append(["Point", "Point ready", "observed"])
    children = ["Fork A", "Fork B"]
    if schedule == "continuity":
        children.extend(["Cold C", "Restore D"])
        for role in children:
            launch(role)
    elif schedule == "serial":
        launch("Fork A")
        remove("Fork A")
        step("Fork A", "Remove disk")
        children.remove("Fork A")
        launch("Fork B")
    elif schedule == "parallel":
        for role in children:
            prepare(role)
        for role in children:
            shape.append([role, "Restore", "intent"])
        receipt_order = sorted(children, key=lambda role: role != first)
        for role in receipt_order:
            shape.append([role, "Restore", "receipt"])
        for role in children:
            shape.append([role, "Running", "observed"])
    else:
        raise ValueError("unknown lifecycle")

    # Machines are pushed in receipt order. Disks retain preparation order.
    machines = receipt_order if schedule == "parallel" else children
    for role in reversed(["Parent", *machines]):
        remove(role)
    for role in reversed(["Parent", *children]):
        step(role, "Remove disk")
    step("Point", "Remove point")
    shape.append(["Inventory", "Final inventory", "observed"])
    return shape


def oracle(n):
    base = [(i, i) for i in range(1, n+1)]
    cases = [base, base + base[:1], [(11, 7), (3, 7), (11, 7), (2, 0), (3, 7)], base[::-2]*2]
    scores = {
        "correct": [sum(dict(c).values()) for c in cases],
        "buggy": [sum(value for _, value in c) for c in cases],
        "value": [sum({value for _, value in c}) for c in cases],
    }
    return scores, hashlib.sha256(encode(cases)).hexdigest()


def forks(data):
    require(set(data) == {"events", "drills", "viewer", "candidates"}, "unexpected fork fields")
    exact(data["drills"], [
        dict(schema="tomo.fork-recovery.v1", cleanup_dispatches=1, setup_dispatches=1,
             sigkill=True, generation=2, inventory_empty=True, cut=cut,
             paired=True, replay_refused=True, altered_log_refused=True)
        for cut in ("copy", "running", "removed")], "invalid fork recovery controls")
    shape = trace_shape()
    previous = -1
    for event, expected in zip(data["events"], shape, strict=True):
        require(type(event) is list and event[1:] == expected, "bad lifecycle transition")
        time = number(event[0], kinds=(int, float))
        require(time > previous, "unordered event timestamps")
        previous = time
    exact(data["viewer"], dict(records=len(shape), receipts=sum(r[2] == "receipt" for r in shape),
                               driver_exit=0, pending=0, statuses=[
                                   "Waiting for journal", "Observing", "Final inventory empty"]),
          "trace summary mismatch")
    for row, n in zip(data["candidates"], (17, 10000), strict=True):
        values, digest = oracle(n)
        grades = {role: dict(candidate_sha256=SOURCES[name], observed=values[name],
                             reward=int(values[name] == values["correct"]))
                  for role, name in (("A", "buggy"), ("B", "correct"))}
        exact(row, dict(**LIVE, schema="tomo.live.candidates.v1", batch_size=n, cases=4,
                        expected=values["correct"], cases_sha256=digest,
                        branch_isolation=True, grades=grades), "candidate replay mismatch")


def counter(data):
    modes = data["cpu_ticks_by_mode"]
    busy = {"user", "nice", "system", "irq", "softirq"}
    require(set(modes) == busy | {"idle", "iowait", "steal"}, "unexpected CPU modes")
    for ticks in modes.values():
        number(ticks)
    memory = {f"mem_available_{b}_bytes": number(data[f"mem_available_{b}_bytes"], 1, 512*1024**2)
              for b in ("before", "after")}
    exact(data, dict(**memory, scope="guest_wide", source="guest_procfs", cpu_unit="USER_HZ ticks",
                     cpu_ticks_by_mode=modes, cpu_busy_ticks=sum(modes[k] for k in busy)),
          "guest resource evidence mismatch")


def submissions(data):
    require(set(data) == {"recovery", "trials"}, "unexpected submission fields")
    exact(data["recovery"], parent_drill(3, "tomo.lost-receipt.v1"), "receipt drill mismatch")
    require(set(data["trials"]) == set(SOURCES), "missing trial control")
    values, _ = oracle(10000)
    seen = set()
    for name, row in data["trials"].items():
        counters = row["guest_counters"]
        windows = row["trial_windows_us"]
        require(set(counters) == set(windows) == {"baseline", "submission"}, "missing trial arm")
        for arm in windows:
            counter(counters[arm])
            start, stop = windows[arm]
            require(number(stop) > number(start), "invalid trial window")
        a, b = windows["baseline"], windows["submission"]
        overlap = min(a[1], b[1]) - max(a[0], b[0])
        require(overlap > 0 and encode(windows) not in seen, "missing or repeated overlap")
        seen.add(encode(windows))
        hits = sum(a == b for a, b in zip(values[name], values["correct"], strict=True))
        exact(row, dict(schema="tomo.submission.v1", build=BUILD, batch_size=10000,
                        baseline=values["buggy"], expected=values["correct"], observed=values[name],
                        inventory_empty=True, passed=hits, reward=int(hits == 4),
                        source_sha256=SOURCES[name], overlap_us=overlap, trial_windows_us=windows,
                        guest_counters=counters, pair_ready_us=number(row["pair_ready_us"], 1)),
              "incorrect score, source, timing or control")


def scheduling(rows):
    values, _ = oracle(10000)
    for row, (cap, cpus, count) in zip(rows, [(1,4,1), (2,4,2), (2,2,1)], strict=True):
        a = row["admission"]
        require(a["max_parallel"] == cap and a["admitted_children"] == count,
                "incorrect capacity decision")
        for stage in ("before_children", "before_parent"):
            require(a[stage]["affinity_cpus"] == cpus, "unexpected affinity")
        require(a["before_parent"]["available_mib"] >= 1024 + (1+count)*640, "insufficient memory")
        require(row["execution_mode"] == ("parallel" if count == 2 else "serial"), "bad mode")
        require(row["observed"] == row["expected"] == values["correct"]
                and row["baseline"] == values["buggy"] and row["reward"] == 1
                and row["inventory_empty"] is True and row["source_sha256"] == SOURCES["correct"],
                "grade mismatch")
        for key in ("baseline", "submission"):
            counter(row["guest_counters"][key])
        left, right = (row["trial_windows_us"][k] for k in ("baseline", "submission"))
        overlap = max(0, min(left[1], right[1]) - max(left[0], right[0]))
        require(left[0] < left[1] and right[0] < right[1] and overlap == row["overlap_us"]
                and (overlap > 0) == (count == 2), "schedule overlap mismatch")


def validate(data):
    scheduling(data["schedule"])
    for row, n in zip(data["native"], (17, 2, 1000, 10000, 17, 73), strict=True):
        report(row, n)
    batches = random.Random(149).sample(range(2, 10001), 12)
    for row, n in zip(data["samples"], batches, strict=True):
        require(set(row) == {"report", "host_busy_pct", "available_drop_kib"}, "bad host sample")
        number(row["host_busy_pct"], 0, 100, (float, int))
        number(row["available_drop_kib"])
        report(row["report"], n)
    all_reports = data["native"] + [r["report"] for r in data["samples"]]
    require(len({encode(r) for r in all_reports}) == len(all_reports), "reused native run")
    exact(data["drills"], [parent_drill(2), parent_drill(3)], "parent recovery mismatch")
    forks(data["forks"])
    submissions(data["submissions"])


def unique(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "duplicate evidence field")
    return result


def load_verified(root: Path) -> dict:
    """Return only the six unmodified snapshots after the whole set passes."""
    data = {}
    try:
        for name, (stem, _) in FILES.items():
            with (root / "docs/runs" / (stem + ".json")).open("rb") as f:
                raw = f.read(65537)
            require(len(raw) <= 65536, "oversized evidence")
            data[name] = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
        validate(data)
        for name, (_, pin) in FILES.items():
            require(hashlib.sha256(encode(data[name])).hexdigest() == pin,
                    "unreviewed measurement changes")
    except (OSError, TypeError, ValueError, KeyError, IndexError, RecursionError):
        # Do not reflect attacker-controlled data into dashboards, logs or errors.
        raise ValueError("showcase evidence failed verification") from None
    return data


if __name__ == "__main__":
    load_verified(Path(__file__).resolve().parents[1])
    print("Verified six reviewed evidence files. No live probes performed.")
