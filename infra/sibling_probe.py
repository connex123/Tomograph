"""Observe KVM holders on an exclusive disposable Linux host. Never act on a PID."""
import ctypes
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
from vm_accounting import counters

ORDER = ["empty", "parent", "A", "B", "cold", "phases", "removed-cold", "removed-B", "removed-A", "final"]


def handles(path):
    vm = vcpu = 0
    for fd in (path/"fd").iterdir():
        try:
            target = os.readlink(fd)
        except FileNotFoundError:
            continue  # short-lived fd
        vm += target in ("anon_inode:kvm-vm", "anon_inode:[kvm-vm]")
        vcpu += target.startswith(("anon_inode:kvm-vcpu", "anon_inode:[kvm-vcpu"))
    return vm, vcpu


def alias(mapping, value):
    return mapping.setdefault(value, len(mapping))


def process_clock(pid):
    # clock_getcpuclockid returns a POSIX process clock, including all threads.
    clock = ctypes.c_int()
    error = ctypes.CDLL(None).clock_getcpuclockid(pid, ctypes.byref(clock))
    if error:
        raise OSError(error, os.strerror(error))
    return time.clock_gettime_ns(clock.value)


def observe(path, ids):
    pid = int(path.name)
    first = counters((path/"stat").read_bytes(), pid)
    vm, vcpu = handles(path)
    if not (vm or vcpu):
        return None
    group = (path/"cgroup").read_text()
    [relative] = [line[3:] for line in group.splitlines() if line.startswith("0::/")]
    root = Path("/sys/fs/cgroup")
    scope = (root/relative.lstrip("/")).resolve(strict=True)
    scope.relative_to(root)
    inode = scope.stat().st_ino
    members = (scope/"cgroup.procs").read_text().split()
    usage = dict(line.split() for line in (scope/"cpu.stat").read_text().splitlines())
    tasks = sorted((int(t.name), counters((t/"stat").read_bytes(), int(t.name))[0])
                   for t in (path/"task").iterdir())
    if sorted(int(t.name) for t in (path/"task").iterdir()) != [tid for tid, _ in tasks]:
        raise ValueError("task membership changed")
    clock = process_clock(pid)
    last = counters((path/"stat").read_bytes(), pid)
    if (first[0] != last[0] or group != (path/"cgroup").read_text() or scope.stat().st_ino != inode
            or (vm, vcpu) != handles(path) or str(pid) not in members):
        raise ValueError("unstable holder")
    return dict(holder=alias(ids["holders"], f"{pid}/{last[0]}"), vm=vm, vcpu=vcpu,
                scope=alias(ids["groups"], str(inode)), members=len(members),
                task_set=alias(ids["tasks"], repr(tasks)), threads=len(tasks), clock_ns=clock,
                cpu_ticks=sum(last[1:]), group_us=int(usage["usage_usec"]))


def snapshot(ids):
    if Path("/proc/sys/kernel/random/boot_id").read_text() != ids["boot"]:
        raise ValueError("host rebooted")
    start = time.monotonic_ns()
    rows = []
    for path in Path("/proc").glob("[0-9]*"):
        try:
            item = observe(path, ids)
        except (FileNotFoundError, ProcessLookupError):
            if not path.exists():
                continue
            raise
        except ValueError:
            # A zombie with no open handles cannot own a VM.
            if not any(handles(path)):
                continue
            raise
        if item:
            rows.append(item)
    return dict(start_ns=start, end_ns=time.monotonic_ns(), holders=sorted(rows, key=lambda h: h["holder"]))


def main(stage, *machines):
    private = Path("bindings.json")
    if stage == "empty":
        ids = dict(holders={}, groups={}, tasks={}, boot=Path("/proc/sys/kernel/random/boot_id").read_text())
        report = dict(schema="tomo.sibling.v2", hz=os.sysconf("SC_CLK_TCK"), steps={})
    else:
        ids = json.loads(private.read_text())
        report = json.loads(Path("samples.json").read_text())
    if stage != ORDER[len(report["steps"])]:
        raise ValueError("out of order")
    if stage == "phases":
        from sibling_load import run
        result = run(*machines, lambda: snapshot(ids))
    else:
        result = snapshot(ids)
    report["steps"][stage] = result
    private.write_text(json.dumps(ids))
    Path("samples.json").write_text(json.dumps(report, separators=(",", ":")))


if __name__ == "__main__":
    main(*sys.argv[1:])
