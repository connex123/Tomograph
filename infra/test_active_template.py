"""Clean up a settled two-VM template crash without replaying a single trial."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import subprocess

if __package__:
    from . import test_grade_startup as startup
    from .recover_grade_startup import read_plan
    from .test_live_crash import verify_native, require, unique
else:
    import test_grade_startup as startup
    from recover_grade_startup import read_plan
    from test_live_crash import verify_native, require, unique

bench, live = startup.bench, startup.live
CUTS = {"first-before": 17, "first-after": 18, "second-before": 43, "second-after": 44}


def retained(rows):
    """Select current receipts only. Retired IDs must never be reused."""
    cut = len(rows)
    require(cut in CUTS.values(), "unsupported template boundary")
    details = [json.loads(row[3], object_pairs_hook=unique)["details"] for row in rows]
    starts = [4, 11] if cut <= 18 else [4, 11, 30, 37]
    machines = [details[i+4]["machine"] for i in starts]
    disks = [details[i+1]["disk"] for i in starts]
    template = details[2]["disk"]
    require(len(set(machines + disks + [template])) == 2*len(starts)+1, "reused identity")
    return dict(machine=sorted(machines[-2:]), disk=sorted([template]+disks[-2:]),
                point=[], network=[])


def unpublished(job, work):
    for parent in (job, work):
        for name in ("verdict.json", "comparison.json", "cancel-request.json"):
            require(not os.path.lexists(parent/name), "unexpected receipt")
    live.private(work/"report.json")
    require((work/"report.json").stat().st_size == 0, "unexpected completed report")


def reconcile(job, lock, env, binary, pin, grader, expected=None):
    raw, plan, _, request = read_plan(job, env, pin, grader)
    work = job/plan["jobs"]["template"]
    live.private(work, directory=True)
    unpublished(job, work)
    for name in ("native.sqlite", "lab.jsonl"):
        live.private(work/name)
    require((work/"lab.jsonl").stat().st_size <= 32768, "oversize journal")
    rows = verify_native(work)
    cut = len(rows)
    require(expected is None or expected == cut, "missed template interruption")
    wanted = retained(rows)
    digest, seed = request["handoff_sha256"], request["seed"]
    details = [json.loads(r[3], object_pairs_hook=unique)["details"] for r in rows]
    for i in (10, 17, 36, 43):
        if i < cut:
            require(details[i]["handoff_sha256"] == digest and details[i]["seed"] == seed,
                    "unrelated grading job")
    payload = live._encode(dict(token=details[0]["run_token"], seed=seed, cut=cut,
                                handoff_sha256=digest))
    for _ in range(2):
        require(live.inventory(env) == wanted, "retained inventory mismatch")
    require(live._read_job(job/"startup.json") == raw, "changed plan")
    done = subprocess.run([binary, "--recover-template-grade"], cwd=work, input=payload,
                          pass_fds=(lock.fileno(),), stdout=subprocess.PIPE, timeout=360, check=True)
    reply = json.loads(done.stdout, object_pairs_hook=unique)
    require(live._encode(reply) == live._encode(dict(schema="tomo.template-cleanup.v1", cut=cut,
                                                     inventory_empty=True)), "unexpected cleanup result")
    verify_native(work, rows)
    counts, events = live.verify_records(work)
    for _ in range(2):
        require(not any(live.inventory(env).values()), "resources remain")
    unpublished(job, work)
    pair = 1 if cut <= 18 else 2
    recorded = sum(r["action"] == "grade_trial" for r in events)
    require(events[cut]["action"] == "grade_aborted" and counts["generations"] >= 2
            and counts["events"] == cut+16 and counts["operations"] == 2+10*pair
            and recorded == 2*pair-int(cut in (17, 43)), "unexpected recovered lifecycle")
    return dict(cut=cut, job=live._digest(raw), seed=seed, ledger=counts, recorded_trials=recorded,
                retained_machines=len(wanted["machine"]), retained_disks=len(wanted["disk"]),
                cli_empty_reads=2, status="aborted", verdict=None)


def drill(root, lock, env, binary, scanner, pin, grader, boundary):
    job, _ = live.prepare_grade(root, lock, env, binary, scanner, pin, grader)
    seed = startup.SEEDS[0]
    _, handoff, _ = bench.admitted(job, pin, grader, env, seed)
    payload = bench.compact(bench.request(handoff, seed))
    paths, _ = startup.reserve_plan(job, seed, startup.ORDERS[0], payload)
    work = paths["template"]
    require(not any(live.inventory(env).values()), "lab is not empty")
    with (work/"report.json").open("xb") as out, (work/"driver.log").open("xb") as log:
        done = subprocess.run([binary, "--interrupt-template-grade", boundary], cwd=work,
                              input=payload, pass_fds=(lock.fileno(),), stdout=out, stderr=log, timeout=710)
    require(done.returncode == -signal.SIGKILL, "template interruption failed")
    return dict(reconcile(job, lock, env, binary, pin, grader, CUTS[boundary]), sigkill=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--live-disposable", type=Path, required=True)
    parser.add_argument("--grader", type=Path, required=True)
    parser.add_argument("--scanner-sha256", dest="pin", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--recover", help="private grade job to reconcile and dispose")
    mode.add_argument("--drill", type=Path, metavar="SCANNER", help="run all four fresh interruptions")
    args = parser.parse_args()
    if not re.fullmatch("[a-f0-9]{64}", args.pin) or not all(os.environ.get(k) for k in
                                                            ("VIRTAX_API", "VIRTAX_API_KEY")):
        parser.error("Dedicated host, credentials and scanner pin required")
    os.umask(0o077)
    root, binary, grader = (p.resolve(strict=True) for p in (args.root, args.live_disposable, args.grader))
    live.private(root, directory=True)
    env = live.cli_env()
    with (root/"native.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.recover is not None:
            return reconcile(live._job(root, args.recover), lock, env, binary, args.pin, grader)
        scanner = args.drill.resolve(strict=True)
        return dict(schema="tomo.active-template.v1", runs=[
            drill(root, lock, env, binary, scanner, args.pin, grader, boundary) for boundary in CUTS])


if __name__ == "__main__":
    print(json.dumps(main()))
