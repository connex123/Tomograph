"""Clean up a settled two-VM template crash without replaying a single trial."""
import argparse
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import tempfile
import subprocess
import time

if __package__:
    from . import test_grade_startup as startup
    from .recover_grade_startup import read_plan
    from .test_live_crash import native_rows, verify_native, require, unique
else:
    import test_grade_startup as startup
    from recover_grade_startup import read_plan
    from test_live_crash import native_rows, verify_native, require, unique

bench, live = startup.bench, startup.live
CUTS = {"first-before": 17, "first-after": 18, "second-before": 43, "second-after": 44}


# Alternate active pairs. Exercise missing and committed receipts separately.
STOP_DRILLS = ((2, "first-before"), (3, "second-after"), (6, "second-before"), (7, "first-after"))
DRILLS = ((4, "first-before"), (5, "second-after"), (10, "second-before"),
          (11, "first-after"), (14, "first-before"), (15, "second-after"))


def interrupted(work):
    rows = native_rows(work)
    cut = next((i for i, row in enumerate(rows) if row[2] != 1), len(rows))
    delta = len(rows)-cut
    require(cut in CUTS.values() and delta in (0, 2, 3, 4, 5, 6, 7, 10, 11, 14, 15),
            "unsupported template generation boundary")
    verified = verify_native(work, rows[:cut] if delta else None)
    require(verified == rows, "journal changed")
    return rows, cut, delta


def torn_controls(work, rows):
    """Damage disposable snapshots only. Never pass a damaged job to a driver."""
    projection = (work/"lab.jsonl").read_bytes()
    last = rows[-1][3]
    require(projection.endswith(last+b"\n") and len(last) > 2, "unexpected journal tail")
    refused = []
    with tempfile.TemporaryDirectory(prefix="journal-control-", dir=work) as tmp:
        clone = Path(tmp)
        db, log = clone/"native.sqlite", clone/"lab.jsonl"
        uri = (work/"native.sqlite").resolve().as_uri()+"?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as src, closing(sqlite3.connect(db)) as dst:
            src.backup(dst)
        log.write_bytes(projection)
        require(interrupted(clone)[0] == rows, "control snapshot changed")
        prefix = projection[:-len(last)-1]
        for name, data in (("partial_record", prefix+last[:len(last)//2]),
                           ("missing_newline", projection[:-1]), ("missing_record", prefix)):
            log.write_bytes(data)
            try:
                interrupted(clone)
            except RuntimeError:
                refused.append(name)
            else:
                raise RuntimeError("damaged projection accepted")
        log.write_bytes(projection)
        with db.open("r+b") as stream:
            stream.truncate(db.stat().st_size//2)
        try:
            interrupted(clone)
        except (sqlite3.DatabaseError, RuntimeError):
            refused.append("truncated_sqlite")
        else:
            raise RuntimeError("truncated database accepted")
    require(interrupted(work)[0] == rows, "source journal changed")
    return refused


def retained(rows, delta=0):
    """Select current receipts only. Retired IDs must never be reused."""
    cut = len(rows)
    require(cut in CUTS.values(), "unsupported template boundary")
    details = [json.loads(row[3], object_pairs_hook=unique)["details"] for row in rows]
    starts = [4, 11] if cut <= 18 else [4, 11, 30, 37]
    machines = [details[i+4]["machine"] for i in starts]
    disks = [details[i+1]["disk"] for i in starts]
    template = details[2]["disk"]
    require(len(set(machines + disks + [template])) == 2*len(starts)+1, "reused identity")
    nm, nd = {0: (2, 3), 2: (2, 3), 3: (2, 3), 6: (1, 3), 7: (1, 3),
              4: (1, 3), 5: (1, 3), 10: (0, 2), 11: (0, 2),
              14: (0, 0), 15: (0, 0)}[delta]
    return dict(machine=sorted(machines[-2:][:nm]), disk=sorted(([template]+disks[-2:])[:nd]),
                point=[], network=[])


class StillPresent(RuntimeError):
    """An earlier dispatch may still be taking effect. Never resubmit it."""


def check_inventory(env, wanted, prior=None):
    # Only tolerate a delay for the exact pending target, and only before
    # its first absence. A reappearance or any unrelated drift is a conflict.
    for delay in (0, 0.25, 0.5, 1, 2):
        if delay:
            time.sleep(delay)
        observed = live.inventory(env)
        if observed == wanted:
            require(live.inventory(env) == wanted, "retained inventory mismatch")
            return
        require(prior is not None and observed == prior, "retained inventory mismatch")
    raise StillPresent("removal unresolved, target still present, preserve journal")


def before_removal(wanted, intent):
    key, field = ("machine", "machine") if intent["action"] == "remove_machine" else ("disk", "id")
    require(intent["stage"] == "intent" and intent["action"] == "remove_"+key,
            "unexpected removal intent")
    return dict(wanted, **{key: sorted(wanted[key]+[intent["details"][field]])})


def unpublished(job, work):
    for parent in (job, work):
        for name in ("verdict.json", "comparison.json", "cancel-request.json"):
            require(not os.path.lexists(parent/name), "unexpected receipt")
    live.private(work/"report.json")
    require((work/"report.json").stat().st_size == 0, "unexpected completed report")


def reconcile(job, lock, env, binary, pin, grader, expected=None, interrupt=None):
    raw, plan, _, request = read_plan(job, env, pin, grader)
    work = job/plan["jobs"]["template"]
    live.private(work, directory=True)
    unpublished(job, work)
    for name in ("native.sqlite", "lab.jsonl"):
        live.private(work/name)
    require((work/"lab.jsonl").stat().st_size <= 32768, "oversize journal")
    rows, cut, delta = interrupted(work)
    require(expected is None or expected == cut, "missed template interruption")
    wanted = retained(rows[:cut], delta)
    digest, seed = request["handoff_sha256"], request["seed"]
    details = [json.loads(r[3], object_pairs_hook=unique)["details"] for r in rows]
    for i in (10, 17, 36, 43):
        if i < cut:
            require(details[i]["handoff_sha256"] == digest and details[i]["seed"] == seed,
                    "unrelated grading job")
    payload = live._encode(dict(token=details[0]["run_token"], seed=seed, cut=cut,
                                handoff_sha256=digest))
    prior = None
    if delta in (4, 10, 14):
        prior = before_removal(wanted, json.loads(rows[-1][3], object_pairs_hook=unique))
    check_inventory(env, wanted, prior)
    require(live._read_job(job/"startup.json") == raw, "changed plan")
    if interrupt == "disconnect":
        require(delta == 0, "unexpected disconnect boundary")
        done = subprocess.run([binary, "--disconnect-template-removal"], cwd=work,
                              input=payload, pass_fds=(lock.fileno(),), stdout=subprocess.PIPE,
                              timeout=360, check=True)
        reply = json.loads(done.stdout, object_pairs_hook=unique)
        require(live._encode(reply) == live._encode(dict(schema="tomo.removal-unresolved.v1",
                                                        cut=cut, response_data_dropped=True)),
                "unverified disconnect")
        pending = verify_native(work, rows)
        require(len(pending) == cut+4, "unexpected pending removal")
        intent = json.loads(pending[-1][3], object_pairs_hook=unique)
        require(intent["stage"] == "intent" and intent["action"] == "remove_machine",
                "expected unresolved VM removal")
        # Always attempt the normal reconciliation even if a diagnostic fails.
        try:
            refused = torn_controls(work, pending)
        finally:
            result = reconcile(job, lock, env, binary, pin, grader, cut)
        require(result["recovered_receipts"] == 1, "missing removal evidence")
        return dict(result, response_data_dropped=True, refused=refused)
    if interrupt is not None:
        require(delta == 0 and interrupt in dict(DRILLS+STOP_DRILLS), "invalid interruption")
        done = subprocess.run([binary, "--interrupt-template-cleanup", str(interrupt)], cwd=work,
                              input=payload, pass_fds=(lock.fileno(),), stdout=subprocess.PIPE, timeout=360)
        require(done.returncode == -signal.SIGKILL and not done.stdout, "cleanup interruption failed")
        resumed = verify_native(work, rows)
        require(len(resumed) == cut+interrupt, "missed cleanup boundary")
        return reconcile(job, lock, env, binary, pin, grader, cut)
    flag = "--resume-template-cleanup" if delta else "--recover-template-grade"
    done = subprocess.run([binary, flag], cwd=work, input=payload,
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
    extra = {}
    if delta:
        recovered = [i for i, row in enumerate(events) if row["details"].get("recovered")]
        require(recovered == ([] if delta % 2 else [cut+delta]), "unexpected cleanup reconciliation")
        extra = dict(cleanup_events=delta, recovered_receipts=len(recovered))
    return dict(**extra, cut=cut, job=live._digest(raw), seed=seed, ledger=counts, recorded_trials=recorded,
                retained_machines=len(wanted["machine"]), retained_disks=len(wanted["disk"]),
                cli_empty_reads=2, status="aborted", verdict=None)


def drill(root, lock, env, binary, scanner, pin, grader, boundary, interrupt=None):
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
    return dict(reconcile(job, lock, env, binary, pin, grader, CUTS[boundary], interrupt), sigkill=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--live-disposable", type=Path, required=True)
    parser.add_argument("--grader", type=Path, required=True)
    parser.add_argument("--scanner-sha256", dest="pin", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--recover", help="private grade job to reconcile and dispose")
    mode.add_argument("--drill", type=Path, metavar="SCANNER", help="run all four fresh interruptions")
    mode.add_argument("--double-drill", type=Path, metavar="SCANNER", help="interrupt cleanup in six fresh jobs")
    mode.add_argument("--stop-drill", type=Path, metavar="SCANNER", help="interrupt each stop before and after its receipt")
    mode.add_argument("--disconnect-drill", type=Path, metavar="SCANNER",
                      help="drop a removal response in each pair and test torn journal copies")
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
        if args.disconnect_drill:
            scanner = args.disconnect_drill.resolve(strict=True)
            return dict(schema="tomo.template-disconnect.v1", runs=[
                drill(root, lock, env, binary, scanner, args.pin, grader, boundary, "disconnect")
                for boundary in ("first-before", "second-after")])
        if args.stop_drill:
            scanner = args.stop_drill.resolve(strict=True)
            return dict(schema="tomo.template-stop.v1", runs=[
                dict(drill(root, lock, env, binary, scanner, args.pin, grader, boundary, delta),
                     cleanup_sigkill=True) for delta, boundary in STOP_DRILLS])
        if args.double_drill:
            scanner = args.double_drill.resolve(strict=True)
            return dict(schema="tomo.template-disposal.v1", runs=[
                dict(drill(root, lock, env, binary, scanner, args.pin, grader, boundary, delta),
                     cleanup_sigkill=True) for delta, boundary in DRILLS])
        scanner = args.drill.resolve(strict=True)
        return dict(schema="tomo.active-template.v1", runs=[
            drill(root, lock, env, binary, scanner, args.pin, grader, boundary) for boundary in CUTS])


if __name__ == "__main__":
    print(json.dumps(main()))
