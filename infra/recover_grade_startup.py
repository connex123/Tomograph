"""Recover a completed comparison under the exclusive lab lock without starting VMs."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re

if __package__:
    from .test_grade_startup import ORDERS, SEEDS, bench, checked, live
else:
    from test_grade_startup import ORDERS, SEEDS, bench, checked, live


def read_plan(job, env, pin, grader):
    raw = live._read_job(job/"startup.json")
    plan = json.loads(raw, object_pairs_hook=live.unique)
    seed, order, names = plan["seed"], tuple(plan["order"]), plan["jobs"]
    live.require(type(seed) is int and seed in SEEDS and order == ORDERS[SEEDS.index(seed)]
                 and set(names) == set(order) and len(set(names.values())) == 3
                 and all(isinstance(n, str) and re.fullmatch(r"startup-[a-z0-9_]{8}", n)
                         for n in names.values()), "invalid comparison plan")
    admission = bench.admitted(job, pin, grader, env, seed)
    request = bench.request(admission[1], seed)
    expected = dict(seed=seed, order=order, jobs=names, request_sha256=live._digest(bench.compact(request)))
    live.require(raw == bench.compact(expected), "request changed")
    return raw, plan, admission, request


def recover(job, env, pin, grader):
    """Reconstruct a missing comparison only after all three journals closed."""
    raw, plan, admission, request = read_plan(job, env, pin, grader)
    seed, order, names = plan["seed"], tuple(plan["order"]), plan["jobs"]
    _, handoff, rejected = admission
    stamps, evidence = {}, None
    for key in order:
        template = key == "template"
        stamps[key], current, usage = checked(job/names[key], template, grader, handoff, seed)
        if template:
            peak = usage
        live.require(evidence is None or evidence == current, "inconsistent trials")
        evidence = current
    live.require(admission == bench.admitted(job, pin, grader, env, seed)
                 and raw == live._read_job(job/"startup.json")
                 and not any(os.path.lexists(job/name) for name in ("cancel-request.json", "verdict.json")),
                 "job changed or incompatible")
    for _ in range(2):
        live.require(not any(live.inventory(env).values()), "resources remain")
    result = dict(seed=seed, order=order, handoff_sha256=request["handoff_sha256"],
                  elapsed_us=stamps, template_peak=peak, isolation_checks=4,
                  tamper=rejected, **evidence)
    # Never infer the original process's CLI reads from driver journals.
    recovered = dict(result, cli_empty_reads=2, recovered=True)
    if os.path.lexists(job/"comparison.json"):
        path = job/"comparison.json"
        live.private(path)
        original = dict(result, cli_empty_reads=10)
        if path.read_bytes() == live._encode(original):
            recovered = original
    created = live.publish(job, "comparison.json", live._encode(recovered))
    return dict(created=created, comparison=recovered)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--grader", type=Path, required=True)
    parser.add_argument("--scanner-sha256", required=True, dest="pin")
    parser.add_argument("--job", required=True)
    args = parser.parse_args()
    if not re.fullmatch("[a-f0-9]{64}", args.pin) or not all(os.environ.get(k) for k in
                                                            ("VIRTAX_API", "VIRTAX_API_KEY")):
        parser.error("Dedicated credentials and scanner pin required")
    os.umask(0o077)
    root = args.root.resolve(strict=True)
    live.private(root, directory=True)
    with (root/"native.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = recover(live._job(root, args.job), live.cli_env(), args.pin,
                         args.grader.resolve(strict=True))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
