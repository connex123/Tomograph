#!/usr/bin/env python3
"""Linux host preflight. No installation, cluster API, persistence or network.

Opens /dev/kvm, creates an empty VM with no vCPU, RAM or disk, then closes it.
Exit 0 for kernel, build prerequisites and empty KVM VM readiness, 2 if blocked.
Optional observations never certify a working Virtax cluster or delegation.
"""
import errno
import fcntl
import json
import os
import platform
import re
import shutil
import stat
import sys
from contextlib import ExitStack
from pathlib import Path

KVM_GET_API_VERSION = 0xAE00
KVM_CREATE_VM = 0xAE01
KVM_API_VERSION = 12


def kvm_probe():
    result = {"stage": "open", "api_version": None, "empty_vm_closed": False}
    try:
        with ExitStack() as stack:
            device = os.open("/dev/kvm", os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
            stack.callback(os.close, device)
            if not stat.S_ISCHR(os.fstat(device).st_mode):
                result["error"] = "not_character_device"
                return result
            result["stage"] = "get_api_version"
            result["api_version"] = fcntl.ioctl(device, KVM_GET_API_VERSION, 0)
            if result["api_version"] != KVM_API_VERSION:
                result["error"] = "incompatible_api"
                return result
            result["stage"] = "create_vm"
            vm = fcntl.ioctl(device, KVM_CREATE_VM, 0)
            stack.callback(os.close, vm)
            result["stage"] = "close"
        result.update(stage="complete", empty_vm_closed=True)
    except OSError as exc:
        result["error"] = errno.errorcode.get(exc.errno, "io_error")
    return result


def read_small(path):
    try:
        with path.open("rb") as f:
            return f.read(4096).decode("ascii", errors="replace")
    except OSError:
        return ""


def inspect_host():
    kernel = os.uname().release
    version = re.match(r"^(\d+)\.(\d+)", kernel)
    arch = platform.machine()
    build = Path("/lib/modules") / kernel / "build"
    cg = Path("/sys/fs/cgroup")
    kvm = kvm_probe()
    required = {
        "linux": sys.platform == "linux",
        "supported_architecture": arch in {"x86_64", "aarch64"},
        "kernel_6_17_or_newer": bool(version and tuple(map(int, version.groups())) >= (6, 17)),
        "kernel_build_tree": os.access(build / "Makefile", os.R_OK),
        "matching_kernel_headers": kernel in read_small(build / "include/generated/utsrelease.h").split('"')[1:2],
        "dkms_available": bool(shutil.which("dkms") or os.access("/usr/sbin/dkms", os.X_OK)),
        "empty_kvm_vm": kvm["empty_vm_closed"],
    }
    optional = {
        "cgroup_v2_visible": (cg / "cgroup.controllers").is_file(),
        "cgroup_root_writable_hint": os.access(cg / "cgroup.subtree_control", os.W_OK),
        "memory_psi": "some " in read_small(Path("/proc/pressure/memory")),
        "kernel_btf": os.access("/sys/kernel/btf/vmlinux", os.R_OK),
        "kvm_exit_tracepoint_visible": any(
            os.access(Path(root) / "events/kvm/kvm_exit/format", os.R_OK)
            for root in ("/sys/kernel/tracing", "/sys/kernel/debug/tracing")
        ),
        "vx_in_path": bool(shutil.which("vx")),
    }
    visible = set(read_small(cg / "cgroup.controllers").split())
    for controller in ("cpu", "cpuset", "memory", "pids", "io"):
        optional["controller_" + controller] = controller in visible
    blocked = [key for key, ok in required.items() if not ok]
    return {
        "schema_version": 1,
        "scope": "local_host_preflight_only",
        "kernel": kernel[:80],
        "arch": arch[:24],
        "kvm": kvm,
        "required": required,
        "optional": optional,
        "blockers": blocked,
        "ready_for_installer_probe": not blocked,
        "virtax_qualified": False,
    }


if __name__ == "__main__":
    report = inspect_host()
    print(json.dumps(report, sort_keys=True, separators=(",", ":")))
    sys.exit(2 if report["blockers"] else 0)
