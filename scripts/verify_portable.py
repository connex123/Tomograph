"""Check Tomograph's redacted 347-event recording using Python 3.10+ alone.

Use --sha256 with an independently obtained file digest. Replay checks internal
consistency, not provenance, host networking, private challenge secrets or the
actual state of a cloud account. Candidate code is compared as data only.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re

WORKER = "b74698cdea521ed7ef3495af0fdd779988a97d51897aa05f7025c8989e2162de"
SCANNER = "ed659b15fdbb2d0cf04c1cc01844453db31ef5a8b23f36a6c73939233732a25a"
IMAGES = {
    "busybox": "docker.io/library/busybox@sha256:aa0fa572d0630601cc88d8f42cd617c4703cef2448bef4a1dbfdcd7c64c39e8a",
    "python": "docker.io/library/python@sha256:139b4d7d7a59d354cc889099e972f4b3e1652b71ee03209024e74c76660d8ac7",
}
SOURCES = {
    "left": "def total(entries):\n    return sum(value for _, value in entries)\n",
    "right": "def total(entries):\n    return sum(dict(entries).values())\n",
}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def encode(value):
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def digest(text):
    return sha256(text.encode()).hexdigest()


def unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs), "duplicate JSON key")
    return result


def cases(seed):
    """Rebuild the batch/seeded-v1 examples with a 32-bit xorshift stream."""
    check(type(seed) is int and 0 < seed <= 0xffffffff, "bad seed")

    def random():
        nonlocal seed
        seed ^= (seed << 13) & 0xffffffff
        seed ^= seed >> 17
        seed ^= (seed << 5) & 0xffffffff
        return seed

    batch = [(i, i) for i in range(1, 318)]
    result = [batch, batch + [(1, 1)], [(11, 7), (3, 7), (11, 7), (2, 0), (3, 7)]]
    for size in (1, 3, 7, 13, 23, 41):
        original = [(i, 1 + random() % 1000) for i in range(1, size + 1)]
        retry = original + [original[random() % size] for _ in original]
        for index in range(len(retry) - 1, 0, -1):
            other = random() % (index + 1)
            retry[index], retry[other] = retry[other], retry[index]
        result.append(retry)
    return result


class Journal:
    """Consume each row once. Names must be fresh even after teardown."""

    def __init__(self, bundle, name):
        self.rows = bundle[name]
        self.name = name
        self.grading = name == "grade"
        self.index = self.elapsed = 0
        self.used = set()
        self.machines, self.disks, self.points, self.copies = [], [], [], []
        check(len(self.rows) == (59 if self.grading else 144), "unexpected journal length")
        self.inventory = self.rows[0]["details"]
        token = self.inventory["run_token"]
        check(re.fullmatch("[0-9a-f]{32}", token), "bad run alias")
        self.read("inventory", build="8c7846ee18fee6db", rules=10, empty_reads=2, run_token=token)

    def read(self, action, stage="observed", *, extra=(), **fields):
        row = self.rows[self.index]
        self.index += 1
        stamp = row["elapsed_us"]
        expected = dict(stage=stage, action=action, elapsed_us=stamp, details=fields)
        if self.index == 11 and not self.grading:
            self.elapsed = 0
            expected["writer_generation"] = 2
        check(type(stamp) is int and self.elapsed <= stamp < 2**53, "invalid writer clock")
        self.elapsed = stamp
        for key in extra:
            fields[key] = row["details"][key]
        if stage != "observed":
            fields["operation"] = self.index - int(stage == "receipt")
        check(encode(row) == encode(expected), f"{self.name} event {self.index} expected {stage} {action}")
        return fields

    def fresh(self, key):
        pattern = "r[0-9]{2}" if self.grading else "[a-f0-9]{64}"
        check(re.fullmatch(pattern, key) and key not in self.used, "invalid or reused alias")
        if self.grading:
            check(key == f"r{len(self.used)+1:02d}", "noncanonical grade alias")
        self.used.add(key)
        return key

    def disk(self, role, source=None):
        pool = "python" if self.grading else "busybox"
        action = "copy_disk" if source is not None else "import_image"
        self.read(action, "intent", role=role, source=source if source else IMAGES[pool])
        disk = self.fresh(self.read(action, "receipt", role=role, extra=["disk"])["disk"])
        self.read("disk_ready", role=role, disk=disk)
        self.disks.append(disk)
        if source is None:
            self.copies.append(dict(role=role, source=pool, disk=disk))
        return disk

    def boot(self, role, disk, point=None, **attached):
        restore = role in ("a", "b", "d")
        action = "restore" if restore else "boot"
        fields = dict(role=role, disk=disk, **attached)
        self.read(action, "intent", point=point, restore=restore, **fields)
        vm = self.fresh(self.read(action, "receipt", extra=["machine"], **fields)["machine"])
        self.read("running", machine=vm, nics=0, **fields)
        self.machines.append(vm)
        return vm

    def capture(self, parent, recovered=False):
        self.read("capture", "intent", parent=parent)
        fields = dict(recovered=True, inventory_reads=2) if recovered else {}
        point = self.fresh(self.read("capture", "receipt", parent=parent, extra=["point"], **fields)["point"])
        self.points.append(point)
        ready = self.read("point_ready", point=point, extra=["frozen_boot"])
        self.fresh(ready["frozen_boot"])
        return ready

    def cleanup(self, keep_template=False):
        def remove(action, **fields):
            self.read(action, "intent", **fields)
            self.read(action, "receipt", **fields)

        while self.machines:
            machine = self.machines.pop()
            remove("stop", machine=machine)
            remove("remove_machine", machine=machine)
        while len(self.disks) > int(keep_template):
            remove("remove_disk", id=self.disks.pop())
        while self.points:
            remove("remove_point", id=self.points.pop())

    def finish(self, bundle):
        self.cleanup()
        self.read("final_inventory", **self.inventory)
        check(self.index == len(self.rows), "trailing events")
        check(self.copies == bundle["copies"][self.name], "wrong source copy receipts")


def recover(j):
    disk = j.disk("parent")
    parent = j.boot("parent", disk)
    marker = j.read("prepared", machine=parent, n=317, extra=["marker"])["marker"]
    check(re.fullmatch("[0-9a-f]{32}", marker), "bad marker")
    barrier = digest(f"tomo-held-v1/{marker}/317/{parent}/{disk}/1/10/{WORKER}")
    ack = dict(status="held", marker=marker, n=317, sum=50403, flushed=True, barrier=barrier)
    j.read("checkpoint_held", machine=parent, boot=disk, worker=WORKER, generation=1,
           capture=10, ack=ack, barrier=barrier)
    snapshot = j.capture(parent, recovered=True)
    point, frozen = snapshot["point"], snapshot["frozen_boot"]
    machines = {}

    def launch(role):
        machine = parent if role == "parent" else j.boot(role, j.disk(role, frozen), point)
        machines[role] = machine
        if role != "cold":
            session = digest(f"tomo-bound-v1/{barrier}/{point}/{frozen}/{role}/{machine}")
            j.read("checkpoint_bound", barrier=barrier, role=role, machine=machine, session=session, **snapshot)

    for role in ("parent", "a", "b", "cold"):
        launch(role)

    # Public answers establish agreement only. The host kept the private questions.
    nonces, replies = set(), {}
    for late, order in enumerate((("parent", "a", "b", "cold", "b"), ("parent", "a", "b", "d", "cold"))):
        nonce = j.rows[j.index]["details"]["nonce"]
        check(re.fullmatch("[0-9a-f]{64}", nonce) and nonce not in nonces, "bad nonce")
        nonces.add(nonce)
        for role in order:
            action = "cold_final" if late and role == "cold" else "query"
            response = j.read(action, machine=machines[role], nonce=nonce, extra=["response"])["response"]
            total = 50403 + int(late and role == "a")
            suffix = "-" + role.upper() if late and role in ("a", "b") else ""
            if role == "cold":
                expected = dict(status="empty", sum=None, digest=None)
            else:
                value = replies.setdefault((nonce, total), response["digest"])
                check(re.fullmatch("[0-9a-f]{64}", value), "bad response digest")
                expected = dict(status="ready", sum=total, digest=value)
            check(encode(response) == encode(dict(expected, marker=marker + suffix, n=317)), "guest state mismatch")
            if not late and role == "cold":
                j.read("write_a", machine=machines["a"])
        if not late:
            j.read("write_b", machine=machines["b"])
            launch("d")
    check(len(nonces | set(replies.values())) == 5, "reused challenge or reply")
    j.witnesses = {marker, j.inventory["run_token"], *nonces}
    check(len(j.witnesses) == 4, "reused witness")
    return machines


def check_devices(report):
    before, after = report["readings"]
    check(encode(before) == encode(after), "attachment changed during scan")
    devices, sizes = set(), []
    for role in ("boot", "left", "right"):
        drive = before[role]
        size, name = drive["bytes"], drive["device"]
        check(re.fullmatch("vd[a-z]", name) and name not in devices, "invalid device")
        devices.add(name)
        check(type(size) is int and 1536 <= size < 2**53 and size % 512 == 0, "invalid drive size")
        if role == "boot":
            check(set(drive) == {"bytes", "device", "mounts"} and type(drive["mounts"]) is int
                  and drive["mounts"] > 0, "unmounted boot drive")
        else:
            sizes.append(size)
            expected = dict(bytes=size, device=name, magic="53ef", mounts=0, writes=0, sectors_written=0)
            check(encode(drive) == encode(expected), "unsafe scan")
    check(set(before) == {"boot", "left", "right"}, "unexpected drive")
    expected = dict(build="8c7846ee18fee6db", rules=10, sdk="0.1.21", schema="tomo.attachment.v1",
                    expected_copy_bytes=sizes, nics=0, readings=[before, after])
    check(encode(expected) == encode(report), "unexpected attachment")


def inspect(j, tamper):
    machines = recover(j)
    j.read("branch_plan", scanner_sha256=SCANNER, worker_sha256=WORKER, tamper=tamper)
    snapshots, copies, expected = {}, {"left": [], "right": []}, {}
    for role, side in (("a", "left"), ("b", "right")):
        source = SOURCES["left" if tamper else side]
        test = "assert retry_total == 50404\n" if tamper and side == "right" else "assert retry_total == 50403\n"
        expected[side] = dict(marker=side, source=source, scope="task-v1", test=test, needs_recovery=False,
                              source_sha256=digest(source), source_bytes=len(source.encode()))
        j.read("branch_ready", machine=machines[role], role=role, side=side,
               source_sha256=digest(source), test_sha256=digest(test))
        snapshots[side] = j.capture(machines[role])

    for number, suffix in enumerate(("", "2"), 1):
        boot = j.disk("inspector" + suffix)
        for side in SOURCES:
            copies[side].append(j.disk(side + suffix, snapshots[side]["frozen_boot"]))
        j.boot("inspector" + suffix, boot, left=copies["left"][-1], right=copies["right"][-1])
        report = j.read("file_check", round=number, scanner_sha256=SCANNER, extra=["files", "attachment"])
        check_devices(report["attachment"])
        for side in SOURCES:
            count = report["files"][side]["bytes_read"]
            check(type(count) is int and 0 < count <= 16 * 1024 * 1024, "bad read count")
            expected[side].setdefault("bytes_read", count)
        check(encode(report["files"]) == encode(expected), "inspector files disagree")
    return snapshots, copies


def handoff(history, snapshots, copies):
    bindings = {}
    for side, source in SOURCES.items():
        path = "/testbed/solution.py"
        candidate = dict(path=path, kind="regular", links=1, source=source, sha256=digest(source))
        scan = dict(baseline_sha256=digest(SOURCES["left"]), coverage=["/testbed", "/opt/deps"],
                    changes=[path] if side == "right" else [], candidate=candidate)
        payload = dict(task="batch/v1", batch_size=317, scan=scan, trial=None)
        bindings[side] = dict(**snapshots[side], copies=copies[side], source_bytes=len(source.encode()),
                              grade_input=payload)
    record = dict(schema="tomo.branch-handoff.v1", scope="task-v1", scanner_sha256=SCANNER,
                  bindings=bindings, history_sha256=history)
    return sha256(encode(record) + b"\n").hexdigest()


def verify(bundle):
    names = ("positive", "negative", "grade")
    check(set(bundle) == {"schema", "seed", "copies", *names} and bundle["schema"] == "tomo.public-pool.v1"
          and set(bundle["copies"]) == set(names), "unexpected schema")
    seed = bundle["seed"]
    examples = cases(seed)
    oracle = [str(sum(dict(rows).values())) for rows in examples]
    baseline = [str(sum(value for _, value in rows)) for rows in examples]
    positive, negative, grade = [Journal(bundle, name) for name in names]
    check(len({j.inventory["run_token"] for j in (positive, negative, grade)}) == 3, "reused run")
    snapshots, copies = inspect(positive, False)
    positive.finish(bundle)
    inspect(negative, True)
    negative.finish(bundle)
    check(positive.witnesses.isdisjoint(negative.witnesses), "reused witness between branches")
    check(positive.used.isdisjoint(negative.used), "reused branch identity")
    history = sha256(encode([positive.rows, negative.rows])).hexdigest()
    request = handoff(history, snapshots, copies)

    template = grade.disk("gradetemplate")
    scores = {}
    for number, order in enumerate((("left", "right"), ("right", "left")), 1):
        for side in order:
            role = f"grade{side}{number}"
            grade.boot(role, grade.disk(role, template))
            answers = baseline if side == "left" else oracle
            grade.read("grade_trial", seed=seed, side=side, uid=65534, isolation=True, round=number,
                       candidate_sha256=digest(SOURCES[side]), cases_sha256=sha256(encode(examples)).hexdigest(),
                       handoff_sha256=request, answers=answers)
            scores[side] = sum(a == b for a, b in zip(answers, oracle, strict=True))
        if number == 1:
            grade.cleanup(keep_template=True)
    grade.finish(bundle)
    return dict(events=sum(len(bundle[k]) for k in names), seed=seed, cases=len(examples),
                original=scores["left"], repair=scores["right"], protected_edit="rejected",
                history_sha256=history, handoff_sha256=request)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--sha256", help="expected SHA-256 of the exact recording bytes")
    args = parser.parse_args()
    try:
        with args.file.open("rb") as stream:
            raw = stream.read(1_048_577)
        check(len(raw) <= 1_048_576, "oversize recording")
        actual = sha256(raw).hexdigest()
        check(args.sha256 is None or actual == args.sha256.lower(), "file digest mismatch")
        result = verify(json.loads(raw.decode(), object_pairs_hook=unique))
    except (ValueError, TypeError, LookupError, RecursionError, OSError, OverflowError) as error:
        parser.exit(1, f"Recording rejected ({error if type(error) is ValueError else 'invalid input'})\n")
    print(json.dumps(dict(result, sha256=actual), sort_keys=True))


if __name__ == "__main__":
    main()
