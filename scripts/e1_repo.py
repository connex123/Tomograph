"""Freeze, collect or replay a two-branch SQLite E1 pilot on a dedicated Virtax lab."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import tempfile

import branch_comparison as e1
import e1_archive as archive
import e1_meter
import review_repo_fork as repo

ledger, live = repo.ledger, repo.live
require, canonical = e1.require, archive.canonical
COLD = dict(events=31, operations=10, generations=1, machines=2, disks=2, points=0)
POINT = dict(events=47, operations=17, generations=1, machines=3, disks=3, points=1)


def expected():
    local = repo.repo_case.run()
    return dict(cases=local["cases"], branches=[
        {k: local[name][k] for k in ("sha256", "passed", "failed")}
        for name in ("before", "after")])


def profile(binary):
    with binary.open("rb") as stream:
        pin = hashlib.sha256(stream.read()).hexdigest()
    return dict(schema="tomo.e1.sqlite.v1", driver_sha256=pin, kernel=platform.release(),
                architecture=platform.machine(), host_cpus=os.cpu_count(), image=ledger.GRADE_IMAGE,
                build="8c7846ee18fee6db", vcpus=1, memory_mib=512, nics=0, concurrent_trials=1,
                prefix="stage pinned SQLite fixture and run all eight baseline checks",
                workload="baseline on left then repair on right", warmup=list(e1.STRATEGIES),
                timeout_seconds=920, sampling_interval_ns=e1_meter.INTERVAL_NS)


def schedule(profile_data, target):
    return e1.plan(seed=42, branches=2, prefix_steps=1, start="warm",
                   profile_sha256=e1.digest(profile_data), expected_sha256=e1.digest(target))


def save(path, value):
    require(live.publish(path.parent, path.name, canonical(value)), "duplicate archive entry")


def freeze(directory, binary):
    directory.mkdir(mode=0o700)
    host, target = profile(binary), expected()
    plan = schedule(host, target)
    for name, value in (("profile", host), ("expected", target), ("plan", plan)):
        save(directory/(name+".json"), value)
    return plan["plan_sha256"]


def check_trace(strategy, rows):
    counts = COLD if strategy == "cold-replay" else POINT
    token = repo.branch.protocol(rows, counts)
    require(rows[1]["action"] == "e1_start" and rows[1]["details"] == {"strategy": strategy},
            "strategy mismatch")
    branches = [dict(sha256=t["source_sha256"], passed=t["passed"], failed=t["failed"])
                for t in repo.trials(rows) if t["action"] != "prepare"]
    return token, dict(cases=8, branches=branches)


def measured(strategy, rows, meter):
    token, outcome = check_trace(strategy, rows)
    metrics = e1_meter.validate(meter)
    # Events share a driver clock. Do not subtract these from a Python timestamp.
    setup = next(r["elapsed_us"] for r in rows if r["action"] == "running")
    last = max(r["elapsed_us"] for r in rows if r["action"] == "repo_trial")
    require(rows[-1]["elapsed_us"] <= metrics["elapsed_us"], "trace exceeds sample window")
    metrics.update(setup_us=setup, cleanup_us=rows[-1]["elapsed_us"]-last)
    status = "ok" if metrics["cpu_us"] and metrics["peak_memory_bytes"] else "failed"
    result = dict(status=status, completed=2, clean=True, outcome_sha256=e1.digest(outcome), metrics=metrics)
    return token, outcome, result


def replay(directory, pin):
    target = expected()
    tokens = set()

    def validate(scheduled, result, outcome, observations):
        require(set(observations) == {"rows", "meter"}, "unexpected E1 observations")
        token, actual, derived = measured(scheduled["strategy"], **observations)
        require(token not in tokens, "reused journal")
        tokens.add(token)
        require(canonical(actual) == canonical(outcome) == canonical(target), "different branch results")
        require(canonical(derived) == canonical(result), "unverified measurements")

    with archive._directory(directory) as root:
        plan = archive._read(root, "plan.json")
        host = archive._read(root, "profile.json", compact=True)
        require(plan["plan_sha256"] == pin and canonical(schedule(host, target)) == canonical(plan),
                "incorrect pilot plan")
        return archive._verify(plan, archive._read(root, "results.json"), root, validate)


def trial(root, lock, env, binary, work, strategy):
    work.mkdir(mode=0o700)
    with e1_meter.Meter(root) as meter:
        live.execute(root, lock, env, [binary, "--e1-repo", strategy], work=work)
    counts, rows, writers = ledger.verify_writers(work)
    require(counts == (COLD if strategy == "cold-replay" else POINT) and writers == [(1, 1)],
            "unexpected driver lifecycle")
    wanted = dict(schema="tomo.e1.repo.v1", strategy=strategy, trials=repo.trials(rows), inventory_empty=True)
    raw = repo.read_file(work/"report.json", 16384)
    require(canonical(json.loads(raw, object_pairs_hook=e1.unique)) == canonical(wanted), "wrong driver report")
    return dict(rows=repo.branch.public_rows(rows), meter=meter.report())


def collect(directory, pin, root, binary):
    root, binary, directory = (p.resolve(strict=True) for p in (root, binary, directory))
    for path in (root, directory):
        ledger.private(path, directory=True)
    host, target = profile(binary), expected()
    plan = schedule(host, target)
    require(plan["plan_sha256"] == pin, "profile or workload changed")
    with archive._directory(directory) as fd:
        for name, data in (("plan", plan), ("profile", host), ("expected", target)):
            archive._read(fd, name+".json", e1.digest(data), compact=True)
    with repo.branch_capture.private_open(root/"native.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        env = live.cli_env()
        require(env.get("VIRTAX_API") and env.get("VIRTAX_API_KEY"), "missing dedicated credentials")
        evidence = directory/"trials"
        evidence.mkdir(mode=0o700)
        private = Path(tempfile.mkdtemp(dir=root, prefix="e1-"))
        results = dict(plan_sha256=pin, trials=[])
        tokens = set()
        # Keep failed attempts private and never skip a failed dispatch or resume in place.
        for n, scheduled in enumerate([dict(strategy=s) for s in e1.STRATEGIES]+plan["trials"], -2):
            strategy = scheduled["strategy"]
            work = private/str(n)
            save(private/f"intent-{n}.json", dict(plan_sha256=pin, index=n, strategy=strategy))
            observations = trial(root, lock, env, binary, work, strategy)
            token, outcome, result = measured(strategy, **observations)
            require(token not in tokens and outcome == target, "repeated run or wrong result")
            tokens.add(token)
            if n <= 0:
                continue
            raw = dict(scheduled=scheduled, result=result, outcome=outcome, observations=observations)
            save(evidence/f"{n:04}.json", raw)
            results["trials"].append(dict(**scheduled, **result, evidence_sha256=e1.digest(raw)))
        save(directory/"results.json", results)
    return replay(directory, pin)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="command", required=True)
    for name in ("freeze", "live-disposable", "replay"):
        mode = modes.add_parser(name)
        mode.add_argument("directory", type=Path)
        if name != "freeze":
            mode.add_argument("pin")
        if name != "replay":
            mode.add_argument("--binary", type=Path, required=True)
        if name == "live-disposable":
            mode.add_argument("--root", type=Path, required=True)
    args = vars(parser.parse_args())
    os.umask(0o077)
    command = args.pop("command")
    value = {"freeze": freeze, "live-disposable": collect, "replay": replay}[command](**args)
    print(value if command == "freeze" else canonical(value).decode())


if __name__ == "__main__":
    main()
