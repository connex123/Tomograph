"""Resume after capture, interrupted inspection, or confirmed inspector removal."""
import hashlib
import os
import signal
import stat
import subprocess

if __package__:
    from . import branch_cleanup
else:
    import branch_cleanup

live = branch_cleanup.live
require = live.require


def private_open(path, mode, *, prior_report=None):
    def checked(name, flags):
        if prior_report is not None:
            flags &= ~os.O_CREAT
        fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            meta = os.fstat(fd)
            require(stat.S_ISREG(meta.st_mode) and meta.st_uid == os.geteuid()
                    and not meta.st_mode & 0o077 and meta.st_nlink == 1
                    and meta.st_size <= 16 << 20, "invalid private file")
            if prior_report is not None:
                require(os.path.samestat(meta, prior_report) and meta.st_size == 0,
                        "report changed during inventory")
            return fd
        except BaseException:
            os.close(fd)
            raise
    return open(path, mode, opener=checked)


def identity(job, pins, challenges, driver, grader, env, *, held=False):
    schema = "tomo.capture.held.v1" if held else "tomo.capture.v1"
    payload = live._encode(dict(schema=schema, pins=pins,
                                challenges=[live._digest(s) for s in challenges]))
    return branch_cleanup.identity(job, payload, driver, grader, env)


def pending_arm(job, expected):
    live.private(job, directory=True)
    require(live._read_job(job/"capture.json") == expected, "wrong capture attempt")
    require(not any(os.path.lexists(job/name) for name in
                    ("request.json", "attempt.json", "grade", "bundle.json")),
            "grading already reserved")
    return "negative" if os.path.lexists(job/"negative") else "positive"


def retained(rows, env):
    machines = sorted(r["details"]["machine"] for r in rows if r["action"] == "running")
    disks = sorted(r["details"]["disk"] for r in rows if r["action"] == "disk_ready")
    points = [r["details"] for r in rows if r["action"] == "point_ready"]
    frozen = [p["frozen_boot"] for p in points]
    if len(rows) in (72, 73, 74, 76, 78):
        inspector = rows[67]["details"]
        machines.remove(inspector["machine"])
        for cut, key in ((74, "right"), (76, "left"), (78, "disk")):
            if len(rows) >= cut:
                disks.remove(inspector[key])
    expected = {56: (5, 5, 3), 68: (6, 8, 3), 69: (6, 8, 3), 70: (6, 8, 3), 72: (5, 8, 3), 73: (5, 8, 3),
                74: (5, 7, 3), 76: (5, 6, 3), 78: (5, 5, 3)}
    require((len(machines), len(disks), len(points)) == expected.get(len(rows)), "wrong capture inventory")
    wanted = dict(machine=machines, point=sorted(p["point"] for p in points), disk=disks, network=[])

    expected_phases = dict.fromkeys(machines, "running")
    if len(rows) == 70:
        expected_phases[rows[67]["details"]["machine"]] = "stopped"

    def snapshot():
        current = live.inventory(env)
        # An ID-only listing cannot establish phase. When exposed, phase must
        # cover every retained machine and agree with branch_inspect.rs.
        phases = getattr(current, "machine_phases", {})
        require(not phases or phases == expected_phases,
                "retained machine phase mismatch")
        return current, phases

    # Some CLI versions hide Point-owned disks. The adapter checks each frozen boot.
    observed, phases = snapshot()
    require(observed in (wanted, dict(wanted, disk=sorted(disks + frozen)))
            and snapshot() == (observed, phases), "retained capture inventory mismatch")
    return observed, phases


def check_retained(work, prefix, env):
    """Check the interrupted operator files and two provider inventory reads."""
    report = work/"report.json"
    live.private(report)
    prior_report = report.stat()
    require(prior_report.st_size == 0, "unexpected prior report")
    observed = retained(prefix, env)
    log = work/"resume.log"
    if os.path.lexists(log):
        live.private(log)
    return prior_report, observed


INTENT = "refusal-intent.json"
CONFIRMED = "refusal-confirmed.json"
REFUSAL = b"live: injected inspector admission refusal\n"


def refusal_records(work, prefix):
    intent = live._encode(dict(schema="tomo.refusal-intent.v1", arm=work.name,
                               capture=live._digest(live._read_job(work.parent/"capture.json")),
                               prefix=live._digest(live._encode(prefix)), generation=1))
    receipt = live._encode(dict(schema="tomo.refusal-confirmed.v1", intent=live._digest(intent),
                                generation=2, events=69, inventory_reads=4))
    return intent, receipt


def check_refusal(work, prefix, fence):
    """An unconfirmed injection stays quarantined even if the fence advanced."""
    if any(os.path.lexists(work/name) for name in (INTENT, CONFIRMED)):
        intent, receipt = refusal_records(work, prefix)
        require(len(prefix) == 69 and fence == 2 and os.path.lexists(work/INTENT)
                and os.path.lexists(work/CONFIRMED)
                and live._read_job(work/INTENT) == intent and live._read_job(work/CONFIRMED) == receipt,
                "uncertain or changed admission refusal")


def refuse(work, lock, env, command, secret, prefix, prior_report, observed, recheck):
    """Leave the exact same inventory and committed history at the next fence."""
    intent, receipt = refusal_records(work, prefix)
    require(live.publish(work, INTENT, intent), "duplicate admission refusal")
    with private_open(work/"report.json", "ab", prior_report=prior_report) as out:
        done = subprocess.run(command, cwd=work, input=secret, stdout=out, stderr=subprocess.PIPE,
                              pass_fds=(lock.fileno(),), timeout=980)
    require(done.returncode == 1 and done.stderr == REFUSAL, "unexpected admission outcome")
    require(retained(prefix, env) == observed, "inventory changed during refusal")
    with private_open(work/"report.json", "rb", prior_report=prior_report):
        recheck(2)
        require(live._read_job(work/INTENT) == intent, "refusal intent changed")
        require(live.publish(work, CONFIRMED, receipt), "duplicate refusal confirmation")


def drive(work, lock, env, command, secret, prior_report=None, *, pool=None):
    inventory = live.inventory if pool is None else pool.inventory
    resuming = prior_report is not None
    report = work/"report.json"
    if not resuming:
        require(not any(inventory(env).values()), "lab is not empty")
    log = work/("resume.log" if resuming else "driver.log")
    mode = "ab" if resuming else "xb"
    # Retirement adds a separate reconciliation deadline before fresh scans.
    interrupted = command[1].startswith(("--interrupt-retirement-", "--disconnect-retirement-",
                                         "--disconnect-disk-retirement-", "--disconnect-left-retirement-",
                                         "--disconnect-boot-retirement-", "--disconnect-stop-retirement-"))
    retiring = interrupted or command[1].startswith(("--resume-scan-", "--resume-retirement-",
                                                      "--resume-stop-retirement-", "--resume-pending-retirement-", "--resume-disk-retirement-"))
    timeout = 1300 if retiring else 980
    with private_open(report, mode, prior_report=prior_report) as out, private_open(log, mode) as err:
        done = subprocess.run(command, cwd=work, input=secret, stdout=out, stderr=err,
                              env=None if pool is None else pool.driver_env(),
                              pass_fds=(lock.fileno(),), timeout=timeout)
    if not resuming or interrupted:
        require(done.returncode == -signal.SIGKILL and report.stat().st_size == 0,
                "missed capture interruption")
        return
    require(done.returncode == 0, "inspection resume failed")
    for _ in range(2):
        require(not any(inventory(env).values()), "resources remain")


def held_snapshot(work, lock, identity, pins, secret, env, *, pool=None):
    """Inspect a lost parent capture without allowing branch inspection yet."""
    import checkpoint_review

    job = work.parent
    live.private(work, directory=True)
    prior = (work/"report.json").lstat()
    key = hashlib.sha256(b"tomo-held-branch-v1/" + pins[1].encode()
                         + bytes([work.name == "negative"]) + secret).digest()
    endpoint = "http://" + env["VIRTAX_API"] + ":7400"
    with private_open(work/"report.json", "rb", prior_report=prior):
        rows, fence = checkpoint_review.inspect(work, endpoint, 317, pins[0], key,
                                                 inventory_reader=pool.inventory if pool else None)
        require(os.path.samestat(os.fstat(lock.fileno()), (job.parent/"native.lock").lstat())
                and pending_arm(job, identity) == work.name, "held capture changed")
    return (rows, fence, [(1, 1)]), prior
