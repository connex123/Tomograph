"""Linux drill. The actual vx child must retain exclusion after both parents die."""
import os
from pathlib import Path
import select
import signal
import sys
import time

from orphan_writer import blocked, campaign, supervisor, terminate
from supervisor_loss import require


def stopped(pid, writer):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        fields = dict(line.split(":", 1) for line in Path(f"/proc/{pid}/status").read_text().splitlines())
        require(int(fields["PPid"]) == writer, "unexpected CLI parent")
        if fields["State"].split()[0] == "T":
            return time.monotonic_ns()
        time.sleep(0.001)
    raise TimeoutError("CLI did not stop")


def interrupt(child, mode, marker, command):
    label, action, writer, cli = marker.split()
    require((label, action) == ("CLI", mode), "expected a spawned CLI")
    writer, cli = int(writer), int(cli)
    require(len({writer, cli, child.pid}) == 3 and min(writer, cli) > 1
            and os.getpgid(writer) == os.getpgid(cli) == child.pid, "outside drill")
    writer_fd = os.pidfd_open(writer)
    try:
        handle = os.pidfd_open(cli)
        reaped = False
        try:
            signal.pidfd_send_signal(handle, signal.SIGSTOP)
            marked = stopped(cli, writer)
            child.kill()
            require(child.wait(timeout=10) == -signal.SIGKILL, "supervisor survived")
            ended = time.monotonic_ns()
            require(os.waitpid(writer, os.WNOHANG) == (0, 0), "writer not adopted alive")
            finished = terminate(writer, writer_fd)
            require(os.waitpid(cli, os.WNOHANG) == (0, 0), "CLI not adopted alive")
            denied = blocked(command, handle)
            resumed = time.monotonic_ns()
            signal.pidfd_send_signal(handle, signal.SIGCONT)
            require(select.select([handle], [], [], 100)[0], "CLI timeout")
            _, status = os.waitpid(cli, 0)
            reaped = True
            exited = time.monotonic_ns()
            require(os.waitstatus_to_exitcode(status) == 0, "CLI failed, reconcile manually")
        finally:
            if not reaped:
                if not select.select([handle], [], [], 0)[0]:
                    signal.pidfd_send_signal(handle, signal.SIGKILL)
                try:
                    os.waitpid(cli, 0)
                except ChildProcessError:
                    # The writer still owns the child on an early failure.
                    pass
            os.close(handle)
    finally:
        os.close(writer_fd)
    return (dict(marker_ns=marked, exit_ns=finished, status=-9),
            dict(exit_ns=ended, status=-9, cli=dict(blocked_ns=denied, resume_ns=resumed,
                                                    exit_ns=exited, status=0)))


if __name__ == "__main__":
    os.umask(0o077)
    executable = Path(sys.argv[1])
    if len(sys.argv) == 2:
        campaign(executable, __file__, interrupt)
    else:
        sys.exit(supervisor(executable, sys.argv[2], cli=True))
