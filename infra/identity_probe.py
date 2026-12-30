"""Record sanitized control-plane and guest identities in the disposable lab."""
import json
from pathlib import Path
import re
import subprocess
import sys
import uuid

from sibling_probe import alias, snapshot

ORDER = ["empty", "parent", "A", "B", "cold", "before", "paused", "resumed", "hibernated",
         "awake", "stopped",
         "restarted", "absent", "replacement", "removed-cold", "removed-B", "removed-A", "final"]
STATES = dict(before="running", paused="paused", resumed="running", hibernated="hibernated",
              awake="running", stopped="stopped",
              restarted="running", absent=None, replacement="running")


def vx(*args):
    return subprocess.run(["vx", "machine", *args], check=True, timeout=30,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE).stdout


def machine(ids, mid, expected):
    data = json.loads(vx("get", mid, "--json"))
    if (data["id"] != mid or data["phase"] != expected or data["wanted"] != expected
            or data.get("moving") or data.get("arriving") or (expected != "hibernated" and data.get("from"))):
        raise ValueError("unexpected machine state")
    worker = data.get("on")
    if (expected in ("stopped", "hibernated")) != (worker is None):
        raise ValueError("unexpected placement")
    return dict(machine=alias(ids["machines"], mid), phase=expected,
                worker=alias(ids["workers"], worker) if worker else None)


def guest(mid, command):
    return vx("exec", mid, "--no-terminal", "--", "sh", "-ec", command).decode().strip()


def witness(ids, mid, role):
    lines = guest(mid, "cat /proc/sys/kernel/random/boot_id; cat /durable").splitlines()
    if len(lines) != 2 or lines[1] != role:
        raise ValueError("wrong disk witness")
    return dict(boot=alias(ids["boots"], str(uuid.UUID(lines[0]))), disk=role)


def inspect(ids, stage, a, b):
    if a == b or not all(re.fullmatch(r"mch_[a-z0-9]+", m) for m in (a, b)):
        raise ValueError("invalid receipts")
    expected = STATES[stage]
    index = list(STATES).index(stage)
    left = machine(ids, a, "running")
    right = machine(ids, b, expected) if expected else None
    if not expected:
        machines = json.loads(vx("list", "--json"))["machines"]
        if b in {row["id"] for row in machines}:
            raise ValueError("old machine remains")
    # Require an actual in-memory transition on A while B is in each state.
    previous = "A" if index == 0 else f"progress-{index}"
    marker = f"progress-{index+1}"
    if ask(a, "read") != previous or ask(a, marker) != marker or ask(a, "read") != marker:
        raise ValueError("sibling did not advance")
    left.update(witness(ids, a, "A"), progress=index+1)
    if expected == "running":
        value = ask(b, "read")
        if stage in ("before", "resumed", "awake"):
            if value != "B":
                raise ValueError("lost paused state")
        else:
            uuid.UUID(value)
        right.update(witness(ids, b, "B"), memory=alias(ids["memory"], value))
    host = snapshot(ids)
    for mid, state, observed in [(a, "running", left), (b, expected, right)]:
        if state and not machine(ids, mid, state).items() <= observed.items():
            raise ValueError("placement changed during sample")
    return dict(a=left, b=right, host=host)


def ask(mid, message):
    return guest(mid, f"echo {message} >/ask.tmp; mv /ask.tmp /ask; "
                 "while [ ! -f /reply ]; do sleep 0.05; done; cat /reply; rm /reply")


def main(stage, *machines):
    private = Path("bindings.json")
    if stage == "empty":
        ids = {name: {} for name in ("holders", "groups", "tasks", "machines", "workers", "boots", "memory")}
        ids["boot"] = Path("/proc/sys/kernel/random/boot_id").read_text()
        report = dict(schema="tomo.identity.v2", steps={})
    else:
        ids = json.loads(private.read_text())
        report = json.loads(Path("samples.json").read_text())
    if stage != ORDER[len(report["steps"])]:
        raise ValueError("out of order")
    report["steps"][stage] = inspect(ids, stage, *machines) if stage in STATES else snapshot(ids)
    private.write_text(json.dumps(ids))
    Path("samples.json").write_text(json.dumps(report, separators=(",", ":")))


if __name__ == "__main__":
    main(*sys.argv[1:])
