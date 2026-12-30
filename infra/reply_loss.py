"""Withhold the vx exit status and observe the VM before killing both parents."""
import os
from pathlib import Path
import select
import signal
import sys
import time

from orphan_writer import campaign, supervisor, terminate
from supervisor_loss import anchor, confirm, pending, require


def interrupt(child, mode, marker, command):
    marked = time.monotonic_ns()
    label, action, writer, cli = marker.split()
    require((label, action) == ("CLI", mode), "missing CLI launch")
    writer, cli = int(writer), int(cli)
    require(len({writer, cli, child.pid}) == 3 and min(writer, cli) > 1
            and os.getpgid(writer) == os.getpgid(cli) == child.pid, "outside drill")
    handle = os.pidfd_open(cli)
    try:
        # Poll reports termination without consuming or revealing exit status.
        require(select.select([handle], [], [], 100)[0], "CLI timeout")
        done = time.monotonic_ns()
        fields = dict(line.split(":", 1) for line in Path(f"/proc/{cli}/status").read_text().splitlines())
        require(int(fields["PPid"]) == writer and fields["State"].split()[0] == "Z",
                "CLI result no longer pending for writer")
    finally:
        os.close(handle)

    binary, pin = command[-2:]
    actual, target, worker = anchor(Path(binary))
    expected, phase = {"hibernate": ("wake", "hibernated"), "wake": ("recover", "running")}[mode]
    require(actual == pin and pending(pin, target) == expected, "changed dispatch")
    observed = confirm(target, worker, phase)
    handle = os.pidfd_open(writer)
    try:
        child.kill()
        require(child.wait(timeout=10) == -signal.SIGKILL, "supervisor survived")
        ended = time.monotonic_ns()
        require(os.waitpid(writer, os.WNOHANG) == (0, 0), "writer not adopted alive")
        finished = terminate(writer, handle)
    finally:
        os.close(handle)
    # Only this external witness reads the result. The replacement starts in
    # a fresh process and sees neither these timestamps nor the status.
    pid, status = os.waitpid(cli, os.WNOHANG)
    require(pid == cli and os.WIFEXITED(status), "missing adopted CLI result")
    return (dict(marker_ns=marked, exit_ns=finished, status=-9),
            dict(exit_ns=ended, status=-9, cli=dict(done_ns=done, observed=observed,
                                                    reaped_ns=time.monotonic_ns(),
                                                    status=os.WEXITSTATUS(status))))


if __name__ == "__main__":
    os.umask(0o077)
    executable = Path(sys.argv[1])
    if len(sys.argv) == 2:
        campaign(executable, __file__, interrupt)
    else:
        sys.exit(supervisor(executable, sys.argv[2], cli="reply"))
