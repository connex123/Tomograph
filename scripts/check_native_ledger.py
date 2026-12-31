"""Offline consistency checks for closed lifecycles and interrupted branch prefixes.

This checks the two private records against each other and the driver's
protocol. Neither is a signature, a guest verdict or independent inventory.
"""
import fcntl
import hashlib
import json
import os
import re
import signal
import sqlite3
import stat
import sys
from contextlib import closing
from pathlib import Path

IMAGE = "docker.io/library/busybox@sha256:aa0fa572d0630601cc88d8f42cd617c4703cef2448bef4a1dbfdcd7c64c39e8a"
GRADE_IMAGE = "docker.io/library/python@sha256:139b4d7d7a59d354cc889099e972f4b3e1652b71ee03209024e74c76660d8ac7"
GRADE_CASES = "9856a6497286713313c534a18928f1c97dfbb19ef899900c6f105ad5c9df1ae8"
SOURCES = {
    "left": "def total(entries):\n    return sum(value for _, value in entries)\n",
    "right": "def total(entries):\n    return sum(dict(entries).values())\n",
}
REPO_ORIGINAL = "32a37e70a3f5dfbd48f8eefbb717bfc1a553b783d78269f482724e5e651b9a87"
REPO_REPAIR = "e62ff530afb595adb727a5eb3b63d406e984de8ac0a9a55b91fdf2711ee1a169"
REPO_MASK = "db8692d0f0dd40671001ea0c071cd459ceae76ba8f10d37ac1d88482bb67d392"
REPO_EDIT = "c84aaaa62efcccbb30818d7de413de1ee0416a638505cf6a9e5e06621061ff1f"
REPO_FAILURES = {"partial_index": "accepted", "orphan_index": "UnboundLocalError"}
REPO_GRADERS = ("repoleft", "reporight")
# Action, exact source bytes, passing cases and unresolved failures.
REPO_SOURCES = {
    REPO_ORIGINAL: ("baseline", 5234, 6, REPO_FAILURES),
    REPO_MASK: ("mask", 5407, 7, {"partial_index": "accepted"}),
    REPO_REPAIR: ("repair", 5052, 8, {}),
}
REPO_PAIRS = ((REPO_ORIGINAL, REPO_REPAIR), (REPO_ORIGINAL, REPO_MASK), (REPO_MASK, REPO_REPAIR))
# Only these ordered two-file pairs may be inspected and graded together.
MULTIFILE_PAIRS = (("before", "after"), ("writer_only", "reader_only"))
PREFIX_PAIRS = {"paired-restore": 1, "repeat-restore": 3, "repeat-six": 6}

# SHA-256 of ordered posting tuples, pinned independently of the guest report.
PREFIX_DIGESTS = {
    1000: {
        "prepare": "1fb2e76a80e3fa51dc8470bb5aa5552deeef806ac49248318d6f7caeaf637cb1",
        "A": "dad2041024d430688dd11149eb6e07b7c4d0626bd7e77ab0c0b719c5122ed0bc",
        "B": "18adad90599a4b43fcbe8f4078a08c17f7342cb600a79030dd1cc1195d385a2a",
    },
    100000: {
        "prepare": "5ca990250edb1496effa6a4eb46d2b7cb5af347c799ecb5e37c064c88ae2db89",
        "A": "e8421fd90529f98a1ef9f138989b9f872501869ff25854c6105976dabdc26dec",
        "B": "c95498660c97bc6a51b533403c9aff8698184ada41a4ce7a62e0d2a19c0880e2",
    },
}
GRADE_ROLES = ("gradeleft", "graderight")
TEMPLATE_ORDER = (("left", 1), ("right", 1), ("right", 2), ("left", 2))
BOOT_ROLES = ("parent", "repo", "cold", *REPO_GRADERS, *GRADE_ROLES, *(f"grade{s}{n}" for s, n in TEMPLATE_ORDER))
INSPECTOR_DISK_CUTS = (74, 76, 78)
INSPECTOR_RETIREMENT = {70: "stop", 72: "remove_machine", **dict.fromkeys(INSPECTOR_DISK_CUTS, "remove_disk")}
RULES = {"d9ad17fef3331ffd": 9, "8c7846ee18fee6db": 10}


def require(ok):
    if not ok:
        raise ValueError


class ManifestMismatch(ValueError):
    """The inspector reported a different source pair from the recorded trial."""

    def __init__(self, number, side):
        self.number, self.side = number, side
        super().__init__(f"inspection {number} on {side} differs from the trial manifest")


def multifile_sources():
    # Legacy guests include this module without the two-file fixture. Resolve
    # only for these schedules and never execute source from a journal.
    try:
        if __package__:
            from . import multifile_case as fixture
        else:
            import multifile_case as fixture
    except ImportError:
        raise ValueError("missing two-file fixture") from None
    records = {}
    for name in fixture.VERSIONS:
        manifest = fixture.manifest(name)
        raw = json.dumps(manifest, separators=(",", ":"), sort_keys=True).encode()
        failed = fixture.EXPECTED[name]
        records[hashlib.sha256(raw).hexdigest()] = (name, manifest["files"], 8-len(failed), failed)
    return records


def seeded_cases(seed):
    """Recreate batch/seeded-v1 from the seed, independently of the Rust grader."""
    require(type(seed) is int and 1 <= seed <= 0xffffffff)
    state = seed

    def draw():
        nonlocal state
        state ^= (state << 13) & 0xffffffff
        state ^= state >> 17
        state ^= (state << 5) & 0xffffffff
        return state

    batch = [[i, i] for i in range(1, 318)]
    cases = [batch, batch + [[1, 1]], [[11, 7], [3, 7], [11, 7], [2, 0], [3, 7]]]
    for size in (1, 3, 7, 13, 23, 41):
        base = [[i + 1, 1 + draw() % 1000] for i in range(size)]
        case = base + [base[draw() % size].copy() for _ in range(size)]
        for j in range(len(case) - 1, 0, -1):
            k = draw() % (j + 1)
            case[j], case[k] = case[k], case[j]
        cases.append(case)
    return cases


def unique(items):
    obj = dict(items)
    require(len(obj) == len(items))
    return obj


def hex_value(value, length=32):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{%d}" % length, value))
    return value


def checkpoint_barrier(marker, n, parent, boot, worker):
    """Derive the hold for generation one and capture intent ten using public aliases."""
    preimage = f"tomo-held-v1/{marker}/{n}/{parent}/{boot}/1/10/{worker}"
    return hashlib.sha256(preimage.encode()).hexdigest()


def checkpoint_session(barrier, point, frozen, role, machine):
    """Bind one writer to the ready Point using public aliases."""
    preimage = f"tomo-bound-v1/{barrier}/{point}/{frozen}/{role}/{machine}"
    return hashlib.sha256(preimage.encode()).hexdigest()


def parse(line):
    event = json.loads(line.decode("utf-8"), object_pairs_hook=unique)
    require(set(event) == {"stage", "action", "details", "elapsed_us"})
    require(type(event["elapsed_us"]) is int and 0 <= event["elapsed_us"] < 2**53)
    require(type(event["details"]) is dict)
    return event


def cross_check(db, lines, events, token, *, open_prefix=False, pending_operation=None):
    require(db.execute("PRAGMA user_version").fetchone() == (3,))
    require(db.execute("PRAGMA integrity_check").fetchone() == ("ok",))
    require(db.execute("PRAGMA foreign_key_check").fetchone() is None)
    require(db.execute("SELECT 1 FROM effects UNION ALL SELECT 1 FROM observed_ids").fetchone() is None)
    [(run, deployment, name, policy, generations)] = db.execute(
        "SELECT id,deployment,name,policy,generation FROM runs")
    require(run == 1 and deployment == "tomograph-lab" and name == token
            and type(policy) is bytes and len(policy) == 32 and type(generations) is int and generations >= 1)
    rows = db.execute("SELECT run,seq,generation,record FROM native_events ORDER BY seq")
    commands, outbox, pending = [], [], {}
    elapsed = generation = 0
    restart = again = None
    writers = []
    for seq, (line, event, row) in enumerate(zip(lines, events, rows, strict=True), 1):
        owner, index, gen, raw = row
        require((owner, index, raw) == (run, seq, line))
        if gen != generation:
            require(type(gen) is int and gen > generation)
            if not generation:
                require(gen == 1)
            elif restart is None:
                # Refused recoveries may acquire a generation without writing.
                restart = seq
            elif restart == 69 and events[1]["details"].get("role") == "parent":
                # A confirmed VM handoff at 74 is a separate schedule.
                # Otherwise every new writer closes the last dispatch.
                if seq == 74:
                    require(again is None and not pending)
                else:
                    op = seq - 1
                    require(again != 74 and op in INSPECTOR_RETIREMENT)
                    action = INSPECTOR_RETIREMENT[op]
                    require(pending == {op: (len(commands), action, None)})
                if again is None:
                    again = seq
            elif events[1]["details"].get("role") == "repoleft":
                # The second writer reconciled the right VM, stopped the
                # left one and died with its removal still outstanding.
                require(again is None and (restart, seq, generation, gen) == (19, 23, 2, 3))
                require(pending == {22: (8, "remove_machine", None)})
                again = seq
            elif events[1]["details"].get("role") == "gradeleft":
                # Two seeded trials, then one stop and an outstanding VM
                # removal. The next writer must close that same operation.
                require(again is None and (restart, seq) == (16, 19))
                again = seq
            elif events[1]["details"].get("role") == "gradetemplate":
                # The first recovery begins with grade_aborted. The next
                # writer can take over just before or after either stop
                # receipt or a supported machine or disk removal receipt.
                # Lifecycle checks the prefix, exact targets and receipt fields.
                require(again is None and seq - restart in (2, 3, 4, 5, 6, 7, 10, 11, 14, 15))
                again = seq
            else:
                # Fork recovery can crash after the recovered receipt, running
                # observation or confirmed child removal, never an open call.
                require(events[1]["details"].get("role") == "parent")
                require((restart, generation, gen) == (15, 2, 3) and seq in (16, 17, 21))
                if seq == 21:
                    require([e["action"] for e in events[16:20]] ==
                            ["stop", "stop", "remove_machine", "remove_machine"])
            writers.append((seq, gen))
            elapsed, generation = 0, gen
        require(gen > 0 and event["elapsed_us"] >= elapsed)
        elapsed = event["elapsed_us"]
        stage, action, details = event["stage"], event["action"], event["details"]
        if stage == "observed":
            continue
        op = details.pop("operation")
        require(type(op) is int)
        if stage == "intent":
            require(op == seq)
            cid = len(commands) + 1
            pending[op] = (cid, action, details.get("role"))
            commands.append([cid, run, f"native/{seq}/{action}", hashlib.sha256(line).digest(),
                             "completed", None])
            kinds = ("intent", "dispatch")
        else:
            require(stage == "receipt")
            cid, original, role = pending.pop(op)
            require(action == original and details.get("role") == role)
            commands[cid - 1][-1] = line
            kinds = ("completed",)
        for kind in kinds:
            outbox.append((run, len(outbox) + 1, cid, gen, kind))
    if pending_operation is not None:
        # Lifecycle binds each pending operation to the original boot receipt.
        allowed = {10: "capture", 18: "remove_machine", 22: "remove_machine", **INSPECTOR_RETIREMENT}
        require(open_prefix and pending_operation == len(events) and pending_operation in allowed)
        action = allowed[pending_operation]
        require(pending == {pending_operation: (len(commands), action, None)})
        commands[-1][-2] = "dispatching"
    else:
        require(not pending)
    # A refused recovery can advance the fence before emitting any events.
    # A later fence may never precede the last committed writer.
    if open_prefix:
        require(generation <= generations)
    else:
        require(generation == generations)
    for table, columns, order, expected in (
        ("commands", "id,run,request,digest,state,reply", "id", commands),
        ("outbox", "run,seq,operation,generation,kind", "seq", outbox),
    ):
        rows = db.execute(f"SELECT {columns} FROM {table} ORDER BY {order}")
        for actual, wanted in zip(rows, expected, strict=True):
            require(actual == tuple(wanted))
    return restart, again, len(commands), generations, writers


def check_attachment(report):
    """Check both named snapshots, independent of Linux device order."""
    sizes = report["expected_copy_bytes"]
    require(type(sizes) is list and len(sizes) == 2)
    first, second = report["readings"]
    expected = {}
    names = set()
    for role in ("boot", "left", "right"):
        disk = first[role]
        name, size = disk["device"], disk["bytes"]
        require(re.fullmatch("vd[a-z]", name) and name not in names)
        names.add(name)
        require(type(size) is int and 1536 <= size < 2**53 and size % 512 == 0)
        if role == "boot":
            require(type(disk["mounts"]) is int and disk["mounts"] > 0)
            expected[role] = dict(device=name, bytes=size, mounts=disk["mounts"])
        else:
            index = 0 if role == "left" else 1
            require(type(sizes[index]) is int and sizes[index] == size)
            expected[role] = dict(device=name, bytes=size, mounts=0, writes=0,
                                  sectors_written=0, magic="53ef")
    wanted = dict(schema="tomo.attachment.v1", build="8c7846ee18fee6db", rules=10,
                  sdk="0.1.21", readings=[expected, expected], expected_copy_bytes=sizes, nics=0)
    require(json.dumps(report, sort_keys=True) == json.dumps(wanted, sort_keys=True))


class Lifecycle:
    """Consume the exact supported driver schedules, including reverse cleanup."""

    def __init__(self, events, restart, again=None, more=(), *, public_held=False):
        self.public_held = public_held
        self.held_worker = None
        if public_held:
            require(len(events) == 144 and events[8]["action"] == "checkpoint_held")
        self.events, self.restart, self.again = events, restart, again
        self.transitions = (restart, again, *more)
        if restart == 69 and again is not None:
            # Only an ordered subset of recovered receipts may switch writers.
            # A standalone restart before disk cleanup has no recovered reply.
            receipts = tuple(op + 1 for op in INSPECTOR_RETIREMENT if op + 1 in self.transitions)
            require(self.transitions[1:] in ((74,), receipts))
        else:
            require(not more)
        self.index = 0
        self.used = set()
        self.machines, self.disks, self.points = {}, {}, []
        self.frozen = None
        self.guard = None
        self.retired_machines, self.retired_disks = set(), set()
        self.retired_point = False

    def fresh(self, rid):
        require(type(rid) is str and 0 < len(rid) <= 256 and rid.isprintable()
                and rid.strip() == rid and rid not in self.used)
        if self.public_held:
            hex_value(rid, 64)
        self.used.add(rid)
        return rid

    def next_is(self, action):
        return self.events[self.index]["action"] == action

    def take(self, stage, action, **fields):
        event = self.events[self.index]
        self.index += 1
        require((event["stage"], event["action"]) == (stage, action))
        d = event["details"]
        # Python considers False == 0 and True == 1.
        require(all(k in d and type(d[k]) is type(v) and d[k] == v for k, v in fields.items()))
        if action in ("repo_trial", "repo_grade") and "failed" in fields:
            # Nested posting counts must also distinguish booleans and floats from integers.
            require(json.dumps(d["failed"], sort_keys=True) == json.dumps(fields["failed"], sort_keys=True))
        return {k: v for k, v in d.items() if k not in fields}

    def exact(self, stage, action, **fields):
        require(not self.take(stage, action, **fields))

    def create(self, action, field, **fields):
        result = self.take("receipt", action, **fields)
        require(set(result) == {field})
        return self.fresh(result[field])

    def disk(self, role, source=None, *, frozen_copy=False):
        imports = ("parent", "repo", "inspector", "inspector2", "gradetemplate", *REPO_GRADERS, *GRADE_ROLES)
        action = "import_image" if role in imports and not frozen_copy else "copy_disk"
        if source is None:
            source = IMAGE if action == "import_image" else self.frozen
        self.exact("intent", action, role=role, source=source)
        disk = self.create(action, "disk", role=role)
        self.disks[role] = disk
        self.exact("observed", "disk_ready", role=role, disk=disk)

    def launch(self, role):
        self.disk(role)
        self.start_machine(role)

    def start_machine(self, role):
        restore = role not in BOOT_ROLES
        self.exact("intent", "restore" if restore else "boot", role=role,
                   disk=self.disks[role], restore=restore, point=self.points[-1] if self.points else None)
        self.receive(role)
        self.running(role)

    def receive(self, role):
        extra = {"recovered": True} if self.restart == self.index + 1 else {}
        action = "boot" if role in BOOT_ROLES else "restore"
        self.machines[role] = self.create(action, "machine", role=role, disk=self.disks[role], **extra)

    def running(self, role):
        self.exact("observed", "running", role=role, disk=self.disks[role],
                   machine=self.machines[role], nics=0)

    def pair(self, *, rejection=False):
        for role in ("a", "b"):
            self.disk(role)
        first = self.events[self.index + 2]["details"]["role"]
        require(first in ("a", "b"))
        second = "b" if first == "a" else "a"
        for role in ("a", "b"):
            extra = {"name_bytes": 4096} if rejection and role == second else {}
            self.exact("intent", "restore", role=role, disk=self.disks[role],
                       restore=True, point=self.points[-1], **extra)
        self.receive(first)
        if rejection:
            self.exact("receipt", "restore", role=second, disk=self.disks[second],
                       rejected="name_over_limit")
            self.running(first)
            self.exact("observed", "rejection_confirmed", role=second,
                       disk=self.disks[second], reads=2)
            return
        self.receive(second)
        for role in ("a", "b"):
            self.running(role)

    def capture(self, role="parent", *, recovered=False):
        parent = self.machines[role]
        self.exact("intent", "capture", parent=parent)
        extra = dict(recovered=True, inventory_reads=2) if recovered else {}
        point = self.create("capture", "point", parent=parent, **extra)
        self.points.append(point)
        result = self.take("observed", "point_ready", point=point)
        require(set(result) == {"frozen_boot"})
        self.frozen = self.fresh(result["frozen_boot"])

    def remove(self, action, **fields):
        self.exact("intent", action, **fields)
        if action == "stop" and self.index + 1 == self.again:
            # The retained VM must be confirmed stopped, never absent.
            fields.update(recovered=True, stopped_reads=2)
        elif self.index + 1 in self.transitions:
            require(action in ("remove_machine", "remove_disk", "remove_point"))
            fields.update(recovered=True, absent_reads=2)
        self.exact("receipt", action, **fields)

    def retire(self, machine):
        if self.next_is("stop"):
            self.remove("stop", machine=machine)
        self.remove("remove_machine", machine=machine)

    def checkpoint_hold(self, marker, n, alias):
        inventory = self.events[0]["details"]
        require((inventory["build"], inventory["rules"]) == ("8c7846ee18fee6db", 10))
        require(self.index == 8 and self.restart in (None, 11) and self.again is None)
        machine, boot = self.machines["parent"], self.disks["parent"]
        held = self.take("observed", "checkpoint_held", machine=machine, boot=boot,
                         generation=1, capture=10)
        require(set(held) == {"worker", "barrier", "ack"})
        worker = hex_value(held["worker"], 64)
        self.held_worker = worker
        barrier = checkpoint_barrier(marker, n, alias(machine), alias(boot), worker)
        ack = dict(status="held", barrier=barrier, n=n, marker=marker,
                   sum=n * (n + 1) // 2, flushed=True)
        require(held["barrier"] == barrier and _canonical(held["ack"]) == _canonical(ack))
        return barrier

    def preparation(self):
        setup = self.take("observed", "prepared", machine=self.machines["parent"])
        require(set(setup) == {"n", "marker"})
        marker, n = hex_value(setup["marker"]), setup["n"]
        require(type(n) is int and 1 <= n <= 10000)

        def alias(identity):
            # Public held traces carry the exact marker-scoped identifiers
            # bound by the worker. Private traces carry provider IDs.
            if self.public_held:
                return identity
            return hashlib.sha256(f"{marker}/{identity}".encode()).hexdigest()

        barrier = self.checkpoint_hold(marker, n, alias) if self.next_is("checkpoint_held") else None
        return marker, n, alias, barrier

    def proof(self):
        marker, n, alias, barrier = self.preparation()
        if self.restart == 11:
            require(barrier is not None and len(self.events) in (85, 144))
        sessions = set()

        def bind(role):
            if barrier is None:
                return
            machine, point = self.machines[role], self.points[0]
            session = checkpoint_session(barrier, alias(point), alias(self.frozen), role, alias(machine))
            require(session != barrier and session not in sessions)
            self.exact("observed", "checkpoint_bound", role=role, machine=machine, point=point,
                       frozen_boot=self.frozen, barrier=barrier, session=session)
            sessions.add(session)

        self.capture(recovered=self.restart == 11)
        bind("parent")
        for role in ("a", "b", "cold"):
            self.launch(role)
            if role != "cold":
                bind(role)
        reset = False
        nonces, digests = {}, {}
        probe_values = []
        for i, role in enumerate(("parent", "a", "b", "cold", "b", "parent", "a", "b", "d")):
            if i == 4:
                self.exact("observed", "write_a", machine=self.machines["a"])
            if i == 5:
                self.exact("observed", "write_b", machine=self.machines["b"])
                self.launch("d")
                bind("d")
                reset = self.next_is("reset_a")
                if reset:
                    require(barrier is None)
                    extra = self.take("observed", "reset_a", machine=self.machines["a"],
                                      prior_state_checked=True)
                    if extra:  # Legacy resets only recorded the precondition flag.
                        require(set(extra) == {"probe", "before"})
                        prior = extra["before"]
                        require(type(prior) is dict and type(prior["n"]) is int and type(prior["sum"]) is int)
                        digest = hex_value(prior["digest"], 64)
                        require(prior == dict(status="ready", marker=marker + "-A", n=n,
                                              sum=n * (n + 1) // 2 + 1, digest=digest))
                        probe_values = [hex_value(extra["probe"], 64), digest]
            result = self.take("observed", "query", machine=self.machines[role])
            require(set(result) == {"nonce", "response"})
            final = i >= 5
            nonce = hex_value(result["nonce"], 64)
            require(nonces.setdefault(final, nonce) == nonce)
            r = result["response"]
            require(set(r) == {"marker", "n", "status", "sum", "digest"})
            suffix = {6: "-A", 7: "-B"}.get(i, "")
            require(r["marker"] == marker + suffix and type(r["n"]) is int and r["n"] == n)
            if role == "cold":
                cold = r
            if role == "cold" or (i == 6 and reset):
                require(r["status"] == "empty" and r["sum"] is None and r["digest"] is None)
            else:
                require(r["status"] == "ready" and type(r["sum"]) is int
                        and r["sum"] == n * (n + 1) // 2 + (i == 6))
                digest = hex_value(r["digest"], 64)
                require(digests.setdefault((final, i == 6), digest) == digest)
        witnesses = [*nonces.values(), *digests.values(), *probe_values]
        require(len(set(witnesses)) == len(witnesses))
        if barrier is not None:
            require(self.next_is("cold_final"))
        if self.next_is("cold_final"):
            last = self.take("observed", "cold_final", machine=self.machines["cold"], nonce=nonces[True])
            require(last == {"response": cold} and type(last["response"]["n"]) is int)
            if self.next_is("branch_plan"):
                require(n == 317 and not reset)
                return self.branch_points()
        return None

    def branch_points(self):
        """Link the two proof siblings to their final Points before inspection."""
        inventory = self.events[0]["details"]
        require((inventory["build"], inventory["rules"]) == ("8c7846ee18fee6db", 10))
        plan = self.take("observed", "branch_plan")
        require(set(plan) == {"worker_sha256", "scanner_sha256", "tamper"}
                and type(plan["tamper"]) is bool)
        scanner = hex_value(plan["scanner_sha256"], 64)
        require(hex_value(plan["worker_sha256"], 64) != scanner)
        if self.held_worker is not None:
            require(len(self.events) == 144 and plan["worker_sha256"] == self.held_worker)
        frozen, expected = [], {}
        for role, side in (("a", "left"), ("b", "right")):
            edited_test = side == "right" and plan["tamper"]
            source = SOURCES["left" if edited_test else side]
            test = "assert retry_total == 50404\n" if edited_test else "assert retry_total == 50403\n"
            expected[side] = source, test
            self.exact("observed", "branch_ready", role=role, machine=self.machines[role], side=side,
                       source_sha256=hashlib.sha256(source.encode()).hexdigest(),
                       test_sha256=hashlib.sha256(test.encode()).hexdigest())
            self.capture(role)
            frozen.append(self.frozen)
        require(self.index == (61 if self.held_worker is not None else 56))
        return frozen[0], scanner, expected

    def branch_prefix(self):
        self.launch("parent")
        points = self.proof()
        require(points is not None)
        return points

    def first_branch_scan(self, first_frozen, scanner, expected):
        # Use the final A and B snapshots. The earlier parent Point must not
        # supply a scan, even when its original candidate bytes match A.
        self.inspector(first_frozen, "")
        first = self.file_check(1)
        pin, _, files = first
        require(pin == scanner)
        for side, (source, test) in expected.items():
            entry = files[side]
            require(entry["scope"] == "task-v1" and entry["source"] == source and entry["test"] == test)
        first_scan = 74 if self.held_worker is not None else 69
        require(self.index == (92 if self.restart == 69 else first_scan))
        return first

    def abandon_machine(self, first_frozen, *, pending=None):
        # A running observation cannot establish whether a scanner is still
        # active. Require the entire retirement before the next image import.
        self.inspector(first_frozen, "")
        require(self.index == 68)
        machine = self.machines["inspector"]
        self.exact("observed", "scan_abandoned", machine=machine, round=1)
        for action in ("stop", "remove_machine"):
            if self.index + 1 == pending:
                self.exact("intent", action, machine=machine)
                return
            self.remove(action, machine=machine)
        # Keep the original IDs in the lifetime counts and freshness set,
        # freeing only their role names for the replacement inspector.
        self.machines["abandoned"] = self.machines.pop("inspector")
        self.retired_machines.add("abandoned")
        require(self.index == 73)

    def abandon_inspector(self, first_frozen, *, pending_disk=None):
        self.abandon_machine(first_frozen)
        for role in ("right", "left", "inspector"):
            if self.index + 1 == pending_disk:
                self.exact("intent", "remove_disk", id=self.disks[role])
                return
            disk = self.disks.pop(role)
            self.remove("remove_disk", id=disk)
            name = "abandoned_" + role
            self.disks[name] = disk
            self.retired_disks.add(name)
        require(self.index == 79)

    def branch_inspection(self, first_frozen, scanner, expected):
        if self.restart == 69:
            self.abandon_inspector(first_frozen)
        first = self.first_branch_scan(first_frozen, scanner, expected)
        self.inspector(first_frozen, "2")
        require(self.file_check(2) == first)

    def recovery(self):
        # Generation one must end at a supported interruption boundary.
        # Lost creation and removal receipts must open the new generation.
        cut = self.restart - 1
        require(cut in (4, 5, 7, 10, 11, 13, 14, 16, 19, 20, 21, 22))
        self.disk("parent")
        if cut == 4:
            return
        self.start_machine("parent")
        if cut in (5, 7):
            return
        self.capture()
        if cut == 10:
            return
        if cut == 11:
            self.remove("remove_point", id=self.points[-1])
            self.retired_point = True
            return
        # Cuts 19 and 20 also occur during serial machine removal. In a parallel
        # launch, B's disk is copied before either restore is dispatched.
        if cut in (19, 20) and self.events[self.index + 3]["action"] == "copy_disk":
            self.pair(rejection=cut == 20)
            if cut == 20:
                return
            guard = self.take("observed", "protected_inventory", reads=2)
            require(set(guard) == {"machine", "boot", "point", "frozen"})
            for identity in guard.values():
                self.fresh(identity)
            self.guard = guard
            return
        self.disk("a")
        if cut == 13:
            return
        self.start_machine("a")
        if cut in (14, 16):
            return
        self.remove("stop", machine=self.machines["a"])
        self.remove("remove_machine", machine=self.machines["a"])
        self.retired_machines.add("a")
        if cut in (21, 22):
            self.remove("remove_disk", id=self.disks["a"])
            self.retired_disks.add("a")
        require(self.index == cut + int(cut in (19, 21)))

    def grade(self, inventory, *, template, seeded_cleanup=False):
        require((inventory["build"], inventory["rules"]) == ("8c7846ee18fee6db", 10))
        # The first event of the new writer must begin a settled teardown.
        # Template recovery is legal only immediately before or after
        # recording the second trial of a pair. Never resume guest execution.
        abort = self.restart - 1 if template and self.restart else None
        if template:
            require(abort in (None, 17, 18, 43, 44))
        else:
            # Fixed grading can also resume after a confirmed VM removal.
            require(self.restart in (None, 15, 16, 20))
            require(self.again is None or (self.restart, self.again) == (16, 19))
        handoff = None
        seed = None
        cases_digest, answer_count = GRADE_CASES, 3
        # A template is imported exactly once, never booted. Each trial
        # must boot its own direct copy, including the reversed second pair.
        if template:
            self.disk("gradetemplate", GRADE_IMAGE)
        sequence = TEMPLATE_ORDER if template else (("left", 0), ("right", 0))
        prior = {}
        for side, number in sequence:
            # Only the bounded schedule retires the entire first pair before
            # the third copy. Keep all IDs reserved through final inventory.
            if (side, number) == ("right", 2) and self.next_is("stop"):
                first_pair = ("graderight1", "gradeleft1")
                for old in first_pair:
                    require(self.next_is("stop"))
                    self.retire(self.machines[old])
                    self.retired_machines.add(old)
                for old in first_pair:
                    self.remove("remove_disk", id=self.disks[old])
                    self.retired_disks.add(old)
                if self.next_is("grade_cancelled"):
                    # Acknowledged interruption, never a successful grade.
                    # Only template removal and final inventory may follow.
                    require(abort is None)
                    self.exact("observed", "grade_cancelled", completed_pairs=1)
                    return
            role = f"grade{side}{number}" if template else "grade" + side
            self.disk(role, self.disks["gradetemplate"] if template else GRADE_IMAGE)
            self.start_machine(role)
            if self.index == abort:
                break
            if side == "right" and self.restart == 15:
                # The common reverse cleanup must follow immediately. An
                # answer arriving after this restart can never be graded.
                return
            extra = dict(round=number, isolation=True) if template else {}
            result = self.take("observed", "grade_trial", side=side, uid=65534, **extra,
                               candidate_sha256=hashlib.sha256(SOURCES[side].encode()).hexdigest())
            if self.again is not None or seeded_cleanup:
                require("seed" in result)
            if not prior and (template or "seed" in result):
                # Seeded two-VM recovery can only begin with the first stop
                # after both trial observations have been committed.
                require(template or self.restart in (None, 16))
                seed = result["seed"]
                cases = seeded_cases(seed)
                cases_digest = hashlib.sha256(json.dumps(cases, separators=(",", ":")).encode()).hexdigest()
                answer_count = len(cases)
            if seed is not None:
                require(type(result["seed"]) is int and result.pop("seed") == seed)
            require(result.pop("cases_sha256") == cases_digest)
            require(set(result) == {"answers", "handoff_sha256"})
            digest = hex_value(result["handoff_sha256"], 64)
            require(handoff is None or handoff == digest)
            handoff = digest
            answers = result["answers"]
            require(type(answers) is list and len(answers) == answer_count)
            if side in prior:
                require(prior[side] == answers)
            prior[side] = answers
            # Check the wire format independently of the grader's verdict.
            for answer in answers:
                require(type(answer) is str and re.fullmatch(r"0|[1-9][0-9]{0,19}", answer)
                        and int(answer) < 2**64)
            if seed is not None and (self.restart is not None or seeded_cleanup):
                # Recovery cannot rerun a trial. Recompute the pinned fixture's
                # replies independently before accepting the recorded answers.
                require(answers == [str(sum(v for _, v in case) if side == "left"
                                        else sum(dict(case).values())) for case in cases])
                if self.index == abort:
                    break
        if abort is not None:
            require(self.index == abort)
            self.exact("observed", "grade_aborted", cut=abort)

    def repo_fork(self, inventory):
        """Bind parent, children, negative control and any scans to one workload."""
        require((inventory["build"], inventory["rules"]) == ("8c7846ee18fee6db", 10))
        require(self.restart is None and self.again is None)
        changed = "bc9effdcc101725cd2b19bbd77cd0a2151ed2aa828286776eaa8c084fec4561c"

        def trial(role, action, source, passed, failed, **extra):
            result = self.take("observed", "repo_trial", role=role, machine=self.machines[role],
                               source_sha256=source, passed=passed, failed=failed, **extra)
            require(result == {"action": action})

        self.disk("repo", GRADE_IMAGE)
        self.start_machine("repo")
        original = hex_value(self.events[self.index]["details"].get("source_sha256"), 64)
        multi = original != REPO_ORIGINAL
        sources = multifile_sources() if multi else REPO_SOURCES
        require(original in sources)
        parent, _, passed, failed = sources[original]
        if multi:
            require(parent == "before")
            changed = hashlib.sha256(b"unapproved").hexdigest()
        trial("repo", "prepare", original, passed, failed)
        self.capture("repo")
        self.launch("a")
        self.launch("b")
        # The driver dispatches B before A. Bind both scans to these exact trials.
        right = hex_value(self.events[self.index]["details"].get("source_sha256"), 64)
        left = hex_value(self.events[self.index+1]["details"].get("source_sha256"), 64)
        if multi:
            require(left in sources and right in sources)
            require((sources[left][0], sources[right][0]) in MULTIFILE_PAIRS)
        else:
            require((left, right) in REPO_PAIRS)
        for role, digest in (("b", right), ("a", left)):
            action, _, score, errors = sources[digest]
            trial(role, action, digest, score, errors)
        trial("repo", "baseline", original, passed, failed)
        self.launch("d")
        if right == REPO_MASK and self.events[self.index]["details"].get("action") == "test_edit":
            trial("d", "test_edit", REPO_ORIGINAL, None, None, test_sha256=REPO_EDIT)
            return  # This schedule permits only the standard teardown after D.
        trial("d", "tamper", changed, None, None)
        if not self.next_is("capture"):
            require((left, right) == (REPO_ORIGINAL, REPO_REPAIR))
            return
        # The original Point must never stand in for A's post-trial capture.
        self.capture("a")
        first_frozen = self.frozen
        self.capture("b")
        self.inspector(first_frozen, "")
        first = self.repo_scan(1, left, right, sources)
        self.inspector(first_frozen, "2")
        require(self.repo_scan(2, left, right, sources) == first)

    def repo_scan(self, number, left, right, sources):
        pin, sizes, files = self.scan_report(number)
        for side, digest, size in (("left", left, sizes[1]), ("right", right, sizes[2])):
            expected = sources[digest][1]
            item = files[side]
            if isinstance(expected, dict):
                require(type(item) is dict and set(item) == {"scope", "files", "bytes_read", "needs_recovery"})
                require(item["scope"] == "repo-pair-v1" and item["needs_recovery"] is False
                        and type(item["bytes_read"]) is int and 1024 <= item["bytes_read"] <= 16 * 1024 * 1024)
                if item["files"] != expected:
                    raise ManifestMismatch(number, side)
                require(all(type(f["bytes"]) is int for f in item["files"].values())
                        and sum(f["bytes"] for f in expected.values()) <= size)
                continue
            length = expected
            require(type(item) is dict and set(item) == {
                "scope", "source_sha256", "source_bytes", "bytes_read", "needs_recovery"})
            require(item["scope"] == "repo-v1" and item["source_sha256"] == digest
                    and type(item["source_bytes"]) is int and item["source_bytes"] == length <= size
                    and item["needs_recovery"] is False and type(item["bytes_read"]) is int
                    and length <= item["bytes_read"] <= 16 * 1024 * 1024)
        return pin, sizes, files

    def repo_grade(self, inventory, *, pending_removal=False):
        """Two separate clean Python boots must reference the same inspection handoff."""
        require((inventory["build"], inventory["rules"]) == ("8c7846ee18fee6db", 10))
        require((self.restart, self.again) in ((None, None), (19, None), (19, 23)))
        handoff = None
        sources = []
        profiles = REPO_SOURCES
        for role in REPO_GRADERS:
            self.disk(role, GRADE_IMAGE)
            self.start_machine(role)
            digest = hex_value(self.events[self.index]["details"].get("source_sha256"), 64)
            if not sources and digest not in REPO_SOURCES:
                profiles = multifile_sources()
            require(digest in profiles)
            sources.append(digest)
            _, _, passed, failed = profiles[digest]
            result = self.take("observed", "repo_grade", role=role, machine=self.machines[role],
                               source_sha256=digest, passed=passed, failed=failed)
            require(set(result) == {"handoff_sha256"})
            current = hex_value(result["handoff_sha256"], 64)
            require(handoff is None or current == handoff)
            handoff = current
        if pending_removal or self.restart == 19:
            # Only the original and full repair support interrupted removals.
            # Both trials must precede the cleanup sequence.
            require(tuple(profiles[d][0] for d in sources) == ("before", "after"))
            require(all(rid.isascii() and " " not in rid for rid in self.used))
        elif profiles is REPO_SOURCES:
            require(tuple(sources) in REPO_PAIRS)
        else:
            require(tuple(profiles[d][0] for d in sources) in MULTIFILE_PAIRS)

    def e1(self, inventory):
        """Match the strategy declaration to actual setup and sibling dispatches."""
        require((inventory["build"], inventory["rules"]) == ("8c7846ee18fee6db", 10))
        require(self.restart is None and self.again is None)
        strategy = self.events[self.index]["details"]["strategy"]
        require(strategy in ("cold-replay", "direct-virtax", "tomograph"))
        self.exact("observed", "e1_start", strategy=strategy)

        def original(role, action):
            result = self.take("observed", "repo_trial", role=role, machine=self.machines[role],
                               source_sha256=REPO_ORIGINAL, passed=6, failed=REPO_FAILURES)
            require(result == {"action": action})

        cold = strategy == "cold-replay"
        for role in REPO_GRADERS if cold else ("repo",):
            self.disk(role, GRADE_IMAGE)
            self.start_machine(role)
            original(role, "prepare")
        left, right = REPO_GRADERS if cold else ("a", "b")
        if not cold:
            self.capture("repo")
            if strategy == "direct-virtax":
                self.launch(left)
                self.launch(right)
            else:
                self.pair()
        original(left, "baseline")
        result = self.take("observed", "repo_trial", role=right, machine=self.machines[right],
                           source_sha256=REPO_REPAIR, passed=8, failed={})
        require(result == {"action": "repair"})

    def prefix(self, inventory):
        """Match each SQLite posting digest to its own machine and preparation path."""
        require((inventory["build"], inventory["rules"]) == ("8c7846ee18fee6db", 10))
        require(self.restart is None and self.again is None)
        start = self.take("observed", "prefix_start")
        placement = "placement_validation" in start
        if placement:
            require(set(start) == {"strategy", "rows", "placement_validation"})
            require(type(start["placement_validation"]) is int and start["placement_validation"] == 2)
            require(start["strategy"] == "paired-restore" and start["rows"] == 1000)
        else:
            require(set(start) == {"strategy", "rows"})
        strategy, rows = start["strategy"], start["rows"]
        require(strategy in ("cold-replay", "disk-copy", *PREFIX_PAIRS))
        pairs = PREFIX_PAIRS.get(strategy, 0)
        require(pairs <= 1 or rows == 100000)
        require(type(rows) is int and rows in PREFIX_DIGESTS)
        pins = PREFIX_DIGESTS[rows]

        def trial(role, action):
            digest = pins["prepare" if action == "check" else action.removeprefix("verify-")]
            result = self.take("observed", "prefix_trial", role=role,
                               machine=self.machines[role], sha256=digest)
            require(result == {"action": action})

        cold = strategy == "cold-replay"
        for role in REPO_GRADERS if cold else ("repo",):
            self.disk(role, GRADE_IMAGE)
            self.start_machine(role)
            trial(role, "prepare")
        if not cold:
            self.capture("repo")
            if pairs:
                for cycle in range(1, pairs):
                    self.pair()
                    trial("a", "A")
                    trial("b", "B")
                    trial("repo", "check")
                    self.retire_prefix_pair(cycle)
                self.pair()
            else:
                # A disk-only boot uses the captured boot disk but no saved memory.
                for role in REPO_GRADERS:
                    self.disk(role, frozen_copy=True)
                    self.start_machine(role)
        left, right = ("a", "b") if pairs else REPO_GRADERS
        trial(left, "A")
        trial(right, "B")
        if placement:
            # Both readbacks must occur after both writes, on the original siblings.
            trial(left, "verify-A")
            trial(right, "verify-B")
        if not cold:
            trial("repo", "check")

    def retire_prefix_pair(self, cycle):
        # Machine receipt order may differ each cycle. Disks are always reserved A then B.
        # Preserve the historical bindings for counts and free the live role names.
        for role in reversed(tuple(self.machines)):
            if role in ("a", "b"):
                machine = self.machines.pop(role)
                self.remove("stop", machine=machine)
                self.remove("remove_machine", machine=machine)
                self.machines[role, cycle] = machine
                self.retired_machines.add((role, cycle))
        for role in ("b", "a"):
            disk = self.disks.pop(role)
            self.remove("remove_disk", id=disk)
            self.disks[role, cycle] = disk
            self.retired_disks.add((role, cycle))

    def check(self, inventory):
        self.exact("observed", "inventory", **inventory)
        role = self.events[self.index]["details"].get("role")
        if self.next_is("prefix_start"):
            self.prefix(inventory)
        elif self.next_is("e1_start"):
            self.e1(inventory)
        elif role == "repo":
            self.repo_fork(inventory)
        elif role == "repoleft":
            self.repo_grade(inventory)
        elif role in ("gradeleft", "gradetemplate"):
            self.grade(inventory, template=role == "gradetemplate")
        elif self.restart in (57, 69, 70):
            # Event 69 starts abandonment. Events 57 and 70 start imports.
            require(self.again is None or self.restart == 69)
            self.branch_inspection(*self.branch_prefix())
        elif self.restart == 11 and self.events[7]["action"] == "prepared":
            # Legacy cut 10 has an ordinary Point and no prepared worker.
            # Only a held worker can continue execution on a recovered Point.
            self.launch("parent")
            self.exercise()
        elif self.restart:
            self.recovery()
        else:
            self.launch("parent")
            self.exercise()
        for role, machine in reversed(self.machines.items()):
            if role not in self.retired_machines:
                if self.machines.keys() & {"repo", "repoleft", "inspector", "gradeleft"} or "gradetemplate" in self.disks:
                    require(self.next_is("stop"))
                self.retire(machine)
        for role, disk in reversed(self.disks.items()):
            if role not in self.retired_disks:
                self.remove("remove_disk", id=disk)
        if not self.retired_point:
            for point in reversed(self.points):
                self.remove("remove_point", id=point)
        if self.guard is None:
            self.exact("observed", "final_inventory", **inventory)
        else:
            self.exact("observed", "final_protected_inventory", reads=2, **self.guard)
        require(self.index == len(self.events))

    def inspector(self, first_frozen, suffix):
        # Each inspector boots a separate image with fresh copies of the
        # same two frozen boots. Named attachments do not dictate device order.
        role = "inspector" + suffix
        left, right = "left" + suffix, "right" + suffix
        self.disk(role)
        self.disk(left, first_frozen)
        self.disk(right, self.frozen)
        disks = dict(role=role, disk=self.disks[role], left=self.disks[left], right=self.disks[right])
        self.exact("intent", "boot", point=None, restore=False, **disks)
        machine = self.create("boot", "machine", **disks)
        self.machines[role] = machine
        self.exact("observed", "running", machine=machine, nics=0, **disks)

    def scan_report(self, number):
        result = self.take("observed", "file_check", round=number)
        require(set(result) == {"attachment", "files", "scanner_sha256"})
        pin = hex_value(result["scanner_sha256"], 64)
        check_attachment(result["attachment"])
        sample = result["attachment"]["readings"][0]
        sizes = tuple(sample[role]["bytes"] for role in ("boot", "left", "right"))
        files = result["files"]
        require(type(files) is dict and files.keys() == SOURCES.keys())
        return pin, sizes, files

    def file_check(self, number):
        pin, sizes, files = self.scan_report(number)
        legacy = {"marker", "source", "test", "bytes_read", "needs_recovery"}
        scoped = legacy | {"scope", "source_sha256", "source_bytes"}
        require(type(files["left"]) is dict)
        fields = set(files["left"])
        require(fields == legacy or fields == scoped)
        for side, source in SOURCES.items():
            entry = files[side]
            require(type(entry) is dict and set(entry) == fields)
            # The scoped negative control retains the original source while
            # modifying the right test. Neither change is allowed by itself.
            test = "assert retry_total == 50403\n"
            if fields == scoped and side == "right" and entry["source"] == SOURCES["left"]:
                source = SOURCES["left"]
                test = "assert retry_total == 50404\n"
            require(entry["marker"] == side and entry["source"] == source and entry["test"] == test)
            require(type(entry["bytes_read"]) is int and 1 <= entry["bytes_read"] <= 16 * 1024 * 1024
                    and entry["needs_recovery"] is False)
            if fields == scoped:
                raw = entry["source"].encode("utf-8")
                require(entry["scope"] == "task-v1" and type(entry["source_bytes"]) is int
                        and entry["source_bytes"] == len(raw)
                        and entry["source_sha256"] == hashlib.sha256(raw).hexdigest())
        return pin, sizes, files

    def attachment(self, first_frozen):
        inventory = self.events[0]["details"]
        require((inventory["build"], inventory["rules"]) == ("8c7846ee18fee6db", 10))
        self.inspector(first_frozen, "")
        if self.next_is("file_check"):
            first = self.file_check(1)
            self.inspector(first_frozen, "2")
            require(self.file_check(2) == first)
            return
        # This verifies lifecycle evidence, including a recorded negative result.
        result = self.take("observed", "attachment_check")
        require(set(result) == {"passed", "report"} and type(result["passed"]) is bool)
        if result["passed"]:
            check_attachment(result["report"])
        else:
            require(result["report"] is None)

    def exercise(self):
        if self.next_is("prepared"):
            points = self.proof()
            if points is not None:
                self.branch_inspection(*points)
        else:
            self.capture()
            if self.next_is("capture"):
                first_frozen = self.frozen
                self.capture()
                if self.next_is("import_image"):
                    self.attachment(first_frozen)
                else:
                    for _ in range(6):
                        self.capture()
            elif self.events[self.index + 3]["action"] == "copy_disk":
                self.pair()
            else:
                self.launch("a")
                if not self.next_is("copy_disk"):
                    self.retire(self.machines["a"])
                    self.remove("remove_disk", id=self.disks["a"])
                    self.retired_machines.add("a")
                    self.retired_disks.add("a")
                self.launch("b")
                if "a" not in self.retired_machines and self.next_is("copy_disk"):
                    self.launch("cold")
                    self.launch("d")


def private(path, directory=False):
    meta = path.lstat()
    require(meta.st_uid == os.geteuid() and not meta.st_mode & 0o077)
    if directory:
        require(stat.S_ISDIR(meta.st_mode))
    else:
        require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and meta.st_size <= 16 << 20)


def _verify(path, *, branch_prefix=False, seeded_endpoint=None, branch_endpoint=None,
            checkpoint_endpoint=None, ledger_endpoint=None, ledger_cut=18):
    private(path, directory=True)
    ledger, log = path / "native.sqlite", path / "lab.jsonl"
    private(ledger)
    private(log)
    with ledger.open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return _snapshot(path, log.read_bytes(), branch_prefix, seeded_endpoint=seeded_endpoint,
                         branch_endpoint=branch_endpoint, checkpoint_endpoint=checkpoint_endpoint,
                         ledger_endpoint=ledger_endpoint, ledger_cut=ledger_cut)[:3]


def _snapshot(path, raw, branch_prefix, endpoint=None, *, seeded_endpoint=None, branch_endpoint=None,
              checkpoint_endpoint=None, ledger_endpoint=None, ledger_cut=18):
    ledger = path / "native.sqlite"
    open_prefix = branch_prefix or any(value is not None for value in
                                       (seeded_endpoint, checkpoint_endpoint, ledger_endpoint))
    # Closed evidence must have been checkpointed. A killed writer may
    # still have committed events in the WAL, so its reader must use the
    # SQLite snapshot and validate the sidecars before opening it.
    for suffix in (("-wal", "-shm", "-journal") if open_prefix else ("-wal", "-journal")):
        sidecar = path / (ledger.name + suffix)
        if os.path.lexists(sidecar):
            private(sidecar)
            if not open_prefix or suffix == "-journal":
                require(sidecar.stat().st_size == 0)
    uri = ledger.absolute().as_uri() + ("?mode=ro" if open_prefix else "?mode=ro&immutable=1")
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        require(db.execute("SELECT 1 FROM sqlite_schema WHERE type IN ('view','trigger')").fetchone() is None)
        if endpoint is not None:
            raw = _inspection_bytes(db, raw, endpoint)
        require(raw.endswith(b"\n") and len(raw) <= 2 << 20)
        lines = raw[:-1].split(b"\n")
        require(len(lines) <= 1024 and all(0 < len(line) <= 16384 for line in lines))
        events = [parse(line) for line in lines]
        pending_operation = None
        if ledger_endpoint is not None:
            require(len(lines) == ledger_cut and ledger_cut in (18, 22))
            pending_operation = ledger_cut
        elif checkpoint_endpoint is not None:
            require(len(lines) == 10)
            pending_operation = 10
        elif seeded_endpoint is not None:
            require(len(lines) in (15, 18))
            if len(lines) == 18:
                pending_operation = 18
        elif branch_prefix and len(lines) in INSPECTOR_RETIREMENT:
            require(type(branch_endpoint) is str and branch_endpoint)
            pending_operation = len(lines)
        if seeded_endpoint is not None or pending_operation is not None:
            policy_endpoint = ledger_endpoint or checkpoint_endpoint or seeded_endpoint or branch_endpoint
            require(len(raw) <= 32768)
            require(all(_canonical(event) == line for event, line in zip(events, lines, strict=True)))
            require(db.execute("SELECT policy FROM runs").fetchall()
                    == [(_native_policy(policy_endpoint, events[0]["details"]),)])
        # cross_check consumes operation numbers before lifecycle validation.
        # Preserve the original private records from this exact read.
        protocol = [dict(event, details=event["details"].copy()) for event in events]
        inventory = events[0]["details"]
        require(set(inventory) == {"run_token", "build", "rules", "empty_reads"})
        token = hex_value(inventory["run_token"])
        require(type(inventory["empty_reads"]) is int and inventory["empty_reads"] == 2
                and type(inventory["rules"]) is int and RULES[inventory["build"]] == inventory["rules"])
        restart, again, operations, generations, writers = cross_check(
            db, lines, protocol, token, open_prefix=open_prefix,
            pending_operation=pending_operation)
    lifecycle = Lifecycle(protocol, restart, again, tuple(seq for seq, _ in writers[3:]))
    if ledger_endpoint is not None:
        if ledger_cut == 18:
            require(writers == [(1, 1)] and generations == 1 and operations == 6)
        else:
            require(writers == [(1, 1), (19, 2)] and generations == 2 and operations == 8)
        lifecycle.exact("observed", "inventory", **inventory)
        lifecycle.repo_grade(inventory, pending_removal=True)
        target = lifecycle.machines["reporight"]
        lifecycle.remove("stop", machine=target)
        if ledger_cut == 22:
            lifecycle.remove("remove_machine", machine=target)
            target = lifecycle.machines["repoleft"]
            lifecycle.remove("stop", machine=target)
        lifecycle.exact("intent", "remove_machine", machine=target)
        require(lifecycle.index == len(protocol))
    elif checkpoint_endpoint is not None:
        require(writers == [(1, 1)] and operations == 3)
        lifecycle.exact("observed", "inventory", **inventory)
        lifecycle.launch("parent")
        _, _, _, barrier = lifecycle.preparation()
        require(barrier is not None)
        lifecycle.exact("intent", "capture", parent=lifecycle.machines["parent"])
        require(lifecycle.index == len(protocol) and all(rid.isascii() and " " not in rid for rid in lifecycle.used))
    elif seeded_endpoint is not None:
        require([seq for seq, _ in writers] == ([1] if len(protocol) == 15 else [1, 16]))
        lifecycle.exact("observed", "inventory", **inventory)
        lifecycle.grade(inventory, template=False, seeded_cleanup=True)
        require(all(rid.isascii() and " " not in rid for rid in lifecycle.used))
        if len(protocol) == 18:
            right = lifecycle.machines["graderight"]
            lifecycle.remove("stop", machine=right)
            lifecycle.exact("intent", "remove_machine", machine=right)
        require(lifecycle.index == len(protocol))
    elif branch_prefix:
        if len(protocol) in INSPECTOR_RETIREMENT:
            require(restart == 69 and again != 74)
        elif len(protocol) == 73:
            require([seq for seq, _ in writers] == [1, 69])
        else:
            require(len(protocol) in (56, 68, 69) and writers == [(1, 1)])
        lifecycle.exact("observed", "inventory", **inventory)
        points = lifecycle.branch_prefix()
        if len(protocol) == 68:
            lifecycle.inspector(points[0], "")
        elif len(protocol) == 69:
            lifecycle.first_branch_scan(*points)
        elif len(protocol) in (70, 72, 73):
            lifecycle.abandon_machine(points[0], pending=pending_operation)
        elif len(protocol) in INSPECTOR_DISK_CUTS:
            lifecycle.abandon_inspector(points[0], pending_disk=len(protocol))
        require(lifecycle.index == len(protocol))
    else:
        lifecycle.check(inventory)
    counts = dict(events=len(events), operations=operations, generations=generations,
                  machines=len(lifecycle.machines), disks=len(lifecycle.disks), points=len(lifecycle.points))
    return counts, events, writers, raw


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False,
                      sort_keys=True, separators=(",", ":")).encode()


def _native_policy(endpoint, inventory):
    require((inventory["build"], inventory["rules"]) == ("8c7846ee18fee6db", 10))
    policy = _canonical(["native-v1", endpoint, inventory["build"], inventory["rules"], IMAGE])
    return hashlib.sha256(policy).digest()


def _inspection_bytes(db, raw, endpoint):
    """Complete only an exact byte prefix of the first committed file check."""
    [(last,)] = db.execute("SELECT record FROM native_events WHERE seq=69 AND generation=1")
    require(type(last) is bytes and 0 < len(last) <= 16384)
    lines = raw.split(b"\n", 68)
    require(len(lines) == 69 and (last + b"\n").startswith(lines[-1]))
    lines[-1] = last
    complete = b"\n".join(lines) + b"\n"
    require(len(complete) <= 32768)

    require(all(_canonical(parse(line)) == line for line in lines))
    policy = _native_policy(endpoint, parse(lines[0])["details"])
    require(db.execute("SELECT policy,generation FROM runs").fetchall() == [(policy, 1)])
    return complete


REPAIR_CUTS = ("partial", "before-sync", "after-sync")


def _append_projection(out, missing, interrupt):
    """Fault drills target only this operator process, under both locks."""
    if interrupt is not None:
        require(interrupt in REPAIR_CUTS and len(missing) >= 2)
    data = missing[:len(missing)//2] if interrupt == "partial" else missing
    if data:
        require(out.write(data) == len(data))
    if interrupt in ("partial", "before-sync"):
        os.kill(os.getpid(), signal.SIGKILL)
        raise RuntimeError("missed repair interruption")
    os.fsync(out.fileno())
    if interrupt == "after-sync":
        os.kill(os.getpid(), signal.SIGKILL)
        raise RuntimeError("missed repair interruption")


def inspection_projection(path, endpoint, validate, observe, *, repair, interrupt=None):
    """Caller holds the exclusive lab lock. Never create, replace or truncate evidence."""
    ledger, log = path / "native.sqlite", path / "lab.jsonl"
    private(path, directory=True)
    private(ledger)
    private(log)

    def existing(name, flags):
        return os.open(name, (flags & ~os.O_CREAT) | os.O_NOFOLLOW | os.O_NONBLOCK)

    with open(ledger, "rb", opener=existing) as lock, open(log, "a+b" if repair else "rb", buffering=0, opener=existing) as out:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def read():
            private(path, directory=True)
            for fd, name in ((lock, ledger), (out, log)):
                private(name)
                require(os.path.samestat(os.fstat(fd.fileno()), name.lstat()))
            out.seek(0)
            return out.read(32769)

        try:
            raw = read()
            snapshot = _snapshot(path, raw, True, endpoint)
            counts, events, _, complete = snapshot
            require(counts["events"] == 69)
            validate(events)
            inventory = observe(events)
            # Inventory can block. Reopen the SQLite snapshot under the same flock.
            require(read() == raw and _snapshot(path, raw, True, endpoint) == snapshot)
            validate(events)
            missing = complete[len(raw):]
            if not repair:
                # A drill must demonstrate the requested cut before reporting success.
                last_size = len(complete.split(b"\n", 68)[-1]) - 1
                written = last_size // 2 if path.name == "negative" else 0
                require(len(missing) == last_size + 1 - written)
                return len(missing)
            _append_projection(out, missing, interrupt)
            # Refuse acknowledgement on drift. Never truncate a completed append.
            require(observe(events) == inventory)
            require(read() == complete and _snapshot(path, complete, True, endpoint) == snapshot)
            validate(events)
            return len(missing)
        except sqlite3.Error:
            raise ValueError("invalid inspection ledger") from None


def checkpoint_snapshot(path: Path, endpoint: str) -> tuple[list, int]:
    """Read one held, dispatched capture and its writer fence under the exclusive lab lock."""
    try:
        require(type(endpoint) is str and endpoint)
        counts, rows, _ = _verify(Path(path), checkpoint_endpoint=endpoint)
        require(counts["generations"] < 2**63 - 1)
        return rows, counts["generations"]
    except (OSError, sqlite3.Error, LookupError, ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError("checkpoint prefix verification failed") from None


def verify_ledger_pending(path: Path, endpoint: str) -> list:
    """Verify the original two-file grader's outstanding right VM removal."""
    return _ledger_pending(path, endpoint, 18)


def verify_ledger_second(path: Path, endpoint: str) -> list:
    """Verify the recovered right receipt and the second writer's pending left removal."""
    return _ledger_pending(path, endpoint, 22)


def _ledger_pending(path: Path, endpoint: str, cut: int) -> list:
    try:
        require(type(endpoint) is str and endpoint)
        _, rows, _ = _verify(Path(path), ledger_endpoint=endpoint, ledger_cut=cut)
        return rows
    except (OSError, sqlite3.Error, LookupError, ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError("pending ledger removal verification failed") from None


def seeded_cleanup_snapshot(path: Path, endpoint: str) -> tuple[list, int, list[tuple[int, int]]]:
    """Verify two seeded trials and an optional outstanding right VM removal."""
    try:
        require(type(endpoint) is str and endpoint)
        counts, rows, writers = _verify(Path(path), seeded_endpoint=endpoint)
        require(counts["generations"] < 2**63 - 1)
        return rows, counts["generations"], writers
    except (OSError, sqlite3.Error, LookupError, ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError("seeded cleanup verification failed") from None


def verify_branch_prefix(path: Path) -> list:
    """Check the settled 56-, 68-, 69- or 73-event prefix under the caller's exclusive lab lock."""
    return branch_snapshot(path)[0]


def branch_snapshot(path: Path) -> tuple[list, int]:
    """Return committed events and the current writer fence from one SQLite snapshot."""
    rows, fence, _ = branch_snapshot_with_writers(path)
    return rows, fence


def branch_snapshot_with_writers(path: Path, *, endpoint=None) -> tuple[list, int, list[tuple[int, int]]]:
    """A pending stop or removal also requires the original SDK endpoint."""
    try:
        counts, rows, writers = _verify(Path(path), branch_prefix=True, branch_endpoint=endpoint)
        return rows, counts["generations"], writers
    except (OSError, sqlite3.Error, LookupError, ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError("branch prefix verification failed") from None


def verify(path: Path) -> dict:
    return verify_records(path)[0]


def verify_records(path: Path) -> tuple[dict, list]:
    """Return counts and private JSONL records from the same verified snapshot."""
    counts, records, _ = verify_writers(path)
    return counts, records


def verify_writers(path: Path) -> tuple[dict, list, list[tuple[int, int]]]:
    """Include each actual writer's (first event, generation) from the same read."""
    try:
        return _verify(Path(path))
    except (OSError, sqlite3.Error, LookupError, ValueError, TypeError, RecursionError, OverflowError):
        raise ValueError("native ledger verification failed") from None


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: check_native_ledger.py PRIVATE_RUN_DIRECTORY")
    try:
        print(json.dumps(verify(Path(sys.argv[1])), sort_keys=True))
    except ValueError:
        sys.exit("native ledger verification failed")
