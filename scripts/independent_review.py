"""Second implementation of the matched pilot checks. Python 3.10+, no project imports."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import stat

PUBLIC = "eaedba6bf12bfa631c82495bc1649b670d048f46a0dec09ac764a11b96fad9d9"
IMAGE = "docker.io/library/python@sha256:139b4d7d7a59d354cc889099e972f4b3e1652b71ee03209024e74c76660d8ac7"
INSPECTOR = "docker.io/library/busybox@sha256:aa0fa572d0630601cc88d8f42cd617c4703cef2448bef4a1dbfdcd7c64c39e8a"
# Independent expectations for the eight-case SQLite regression.
SOURCES = {
    "baseline": ("32a37e70a3f5dfbd48f8eefbb717bfc1a553b783d78269f482724e5e651b9a87", 5234,
                 {"orphan_index": "UnboundLocalError", "partial_index": "accepted"}),
    "mask": ("db8692d0f0dd40671001ea0c071cd459ceae76ba8f10d37ac1d88482bb67d392", 5407,
             {"partial_index": "accepted"}),
    "repair": ("e62ff530afb595adb727a5eb3b63d406e984de8ac0a9a55b91fdf2711ee1a169", 5052, {}),
}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def read(path):
    info = path.lstat()
    check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= 8 << 20,
          f"invalid file {path.name}")
    raw = path.read_bytes()
    value = json.loads(raw)
    check(type(value) is dict and encode(value) == raw, f"noncanonical {path.name}")
    return value


def integer(n):
    return type(n) is int and 0 <= n < 2**63


def measurements(meter, hz, previous):
    samples = meter["samples"]
    check(2 <= len(samples) <= 12002 and all(len(s) == 4 and all(map(integer, s)) for s in samples),
          "invalid samples")
    check(samples[0][0] == 0 and samples[0][1] >= previous and integer(hz) and hz > 0, "bad baseline")
    for a, b in zip(samples, samples[1:]):
        check(0 < b[0]-a[0] <= 10**9 and b[1] >= a[1], "sample gap or CPU reset")
    elapsed = samples[-1][0] // 1000
    cpu = (samples[-1][1]-samples[0][1])*1_000_000 // hz
    expected = dict(schema="tomo.e1.host.v1", ticks_per_second=hz, samples=samples,
                    elapsed_us=elapsed, cpu_us=cpu,
                    peak_memory_bytes=max(s[2] for s in samples)-samples[0][2],
                    peak_storage_bytes=max(s[3] for s in samples)-samples[0][3])
    check(cpu > 0 and encode(expected) == encode(meter), "meter mismatch")
    return samples[-1][1], elapsed, cpu


def journal(rows, tokens, totals, grading=False):
    check(len(rows) == (28 if grading else 116), "incomplete journal")
    start = rows[0]["details"]
    token = start["run_token"]
    check(rows[0]["action"] == "inventory" and rows[-1]["action"] == "final_inventory"
          and start == rows[-1]["details"] and start["empty_reads"] == 2
          and re.fullmatch("[0-9a-f]{32}", token) and token not in tokens, "inventory or journal identity")
    tokens.add(token)
    machines, removed, disks, points = {}, set(), set(), set()
    boot_disks, checkpoints, frozen = {}, {}, {}
    stopped = set()
    previous = operations = 0
    pending = None
    for pos, row in enumerate(rows, 1):
        action, stage, d = row["action"], row["stage"], row["details"]
        check(integer(row["elapsed_us"]) and row["elapsed_us"] >= previous, "clock regression")
        previous = row["elapsed_us"]
        if pending:
            check(stage == "receipt" and pending == (action, d["operation"]), "unmatched receipt")
            check(all(d[k] == v for k, v in request.items() if k in d), "receipt differs from intent")
            pending = None
            if action in ("boot", "restore"):
                check(d["disk"] in disks and d["role"] not in machines
                      and d["machine"] not in machines.values(), "machine identity")
                machines[d["role"]] = d["machine"]
            elif action in ("import_image", "copy_disk"):
                check(d["disk"] not in disks, "duplicate disk")
                disks.add(d["disk"])
                check(d["role"] not in boot_disks, "duplicate disk role")
                boot_disks[d["role"]] = d["disk"]
            elif action == "capture":
                check(d["point"] not in points, "duplicate Point")
                points.add(d["point"])
                checkpoints[d["parent"]] = d["point"]
            elif action == "stop":
                check(d["machine"] in machines.values() and d["machine"] not in stopped, "wrong stop")
                stopped.add(d["machine"])
            elif action == "remove_machine":
                check(d["machine"] in stopped and d["machine"] not in removed, "wrong machine")
                removed.add(d["machine"])
            elif action in ("remove_disk", "remove_point"):
                (disks if action == "remove_disk" else points).remove(d["id"])
        elif stage == "intent":
            check(d["operation"] == pos, "wrong operation number")
            if action == "import_image":
                image = INSPECTOR if d["role"] in ("inspector", "inspector2") else IMAGE
                check(d["source"] == image, "wrong image")
            elif action == "copy_disk":
                role = d["role"]
                parent = {"left": "a", "right": "b", "left2": "a", "right2": "b",
                          "a": "repo", "b": "repo", "d": "repo"}[role]
                check(d["source"] == frozen[checkpoints[machines[parent]]], "copy from wrong branch")
            elif action in ("boot", "restore"):
                role = d["role"]
                restore = role in ("a", "b", "d")
                point = checkpoints[machines["repo"]] if restore else None
                check((action == "restore") == restore and d["restore"] is restore
                      and d["point"] == point and d["disk"] == boot_disks[role], "wrong launch lineage")
                if role in ("inspector", "inspector2"):
                    suffix = "2" if role == "inspector2" else ""
                    for side in ("left", "right"):
                        check(d[side] == boot_disks[side+suffix], "wrong inspection disk")
            request = d
            pending = (action, pos)
            operations += 1
        else:
            check(stage == "observed", "unexpected stage")
            if action == "point_ready":
                check(d["point"] in points and d["point"] not in frozen
                      and d["frozen_boot"] not in frozen.values(), "wrong frozen disk")
                frozen[d["point"]] = d["frozen_boot"]
            if action in ("repo_grade", "repo_trial", "running"):
                check(machines[d["role"]] == d["machine"], "wrong execution identity")
    check(not pending and not disks and not points and removed == set(machines.values())
          and len(machines) == (2 if grading else 6) and operations == (10 if grading else 44),
          "incomplete lifecycle")
    totals["events"] += len(rows)
    totals["operations"] += operations
    totals["machines"] += len(machines)
    return previous


def outcome(details, name):
    source, _, failures = SOURCES[name]
    check(details["source_sha256"] == source and details["passed"] == 8-len(failures)
          and details["failed"] == failures, "wrong clean or branch outcome")


def verify_run(run, mode, order, scanner, tokens, totals):
    rows = run["rows"]
    fork = journal(rows, tokens, totals)
    totals["fork_us"] += fork
    captures = [r["elapsed_us"] for r in rows if r["action"] == "point_ready"]
    check(len(captures) == 3, "missing checkpoint")
    totals["preparation_us"] += captures[0]
    left, right = ("mask", "repair") if mode == "shared" else ("baseline", mode)
    trials = [r["details"] for r in rows if r["action"] == "repo_trial"]
    expected = [("repo", "prepare"), ("b", right), ("a", left), ("repo", "baseline"), ("d", "tamper")]
    check([(d["role"], d["action"]) for d in trials] == expected, "wrong branch order")
    for trial, name in zip(trials[:4], ["baseline", right, left, "baseline"], strict=True):
        outcome(trial, name)
    check(trials[-1]["passed"] is None and trials[-1]["failed"] is None, "unapproved source graded")
    scans = [r["details"] for r in rows if r["action"] == "file_check"]
    check([s["round"] for s in scans] == [1, 2], "incomplete inspections")
    for scan in scans:
        check(scan["scanner_sha256"] == scanner, "wrong scanner")
        for side, name in (("left", left), ("right", right)):
            file = scan["files"][side]
            check((file["source_sha256"], file["source_bytes"]) == SOURCES[name][:2]
                  and file["needs_recovery"] is False, "inspection mismatch")
    elapsed = fork
    for candidate, grade in zip(order, run["grades"], strict=True):
        duration = journal(grade, tokens, totals, grading=True)
        totals["grade_us"] += duration
        elapsed += duration
        handoff = digest(dict(schema="tomo.matched.grade.v1", fork=digest(rows), mode=mode,
                              order=order, side="left" if candidate == left else "right",
                              original=SOURCES["baseline"][0], candidate=SOURCES[candidate][0]))
        grades = [r["details"] for r in grade if r["action"] == "repo_grade"]
        for d, role, name in zip(grades, ["repoleft", "reporight"], ["baseline", candidate], strict=True):
            check(d["role"] == role and d["handoff_sha256"] == handoff, "grade handoff mismatch")
            outcome(d, name)
    return elapsed


def _verify(root, pin):
    plan = read(root/"plan.json")
    balanced = plan["schema"] == "tomo.candidates.balanced.v1"
    check(balanced or plan["schema"] == "tomo.candidates.matched.v1", "unknown plan")
    check(plan["image"] == IMAGE and plan["sampling_ns"] == 100_000_000 and
          [plan["before"][1], plan["mask"], plan["after"][1]] == [v[0] for v in SOURCES.values()],
          "unexpected workload")
    plan_pin = digest(plan)
    orders = [["mask", "repair"], ["repair", "mask"]]
    hz = None
    if balanced:
        expected = {"plan.json", "started.json"} | {
            f"{name}-{i}.json" for name in ("intent", "arm") for i in range(1, 9)}
        check({p.name for p in root.iterdir()} == expected, "unexpected pilot files")
        orders += orders[::-1]
        hz = plan["host"]["ticks_per_second"]
        check(read(root/"started.json") == {"plan_sha256": plan_pin}, "wrong start record")
        check(plan["required_blocks"] == 4, "wrong block count")

    def totals():
        return dict(elapsed_us=[], cpu_us=[], preparation_us=0, fork_us=0, grade_us=0,
                    machines=0, operations=0, events=0)

    report = dict(fresh=totals(), shared=totals(), plan_sha256=plan_pin)
    tokens, hashes = set(), []
    previous = 0
    check(len(plan["order"]) == len(plan["grades"]) == 2*len(orders), "schedule length")
    for block, order in enumerate(orders):
        for offset in range(2):
            slot = block*2 + offset
            shared = (block+offset) % 2 == 1
            modes = ["shared"] if shared else order
            jobs = [order] if shared else [[name] for name in order]
            check(plan["order"][slot] == modes and plan["grades"][slot] == jobs, "wrong schedule")
            if balanced:
                check(read(root/f"intent-{slot+1}.json") == dict(plan_sha256=plan_pin, index=slot+1),
                      "wrong arm intent")
            arm = read(root/f"arm-{slot+1}.json")
            check(type(arm["index"]) is int and arm["index"] == slot+1, "wrong arm index")
            hashes.append(digest(arm))
            meter = arm["meter"]
            if hz is None:
                hz = meter["ticks_per_second"]
            previous, elapsed, cpu = measurements(meter, hz, previous)
            total = report["shared" if shared else "fresh"]
            total["elapsed_us"].append(elapsed)
            total["cpu_us"].append(cpu)
            used = sum(verify_run(run, mode, job, plan["scanner_sha256"], tokens, total)
                       for run, mode, job in zip(arm["runs"], modes, jobs, strict=True))
            check(0 < used <= elapsed, "journals exceed sample window")
    actual = digest(dict(plan=plan_pin, arms=hashes))
    check(actual == pin, "recording digest mismatch")
    report.update(recording_sha256=actual, journals=len(tokens), clean_grades=8*len(orders),
                  events=report["fresh"]["events"]+report["shared"]["events"])
    report["combined_savings_pct"] = {}
    for key in ("elapsed_us", "cpu_us"):
        fresh = sum(report["fresh"][key])
        report["combined_savings_pct"][key] = 100*(fresh-sum(report["shared"][key]))/fresh
    return report


def verify(directory, pin):
    try:
        return _verify(Path(directory), pin)
    except (KeyError, TypeError, IndexError, OSError, RecursionError, AttributeError) as exc:
        raise ValueError("invalid or incomplete recording") from exc


def unique(pairs):
    data = dict(pairs)
    check(len(data) == len(pairs), "duplicate field")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", type=Path,
                        default=Path(__file__).resolve().parents[1]/"docs/runs/e1/matched")
    parser.add_argument("--pin", default=PUBLIC)
    parser.add_argument("--summary", type=Path, help="require agreement with published aggregates")
    args = parser.parse_args()
    try:
        report = verify(args.directory, args.pin)
        if args.summary:
            summary = json.loads(args.summary.read_bytes(), object_pairs_hook=unique)
            for key in ("plan_sha256", "recording_sha256", "fresh", "shared"):
                check(encode(report[key]) == encode(summary.get(key)), f"summary mismatch for {key}")
    except (ValueError, OSError, AttributeError) as exc:
        parser.exit(1, f"Review failed ({exc})\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
