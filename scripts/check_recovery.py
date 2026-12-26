"""Replay the public Tomograph recovery bundle using only the Python stdlib.

Checks internal consistency of the recorded evidence. The recording cannot
independently authenticate a provider or establish the physical cause of a fault.
"""
import json
import os
import stat
import sys
from pathlib import Path

BUILD = "8c7846ee18fee6db"
RULES = 10
IMAGE = "docker.io/library/busybox@sha256:aa0fa572d0630601cc88d8f42cd617c4703cef2448bef4a1dbfdcd7c64c39e8a"
CUTS = ("timeout", "full", "restore")
SCHEMAS = {"tomo.recovery.v1": CUTS, "tomo.recovery.v2": ("sqlite", "transport"),
           "tomo.recovery.v3": ("hidden", "twice"), "tomo.recovery.v4": ("receipt", "cleanup")}
# First persisted event after the second interruption. A hidden child
# prevents generation two from writing anything at all.
THIRD_START = {"hidden": 15, "twice": 17, "receipt": 16, "cleanup": 21}
LIMIT = 256 * 1024


def require(condition):
    if not condition:
        raise ValueError("recovery evidence mismatch")


def unique(pairs):
    obj = dict(pairs)
    require(len(pairs) == len(obj))
    return obj


def exact(actual, expected):
    """Compare in JSON types, so e.g. True and 1.0 cannot stand in for 1."""
    require(type(actual) is type(expected))
    if type(expected) is dict:
        require(actual.keys() == expected.keys())
        for key, value in expected.items():
            exact(actual[key], value)
    elif type(expected) is list:
        require(len(actual) == len(expected))
        for a, b in zip(actual, expected):
            exact(a, b)
    else:
        require(actual == expected)


def outbox(commands):
    # Each pair gives dispatch and completion generations. Command IDs in
    # these single-run SQLite databases differ from intent event positions.
    rows = []
    for command, (start, end) in enumerate(commands, 1):
        for kind, generation in (("intent", start), ("dispatch", start), ("completed", end)):
            rows.append([len(rows) + 1, command, generation, kind])
    return rows


def replay(trial, number, cut):
    require(type(trial) is dict)
    events = trial["events"]
    require(type(events) is list and len(events) == 31)
    # For ENOSPC, the receipt reached JSONL, but running only reached SQLite.
    full = cut == "full"
    first_end = 16 if full else 14
    last_generation = 3 if cut in THIRD_START else 2
    expected, commands = [], []
    clock = {1: 0, 2: 0, 3: 0}

    def event(stage, action, details):
        seq = len(expected) + 1
        generation = 1 if seq <= first_end else 2
        if cut in THIRD_START and seq >= THIRD_START[cut]:
            generation = 3
        row = events[seq - 1]
        require(type(row) is dict)
        stamp = row["elapsed_us"]
        require(type(stamp) is int and clock[generation] <= stamp < 2**53)
        clock[generation] = stamp
        expected.append(dict(seq=seq, generation=generation, elapsed_us=stamp, stage=stage,
                             action=action, details=details))
        return generation

    def command(action, request, reply=None):
        operation = len(expected) + 1
        start = event("intent", action, dict(request, operation=operation))
        result = request if reply is None else reply
        end = event("receipt", action, dict(result, operation=operation))
        commands.append((start, end))

    inventory = dict(build=BUILD, rules=RULES, empty_reads=2, run_token=f"trial-{number}")
    event("observed", "inventory", inventory)
    boot = dict(role="parent", disk="d1")
    parent = dict(boot, machine="m1")
    command("import_image", dict(role="parent", source=IMAGE), boot)
    event("observed", "disk_ready", boot)
    command("boot", dict(boot, point=None, restore=False), parent)
    event("observed", "running", dict(parent, nics=0))
    command("capture", dict(parent="m1"), dict(parent="m1", point="p1"))
    event("observed", "point_ready", dict(point="p1", frozen_boot="d2"))
    copy = dict(role="a", disk="d3")
    child = dict(copy, machine="m2")
    command("copy_disk", dict(role="a", source="d2"), copy)
    event("observed", "disk_ready", copy)
    command("restore", dict(copy, point="p1", restore=True),
            child if full else dict(child, recovered=True))
    event("observed", "running", dict(child, nics=0))
    for machine in ("m2", "m1"):
        command("stop", dict(machine=machine))
        command("remove_machine", dict(machine=machine))
    for disk in ("d3", "d1"):
        command("remove_disk", dict(id=disk))
    command("remove_point", dict(id="p1"))
    event("observed", "final_inventory", inventory)

    # vx may omit the frozen disk belonging to the Point. Both independent
    # reads must expose the same sorted set, including both writable disks.
    retained = trial["retained"]
    require(type(retained) is list and len(retained) == 2 and type(retained[0]) is dict)
    disks = retained[0]["disk"]
    require(type(disks) is list and disks in (["d1", "d3"], ["d1", "d2", "d3"]))
    snapshot = dict(machine=["m1", "m2"], disk=disks, point=["p1"], network=[])
    # Only the cleanup cut interrupts an already dispatched disposal.
    dispose = 2 if cut == "cleanup" else last_generation
    setup = outbox([(1, dispose), (dispose, last_generation)])
    exact(trial, dict(cut=cut, prefix_lines=15 if full else 14, events=expected,
                      native_outbox=outbox(commands), setup_outbox=setup,
                      retained=[snapshot, snapshot]))


def check(bundle):
    """Validate an already parsed document. Return the original object."""
    try:
        require(type(bundle) is dict and set(bundle) == {"schema", "build", "rules", "trials"})
        require(type(bundle["schema"]) is str)
        cuts = SCHEMAS[bundle["schema"]]
        exact(bundle["build"], BUILD)
        exact(bundle["rules"], RULES)
        require(type(bundle["trials"]) is list and len(bundle["trials"]) == len(cuts))
        for number, cut in enumerate(cuts, 1):
            replay(bundle["trials"][number - 1], number, cut)
        return bundle
    except (TypeError, LookupError, ValueError, RecursionError):
        raise ValueError("recovery evidence mismatch") from None


def verify(path):
    """Read a bounded, duplicate-free UTF-8 file and replay every trial."""
    try:
        with os.fdopen(os.open(Path(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= LIMIT)
            raw = stream.read(LIMIT + 1)
            require(len(raw) == info.st_size)
        return check(json.loads(raw.decode("utf-8"), object_pairs_hook=unique))
    except (OSError, ValueError, RecursionError, TypeError, OverflowError):
        raise ValueError("invalid recovery bundle") from None


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python3 scripts/check_recovery.py BUNDLE")
    try:
        trials = verify(sys.argv[1])["trials"]
    except ValueError:
        sys.exit("invalid recovery bundle")
    count = sum(len(t["events"]) for t in trials)
    print(f"Verified {len(trials)} recovery trials, {count} events and both outboxes per trial.")
