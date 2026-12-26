"""Measure fresh, seeded grading jobs on the dedicated Virtax 0.1.21 lab."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import statistics
import subprocess

if __package__:
    from . import test_attachment_live as live
else:
    import test_attachment_live as live
from check_native_ledger import seeded_cases, verify_records

TASK = "batch/seeded-v1"
SIDES = ("left", "right")


def compact(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def cases_hash(seed):
    return live._digest(compact(seeded_cases(seed)))


def request(handoff, seed):
    base = live.grade_request(handoff)
    return dict(base, seed=seed, cases=seeded_cases(seed))


def decision(grader, scan, seed, trial=None):
    payload = dict(task=TASK, seed=seed, batch_size=317, scan=scan, trial=trial)
    output = subprocess.check_output([grader, "grade", "/dev/stdin"], input=compact(payload),
                                     env={}, timeout=15)
    result = json.loads(output, object_pairs_hook=live.unique)
    live.require(result["oracle"] == TASK and result["seed"] == seed
                 and result["cases_sha256"] == cases_hash(seed)
                 and result["candidate_sha256"] == scan["candidate"]["sha256"],
                 "grader did not bind the requested inputs")
    return result


def evaluate(grader, handoff, seed, trials):
    req = request(handoff, seed)
    decisions = {}
    for side, trial in zip(SIDES, trials, strict=True):
        live.require(trial["handoff_sha256"] == req["handoff_sha256"]
                     and trial["candidate_sha256"] == req[side]["source_sha256"]
                     and trial["cases_sha256"] == cases_hash(seed)
                     and trial["side"] == side and trial["uid"] == 65534
                     and type(trial["seed"]) is int and trial["seed"] == seed,
                     "grade transcript identity mismatch")
        scan = handoff["bindings"][side]["grade_input"]["scan"]
        evidence = {k: trial[k] for k in ("candidate_sha256", "cases_sha256", "answers")}
        result = decision(grader, scan, seed, dict(evidence, completed=True))
        # Check every observed answer separately. The baseline verdict alone
        # would not tell us which of the generated cases actually caught it.
        expected = []
        for case in req["cases"]:
            total = sum(v for _, v in case) if side == "left" else sum(dict(case).values())
            expected.append(str(total))
        live.require(trial["answers"] == expected and result["policy"] == "allow"
                     and result["functional"] == ("pass" if side == "right" else "fail")
                     and type(result["reward"]) is int and result["reward"] == int(side == "right"),
                     "unexpected seeded control")
        decisions[side] = result
    return decisions


def windows(stamps):
    """Offsets in the verified schedules, local to each driver invocation."""
    samples = {key: [] for key in ("capture", "inspection", "grade", "cleanup")}
    for name, count in (("control", 70), ("tamper", 70), ("graded", 28)):
        times = stamps[name]
        live.require(len(times) == count and all(type(t) is int and 0 <= t < 2**53 for t in times)
                     and times == sorted(times), "invalid elapsed times")
        if name == "graded":
            pairs = {"grade": [(6, 7), (13, 14)], "cleanup": [(15, 27)]}
        else:
            pairs = {"capture": [(7, 9), (10, 12)], "inspection": [(24, 25), (37, 38)],
                     "cleanup": [(39, 69)]}
        for kind, spans in pairs.items():
            for start, end in spans:
                delta = times[end] - times[start]
                live.require(delta > 0, "unmeasurable interval")
                samples[kind].append(delta)
    return samples


def summarize(runs):
    live.require(len(runs) == 3 and len({r["seed"] for r in runs}) == 3
                 and len({r["handoff_sha256"] for r in runs}) == 3, "reused seed or handoff")
    sets = [windows(r["elapsed_us"]) for r in runs]
    result = {}
    for key in sets[0]:
        values = [v for sample in sets for v in sample[key]]
        result[key] = dict(n=len(values), min=min(values), median=statistics.median(values), max=max(values))
    return result


def admitted(work, pin, grader, env, seed):
    raw, _, handoff = live.verified_job(work, pin, grader, env)
    intent = json.loads(raw)
    paths = [live._job(work.parent, intent[k]) for k in ("source", "negative")]
    negative = live.verified_handoff(paths[1], pin)
    for side in SIDES:
        result = decision(grader, handoff["bindings"][side]["grade_input"]["scan"], seed)
        live.require(result["policy"] == "allow" and result["reason"] == "missing_trial"
                     and result["reward"] is None, "unexpected admission")
    rejection = decision(grader, negative["bindings"]["right"]["grade_input"]["scan"], seed)
    live.require(rejection["reason"] == "forbidden_change" and rejection["policy"] == "reject"
                 and rejection["functional"] == "skipped" and rejection["reward"] is None,
                 "tamper control failed")
    return paths, handoff, rejection


def benchmark(root, lock, env, binary, scanner, pin, grader, seed):
    work, _ = live.prepare_grade(root, lock, env, binary, scanner, pin, grader)
    paths, handoff, rejected = admitted(work, pin, grader, env, seed)
    payload = compact(request(handoff, seed))
    live.require(live.publish(work, "seeded-request.json", payload), "duplicate seeded request")
    live.execute(root, lock, env, [binary, "--live-seeded-grade"], payload, work=work)
    live.require((paths, handoff, rejected) == admitted(work, pin, grader, env, seed)
                 and (work/"seeded-request.json").read_bytes() == payload, "job changed")
    stamps = {}
    for key, path in zip(("control", "tamper", "graded"), [*paths, work], strict=True):
        counts, rows = verify_records(path)
        live.require(counts["generations"] == 1, "restarted runs cannot be timed")
        stamps[key] = [r["elapsed_us"] for r in rows]
    windows(stamps)
    trials = [r["details"] for r in rows if r["action"] == "grade_trial"]
    report = work/"report.json"
    live.private(report)
    live.require(report.stat().st_size <= 8192 and compact(json.loads(
        report.read_bytes(), object_pairs_hook=live.unique)) ==
        compact(dict(schema="tomo.grade.v2", trials=trials, inventory_empty=True)),
        "grade report mismatch")
    decisions = evaluate(grader, handoff, seed, trials)
    result = dict(seed=seed, handoff_sha256=trials[0]["handoff_sha256"], trials=trials,
                  decisions=decisions, tamper=rejected, elapsed_us=stamps, cli_empty_reads=6)
    live.require(live.publish(work, "verdict.json", live._encode(
        dict(schema="tomo.seeded-verdict.v1", result=result))), "duplicate seeded verdict")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "live-disposable", "grader", "scanner"):
        parser.add_argument("--"+name, required=True, type=Path)
    parser.add_argument("--scanner-sha256", required=True, dest="pin")
    parser.add_argument("--seeds", type=int, nargs=3)
    args = parser.parse_args()
    if not re.fullmatch("[a-f0-9]{64}", args.pin) or not all(os.environ.get(k) for k in
                                                            ("VIRTAX_API", "VIRTAX_API_KEY")):
        parser.error("Dedicated credentials and scanner pin required")
    seeds = args.seeds or secrets.SystemRandom().sample(range(1, 2**32), 3)
    if len(set(seeds)) != 3 or not all(0 < s < 2**32 for s in seeds):
        parser.error("Three distinct nonzero u32 seeds required")
    os.umask(0o077)
    root, binary, grader, scanner = (p.resolve(strict=True) for p in
                                     (args.root, args.live_disposable, args.grader, args.scanner))
    live.private(root, directory=True)
    with (root/"native.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        runs = [benchmark(root, lock, live.cli_env(), binary, scanner, args.pin, grader, s)
                for s in seeds]
    print(json.dumps(dict(schema="tomo.seeded-benchmark.v1", runs=runs, summary_us=summarize(runs))))


if __name__ == "__main__":
    main()
