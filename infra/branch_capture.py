"""Resume after sibling capture or the first verified inspection."""
import os
import signal
import subprocess

if __package__:
    from . import branch_cleanup
else:
    import branch_cleanup

live = branch_cleanup.live
require = live.require


def private_open(path, mode):
    return open(path, mode, opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW, 0o600))


def identity(job, pins, challenges, driver, grader, env):
    payload = live._encode(dict(schema="tomo.capture.v1", pins=pins,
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
    expected = {56: (5, 5, 3), 69: (6, 8, 3)}
    require((len(machines), len(disks), len(points)) == expected.get(len(rows)), "wrong capture inventory")
    wanted = dict(machine=machines, point=sorted(p["point"] for p in points), disk=disks, network=[])
    # Some CLI versions hide Point-owned disks. The adapter checks each frozen boot.
    observed = live.inventory(env)
    require(observed in (wanted, dict(wanted, disk=sorted(disks + frozen)))
            and live.inventory(env) == observed, "retained capture inventory mismatch")


def drive(work, lock, env, command, secret, prefix=None):
    resuming = prefix is not None
    report = work/"report.json"
    if resuming:
        live.private(report)
        require(report.stat().st_size == 0, "unexpected prior report")
        retained(prefix, env)
    else:
        require(not any(live.inventory(env).values()), "lab is not empty")
    log = work/("resume.log" if resuming else "driver.log")
    if resuming and os.path.lexists(log):
        live.private(log)
    mode = "ab" if resuming else "xb"
    with private_open(report, mode) as out, private_open(log, mode) as err:
        done = subprocess.run(command, cwd=work, input=secret, stdout=out, stderr=err,
                              pass_fds=(lock.fileno(),), timeout=980)
    if not resuming:
        require(done.returncode == -signal.SIGKILL and report.stat().st_size == 0,
                "missed capture interruption")
        return
    require(done.returncode == 0, "inspection resume failed")
    for _ in range(2):
        require(not any(live.inventory(env).values()), "resources remain")
