"""Compare two independent grading lifecycles with one never-booted template."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import statistics
import tempfile

if __package__:
    from . import test_seeded_grade as bench
else:
    import test_seeded_grade as bench

live = bench.live
SEEDS = (2185029208, 1096460911, 2219781459)
ORDERS = (("template", "first", "second"), ("first", "template", "second"),
          ("first", "second", "template"))


def intervals(times, template):
    """Use the verified single-generation schedule. All durations are microseconds."""
    live.require(len(times) == (59 if template else 28)
                 and all(type(t) is int and 0 <= t < 2**53 for t in times)
                 and times == sorted(times), "invalid startup timestamps")
    offset = 4 if template else 1
    starts = [offset + 7*i for i in range(4 if template else 2)]

    def span(start, end):
        live.require(times[end] > times[start], "empty measurement")
        return times[end] - times[start]

    return dict(lifecycle=span(0, len(times)-1), imports=[span(1, 3)] if template else [],
                disks=[span(i, i+2) for i in starts], boots=[span(i+3, i+5) for i in starts],
                executions=[span(i+5, i+6) for i in starts],
                teardown=span(starts[-1]+7, len(times)-1))


def summary(runs):
    live.require(len(runs) == 3 and len({r["handoff_sha256"] for r in runs}) == 3,
                 "expected three independent jobs")
    samples = []
    for run, order, seed in zip(runs, ORDERS, SEEDS, strict=True):
        live.require(run["seed"] == seed and tuple(run["order"]) == order
                     and set(run["elapsed_us"]) == set(order), "wrong campaign order")
        first, second, shared = [intervals(run["elapsed_us"][k], k == "template")
                                 for k in ("first", "second", "template")]
        fresh = first["lifecycle"] + second["lifecycle"]
        samples.append(dict(fresh=fresh, template=shared["lifecycle"],
                            saved=fresh-shared["lifecycle"],
                            first_import=[first["disks"][0], second["disks"][0]],
                            second_import=[first["disks"][1], second["disks"][1]],
                            template_import=shared["imports"], copies=shared["disks"],
                            fresh_boot=first["boots"]+second["boots"], copy_boot=shared["boots"],
                            fresh_exec=first["executions"]+second["executions"], copy_exec=shared["executions"],
                            fresh_cleanup=first["teardown"]+second["teardown"], copy_cleanup=shared["teardown"]))
    result = {}
    for key in samples[0]:
        vals = [v for s in samples for v in (s[key] if isinstance(s[key], list) else [s[key]])]
        result[key] = dict(n=len(vals), min=min(vals), median=statistics.median(vals), max=max(vals))
    return result


def checked(work, template, grader, handoff, seed):
    counts, rows = live.verify_records(work)
    events, operations, machines, disks = (59, 22, 4, 5) if template else (28, 10, 2, 2)
    live.require(counts == dict(events=events, operations=operations, generations=1,
                                machines=machines, disks=disks, points=0), "wrong lifecycle")
    stamps = [r["elapsed_us"] for r in rows]
    intervals(stamps, template)
    trials = [r["details"] for r in rows if r["action"] == "grade_trial"]
    path = work/"report.json"
    live.private(path)
    schema = "tomo.grade-template.v1" if template else "tomo.grade.v2"
    expected = dict(schema=schema, trials=trials, inventory_empty=True)
    live.require(path.stat().st_size <= 8192 and bench.compact(expected) ==
                 bench.compact(json.loads(path.read_bytes(), object_pairs_hook=live.unique)),
                 "driver and journal disagree")
    pairs = [trials[:2]]
    if template:
        pairs.append(trials[2:][::-1])
    normalized = []
    for number, pair in enumerate(pairs, 1):
        cleaned = []
        for item in pair:
            row = item.copy()
            if template:
                live.require(row.pop("isolation") is True and row.pop("round") == number,
                             "invalid isolation evidence")
            cleaned.append(row)
        decisions = bench.evaluate(grader, handoff, seed, cleaned)
        normalized.append(dict(trials=cleaned, decisions=decisions))
    live.require(normalized[0] == normalized[-1], "cross-copy mismatch")
    return stamps, normalized[0]


def compare(root, lock, env, binary, scanner, pin, grader, seed, order):
    # Only one comparison receipt per handoff. Repetitions are measurements.
    job, _ = live.prepare_grade(root, lock, env, binary, scanner, pin, grader)
    admission = bench.admitted(job, pin, grader, env, seed)
    _, handoff, rejected = admission
    request = bench.request(handoff, seed)
    payload = bench.compact(request)
    directories = {key: Path(tempfile.mkdtemp(prefix="startup-", dir=job)) for key in order}
    plan = bench.compact(dict(seed=seed, order=order, request_sha256=live._digest(payload),
                              jobs={key: path.name for key, path in directories.items()}))
    live.require(live.publish(job, "startup.json", plan), "duplicate comparison")
    evidence, stamps = None, {}
    for key, work in directories.items():
        live.require((job/"startup.json").read_bytes() == plan
                     and admission == bench.admitted(job, pin, grader, env, seed), "admission changed")
        template = key == "template"
        flag = "--live-template-grade" if template else "--live-seeded-grade"
        live.execute(root, lock, env, [binary, flag], payload, work=work)
        stamps[key], current = checked(work, template, grader, handoff, seed)
        live.require(evidence is None or evidence == current, "grading result changed with setup")
        evidence = current
    live.require(admission == bench.admitted(job, pin, grader, env, seed), "handoff changed")
    result = dict(seed=seed, order=order, handoff_sha256=request["handoff_sha256"],
                  elapsed_us=stamps, isolation_checks=4, cli_empty_reads=10,
                  tamper=rejected, **evidence)
    live.require(live.publish(job, "comparison.json", live._encode(result)), "duplicate result")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "live-disposable", "grader", "scanner"):
        parser.add_argument("--"+name, required=True, type=Path)
    parser.add_argument("--scanner-sha256", required=True, dest="pin")
    args = parser.parse_args()
    if not re.fullmatch("[a-f0-9]{64}", args.pin) or not all(os.environ.get(k) for k in
                                                            ("VIRTAX_API", "VIRTAX_API_KEY")):
        parser.error("Dedicated credentials and scanner pin required")
    os.umask(0o077)
    root, binary, grader, scanner = (p.resolve(strict=True) for p in
                                     (args.root, args.live_disposable, args.grader, args.scanner))
    live.private(root, directory=True)
    with (root/"native.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        runs = [compare(root, lock, live.cli_env(), binary, scanner, args.pin, grader, seed, order)
                for seed, order in zip(SEEDS, ORDERS, strict=True)]
    print(json.dumps(dict(schema="tomo.grade-startup.v1", runs=runs, summary_us=summary(runs))))


if __name__ == "__main__":
    main()
