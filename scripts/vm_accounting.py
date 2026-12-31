"""Linux CPU counter calibration on two owned processes for H61.

Compare parent observations of /proc/PID/stat with each child's process CPU
clock. Both use kernel accounting. The residual includes IPC overhead and
tick rounding. These processes are not VMs. A pass establishes neither an
exclusive VMM boundary nor cgroup accuracy and cannot authorize enforcement.
Run python3 scripts/vm_accounting.py on the measurement host.
"""
from contextlib import ExitStack, contextmanager
import json
import math
import multiprocessing
import os
from pathlib import Path
import time


TARGET_NS = 120_000_000
PHASES = ("idle", "quiet", "A", "B", "AB")


def counters(raw, pid):
    # comm can contain spaces, newlines, and closing parentheses.
    head, sep, tail = raw.rpartition(b") ")
    fields = tail.split()  # first field is state (#3)
    if (not sep or not head.startswith(f"{pid} (".encode()) or len(fields) < 20
            or fields[0] in (b"X", b"Z", b"x")):
        raise ValueError("invalid or dead worker")
    values = [int(fields[i]) for i in (19, 11, 12)]  # starttime, utime, stime
    if min(values) < 0:
        raise ValueError("negative process counter")
    return values


def delta(before, after, hz):
    if before[0] != after[0] or any(a < b for a, b in zip(after[1:], before[1:], strict=True)):
        raise ValueError("worker replaced or counter reset")
    ticks = after[1] - before[1] + after[2] - before[2]
    return ticks * 1_000_000_000 // hz


def _worker(pipe):
    with pipe:
        pipe.send("ready")
        while (active := pipe.recv()) is not None:
            start = time.monotonic_ns()
            cpu = time.process_time_ns()
            if active:
                # Spend the interval on user work instead of a tight loop of
                # clock syscalls. Sample once per small block of additions.
                while time.process_time_ns() - cpu < TARGET_NS:
                    sum(range(4096))
            else:
                time.sleep(TARGET_NS / 1e9)
            pipe.send((start, time.monotonic_ns(), time.process_time_ns() - cpu))


def _receive(pipe):
    if not pipe.poll(10):
        raise TimeoutError("CPU worker stalled")
    return pipe.recv()


@contextmanager
def _owned():
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    worker = ctx.Process(target=_worker, args=(child,))
    with parent, child:
        worker.start()
        child.close()
        try:
            if _receive(parent) != "ready":
                raise RuntimeError("CPU worker startup failed")
            yield parent, worker.pid
            parent.send(None)
            worker.join(2)
            if worker.exitcode != 0:
                raise RuntimeError("CPU worker did not exit cleanly")
        finally:
            if worker.is_alive():
                worker.kill()
                worker.join()
            worker.close()


def _sample(pid):
    return counters(Path(f"/proc/{pid}/stat").read_bytes(), pid)


def _warm_up(workers, hz):
    # Exercise both directions of the measurement protocol before sampling.
    # A newly spawned worker has only sent its startup string at this point.
    initial = {name: _sample(pid) for name, (_, pid) in workers.items()}
    for pipe, _ in workers.values():
        pipe.send(False)
    for pipe, _ in workers.values():
        _receive(pipe)
    baseline = {name: _sample(pid) for name, (_, pid) in workers.items()}
    for name in workers:
        delta(initial[name], baseline[name], hz)
    return baseline


def calibrate():
    hz = os.sysconf("SC_CLK_TCK")
    tick = math.ceil(1e9 / hz)
    resolution = math.ceil(1e9 * time.get_clock_info("process_time").resolution)
    phases = {}
    with ExitStack() as stack:
        workers = {name: stack.enter_context(_owned()) for name in "AB"}
        last = _warm_up(workers, hz)
        for phase in PHASES:
            before = {name: _sample(pid) for name, (_, pid) in workers.items()}
            for name, (pipe, _) in workers.items():
                delta(last[name], before[name], hz)
                pipe.send(name in phase)
            observations = {name: _receive(pipe) for name, (pipe, _) in workers.items()}
            last = {name: _sample(pid) for name, (_, pid) in workers.items()}
            rows = phases[phase] = {}
            for name, (start, end, reference) in observations.items():
                measured = delta(before[name], last[name], hz)
                rows[name] = dict(before=before[name], after=last[name], start_ns=start,
                                  end_ns=end, clock_ns=reference, proc_ns=measured,
                                  residual_ns=measured-reference)
            if phase == "idle":
                # Set the bound before scoring. Two separately rounded tick
                # deltas, two clock reads and observed quiet overhead.
                idle = max(max(r["proc_ns"], r["clock_ns"]) for r in rows.values())
                tolerance = 2 * tick + 2 * resolution + idle
                if tolerance * 3 >= TARGET_NS:
                    raise ValueError("insufficient resolution or noisy idle baseline")
            else:
                score(rows, phase, tolerance)
    return dict(schema="tomo.process-cpu.v1", ticks_per_second=hz, clock_resolution_ns=resolution,
                tolerance_ns=tolerance, target_ns=TARGET_NS, phases=phases)


def score(rows, phase, tolerance):
    if min(r["end_ns"] for r in rows.values()) <= max(r["start_ns"] for r in rows.values()):
        raise ValueError("workers ran in disjoint windows")
    for name in "AB":
        row = rows[name]
        if abs(row["residual_ns"]) > tolerance:
            raise ValueError("process counters disagree")
        if name in phase:
            if row["clock_ns"] < TARGET_NS or row["proc_ns"] < TARGET_NS - tolerance:
                raise ValueError("active worker missed")
        elif max(row["clock_ns"], row["proc_ns"]) > tolerance:
            raise ValueError("quiet worker charged")


if __name__ == "__main__":
    print(json.dumps(calibrate()))
