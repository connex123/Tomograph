"""Read-only Linux host observations for an E1 trial on a dedicated lab.

Samples are [relative monotonic ns, cumulative busy ticks, used RAM bytes,
allocated filesystem bytes]. RAM is MemTotal minus MemAvailable. Storage is
allocated blocks on the filesystem containing the supplied directory. Choose
the filesystem holding Virtax data. Neither measure isolates a process, VM,
thin pool or device. Concurrent work, page reclaim and this sampler affect
the totals. Incremental peaks can miss short spikes or be zero. Replay checks
arithmetic and coverage only, not provenance. Do not use for enforcement.
"""
import os
from pathlib import Path
import threading
import time


SCHEMA = "tomo.e1.host.v1"
INTERVAL_NS = 100_000_000
MAX_GAP_NS = 10 * INTERVAL_NS
MAX_SAMPLES = 12_002
METRICS = ("elapsed_us", "cpu_us", "peak_memory_bytes", "peak_storage_bytes")


def _uint(n):
    return type(n) is int and 0 <= n < 2**63


def _busy(line):
    fields = line.split()
    if len(fields) < 8 or fields[0] != "cpu":
        raise ValueError("missing aggregate CPU")
    # guest and guest_nice are already in user and nice. Exclude idle,
    # iowait and stolen time. Include irq and softirq.
    ticks = [int(fields[i]) for i in (1, 2, 3, 6, 7)]
    if not all(map(_uint, ticks)):
        raise ValueError("invalid CPU counter")
    return sum(ticks)


def _memory(lines):
    values = {}
    for line in lines:
        fields = line.split()
        if fields and fields[0] in ("MemTotal:", "MemAvailable:"):
            if len(fields) != 3 or fields[2] != "kB" or fields[0] in values:
                raise ValueError("invalid memory field")
            values[fields[0]] = int(fields[1])
    total, available = values.get("MemTotal:", 0), values.get("MemAvailable:", -1)
    if not 0 <= available <= total or not total:
        raise ValueError("missing or invalid host memory")
    return total * 1024, (total - available) * 1024


def _observe(path):
    with Path("/proc/stat").open(encoding="ascii") as stream:
        ticks = _busy(stream.readline())
    with Path("/proc/meminfo").open(encoding="ascii") as stream:
        total, used = _memory(stream)
    fs = os.statvfs(path)
    if not (fs.f_frsize > 0 and fs.f_blocks > 0 and 0 <= fs.f_bfree <= fs.f_blocks):
        raise ValueError("invalid filesystem counters")
    identity = (total, os.stat(path).st_dev, fs.f_blocks, fs.f_frsize)
    return identity, [time.monotonic_ns(), ticks, used, (fs.f_blocks - fs.f_bfree) * fs.f_frsize]


def _metrics(samples, hz):
    if not _uint(hz) or hz == 0 or type(samples) is not list or not 2 <= len(samples) <= MAX_SAMPLES:
        raise ValueError("invalid host sampling window")
    for i, row in enumerate(samples):
        if type(row) is not list or len(row) != 4 or not all(map(_uint, row)):
            raise ValueError("invalid host sample")
        if i == 0:
            if row[0] != 0:
                raise ValueError("missing baseline")
            continue
        prev = samples[i-1]
        if not 0 < row[0] - prev[0] <= MAX_GAP_NS or row[1] < prev[1]:
            raise ValueError("host sampling gap or counter reset")
    start, end = samples[0], samples[-1]
    return dict(elapsed_us=end[0] // 1000, cpu_us=(end[1] - start[1]) * 1_000_000 // hz,
                peak_memory_bytes=max(row[2] for row in samples) - start[2],
                peak_storage_bytes=max(row[3] for row in samples) - start[3])


def validate(report):
    """Recompute all four metrics from the integer series without reading the host."""
    if (type(report) is not dict or set(report) != {"schema", "ticks_per_second", "samples", *METRICS}
            or report["schema"] != SCHEMA):
        raise ValueError("invalid host report")
    actual = _metrics(report["samples"], report["ticks_per_second"])
    if any(not _uint(report[k]) or report[k] != v for k, v in actual.items()):
        raise ValueError("host metric mismatch")
    return actual


class Meter:
    """Single-use context. Call report() after exit, including after failed trials."""

    def __init__(self, path):
        self.path = Path(path)
        self._samples = []
        self._stop = threading.Event()
        self._worker = threading.Thread(target=self._poll, daemon=True)
        self._error = None

    def __enter__(self):
        if self._samples:
            raise ValueError("meter is single-use")
        self._hz = os.sysconf("SC_CLK_TCK")
        self._identity, first = _observe(self.path)
        self._start = first[0]
        first[0] = 0
        self._samples.append(first)
        self._worker.start()
        return self

    def _sample(self):
        if len(self._samples) >= MAX_SAMPLES:
            raise ValueError("host sample limit reached")
        identity, row = _observe(self.path)
        if identity != self._identity:
            raise ValueError("host memory or filesystem changed")
        row[0] -= self._start
        self._samples.append(row)

    def _poll(self):
        try:
            while not self._stop.wait(INTERVAL_NS / 1_000_000_000):
                self._sample()
        except Exception as exc:
            self._error = exc

    def __exit__(self, *exc):
        self._stop.set()
        self._worker.join(timeout=MAX_GAP_NS / 1_000_000_000)
        if self._worker.is_alive():
            self._error = ValueError("host sampler stalled")
        if self._error is None:
            try:
                self._sample()
            except Exception as error:
                self._error = error

    def report(self):
        # Preserve any workload exception. Surface collection failures here.
        if not self._stop.is_set():
            raise ValueError("host sampling has not finished")
        if self._error is not None:
            raise ValueError("host sampling failed") from self._error
        samples = [row.copy() for row in self._samples]
        report = dict(schema=SCHEMA, ticks_per_second=self._hz, samples=samples,
                      **_metrics(samples, self._hz))
        validate(report)
        return report
