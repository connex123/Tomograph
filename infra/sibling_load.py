"""Paired bounded loads on the two restored smoke-test guests.

Overlap measures concurrent host CLI calls. Guest clocks are never compared
across machines. Background guest work and exec overhead remain in scope.
"""
from concurrent.futures import ThreadPoolExecutor
import re
import subprocess
from threading import Barrier
import time

PHASES = ("idle", "quiet", "A", "B", "AB")
_ACTIVE = """
tmp=$(mktemp /tomo-load.XXXXXX)
trap 'rm -f "$tmp"' EXIT
dd if=/dev/zero of="$tmp" bs=65536 count=16 2>/dev/null
file=$(sha256sum "$tmp")
test "${file%% *}" = 30e14955ebf1352266dc2ff8067e68104607e750abb9d3b36582b8af909fcb58
stream=$(dd if=/dev/zero bs=65536 count=1536 2>/dev/null | sha256sum)
test "${stream%% *}" = 425382d5857f04fc49585cabbdef6fc647472ee26f52c54caaaeaad17320b3f8
rm "$tmp"
trap - EXIT
echo active
"""
_QUIET = "sleep 1; echo quiet"


def _execute(machine, active, ready):
    command = ["vx", "machine", "exec", machine, "--no-terminal", "--", "sh", "-ec",
               _ACTIVE if active else _QUIET]
    ready.wait(timeout=5)
    start = time.monotonic_ns()
    try:
        result = subprocess.run(command, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=30, check=True)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("sibling load failed or timed out") from None
    end = time.monotonic_ns()
    if result.stdout.strip() != (b"active" if active else b"quiet"):
        raise RuntimeError("missing sibling workload receipt")
    return start, end


def run(a, b, sample):
    if a == b or not all(re.fullmatch(r"mch_[a-z0-9]+", m) for m in (a, b)):
        raise ValueError("expected distinct machine receipts")
    phases = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        for phase in PHASES:
            before = sample()
            ready = Barrier(2)
            jobs = {role: pool.submit(_execute, machine, role in phase, ready)
                    for role, machine in (("A", a), ("B", b))}
            windows = {role: job.result() for role, job in jobs.items()}
            after = sample()
            overlap = min(end for _, end in windows.values()) - max(start for start, _ in windows.values())
            if overlap <= 0:
                raise RuntimeError("sibling exec windows did not overlap")
            phases.append(dict(phase=phase, before=before, after=after, cli_overlap_ns=overlap,
                               cli_ns={role: end-start for role, (start, end) in windows.items()}))
    return phases
