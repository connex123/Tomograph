"""Validate the operator's live result and construct a fresh public projection.

This checks internal consistency, not the origin or authenticity of the report.
Unknown metadata is discarded. No operator-provided text is copied into output.
"""

if __package__:
    from .control_room import LIVE_RULES, compatible
    from .verify_showcase import SOURCES, oracle
else:
    from control_room import LIVE_RULES, compatible
    from verify_showcase import SOURCES, oracle

ARMS = ("baseline", "submission")
MAX_US = 420_000_000


def _check(condition):
    if not condition:
        raise ValueError("operator result failed validation")


def _number(value, lo=0, hi=2**63-1):
    _check(type(value) is int and lo <= value <= hi)
    return value


def _match(row, template):
    """Require strict JSON value types. Return only the keys from the template."""
    _check(type(row) is type(template))
    if type(template) is dict:
        _check("synthetic" not in row and "simulated" not in row)
        if "source" not in template:
            _check("source" not in row)
        for key, expected in template.items():
            _match(row[key], expected)
    elif type(template) is list:
        _check(len(row) == len(template))
        for item, expected in zip(row, template):
            _match(item, expected)
    else:
        _check(row == template)
    return template


def _continuity(data, n):
    sdk = data["sdk"]
    _check(sdk == "0.1.21" or (sdk == "0.1.15" and LIVE_RULES[data["build"]] == 9))
    timing = {k: _number(data["timings_ms"][k], 1, 690_000)
              for k in ("parent", "capture", "A", "B", "cold", "D", "cleanup")}
    timing["total"] = _number(data["timings_ms"]["total"], sum(timing.values()), 690_000)
    total = n * (n + 1) // 2
    witness = dict(batch_size=n, expected_sum=total, shared_origin=True,
                   volatile_continuity=True, cold_distinct=True, branch_isolation=True,
                   late_restore=True, grades={"A": dict(observed=total+1, reward=0),
                                              "B": dict(observed=total, reward=1)})
    return dict(schema="tomo.live.v1", build=data["build"], sdk=sdk, inventory_empty=True,
                verified=True, timings_ms=timing, witness=witness)


def _counter(data):
    busy = ("user", "nice", "system", "irq", "softirq")
    ticks = {key: _number(data["cpu_ticks_by_mode"][key], -(2**63) if key == "iowait" else 0)
             for key in (*busy, "idle", "iowait", "steal")}
    memory = {key: _number(data[key], 1, 512 * 1024**2)
              for key in ("mem_available_before_bytes", "mem_available_after_bytes")}
    return dict(scope="guest_wide", source="guest_procfs", cpu_unit="USER_HZ ticks",
                cpu_ticks_by_mode=ticks, cpu_busy_ticks=sum(ticks[k] for k in busy), **memory)


def _admission(data):
    cap = _number(data["max_parallel"], 1, 2)
    admission = dict(scope="local_driver_host", policy="submission.v1", guest_mib=512,
                     vmm_allowance_mib=128, headroom_mib=1024, max_parallel=cap)

    def capacity(stage, parent):
        # The parent is budgeted once, before its first allocation.
        minimum = 1024 + (2 if parent else 1) * 640
        host = data[stage]
        memory = _number(host["available_mib"], minimum)
        affinity = _number(host["affinity_cpus"], 1)
        cpus = _number(host["available_parallelism"], 1)
        admission[stage] = dict(available_mib=memory, affinity_cpus=affinity,
                                available_parallelism=cpus)
        return 2 if memory >= minimum + 640 and min(affinity, cpus) >= 3 else 1

    count = min(cap, capacity("before_parent", True), capacity("before_children", False))
    admission["admitted_children"] = count
    if count == 1:
        capacity("before_replacement", False)
    else:
        _check("before_replacement" not in data)
    return admission


def _submission(data, mode, batch):
    admission = _admission(data["admission"])
    parallel = admission["admitted_children"] == 2
    windows = {}
    for arm in ARMS:
        interval = data["trial_windows_us"][arm]
        _check(type(interval) is list and len(interval) == 2)
        start = _number(interval[0], 0, MAX_US)
        windows[arm] = [start, _number(interval[1], start+1, MAX_US)]
    a, b = windows["baseline"], windows["submission"]
    overlap = max(0, min(a[1], b[1]) - max(a[0], b[0]))
    pair = serial = None
    if parallel:
        pair = _number(data["pair_ready_us"], 1, MAX_US)
        _check(overlap > 0 and pair + max(a[1], b[1]) <= MAX_US)
    else:
        serial = {k: _number(data["serial_ready_us"][k], 1, MAX_US) for k in ARMS}
        _check(a[1] + serial["submission"] <= b[0] and serial["baseline"] + b[1] <= MAX_US)
    scores, _ = oracle(batch)
    observed, expected = scores[mode], scores["correct"]
    hits = sum(x == y for x, y in zip(observed, expected))
    return dict(schema="tomo.submission.v1", build=data["build"], inventory_empty=True,
                batch_size=batch, source_sha256=SOURCES[mode], baseline=scores["buggy"],
                expected=expected, observed=observed, passed=hits, reward=int(hits == 4),
                execution_mode="parallel" if parallel else "serial", admission=admission,
                pair_ready_us=pair, serial_ready_us=serial, trial_windows_us=windows,
                overlap_us=overlap, guest_counters={k: _counter(data["guest_counters"][k])
                                                   for k in ARMS})


def sanitize(data: dict, mode: str, batch: int) -> dict:
    """Check a single driver result against the request and drop private metadata."""
    _number(batch, 2, 10_000)
    _check(type(data) is dict and type(mode) is str)
    _check(mode == "continuity" or mode in SOURCES)
    try:
        build = data["build"]
        _check(type(build) is str and build in LIVE_RULES)
        # Existing v1 reports carry a build; rules are mandatory on the
        # inventory records. If a report includes rules they must agree too.
        if "rules" in data:
            _check(compatible(build, data["rules"]))
        template = (_continuity(data, batch) if mode == "continuity"
                    else _submission(data, mode, batch))
        if "rules" in data:
            template["rules"] = LIVE_RULES[build]
        return _match(data, template)
    except (KeyError, IndexError, TypeError):
        raise ValueError("malformed operator result") from None
