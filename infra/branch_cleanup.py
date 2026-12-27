"""Cleanup-only recovery for a settled pair of live seeded graders."""
import hashlib
import json
import os
import signal
import subprocess

if __package__:
    from . import test_seeded_grade as bench
    from .test_active_grade import check_inventory, retained
    from .test_live_crash import native_rows, verify_native
else:
    import test_seeded_grade as bench
    from test_active_grade import check_inventory, retained
    from test_live_crash import native_rows, verify_native

live = bench.live
require = live.require


def identity(job, payload, binary, grader, env):
    def digest(path):
        with path.open("rb") as stream:
            h = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                h.update(chunk)
            return h.hexdigest()
    return live._encode(dict(schema="tomo.branch-attempt.v1", job=job.name,
                             endpoint=live._digest(env["VIRTAX_API"].encode()),
                             driver=digest(binary), grader=digest(grader),
                             request=live._digest(payload)))


def interrupt(work, binary, lock, env, payload):
    require(not any(live.inventory(env).values()), "lab is not empty")
    with (work/"report.json").open("xb") as out, (work/"driver.log").open("xb") as log:
        done = subprocess.run([binary, "--live-seeded-grade-interrupt", "after-record"],
                              cwd=work, input=payload, pass_fds=(lock.fileno(),),
                              stdout=out, stderr=log, timeout=920)
    require(done.returncode == -signal.SIGKILL, "missed seeded interruption")


def pending_target(prefix):
    """Only the stopped right grader may have an unresolved removal."""
    require(len(prefix) == 18 and all(r[2] == 1 for r in prefix[:15]), "wrong removal boundary")
    target = json.loads(prefix[12][3], object_pairs_hook=live.unique)["details"]["machine"]
    schedule = [("intent", "stop", 16), ("receipt", "stop", 16), ("intent", "remove_machine", 18)]
    elapsed = 0
    for raw, (stage, action, operation) in zip(prefix[15:], schedule, strict=True):
        row = json.loads(raw[3], object_pairs_hook=live.unique)
        stamp = row["elapsed_us"]
        require(type(stamp) is int and elapsed <= stamp < 2**53, "invalid cleanup clock")
        elapsed = stamp
        expected = dict(stage=stage, action=action, elapsed_us=stamp,
                        details=dict(machine=target, operation=operation))
        require(live._encode(expected) == live._encode(row), "wrong pending removal")
    return target


def reconcile(job, binary, lock, env, grader, handoff, seed, disconnect=False):
    work = job/"grade"
    live.private(work, directory=True)
    request = bench.request(handoff, seed)
    expected = identity(job, bench.compact(request), binary, grader, env)
    require(live._read_job(job/"attempt.json") == expected, "different grading attempt")
    require(not os.path.lexists(job/"bundle.json"), "already published")
    for name in ("report.json", "lab.jsonl", "native.sqlite"):
        live.private(work/name)
    require((work/"report.json").stat().st_size == 0 and (work/"lab.jsonl").stat().st_size <= 32768,
            "unexpected grade report or journal")
    initial = native_rows(work)
    pending = len(initial) == 18
    require(len(initial) == 15 or (pending and not disconnect), "unsupported grade interruption")
    prefix = verify_native(work, initial[:15] if pending else None)
    require(initial == prefix, "grade prefix changed")
    wanted = retained(prefix[:15], 15)
    prior = None
    if pending:
        target = pending_target(prefix)
        prior = wanted
        wanted = dict(prior, machine=[m for m in prior["machine"] if m != target])
        require(len(wanted["machine"]) == 1, "unknown removal target")
    rows = [json.loads(r[3], object_pairs_hook=live.unique) for r in prefix]
    trials = [r["details"] for r in rows if r["action"] == "grade_trial"]
    # Recompute both candidate and case bindings before authorizing any cleanup.
    # Discard provisional decisions. Only the closed journals can publish.
    bench.evaluate(grader, handoff, seed, trials)
    payload = live._encode(dict(token=rows[0]["details"]["run_token"],
                                handoff_sha256=request["handoff_sha256"], seed=seed))
    check_inventory(env, wanted, prior)
    if disconnect:
        done = subprocess.run([binary, "--disconnect-seeded-removal"], cwd=work, input=payload,
                              pass_fds=(lock.fileno(),), stdout=subprocess.PIPE, timeout=360)
        require(done.returncode == -signal.SIGKILL and not done.stdout, "missed removal interruption")
        pending_target(verify_native(work, prefix))
        return
    flag = "--resume-seeded-cleanup" if pending else "--recover-seeded-grade"
    done = subprocess.run([binary, flag], cwd=work, input=payload, pass_fds=(lock.fileno(),),
                          stdout=subprocess.PIPE, timeout=360, check=True)
    reply = json.loads(done.stdout, object_pairs_hook=live.unique)
    require(live._encode(reply) == live._encode(dict(schema="tomo.grade-cleanup.v1", cut=15,
                                                     inventory_empty=True)), "unexpected cleanup result")
    verify_native(work, prefix)
    for _ in range(2):
        require(not any(live.inventory(env).values()), "resources remain")
