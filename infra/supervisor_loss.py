"""Single-host supervisor-loss drill. Only the outside witness sees the exit reports."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import time

from epoch_supervisor import MODES, check_lock, writer
from grade_store import publish


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def encode(value):
    return json.dumps(value, separators=(",", ":")).encode()


def reserve(name, data):
    require(publish(Path.cwd(), name, data), "already reserved")


def anchor(binary):
    ids = json.loads(Path("bindings.json").read_bytes())
    machines = []
    hashes = []
    for role in "AB":
        raw = Path(role+".json").read_bytes()
        mid = json.loads(raw)["id"]
        require(re.fullmatch("mch_[a-z0-9]+", mid) and ids["machines"][mid] == len(machines),
                "wrong machine receipt")
        machines.append(mid)
        hashes.append(sha256(raw).hexdigest())
    [worker] = [name for name, alias in ids["workers"].items() if alias == 0]
    digest = sha256(encode([hashes, worker, ids["boot"], sha256(binary.read_bytes()).hexdigest()]))
    return digest.hexdigest(), machines[1], worker


def pending(pin, target):
    require(Path("supervisor.intent").read_bytes() == b"tomo.supervisor.v1\n"
            and not os.path.lexists("supervisor.json"), "wrong supervisor state")
    # Require a contiguous prefix of reservations and intent files. A reservation
    # without an intent has no automatic retry path.
    actions = []
    for mode in MODES:
        reserved = Path(mode+".reserved")
        if os.path.lexists(reserved):
            require(reserved.read_bytes() == pin.encode(), "changed reservation")
            actions.append(mode)
    require(len(actions) < len(MODES) and tuple(actions) == MODES[:len(actions)], "wrong reservations")
    for mode in MODES[:2]:
        intent = Path(mode+".intent")
        require(os.path.lexists(intent) == (mode in actions), "ambiguous dispatch")
        if mode in actions:
            require(json.loads(intent.read_bytes()) == dict(machine=target, action=mode), "wrong target")
    return MODES[len(actions)]


def confirm(target, worker, phase):
    start = time.monotonic_ns()
    def vx(*args):
        return subprocess.run(["vx", "machine", *args], stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, timeout=100, check=True).stdout
    vx("wait", target, phase)
    data = json.loads(vx("get", target, "--json"))
    require(data["id"] == target and data["name"] == Path.cwd().name+"-B"
            and data["phase"] == data["wanted"] == phase
            and data.get("on") == (worker if phase == "running" else None)
            and data.get("moving") is None and data.get("arriving") is None
            and (phase != "running" or data.get("from") is None), "target not reconciled")
    return dict(phase=phase, start_ns=start, end_ns=time.monotonic_ns())


def prepare(binary, pin):
    check_lock()
    actual, target, worker = anchor(binary)
    require(actual == pin, "changed lab inputs")
    mode = pending(pin, target)
    confirmation = None
    if mode != "hibernate":
        phase = "hibernated" if mode == "wake" else "running"
        confirmation = confirm(target, worker, phase)
        require(anchor(binary)[0] == pin and pending(pin, target) == mode, "input drift")
    reserve(mode+".reserved", pin.encode())
    return mode, confirmation


def supervise(binary, pin):
    mode, confirmation = prepare(binary, pin)
    outcome = writer(binary, mode, 240)
    # This pipe is for measurements only. It is never fed to the next supervisor.
    print(encode([outcome, confirmation]).decode(), flush=True)
    if mode != "recover":
        while True:
            signal.pause()


def witness(binary, pin, expected):
    launch = time.monotonic_ns()
    with open(expected+".supervisor.log", "xb") as log:
        child = subprocess.Popen([sys.executable, __file__, str(binary), pin], pass_fds=(9,),
                                 start_new_session=True, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=log)
    with child.stdout:
        try:
            require(select.select([child.stdout], [], [], 460)[0], "supervisor timeout")
            line = os.read(child.stdout.fileno(), 4096)
            require(line.endswith(b"\n"), "incomplete supervisor signal")
            outcome, confirmation = json.loads(line)
            require(outcome["mode"] == expected, "unexpected supervisor progression")
            if expected != "recover":
                child.kill()
            status = child.wait(timeout=10)
            end = time.monotonic_ns()
            require(status == (-signal.SIGKILL if expected != "recover" else 0), "wrong supervisor exit")
        finally:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait(timeout=10)
    return outcome, dict(mode=expected, launch_ns=launch, exit_ns=end, status=status, confirmed=confirmation)


def campaign(binary):
    check_lock()
    pin, _, _ = anchor(binary)
    reserve("supervisor.intent", b"tomo.supervisor.v1\n")
    results = [witness(binary, pin, mode) for mode in MODES]
    check_lock()
    reserve("supervisor.json", encode(dict(schema="tomo.supervisor.v1", writers=[r[0] for r in results])))
    reserve("lifetimes.json", encode([r[1] for r in results]))


if __name__ == "__main__":
    os.umask(0o077)
    executable = Path(sys.argv[1])
    if len(sys.argv) == 2:
        campaign(executable)
    else:
        supervise(executable, sys.argv[2])
