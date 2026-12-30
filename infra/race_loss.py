"""Race two independent Linux lock acquisitions after each witness death."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from orphan_writer import BUSY, line
from supervisor_loss import require
from witness_loss import identity, measure, owner


def contender(binary, barrier, gated):
    # A local control record proves that even a losing process reached its
    # own CLI logger. No provider request is made for this control.
    subprocess.run(["vx", "--audit-ready"], check=True, timeout=5)
    print(time.monotonic_ns(), flush=True)
    require(os.read(barrier, 1) == b"R", "missing release")
    os.close(barrier)
    attempt = time.monotonic_ns()

    def report_lock():
        print("locked", attempt, flush=True)
        if gated:
            require(os.read(0, 1) == b"G", "missing contention evidence")

    try:
        owner(binary, False, report_lock)
    except SystemExit as exc:
        if exc.code == BUSY:
            print("busy", attempt, flush=True)
        raise


def start(binary, barrier, *, gated=True):
    real = shutil.which("vx")
    require(real and os.path.isabs(real), "missing CLI")
    directory = Path(tempfile.mkdtemp(prefix="audit-", dir=Path.cwd()))
    wrapper = directory/"vx"
    wrapper.write_bytes(f"#!{sys.executable}\n".encode()+Path(__file__).with_name("audit_vx.py").read_bytes())
    wrapper.chmod(0o500)
    env = dict(os.environ, TOMO_AUDIT_VX=real, PATH=str(directory)+os.pathsep+os.environ["PATH"])
    launch = time.monotonic_ns()
    proc = subprocess.Popen([sys.executable, __file__, str(binary), "--race" if gated else "--free", str(barrier)],
                            env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, pass_fds=(barrier,))
    return proc, directory/"calls", dict(launch_ns=launch)


def calls(path, event):
    control, *records = (json.loads(row) for row in path.read_bytes().splitlines())
    require(control["action"] == "ready" and event["launch_ns"] < control["at_ns"] < event["ready_ns"],
            "missing CLI control")
    return records


def race(binary):
    read, write = os.pipe()
    pair = []
    try:
        for _ in range(2):
            pair.append(start(binary, read))
        for proc, _, event in pair:
            event["ready_ns"] = int(line(proc.stdout, 10))
        release = time.monotonic_ns()
        require(os.write(write, b"RR") == 2, "incomplete release")
        results = {}
        for proc, path, event in pair:
            role, stamp = line(proc.stdout, 10).split()
            require(role in ("locked", "busy") and role not in results, "no unique owner")
            event["try_ns"] = int(stamp)
            results[role] = proc, path, event

        loser, path, event = results["busy"]
        output, _ = loser.communicate(timeout=10)
        exited = time.monotonic_ns()
        event.update(status=loser.returncode, calls=calls(path, event))
        require(loser.returncode == BUSY and not output and not event["calls"], "loser touched provider")
        winner, path, event = results["locked"]
        proceed = time.monotonic_ns()
        raw, _ = winner.communicate(input=b"G", timeout=600)
        end = time.monotonic_ns()
        event.update(status=winner.returncode, calls=calls(path, event))
        require(event["calls"], "owner made no logged calls")
        evidence = dict(release_ns=release, loser_exit_ns=exited, proceed_ns=proceed,
                        contenders=[item[2] for item in pair])
        return raw, event["launch_ns"], end, winner.returncode, evidence
    finally:
        os.close(read)
        os.close(write)
        for proc, _, _ in pair:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)
            proc.stdin.close()
            proc.stdout.close()


if __name__ == "__main__":
    os.umask(0o077)
    executable = Path(sys.argv[1])
    args = sys.argv[2:]
    if not args:
        measure(executable, race)
    elif args == ["--check"]:
        identity(executable)
    else:
        require(len(args) == 2 and args[0] in ("--race", "--free"), "unknown race option")
        contender(executable, int(args[1]), args[0] == "--race")
