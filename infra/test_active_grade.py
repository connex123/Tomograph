"""Recover only settled active grading boundaries on an exclusive Virtax lab."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

if __package__:
    from . import test_attachment_live as live
    from .test_live_crash import verify_native, require, unique
else:
    import test_attachment_live as live
    from test_live_crash import verify_native, require, unique

CUTS = {"before-record": 14, "after-record": 15, "cleanup": 19}


class InventoryConflict(RuntimeError):
    """Distinguish unexpected resources from provider errors or a delayed removal."""


class StillPresent(RuntimeError):
    """An earlier dispatch may still be taking effect. Never resubmit it."""


def check_inventory(env, wanted, prior=None, *, running=False):
    # Only tolerate a delay for the exact pending target, and only before
    # its first absence. A reappearance or any unrelated drift is a conflict.
    phase_visible = None

    def read():
        nonlocal phase_visible
        observed = live.inventory(env)
        if observed != wanted and (prior is None or observed != prior):
            raise InventoryConflict("retained inventory mismatch")
        if running:
            phases = getattr(observed, "machine_phases", {})
            if phase_visible is None:
                phase_visible = bool(phases)
            # During propagation the sole extra VM must be the stopped
            # removal target. The surviving grader must stay running.
            expected = {mid: "running" if mid in wanted["machine"] else "stopped"
                        for mid in observed["machine"]}
            if phases != (expected if phase_visible else {}):
                raise InventoryConflict("retained grader phase mismatch")
        return observed

    for count, delay in enumerate((0, 0.25, 0.5, 1, 2), 1):
        if delay:
            time.sleep(delay)
        if read() == wanted:
            if read() != wanted:
                raise InventoryConflict("retained inventory mismatch")
            return count + 1
    raise StillPresent("removal unresolved, target still present, preserve journal")


def retained(rows, cut):
    """Independent CLI inventory expectation, before any cleanup."""
    require(cut in CUTS.values() and len(rows) == cut, "unsupported grade boundary")
    details = [json.loads(row[3], object_pairs_hook=unique)["details"] for row in rows]
    machines = [details[5]["machine"], details[12]["machine"]]
    disks = [details[2]["disk"], details[9]["disk"]]
    require(len(set(machines + disks)) == 4, "reused grading identity")
    return dict(machine=sorted(machines[:1 if cut == 19 else 2]), disk=sorted(disks),
                point=[], network=[])


def reconcile(work, lock, env, binary, pin, grader, expected=None):
    raw, _, handoff = live.verified_job(work, pin, grader, env)
    require(not os.path.lexists(work/"verdict.json"), "already published")
    if os.path.lexists(work/"report.json"):
        live.private(work/"report.json")
        require((work/"report.json").stat().st_size == 0, "unexpected grade report")
    for name in ("lab.jsonl", "native.sqlite"):
        live.private(work/name)
    require((work/"lab.jsonl").stat().st_size <= 32768, "oversize journal")
    rows = verify_native(work)
    cut = len(rows)
    require(expected is None or cut == expected, "missed grading interruption")
    wanted = retained(rows, cut)
    digest = live.grade_request(handoff)["handoff_sha256"]
    trials = [json.loads(r[3], object_pairs_hook=unique) for r in rows]
    require(trials[7]["details"]["handoff_sha256"] == digest, "unrelated grading job")
    request = live._encode(dict(token=trials[0]["details"]["run_token"], handoff_sha256=digest))
    for _ in range(2):
        require(live.inventory(env) == wanted, "retained inventory mismatch")
    done = subprocess.run([binary, "--recover-active-grade"], cwd=work, input=request,
                          pass_fds=(lock.fileno(),), stdout=subprocess.PIPE, timeout=360, check=True)
    reply = json.loads(done.stdout, object_pairs_hook=unique)
    require(live._encode(reply) == live._encode(dict(schema="tomo.grade-cleanup.v1", cut=cut,
                                                     inventory_empty=True)), "unexpected cleanup result")
    verify_native(work, rows)
    counts, events = live.verify_records(work)
    for _ in range(2):
        require(not any(live.inventory(env).values()), "resources remain")
    complete = cut != 14
    answers = [r["details"] for r in events if r["action"] == "grade_trial"]
    require(len(answers) == (2 if complete else 1) and counts["generations"] >= 2
            and all(t["handoff_sha256"] == digest for t in answers), "invalid recovered observations")
    result = dict(cut=cut, job=live._digest(raw), ledger=counts, retained_machines=len(wanted["machine"]),
                  retained_disks=2, cli_empty_reads=2, recorded_answers=len(answers))
    if not complete:
        require(not os.path.lexists(work/"verdict.json"), "unexpected incomplete verdict")
        return dict(result, status="inconclusive", decisions=None)
    receipt = live.finish(work, pin, grader, env, repair=True)
    require(receipt.pop("created") is True, "unexpected previous verdict")
    repeat = live.finish(work, pin, grader, env, repair=True)
    require(repeat.pop("created") is False and repeat == receipt, "verdict changed on retry")
    return dict(result, status="graded", decisions=receipt["result"]["graded"]["decisions"])


def drill(root, lock, env, binary, scanner, pin, grader, boundary):
    work, payload = live.prepare_grade(root, lock, env, binary, scanner, pin, grader)
    require(not any(live.inventory(env).values()), "lab is not empty")
    with (work/"report.json").open("xb") as out, (work/"driver.log").open("xb") as log:
        done = subprocess.run([binary, "--interrupt-grade", boundary], cwd=work, input=payload,
                              pass_fds=(lock.fileno(),), stdout=out, stderr=log, timeout=710)
    require(done.returncode == -signal.SIGKILL, "grading interruption failed")
    result = reconcile(work, lock, env, binary, pin, grader, CUTS[boundary])
    return dict(result, sigkill=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--live-disposable", type=Path, required=True)
    parser.add_argument("--grader", type=Path, required=True)
    parser.add_argument("--scanner-sha256", dest="pin", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--recover", help="private grade job to reconcile and dispose")
    mode.add_argument("--drill", type=Path, metavar="SCANNER", help="run all three fresh interruptions")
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
        return dict(schema="tomo.active-grade.v1", runs=[
            drill(root, lock, env, binary, scanner, args.pin, grader, boundary) for boundary in CUTS])


if __name__ == "__main__":
    print(json.dumps(main()))
