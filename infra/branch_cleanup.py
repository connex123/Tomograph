"""Cleanup-only recovery for a settled pair of live seeded graders."""
import hashlib
import json
import os
import signal
import stat
import subprocess

if __package__:
    from . import test_seeded_grade as bench
    from .test_active_grade import check_inventory
else:
    import test_seeded_grade as bench
    from test_active_grade import check_inventory
import check_native_ledger as ledger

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


def _evidence(job, lock, env, binary, grader, request):
    work = job/"grade"
    live.private(job, directory=True)
    live.private(work, directory=True)
    lock_path = job.parent/"native.lock"
    live.private(lock_path)
    require(os.path.samestat(lock_path.lstat(), os.fstat(lock.fileno())), "grading lock changed")
    payload = bench.compact(request)
    expected = identity(job, payload, binary, grader, env)
    require(live._read_job(job/"attempt.json") == expected, "different grading attempt")
    required = (job/"request.json", job/"attempt.json", work/"report.json", work/"lab.jsonl", work/"native.sqlite")
    for path in required:
        live.private(path)
    require(stat.S_IMODE(required[0].stat().st_mode) == 0o400 and required[0].read_bytes() == payload,
            "grade request mismatch")
    require(not os.path.lexists(job/"bundle.json"), "already published")
    require((work/"report.json").stat().st_size == 0, "unexpected grade report")
    files = [(meta.st_dev, meta.st_ino) for meta in (path.stat() for path in required)]
    try:
        snapshot = ledger.seeded_cleanup_snapshot(work, "http://" + env["VIRTAX_API"] + ":7400")
    except ValueError:
        raise RuntimeError("invalid grade transcript or wrong pending removal") from None
    require(snapshot[1] < 2**63 - 1, "grading writer exhausted")
    return snapshot, files


def reconcile(job, binary, lock, env, grader, handoff, seed, disconnect=False, check_only=False):
    """Observe both graders or the exact retained set after one missing deletion reply."""
    work = job/"grade"
    request = bench.request(handoff, seed)

    def evidence():
        return _evidence(job, lock, env, binary, grader, request)

    snapshot, files = evidence()
    rows, fence, writers = snapshot
    pending = len(rows) == 18
    require(not disconnect or not (pending or check_only), "unsupported grade interruption")
    machines = [rows[i]["details"]["machine"] for i in (5, 12)]
    disks = [rows[i]["details"]["disk"] for i in (2, 9)]
    prior = dict(machine=sorted(machines), disk=sorted(disks), point=[], network=[])
    wanted = dict(prior, machine=machines[:1]) if pending else prior
    trials = [r["details"] for r in rows if r["action"] == "grade_trial"]
    # Discard provisional decisions. Only the closed journals can publish.
    bench.evaluate(grader, handoff, seed, trials)
    payload = live._encode(dict(token=rows[0]["details"]["run_token"],
                                handoff_sha256=request["handoff_sha256"], seed=seed))
    reads = check_inventory(env, wanted, prior if pending else None, running=True)
    require(evidence() == (snapshot, files), "grading evidence changed during inventory")
    if check_only:
        return dict(schema="tomo.grade-check.v1", events=len(rows), pending_removal=pending,
                    generation=fence, next_generation=fence+1, inventory_reads=reads,
                    challenge_replies_verified=16, published=False)
    if disconnect:
        done = subprocess.run([binary, "--disconnect-seeded-removal"], cwd=work, input=payload,
                              pass_fds=(lock.fileno(),), stdout=subprocess.PIPE, timeout=360)
        require(done.returncode == -signal.SIGKILL and not done.stdout, "missed removal interruption")
        (after, generation, history), _ = evidence()
        require(len(after) == 18 and after[:15] == rows and generation == fence+1
                and history == writers + [(16, generation)], "unexpected pending removal writer")
        return
    flag = "--resume-seeded-cleanup" if pending else "--recover-seeded-grade"
    done = subprocess.run([binary, flag], cwd=work, input=payload, pass_fds=(lock.fileno(),),
                          stdout=subprocess.PIPE, timeout=360, check=True)
    reply = json.loads(done.stdout, object_pairs_hook=live.unique)
    require(live._encode(reply) == live._encode(dict(schema="tomo.grade-cleanup.v1", cut=15,
                                                     inventory_empty=True)), "unexpected cleanup result")
    for _ in range(2):
        require(not any(live.inventory(env).values()), "resources remain")
    return snapshot
