"""Count CLI mutations across unread results and two unavailable reads per operation."""
from functools import partial
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from epoch_supervisor import check_lock
from orphan_writer import campaign, supervisor
from reply_loss import interrupt
from supervisor_loss import anchor, encode, pending, require, reserve

UNRESOLVED = 76


def check_pending(binary, pin, mode):
    actual, target, _ = anchor(binary)
    require(actual == pin and pending(pin, target) == mode, "reservation advanced or target changed")


def unavailable(refusals, child, mode, marker, command):
    writer, parent = interrupt(child, mode, marker, command)
    binary, pin = Path(command[-2]), command[-1]
    expected = "wake" if mode == "hibernate" else "recover"
    check_pending(binary, pin, expected)
    attempts = Path("attempts.jsonl").read_bytes()
    for index in range(2):
        drop = Path(f"{mode}.{index}.drop")
        start = time.monotonic_ns()
        # vx wait emits progress on stderr even when the phase is confirmed.
        # Keep diagnostics private. Only stdout carries the launch protocol.
        with drop.with_suffix(".stderr").open("xb") as log:
            result = subprocess.run(command, env=dict(os.environ, TOMO_DROP_READ=str(drop)),
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log,
                                    timeout=220, pass_fds=(9,))
        end = time.monotonic_ns()
        require(result.returncode == UNRESOLVED and not result.stdout,
                "expected unavailable observation before writer launch")
        stamp = int(drop.read_text())
        require(start < stamp < end, "stale read fault")
        check_pending(binary, pin, expected)
        require(Path("attempts.jsonl").read_bytes() == attempts, "mutation during failed recovery")
        refusals.append(dict(pending=mode, start_ns=start, drop_ns=stamp, end_ns=end, status=result.returncode))
    return writer, parent


def counter(target, name="counter"):
    real = shutil.which("vx")
    require(real and os.path.isabs(real), "missing CLI")
    directory = Path.cwd()/name
    directory.mkdir(mode=0o700)
    wrapper = directory/"vx"
    wrapper.write_bytes(f"#!{sys.executable}\n".encode()+Path(__file__).with_name("count_vx.py").read_bytes())
    wrapper.chmod(0o500)
    os.environ.pop("TOMO_DROP_READ", None)
    os.environ.update(TOMO_REAL_VX=real, TOMO_PENDING_TARGET=target,
                      PATH=str(directory)+os.pathsep+os.environ["PATH"])


def run(binary):
    check_lock()
    _, target, _ = anchor(binary)
    Path("attempts.jsonl").touch(exist_ok=False)
    counter(target)
    refusals = []
    campaign(binary, __file__, partial(unavailable, refusals))
    reserve("refusals.json", encode(refusals))


def recover(binary, pin):
    try:
        return supervisor(binary, pin, cli="reply")
    except subprocess.CalledProcessError as exc:
        expected = ["vx", "machine", "get", os.environ["TOMO_PENDING_TARGET"], "--json"]
        if os.environ.get("TOMO_DROP_READ") and exc.cmd == expected and exc.returncode == 74:
            return UNRESOLVED
        raise


if __name__ == "__main__":
    os.umask(0o077)
    executable = Path(sys.argv[1])
    if len(sys.argv) == 2:
        run(executable)
    else:
        sys.exit(recover(executable, sys.argv[2]))
