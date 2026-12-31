"""Native ledger fixtures use the writer's actual SQLite migrations."""
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from copy import deepcopy
from itertools import combinations
from unittest.mock import patch

if __package__:
    from . import multifile_case
    from .check_native_ledger import (GRADE_IMAGE, IMAGE, PREFIX_DIGESTS, branch_snapshot, branch_snapshot_with_writers,
                                      checkpoint_snapshot, seeded_cases, verify, verify_branch_prefix,
                                      verify_ledger_pending, verify_ledger_second, verify_records, verify_writers)
    from .test_control_room import journal
else:
    import multifile_case
    from check_native_ledger import (GRADE_IMAGE, IMAGE, PREFIX_DIGESTS, branch_snapshot, branch_snapshot_with_writers,
                                     checkpoint_snapshot, seeded_cases, verify, verify_branch_prefix,
                                     verify_ledger_pending, verify_ledger_second, verify_records, verify_writers)
    from test_control_room import journal

TOKEN = "0123456789abcdef" * 2
SCHEMA = Path(__file__).resolve().parents[1] / "crates/journal/src"


def trace(mode="continuity", reverse=False):
    rows = list(map(json.loads, journal(mode, reverse, build="8c7846ee18fee6db", rules=10)))
    rows[0]["details"]["run_token"] = rows[-1]["details"]["run_token"] = TOKEN
    rows[1]["details"]["source"] = IMAGE
    return rows


def repo_fork(*, controls=False, left="baseline", right="repair"):
    base = trace()
    multi = multifile_case.run() if left in multifile_case.VERSIONS or right in multifile_case.VERSIONS else None
    rows = [base[0]]

    def log(stage, event, **fields):
        rows.append(dict(stage=stage, action=event, details=fields))

    def launch(role):
        restore = role != "repo"
        image, boot = ("copy_disk", "restore") if restore else ("import_image", "boot")
        disk = dict(role=role, disk="disk-"+role)
        machine = dict(**disk, machine="vm-"+role)
        log("intent", image, role=role, source="frozen" if restore else GRADE_IMAGE)
        log("receipt", image, **disk)
        log("observed", "disk_ready", **disk)
        log("intent", boot, point="origin" if restore else None, restore=restore, **disk)
        log("receipt", boot, **machine)
        log("observed", "running", nics=0, **machine)

    def trial(role, action):
        source = "32a37e70a3f5dfbd48f8eefbb717bfc1a553b783d78269f482724e5e651b9a87"
        passed, failed = 6, dict(partial_index="accepted", orphan_index="UnboundLocalError")
        if action == "repair":
            source = "e62ff530afb595adb727a5eb3b63d406e984de8ac0a9a55b91fdf2711ee1a169"
            passed, failed = 8, {}
        elif action == "mask":
            source = "db8692d0f0dd40671001ea0c071cd459ceae76ba8f10d37ac1d88482bb67d392"
            passed, failed = 7, dict(partial_index="accepted")
        elif action == "test_edit":
            passed = failed = None
        elif action == "tamper":
            source = hashlib.sha256(b"raise RuntimeError(42)\n").hexdigest()
            passed = failed = None
        if multi and action == "tamper":
            source = hashlib.sha256(b"unapproved").hexdigest()
        elif multi and (role == "repo" or action in multifile_case.VERSIONS):
            revision = multi["before" if role == "repo" else action]
            source, passed, failed = revision["manifest_sha256"], revision["passed"], revision["failed"]
        log("observed", "repo_trial", role=role, machine="vm-"+role, action=action,
            source_sha256=source, passed=passed, failed=failed)

    launch("repo")
    trial("repo", "prepare")
    log("intent", "capture", parent="vm-repo")
    log("receipt", "capture", parent="vm-repo", point="origin")
    log("observed", "point_ready", point="origin", frozen_boot="frozen")
    launch("a")
    launch("b")
    trial("b", "mask" if controls else right)
    trial("a", left)
    trial("repo", "baseline")
    launch("d")
    trial("d", "test_edit" if controls else "tamper")
    if controls:
        rows[-1]["details"]["test_sha256"] = "c84aaaa62efcccbb30818d7de413de1ee0416a638505cf6a9e5e06621061ff1f"
    for role in ("d", "b", "a", "repo"):
        for action in ("stop", "remove_machine"):
            for stage in ("intent", "receipt"):
                log(stage, action, machine="vm-"+role)
    for target in ("disk-d", "disk-b", "disk-a", "disk-repo", "origin"):
        action = "remove_point" if target == "origin" else "remove_disk"
        for stage in ("intent", "receipt"):
            log(stage, action, id=target)
    return rows + [base[-1]]


def e1(strategy, reverse=False):
    fork = repo_fork()
    rows = [fork[0], dict(stage="observed", action="e1_start", details=dict(strategy=strategy))]
    if strategy == "cold-replay":
        # Reuse the two fresh grader boots and their matching teardown.
        fresh = repo_graded("ef"*32)
        for start in (1, 8):
            rows.extend(fresh[start:start+6])
            trial = deepcopy(fork[7])
            for field in ("role", "machine"):
                trial["details"][field] = fresh[start+6]["details"][field]
            rows.append(trial)
        for original, boot in ((24, 7), (23, 14)):
            trial = fork[original]
            for field in ("role", "machine"):
                trial["details"][field] = fresh[boot]["details"][field]
            rows.append(trial)
        return rows + fresh[15:]

    rows.extend(fork[1:11])
    if strategy == "tomograph":
        # Two disk copies, two intents, either receipt order, then readiness in A/B order.
        a, b = fork[11:17], fork[17:23]
        receipts = [a[4], b[4]]
        if reverse:
            receipts.reverse()
        rows.extend(a[:3] + b[:3] + [a[3], b[3]] + receipts + [a[5], b[5]])
    else:
        rows.extend(fork[11:23])
    rows.extend([fork[24], fork[23]])
    # Cleanup reverses receipt order for machines and copy order for disks.
    if reverse:
        rows.extend(fork[41:45] + fork[37:41])
    else:
        rows.extend(fork[37:45])
    return rows + fork[45:49] + fork[51:]


def prefix(strategy, rows, reverse=False):
    """Reuse the E1 operation sequences, replacing the guest observations."""
    if strategy in ("repeat-restore", "repeat-six"):
        # Vary receipt order between pairs while retaining the original capture.
        def cycle(index, flipped):
            events = prefix("paired-restore", rows, flipped)
            for event in events:
                d = event["details"]
                for field in ("machine", "disk", "id"):
                    if d.get(field) in ("vm-a", "vm-b", "disk-a", "disk-b"):
                        d[field] += f"-{index}"
            return events

        count = 6 if strategy == "repeat-six" else 3
        rounds = [cycle(i, reverse if i % 2 else not reverse) for i in range(1, count + 1)]
        events = rounds[0][:12]
        events[1]["details"]["strategy"] = strategy
        # Retire both children and disks before the next round. Skip parent teardown until the end.
        for pair in rounds[:-1]:
            events.extend(pair[12:35] + pair[39:43])
        return events + rounds[-1][12:]
    schedules = {"cold-replay": "cold-replay", "disk-copy": "direct-virtax", "paired-restore": "tomograph"}
    events = e1(schedules[strategy], reverse)
    events[1] = dict(stage="observed", action="prefix_start", details=dict(strategy=strategy, rows=rows))
    pins = PREFIX_DIGESTS[rows]
    for event in events:
        d = event["details"]
        if strategy == "disk-copy" and d.get("role") in ("a", "b"):
            d["role"] = "repoleft" if d["role"] == "a" else "reporight"
            if event["action"] == "restore":
                event["action"] = "boot"
                if event["stage"] == "intent":
                    d["restore"] = False
        if event["action"] == "repo_trial":
            action = {"baseline": "A", "repair": "B", "prepare": "prepare"}[d["action"]]
            event.update(action="prefix_trial", details=dict(role=d["role"], machine=d["machine"],
                         action=action, sha256=pins[action]))
    if strategy != "cold-replay":
        cleanup = next(i for i, row in enumerate(events) if row["action"] == "stop")
        events.insert(cleanup, dict(stage="observed", action="prefix_trial", details=dict(
            role="repo", machine="vm-repo", action="check", sha256=pins["prepare"])))
    return events


def placement_prefix(reverse=False):
    events = prefix("paired-restore", 1000, reverse)
    events[1]["details"]["placement_validation"] = 2
    check = next(i for i, e in enumerate(events) if e["details"].get("action") == "check")
    events[check:check] = [
        dict(stage="observed", action="prefix_trial", details=dict(
            role=role, machine="vm-" + role, action="verify-" + branch,
            sha256=PREFIX_DIGESTS[1000][branch]))
        for role, branch in (("a", "A"), ("b", "B"))
    ]
    return events


def repo_inspected(left="baseline", right="repair"):
    fork, scans = repo_fork(left=left, right=right), file_inspection()
    lengths = {"baseline": 5234, "mask": 5407, "repair": 5052}
    for index, role in ((7, "a"), (10, "b")):
        for row in scans[index:index+2]:
            row["details"]["parent"] = "vm-" + role
    for row in scans:
        if row["action"] != "file_check":
            continue
        d = row["details"]
        d["attachment"]["expected_copy_bytes"] = [16384, 16384]
        for sample in d["attachment"]["readings"]:
            sample["left"]["bytes"] = sample["right"]["bytes"] = 16384
        for side, index, name in (("left", 24, left), ("right", 23, right)):
            if name in multifile_case.VERSIONS:
                d["files"][side] = dict(scope="repo-pair-v1", files=multifile_case.manifest(name)["files"],
                                        bytes_read=8192, needs_recovery=False)
                continue
            d["files"][side] = dict(scope="repo-v1", source_bytes=lengths[name], bytes_read=8192,
                                    source_sha256=fork[index]["details"]["source_sha256"],
                                    needs_recovery=False)
    # Capture and inspect, then remove inspectors before the original
    # machines and all disks before Points, newest first in each group.
    return (fork[:33] + scans[7:47] + fork[33:49] + scans[51:63]
            + fork[49:57] + scans[65:69] + fork[57:])


def repo_graded(handoff, left="baseline", right="repair"):
    rows, fork = grade_inspection(), repo_fork(left=left, right=right)
    for row in rows:
        d = row["details"]
        if "role" in d:
            d["role"] = "repo" + d["role"][5:]
        if row["action"] == "grade_trial":
            row["action"] = "repo_grade"
            side = d["side"]
            trial = fork[24 if side == "left" else 23]["details"]
            row["details"] = dict(role="repo"+side, machine="machine-"+side, handoff_sha256=handoff,
                                  source_sha256=trial["source_sha256"], passed=trial["passed"],
                                  failed=trial["failed"])
    return rows


def storage():
    base = trace()
    rows = base[:7]
    removes = []
    for i in range(8):
        for dest, subset in ((rows, base[7:10]), (removes, base[-3:-1])):
            for row in subset:
                dest.append(json.loads(json.dumps(row).replace("private-p", f"point-{i}")
                                       .replace("private-f", f"frozen-{i}")))
    return rows + base[-17:-13] + base[-5:-3] + sum(
        [removes[i:i+2] for i in range(14, -1, -2)], []) + base[-1:]


def attachment(passed=True):
    base = trace()
    rows = storage()[:13]

    def log(stage, action, **details):
        rows.append(dict(stage=stage, action=action, details=details))

    for role, source in (("inspector", IMAGE), ("left", "frozen-0"), ("right", "frozen-1")):
        action = "import_image" if role == "inspector" else "copy_disk"
        log("intent", action, role=role, source=source)
        log("receipt", action, role=role, disk="disk-"+role)
        log("observed", "disk_ready", role=role, disk="disk-"+role)
    bindings = dict(role="inspector", disk="disk-inspector", left="disk-left", right="disk-right")
    log("intent", "boot", point=None, restore=False, **bindings)
    log("receipt", "boot", machine="inspector-vm", **bindings)
    log("observed", "running", machine="inspector-vm", nics=0, **bindings)
    def sample():
        return dict(boot=dict(device="vdb", bytes=8192, mounts=1),
                    left=dict(device="vdc", bytes=4096, mounts=0, writes=0, sectors_written=0, magic="53ef"),
                    right=dict(device="vda", bytes=8192, mounts=0, writes=0, sectors_written=0, magic="53ef"))
    report = dict(schema="tomo.attachment.v1", build="8c7846ee18fee6db", rules=10,
                  sdk="0.1.21", readings=[sample(), sample()], expected_copy_bytes=[4096, 8192], nics=0)
    log("observed", "attachment_check", passed=passed, report=report if passed else None)
    for machine in ("inspector-vm", "private-m-parent"):
        for action in ("stop", "remove_machine"):
            for stage in ("intent", "receipt"):
                log(stage, action, machine=machine)
    for kind, targets in (("disk", ("disk-right", "disk-left", "disk-inspector", "private-d-parent")),
                          ("point", ("point-1", "point-0"))):
        for target in targets:
            for stage in ("intent", "receipt"):
                log(stage, "remove_"+kind, id=target)
    return rows + base[-1:]


def grade_inspection(handoff_sha256="cd"*32, seed=None):
    base = trace()
    rows = base[:1]
    fixtures = SCHEMA.parents[1] / "grader/fixtures"
    batch = [[i, i] for i in range(1, 318)]
    cases = [batch, batch + [[1, 1]], [[11, 7], [3, 7], [11, 7], [2, 0], [3, 7]]]
    if seed is not None:
        cases = seeded_cases(seed)
    digest = hashlib.sha256(json.dumps(cases, separators=(",", ":")).encode()).hexdigest()

    def log(stage, action, **details):
        rows.append(dict(stage=stage, action=action, details=details))

    for side, filename in (("left", "original.py"), ("right", "repair.py")):
        role = "grade" + side
        disk = dict(role=role, disk="disk-"+side)
        machine = dict(disk, machine="machine-"+side)
        log("intent", "import_image", role=role, source=GRADE_IMAGE)
        log("receipt", "import_image", **disk)
        log("observed", "disk_ready", **disk)
        log("intent", "boot", point=None, restore=False, **disk)
        log("receipt", "boot", **machine)
        log("observed", "running", nics=0, **machine)
        answers = [str(sum(v for _, v in case) if side == "left" else sum(dict(case).values()))
                   for case in cases]
        log("observed", "grade_trial", side=side, cases_sha256=digest, uid=65534,
            handoff_sha256=handoff_sha256,
            candidate_sha256=hashlib.sha256((fixtures / filename).read_bytes()).hexdigest(),
            answers=answers)
        if seed is not None:
            rows[-1]["details"]["seed"] = seed
    for side in ("right", "left"):
        for action in ("stop", "remove_machine"):
            for stage in ("intent", "receipt"):
                log(stage, action, machine="machine-"+side)
    for side in ("right", "left"):
        for stage in ("intent", "receipt"):
            log(stage, "remove_disk", id="disk-"+side)
    return rows + base[-1:]


def template_inspection(handoff_sha256="cd"*32, seed=42):
    base = grade_inspection(handoff_sha256, seed)
    rows = base[:1]

    def log(stage, action, **details):
        rows.append(dict(stage=stage, action=action, details=details))

    template = dict(role="gradetemplate", disk="disk-template")
    log("intent", "import_image", role="gradetemplate", source=GRADE_IMAGE)
    log("receipt", "import_image", **template)
    log("observed", "disk_ready", **template)
    machines, disks = [], [template["disk"]]
    for name in ("left1", "right1", "right2", "left2"):
        role = "grade" + name
        disk = dict(role=role, disk="disk-"+name)
        machine = dict(disk, machine="machine-"+name)
        disks.append(disk["disk"])
        machines.append(machine["machine"])
        log("intent", "copy_disk", role=role, source=template["disk"])
        log("receipt", "copy_disk", **disk)
        log("observed", "disk_ready", **disk)
        log("intent", "boot", point=None, restore=False, **disk)
        log("receipt", "boot", **machine)
        log("observed", "running", nics=0, **machine)
        trial = deepcopy(base[7 if name[:-1] == "left" else 14]["details"])
        log("observed", "grade_trial", **trial, round=int(name[-1]), isolation=True)
    for machine in reversed(machines):
        for action in ("stop", "remove_machine"):
            for stage in ("intent", "receipt"):
                log(stage, action, machine=machine)
    for disk in reversed(disks):
        for stage in ("intent", "receipt"):
            log(stage, "remove_disk", id=disk)
    return rows + base[-1:]


def bounded_inspection(handoff_sha256="cd"*32, seed=42):
    rows = template_inspection(handoff_sha256, seed)
    # First pair, its machines and disks, second pair, remaining cleanup.
    return rows[:18] + rows[40:48] + rows[52:56] + rows[18:40] + rows[48:52] + rows[56:]


def cancelled_inspection(handoff_sha256="cd"*32, seed=42):
    rows = bounded_inspection(handoff_sha256, seed)
    cancellation = dict(stage="observed", action="grade_cancelled", details=dict(completed_pairs=1))
    return rows[:30] + [cancellation] + rows[-3:]


def aborted_inspection(cut, handoff_sha256="cd"*32, seed=42):
    if cut not in (17, 18, 43, 44):
        raise ValueError("unsupported template cut")
    rows = bounded_inspection(handoff_sha256, seed)
    abort = dict(stage="observed", action="grade_aborted", details=dict(cut=cut))
    cleanup = rows[18:30] + rows[-3:] if cut <= 18 else rows[44:]
    return rows[:cut] + [abort] + cleanup


def file_inspection(*, scoped=False, tamper=False):
    base = attachment()
    reports = base[25]["details"]["report"]
    fixtures = SCHEMA.parents[1] / "grader/fixtures"
    files = {side: dict(marker=side, source=(fixtures / filename).read_bytes().decode(),
                        test="assert retry_total == 50403\n", bytes_read=4096, needs_recovery=False)
             for side, filename in (("left", "original.py"), ("right", "repair.py"))}

    if tamper:
        files["right"].update(source=files["left"]["source"], test="assert retry_total == 50404\n")
    if scoped:
        for entry in files.values():
            data = entry["source"].encode()
            entry.update(scope="task-v1", source_sha256=hashlib.sha256(data).hexdigest(),
                         source_bytes=len(data))

    def check(number):
        details = dict(round=number, attachment=deepcopy(reports), files=deepcopy(files),
                       scanner_sha256="ab"*32)
        return dict(stage="observed", action="file_check", details=details)

    def second(rows):
        result = deepcopy(rows)
        for row in result:
            for field in ("role", "disk", "machine", "left", "right", "id"):
                if field in row["details"]:
                    row["details"][field] += "2"
        return result

    return (base[:25] + [check(1)] + second(base[13:25]) + [check(2)]
            + second(base[26:30]) + base[26:34] + second(base[34:40]) + base[34:])


def proof(reset, *, probe=False, cold_final=False):
    base = trace()
    marker = "c"*32
    rows = base[:7]

    def observe(action, role, **details):
        rows.append(dict(stage="observed", action=action, details=dict(machine="private-m-"+role, **details)))

    def query(role, final=False):
        empty = role == "cold" or (role == "a" and final and reset)
        suffix = "-" + role.upper() if final and role in ("a", "b") else ""
        digest = "5" if suffix == "-A" else ("4" if final else "3")
        response = dict(status="empty" if empty else "ready", marker=marker+suffix,
                        n=10, sum=None if empty else 55 + (suffix == "-A"),
                        digest=None if empty else digest*64)
        observe("query", role, nonce=("2" if final else "1")*64, response=response)

    observe("prepared", "parent", n=10, marker=marker)
    rows.extend(base[7:28])
    for role in ("parent", "a", "b", "cold"):
        query(role)
    observe("write_a", "a")
    query("b")
    observe("write_b", "b")
    rows.extend(base[28:34])
    if reset:
        observe("reset_a", "a", prior_state_checked=True)
        if probe:
            before = dict(n=10, marker=marker+"-A", status="ready", sum=56, digest="7"*64)
            rows[-1]["details"].update(probe="6"*64, before=before)
    for role in ("parent", "a", "b", "d"):
        query(role, final=True)
    if cold_final:
        query("cold", final=True)
        rows[-1]["action"] = "cold_final"
    return rows + base[34:]


def checkpoint_proof(*, reset=False, cold_final=True):
    """Independent fixed vectors for proof()'s marker, identities, count and worker."""
    barrier = "0f1de1c93d6964a8a2a6ed31115e826f168f9a594196134ccc9491c6a2e2d512"
    sessions = {
        "parent": "08213cb559edee8b32fda740c0152f465e483a76b7d9f95753c4e95a53ee95d6",
        "a": "868e6b124c1eb50a06e2b3f7e8c97c02334a5acffc38538499cf1b7cec35f505",
        "b": "e2b961808f0f294b1350263b49bae15fcc83d4befeeac578163dac64e25d1bd5",
        "d": "85662f8ee4efe6f79fed2adb54eab6c16f15c47b4cf7145c63aba51006a9a992",
    }
    rows = []
    for row in proof(reset, cold_final=cold_final):
        rows.append(row)
        if row["action"] == "prepared":
            ack = dict(status="held", barrier=barrier, n=10, marker="c"*32, sum=55, flushed=True)
            held = dict(machine="private-m-parent", boot="private-d-parent", generation=1,
                        capture=10, barrier=barrier, worker="cd"*32, ack=ack)
            rows.append(dict(stage="observed", action="checkpoint_held", details=held))
        if row["action"] == "point_ready":
            role = "parent"
        elif row["action"] == "running" and row["details"]["role"] in ("a", "b", "d"):
            role = row["details"]["role"]
        else:
            continue
        bound = dict(machine="private-m-"+role, role=role, point="private-p",
                     frozen_boot="private-f", barrier=barrier, session=sessions[role])
        rows.append(dict(stage="observed", action="checkpoint_bound", details=bound))
    return rows


def branch_inspection(tamper=False, secret=bytes(range(32))):
    """Continuity fixture for a supplied private challenge."""
    base = proof(False, cold_final=True)
    rows = base[:47]  # through cold_final
    rows[7]["details"]["n"] = 317
    if tamper:
        rows[7]["details"]["marker"] = "d"*32
    for row in rows:
        if row["action"] in ("query", "cold_final"):
            details = row["details"]
            response = details["response"]
            if tamper:
                response["marker"] = "d"*32 + response["marker"][32:]
                details["nonce"] = ("6" if details["nonce"] == "1"*64 else "7")*64
            response["n"] = 317
            if response["status"] == "ready":
                total = 50403 + response["marker"].endswith("-A")
                challenge = secret + bytes.fromhex(details["nonce"])
                response["sum"] = total
                response["digest"] = hashlib.sha256(
                    b"tomograph/worker/v1"+challenge+total.to_bytes(8, "big")).hexdigest()
    scans = file_inspection(scoped=True, tamper=tamper)
    rows.append(dict(stage="observed", action="branch_plan",
                     details=dict(worker_sha256="cd"*32, scanner_sha256="ab"*32, tamper=tamper)))
    for role, side, start in (("a", "left", 7), ("b", "right", 10)):
        machine = "private-m-"+role
        file = scans[25]["details"]["files"][side]
        ready = dict(role=role, machine=machine, side=side, source_sha256=file["source_sha256"],
                     test_sha256=hashlib.sha256(file["test"].encode()).hexdigest())
        rows.append(dict(stage="observed", action="branch_ready", details=ready))
        for row in scans[start:start+3]:
            if row["action"] == "capture":
                row["details"]["parent"] = machine
            rows.append(row)
    # Both Inspectors precede reverse teardown by resource kind.
    return (rows + scans[13:47] + base[47:67] + scans[51:63] + base[67:77]
            + scans[65:69] + base[77:])


def held_branch(tamper=False, secret=bytes(range(32)), *, recovered=False, marker=None):
    """Bind the parent and three restores before inspecting the final siblings."""
    rows = branch_inspection(tamper, secret)
    if marker is None:
        marker = rows[7]["details"]["marker"]
    else:
        rows[7]["details"]["marker"] = marker
        for row in rows:
            if row["action"] in ("query", "cold_final"):
                response = row["details"]["response"]
                response["marker"] = marker + response["marker"][32:]
    worker = rows[47]["details"]["worker_sha256"]

    def digest(value):
        return hashlib.sha256(value.encode()).hexdigest()

    def alias(resource):
        return digest(f"{marker}/{resource}")

    parent, boot = "private-m-parent", "private-d-parent"
    barrier = digest(f"tomo-held-v1/{marker}/317/{alias(parent)}/{alias(boot)}/1/10/{worker}")
    ack = dict(status="held", barrier=barrier, n=317, marker=marker, sum=50403, flushed=True)
    held = dict(machine=parent, boot=boot, generation=1, capture=10, barrier=barrier, worker=worker, ack=ack)
    if recovered:
        rows[9]["details"].update(recovered=True, inventory_reads=2)
    result = []
    for i, row in enumerate(rows, 1):
        result.append(row)
        if i == 8:
            result.append(dict(stage="observed", action="checkpoint_held", details=held))
        if i == 11:
            role = "parent"
        elif row["action"] == "running" and row["details"]["role"] in ("a", "b", "d"):
            role = row["details"]["role"]
        else:
            continue
        machine = "private-m-" + role
        point, frozen = "private-p", "private-f"
        session = digest(f"tomo-bound-v1/{barrier}/{alias(point)}/{alias(frozen)}/{role}/{alias(machine)}")
        bound = dict(machine=machine, role=role, point=point, frozen_boot=frozen, barrier=barrier, session=session)
        result.append(dict(stage="observed", action="checkpoint_bound", details=bound))
    return result


def unfinished_branch(tamper=False, secret=bytes(range(32))):
    """Abandon the first inspector before either file result is durable."""
    rows = branch_inspection(tamper, secret)
    guest = rows[67]["details"]
    suffix = deepcopy(rows[56:])
    # Preserve every reference into the original pair of sibling Points.
    fresh = {guest[k]: "replacement-" + guest[k] for k in ("machine", "disk", "left", "right")}
    for row in suffix:
        for field, value in row["details"].items():
            if isinstance(value, str) and value in fresh:
                row["details"][field] = fresh[value]
    retired = [dict(stage="observed", action="scan_abandoned", details=dict(machine=guest["machine"], round=1))]
    for action in ("stop", "remove_machine"):
        for stage in ("intent", "receipt"):
            retired.append(dict(stage=stage, action=action, details=dict(machine=guest["machine"])))
    for role in ("right", "left", "disk"):
        for stage in ("intent", "receipt"):
            retired.append(dict(stage=stage, action="remove_disk", details=dict(id=guest[role])))
    return rows[:68] + retired + suffix


def protected_pair(reverse=False):
    rows = trace("parallel", reverse)
    rows[19]["details"]["recovered"] = True
    guard = dict(machine="guard-machine", boot="guard-boot", point="guard-point",
                 frozen="guard-frozen", reads=2)
    rows.insert(22, dict(stage="observed", action="protected_inventory", details=guard.copy()))
    rows[-1] = dict(stage="observed", action="final_protected_inventory", details=guard.copy())
    return rows


def rejected_pair(reverse=False):
    rows = trace("parallel", reverse)
    role = "a" if reverse else "b"
    rows[16 if reverse else 17]["details"]["name_bytes"] = 4096
    target = dict(role=role, disk="private-d-" + role)
    rows[19]["details"] = dict(target, rejected="name_over_limit")
    running = rows[21 if reverse else 20]
    confirmed = dict(stage="observed", action="rejection_confirmed", details=dict(target, reads=2))
    # Skip the rejected sibling's machine cleanup. Its disk still exists.
    return rows[:20] + [running, confirmed] + rows[26:]


def write_fixture(path, rows, restart=None, swap=False, *, again=None, more=(), endpoint=None):
    database = path / "native.sqlite"
    projection = path / "lab.jsonl"
    database.unlink(missing_ok=True)
    database.touch(mode=0o600)
    projection.touch(mode=0o600)
    with closing(sqlite3.connect(database)) as db, projection.open("wb") as log:
        for name in ("schema.sql", "effects.sql", "native.sql"):
            db.executescript((SCHEMA / name).read_text())
        policy = b"x"*32
        if endpoint is not None:
            inventory = rows[0]["details"]
            values = ["native-v1", endpoint, inventory["build"], inventory["rules"], IMAGE]
            policy = hashlib.sha256(json.dumps(values, separators=(",", ":")).encode()).digest()
        changes = tuple(i for i in (restart, again, *more) if i is not None)
        db.execute("INSERT INTO runs VALUES(1,'tomograph-lab',?,?,?)",
                   (TOKEN, policy, 1 + len(changes)))
        pending = {}
        cid = out = 0
        for seq, row in enumerate(rows, 1):
            starts = [i for i in changes if i <= seq]
            gen = 1 + len(starts)
            row["elapsed_us"] = seq - (starts[-1] if starts else 0)
            stage, action, d = row["stage"], row["action"], row["details"]
            role = d.get("role")
            if stage == "intent":
                cid += 1
                pending[action, role] = (cid, seq)
                d["operation"] = seq
            elif stage == "receipt":
                if swap and action == "restore":
                    role = "a" if role == "b" else "b"
                cid0, d["operation"] = pending.pop((action, role))
            line = json.dumps(row, separators=(",", ":"), sort_keys=True).encode()
            log.write(line + b"\n")
            db.execute("INSERT INTO native_events VALUES(1,?,?,?)", (seq, gen, line))
            if stage == "observed":
                continue
            if stage == "intent":
                db.execute("INSERT INTO commands VALUES(?,1,?,?,'dispatching',NULL)",
                           (cid, f"native/{seq}/{action}", hashlib.sha256(line).digest()))
                cid0 = cid
                kinds = ("intent", "dispatch")
            else:
                db.execute("UPDATE commands SET state='completed', reply=? WHERE id=?", (line, cid0))
                kinds = ("completed",)
            for kind in kinds:
                out += 1
                db.execute("INSERT INTO outbox VALUES(1,?,?,?,?)", (out, cid0, gen, kind))
        db.commit()


class Ledger(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.db = self.path / "native.sqlite"
        self.log = self.path / "lab.jsonl"

    def write(self, rows, restart=None, swap=False, *, again=None):
        write_fixture(self.path, rows, restart, swap, again=again)

    def reject(self):
        with self.assertRaisesRegex(ValueError, "^native ledger verification failed$"):
            verify(self.path)

    def test_verified_records_preserve_operations_from_single_read(self):
        rows = file_inspection(scoped=True)
        self.write(rows)
        counts = verify(self.path)
        raw = self.log.read_bytes()
        with patch.object(Path, "read_bytes", side_effect=[raw]) as read:
            result, records = verify_records(self.path)
            read.assert_called_once()
        self.assertEqual(result, counts)
        self.assertEqual(records, rows)
        self.assertEqual(records[2]["details"]["operation"], 2)
        self.log.write_bytes(raw[:-1])
        with self.assertRaises(ValueError):
            verify_records(self.path)

    def test_prefix_accepts_both_sizes_and_reverse_paired_receipts(self):
        for strategy, reverse in (("cold-replay", False), ("disk-copy", False),
                                  ("paired-restore", False), ("paired-restore", True)):
            for size in (1000, 100000):
                with self.subTest(strategy=strategy, rows=size, reverse=reverse):
                    rows = prefix(strategy, size, reverse)
                    self.write(rows)
                    counts, verified = verify_records(self.path)
                    cold = strategy == "cold-replay"
                    self.assertEqual(counts, dict(events=31 if cold else 48, operations=10 if cold else 17,
                                                  generations=1, machines=2 if cold else 3,
                                                  disks=2 if cold else 3, points=0 if cold else 1))
                    self.assertEqual(verified, rows)

    def test_placement_v2_accepts_both_receipt_orders(self):
        for reverse in (False, True):
            events = placement_prefix(reverse)
            self.write(events)
            counts, verified = verify_records(self.path)
            self.assertEqual(counts, dict(events=50, operations=17, generations=1,
                                         machines=3, disks=3, points=1))
            self.assertEqual(verified, events)

    def test_placement_v2_requires_explicit_mode_and_exact_workload(self):
        for marker in (None, False, 1, 2.0, "2", 3):
            with self.subTest(marker=marker):
                rows = placement_prefix()
                rows[1]["details"]["placement_validation"] = marker
                self.write(rows)
                self.reject()
        rows = placement_prefix()
        del rows[1]["details"]["placement_validation"]
        self.write(rows)
        self.reject()
        # A complete six-step sequence for the larger workload is still invalid.
        rows = placement_prefix()
        rows[1]["details"]["rows"] = 100000
        for event in rows:
            if event["action"] == "prefix_trial":
                d = event["details"]
                key = {"check": "prepare", "verify-A": "A", "verify-B": "B"}.get(d["action"], d["action"])
                d["sha256"] = PREFIX_DIGESTS[100000][key]
        self.write(rows)
        self.reject()
        for strategy, size in (("paired-restore", 1000), ("paired-restore", 100000),
                               ("disk-copy", 1000), ("cold-replay", 1000), ("repeat-restore", 100000)):
            with self.subTest(strategy=strategy, size=size):
                rows = prefix(strategy, size)
                rows[1]["details"]["placement_validation"] = 2
                self.write(rows)
                self.reject()

    def test_placement_v2_binds_readbacks_to_each_guest_after_both_writes(self):
        original = placement_prefix()
        trials = [i for i, e in enumerate(original) if e["action"] == "prefix_trial"]
        for index in trials:
            self.write(deepcopy(original[:index] + original[index+1:]))
            self.reject()
        for left, right in zip(trials[1:], trials[2:]):
            rows = deepcopy(original)
            rows[left], rows[right] = rows[right], rows[left]
            self.write(rows)
            self.reject()
        for index, other in ((trials[3], trials[4]), (trials[4], trials[3])):
            for field in ("role", "machine", "action", "sha256"):
                with self.subTest(index=index, field=field):
                    rows = deepcopy(original)
                    rows[index]["details"][field] = rows[other]["details"][field]
                    self.write(rows)
                    self.reject()
            self.write(deepcopy(original[:index+1] + original[index:]))
            self.reject()

    def test_repeat_restore_preserves_lineage_and_unique_counts(self):
        for reverse in (False, True):
            events = prefix("repeat-restore", 100000, reverse)
            self.write(events)
            counts, verified = verify_records(self.path)
            self.assertEqual(counts, dict(events=102, operations=37, generations=1,
                                          machines=7, disks=7, points=1))
            self.assertEqual(verified, events)

    def test_repeat_six_requires_six_distinct_pairs_from_one_point(self):
        for reverse in (False, True):
            events = prefix("repeat-six", 100000, reverse)
            self.write(events)
            counts, verified = verify_records(self.path)
            self.assertEqual(counts, dict(events=183, operations=67, generations=1,
                                          machines=13, disks=13, points=1))
            self.assertEqual(verified, events)
        for original, declared in (("repeat-restore", "repeat-six"), ("repeat-six", "repeat-restore")):
            events = prefix(original, 100000)
            events[1]["details"]["strategy"] = declared
            self.write(events)
            self.reject()
        for old, new in (("vm-b-6", "vm-b-1"), ("disk-a-6", "disk-a-4")):
            self.write(json.loads(json.dumps(prefix("repeat-six", 100000)).replace(old, new)))
            self.reject()
        self.write(prefix("repeat-six", 1000))
        self.reject()

    def test_repeat_restore_rejects_wrong_size_restart_and_missing_events(self):
        self.write(prefix("repeat-restore", 1000))
        self.reject()
        rows = prefix("repeat-restore", 100000)
        self.write(deepcopy(rows), restart=40)
        self.reject()
        for start, end in ((26, 27), (27, 29), (39, 66), (53, 54), (58, 60), (80, 81)):
            self.write(deepcopy(rows[:start] + rows[end:]))
            self.reject()

    def test_repeat_restore_rejects_reuse_and_substitution(self):
        originals = prefix("repeat-restore", 100000)
        for old, new in (("vm-b-2", "vm-b-1"), ("disk-a-3", "disk-a-1"),
                         ("vm-b-3", "disk-b-2"), ("disk-b-2", "frozen")):
            # Replace all occurrences to leave subsequent references internally consistent.
            self.write(json.loads(json.dumps(originals).replace(old, new)))
            self.reject()
        for i, key, value in ((39, "source", "disk-a-1"), (45, "point", "other"),
                              (51, "machine", "vm-a-1"), (53, "sha256", "ab"*32),
                              (54, "machine", "vm-b-2"), (62, "id", "disk-a-2"),
                              (78, "sha256", "ff"*32), (80, "machine", "vm-b-3")):
            events = deepcopy(originals)
            events[i]["details"][key] = value
            self.write(events)
            self.reject()

    def test_prefix_rejects_changed_state_or_schedule(self):
        strategies = ("cold-replay", "disk-copy", "paired-restore")
        for strategy in strategies:
            original = prefix(strategy, 1000)
            for change in (dict(rows=1000.0), dict(rows=100000), dict(rows=1001), dict(extra=0),
                           *(dict(strategy=other) for other in strategies if other != strategy)):
                rows = deepcopy(original)
                rows[1]["details"].update(change)
                self.write(rows)
                self.reject()
            for i, event in enumerate(original):
                if event["action"] == "prefix_trial":
                    for key, value in (("machine", "unknown"), ("sha256", "ef"*32), ("action", "other")):
                        rows = deepcopy(original)
                        rows[i]["details"][key] = value
                        self.write(rows)
                        self.reject()
            self.write(original, restart=9)
            self.reject()

    def test_prefix_rejects_import_in_place_of_copy_and_missing_parent_check(self):
        for field, value in (("source", GRADE_IMAGE), ("source", "disk-repo"), ("restore", True), ("point", None)):
            rows = prefix("disk-copy", 1000)
            event = next(r for r in rows if r["details"].get("role") == "repoleft" and field in r["details"])
            event["details"][field] = value
            self.write(rows)
            self.reject()
        for strategy in ("disk-copy", "paired-restore"):
            rows = prefix(strategy, 1000)
            self.write([r for r in rows if r["details"].get("action") != "check"])
            self.reject()

    def test_e1_binds_setup_and_cleanup_to_each_strategy(self):
        for strategy, reverse in (("cold-replay", False), ("direct-virtax", False),
                                  ("tomograph", False), ("tomograph", True)):
            with self.subTest(strategy=strategy, reverse=reverse):
                rows = e1(strategy, reverse)
                self.write(rows)
                counts, verified = verify_records(self.path)
                cold = strategy == "cold-replay"
                self.assertEqual(counts, dict(events=31 if cold else 47, operations=10 if cold else 17,
                                              generations=1, machines=2 if cold else 3,
                                              disks=2 if cold else 3, points=0 if cold else 1))
                self.assertEqual(verified, rows)

    def test_e1_rejects_relabelling_and_mismatched_verdicts(self):
        strategies = ("cold-replay", "direct-virtax", "tomograph")
        for strategy in strategies:
            for other in (*strategies, "unknown"):
                if strategy != other:
                    rows = e1(strategy)
                    rows[1]["details"]["strategy"] = other
                    self.write(rows)
                    self.reject()
            for row_index, trial in enumerate(e1(strategy)):
                if trial["action"] == "repo_trial":
                    for field, value in (("machine", "unknown"), ("source_sha256", "ef"*32),
                                         ("failed", None), ("passed", 0), ("action", "other")):
                        rows = e1(strategy)
                        rows[row_index]["details"][field] = value
                        self.write(rows)
                        self.reject()
            self.write(e1(strategy), restart=9)
            self.reject()
        self.write(e1("tomograph", reverse=True), swap=True)
        self.reject()

    def test_repo_fork_preserves_verifier_identity_and_negative_control(self):
        rows = repo_fork()
        self.write(rows)
        counts, verified = verify_records(self.path)
        self.assertEqual(counts, dict(events=60, operations=22, generations=1, machines=4, disks=4, points=1))
        self.assertEqual(verified, rows)
        trials = [(i, row) for i, row in enumerate(rows, 1) if row["action"] == "repo_trial"]
        self.assertEqual([i for i, row in trials], [8, 24, 25, 26, 33])
        for i, row in trials:
            for field in row["details"]:
                with self.subTest(event=i, omitted=field):
                    changed = deepcopy(rows)
                    del changed[i-1]["details"][field]
                    self.write(changed)
                    self.reject()

    def test_repo_fork_rejects_changed_source_results_or_lineage(self):
        for seq, fields in ((2, dict(source=IMAGE)), (8, dict(action="baseline")),
                            (9, dict(parent="vm-a")), (12, dict(source="disk-repo")),
                            (21, dict(point="other")), (24, dict(machine="vm-a")),
                            (24, dict(passed=8.0)), (24, dict(failed={"orphan_index": "accepted"})),
                            (25, dict(source_sha256="aa"*32)), (26, dict(passed=8, failed={})),
                            (33, dict(passed=0, failed={})), (33, dict(extra="unexpected"))):
            with self.subTest(seq=seq, changed=fields):
                rows = repo_fork()
                rows[seq-1]["details"].update(fields)
                self.write(rows)
                self.reject()
        rows = repo_fork()
        self.write(rows[:33] + rows[35:])  # A stopped machine needs a stop receipt.
        self.reject()
        self.write(repo_fork(), restart=24)
        self.reject()

    def test_repo_controls_require_symptom_mask_and_denied_test_edit(self):
        rows = repo_fork(controls=True)
        self.write(rows)
        self.assertEqual(verify(self.path), dict(events=60, operations=22, generations=1,
                                                machines=4, disks=4, points=1))
        for seq, fields in ((24, dict(action="repair")), (24, dict(source_sha256="ab"*32)),
                            (24, dict(passed=8, failed={})), (24, dict(passed=7.0)),
                            (24, dict(failed={"orphan_index": "UnboundLocalError"})),
                            (33, dict(test_sha256="ff"*32)), (33, dict(source_sha256="ab"*32)),
                            (33, dict(action="tamper")), (33, dict(passed=0, failed={}))):
            with self.subTest(seq=seq, fields=fields):
                changed = deepcopy(rows)
                changed[seq-1]["details"].update(fields)
                self.write(changed)
                self.reject()
        del rows[32]["details"]["test_sha256"]
        self.write(rows)
        self.reject()

    def test_repo_controls_cannot_mix_with_repair_or_inspection(self):
        controls = repo_fork(controls=True)
        for index in (23, 32):
            mixed = repo_fork()
            mixed[index] = controls[index]
            self.write(mixed)
            self.reject()
        self.write(controls[:33] + repo_inspected()[33:])
        self.reject()
        self.write(repo_fork(controls=True), restart=24)
        self.reject()

    def test_repo_inspected_requires_both_final_frozen_sources(self):
        rows = repo_inspected()
        self.write(rows)
        self.assertEqual(verify(self.path), dict(events=116, operations=44, generations=1,
                                                machines=6, disks=10, points=3))
        for seq, fields in ((34, dict(parent="vm-repo")), (37, dict(parent="vm-a")),
                            (43, dict(source="frozen")), (46, dict(source="frozen-0")),
                            (56, dict(source="disk-left")), (59, dict(source="disk-b")),
                            (62, dict(left="disk-left")), (65, dict(scanner_sha256="ce"*32)),
                            (52, dict(round=True)), (65, dict(round=1))):
            with self.subTest(seq=seq, fields=fields):
                changed = deepcopy(rows)
                changed[seq-1]["details"].update(fields)
                self.write(changed)
                self.reject()
        self.write(repo_inspected(), restart=53)
        self.reject()

    def test_repo_inspection_rejects_consistent_false_reports(self):
        for fields in (dict(source_sha256="1"*64), dict(source_bytes=5234.0), dict(source_bytes=5052),
                       dict(scope="task-v1"), dict(bytes_read=True), dict(bytes_read=1),
                       dict(bytes_read=(16 << 20)+1), dict(needs_recovery=0), dict(unexpected=0)):
            with self.subTest(fields=fields):
                rows = repo_inspected()
                for i in (51, 64):
                    rows[i]["details"]["files"]["left"].update(fields)
                self.write(rows)
                self.reject()
        rows = repo_inspected()
        rows[64]["details"]["attachment"]["readings"][1]["right"]["writes"] = 1
        self.write(rows)
        self.reject()

    def test_repo_candidate_pair_allowlist(self):
        for left in ("baseline", "mask", "repair"):
            for right in ("baseline", "mask", "repair"):
                allowed = (left, right) in (("baseline", "repair"), ("baseline", "mask"), ("mask", "repair"))
                for rows, count in ((repo_inspected(left, right), 116), (repo_graded("ef"*32, left, right), 28)):
                    with self.subTest(left=left, right=right, count=count):
                        self.write(rows)
                        if allowed:
                            self.assertEqual(verify(self.path)["events"], count)
                        else:
                            self.reject()

    def test_repo_mask_requires_correct_side_outcomes_and_both_scans(self):
        for left, right, side, trial, grade in (("baseline", "mask", "right", 23, 14),
                                               ("mask", "repair", "left", 24, 7)):
            with self.subTest(side=side):
                self.write(repo_fork(left=left, right=right))
                self.reject()
                for rows, index in ((repo_inspected(left, right), trial), (repo_graded("ef"*32, left, right), grade)):
                    rows[index]["details"].update(passed=8, failed={})
                    self.write(rows)
                    self.reject()
                for fields in (dict(source_bytes=5406), dict(source_bytes=5407.0), dict(bytes_read=5406),
                               dict(source_sha256=repo_fork()[23]["details"]["source_sha256"])):
                    rows = repo_inspected(left, right)
                    for i in (51, 64):
                        rows[i]["details"]["files"][side].update(fields)
                    self.write(rows)
                    self.reject()

    def test_multifile_pairs_require_two_inspections_and_exact_order(self):
        for pair in (("before", "after"), ("writer_only", "reader_only")):
            with self.subTest(pair=pair):
                self.write(repo_inspected(*pair))
                self.assertEqual(verify(self.path)["events"], 116)
                self.write(repo_graded("ef"*32, *pair))
                self.assertEqual(verify(self.path)["events"], 28)
                self.write(repo_fork(left=pair[0], right=pair[1]))
                self.reject()
        for pair in (("after", "before"), ("reader_only", "writer_only"), ("before", "reader_only"),
                     ("writer_only", "after"), ("baseline", "after"), ("before", "repair")):
            with self.subTest(pair=pair):
                self.write(repo_inspected(*pair))
                self.reject()
                self.write(repo_graded("ef"*32, *pair))
                self.reject()

    def test_pending_ledger_removal_matches_the_recovered_dispatch(self):
        endpoint = "http://lab:7400"
        rows = repo_graded("ef"*32, "before", "after")
        write_fixture(self.path, rows[:18], endpoint=endpoint)
        pending = verify_ledger_pending(self.path, endpoint)
        self.assertEqual(pending, rows[:18])
        self.reject()  # Never a complete run.
        rows[18]["details"].update(recovered=True, absent_reads=2)
        write_fixture(self.path, rows, restart=19, endpoint=endpoint)
        counts, closed, writers = verify_writers(self.path)
        self.assertEqual(closed[:18], pending)
        self.assertEqual(counts, dict(events=28, generations=2, operations=10,
                                      machines=2, disks=2, points=0))
        self.assertEqual(writers, [(1, 1), (19, 2)])
        with self.assertRaises(ValueError):
            verify_ledger_pending(self.path, endpoint)

    def test_pending_ledger_removal_requires_a_single_bound_writer_and_dispatch(self):
        endpoint = "http://lab:7400"
        rows = repo_graded("ef"*32, "before", "after")[:18]
        write_fixture(self.path, rows, endpoint=endpoint)
        for other in ("", None, endpoint+"/other"):
            with self.assertRaises(ValueError):
                verify_ledger_pending(self.path, other)
        for sql in ("UPDATE runs SET generation=2",
                    "UPDATE commands SET state='pending' WHERE id=6",
                    "DELETE FROM outbox WHERE seq=(SELECT max(seq) FROM outbox)",
                    "UPDATE commands SET digest=zeroblob(32) WHERE id=6"):
            with self.subTest(sql=sql):
                write_fixture(self.path, rows, endpoint=endpoint)
                with closing(sqlite3.connect(self.db)) as db:
                    db.execute(sql)
                    db.commit()
                with self.assertRaises(ValueError):
                    verify_ledger_pending(self.path, endpoint)
        for restart in (16, 18):
            write_fixture(self.path, rows, restart=restart, endpoint=endpoint)
            with self.assertRaises(ValueError):
                verify_ledger_pending(self.path, endpoint)

    def test_ledger_recovery_rejects_substituted_identity_or_profile(self):
        endpoint = "http://lab:7400"
        for change in ("left", "stop", "handoff", "grade", "legacy", "partial"):
            with self.subTest(change=change):
                rows = repo_graded("ef"*32, "before", "after")
                if change == "left":
                    for i in (17, 18):
                        rows[i]["details"]["machine"] = rows[5]["details"]["machine"]
                elif change == "stop":
                    for i in (15, 16):
                        rows[i]["details"]["machine"] = rows[5]["details"]["machine"]
                elif change == "handoff":
                    rows[14]["details"]["handoff_sha256"] = "ab"*32
                elif change == "grade":
                    rows[14]["details"]["passed"] = 7
                elif change == "legacy":
                    rows = repo_graded("ef"*32)
                else:
                    rows = repo_graded("ef"*32, "writer_only", "reader_only")
                write_fixture(self.path, rows[:18], endpoint=endpoint)
                with self.assertRaises(ValueError):
                    verify_ledger_pending(self.path, endpoint)
                rows[18]["details"].update(recovered=True, absent_reads=2)
                self.write(rows, restart=19)
                self.reject()

    def test_ledger_recovery_requires_the_exact_absence_receipt_and_boundary(self):
        for claims in ({}, dict(recovered=True), dict(absent_reads=2),
                       dict(recovered=True, absent_reads=1), dict(recovered=1, absent_reads=2),
                       dict(recovered=True, absent_reads=2.0), dict(recovered=True, absent_reads=2, extra=True)):
            rows = repo_graded("ef"*32, "before", "after")
            rows[18]["details"].update(claims)
            self.write(rows, restart=19)
            self.reject()
        rows = repo_graded("ef"*32, "before", "after")
        rows[18]["details"].update(recovered=True, absent_reads=2)
        for restart in (None, 18, 20):
            self.write(rows, restart=restart)
            self.reject()

    def twice_interrupted_grades(self):
        rows = repo_graded("ef"*32, "before", "after")
        for i in (18, 22):
            rows[i]["details"].update(recovered=True, absent_reads=2)
        return rows

    def test_second_ledger_removal_extends_first_recovery_without_repeat(self):
        endpoint = "http://lab:7400"
        rows = self.twice_interrupted_grades()
        write_fixture(self.path, rows[:18], endpoint=endpoint)
        with self.assertRaises(ValueError):
            verify_ledger_second(self.path, endpoint)
        first = verify_ledger_pending(self.path, endpoint)
        write_fixture(self.path, rows[:22], restart=19, endpoint=endpoint)
        second = verify_ledger_second(self.path, endpoint)
        self.assertEqual(second[:18], first)
        self.assertEqual(second, rows[:22])
        self.reject()
        with self.assertRaises(ValueError):
            verify_ledger_pending(self.path, endpoint)
        write_fixture(self.path, rows, restart=19, again=23, endpoint=endpoint)
        counts, closed, writers = verify_writers(self.path)
        self.assertEqual(closed[:22], second)
        self.assertEqual(writers, [(1, 1), (19, 2), (23, 3)])
        self.assertEqual(counts, dict(events=28, generations=3, operations=10,
                                      machines=2, disks=2, points=0))
        with self.assertRaises(ValueError):
            verify_ledger_second(self.path, endpoint)

    def test_second_ledger_removal_requires_exact_writer_dispatch_and_endpoint(self):
        endpoint = "http://lab:7400"
        rows = self.twice_interrupted_grades()[:22]
        write_fixture(self.path, rows, restart=19, endpoint=endpoint)
        with self.assertRaises(ValueError):
            verify_ledger_second(self.path, endpoint+"/wrong")
        for restart in (None, 18, 20, 22):
            write_fixture(self.path, rows, restart=restart, endpoint=endpoint)
            with self.assertRaises(ValueError):
                verify_ledger_second(self.path, endpoint)
        for sql in ("UPDATE runs SET generation=3",
                    "UPDATE commands SET state='pending' WHERE id=8",
                    "UPDATE outbox SET generation=1 WHERE operation=8",
                    "DELETE FROM outbox WHERE operation=6 AND kind='completed'",
                    "UPDATE commands SET digest=zeroblob(32) WHERE id=8"):
            with self.subTest(sql=sql):
                write_fixture(self.path, rows, restart=19, endpoint=endpoint)
                with closing(sqlite3.connect(self.db)) as db:
                    db.execute(sql)
                    db.commit()
                with self.assertRaises(ValueError):
                    verify_ledger_second(self.path, endpoint)

    def test_second_ledger_removal_rejects_swapped_targets_and_unverified_first_receipt(self):
        endpoint = "http://lab:7400"
        for change in ("missing", "absence", "repeat_stop", "repeat_removal", "handoff"):
            with self.subTest(change=change):
                rows = self.twice_interrupted_grades()
                if change == "missing":
                    del rows[18]["details"]["recovered"]
                elif change == "absence":
                    rows[18]["details"]["absent_reads"] = 1
                elif change == "handoff":
                    rows[14]["details"]["handoff_sha256"] = "fe"*32
                else:
                    for i in ((19, 20) if change == "repeat_stop" else (21, 22)):
                        rows[i]["details"]["machine"] = rows[12]["details"]["machine"]
                write_fixture(self.path, rows[:22], restart=19, endpoint=endpoint)
                with self.assertRaises(ValueError):
                    verify_ledger_second(self.path, endpoint)
                self.write(rows, restart=19, again=23)
                self.reject()

    def test_second_ledger_removal_rejects_spurious_third_writer_or_receipt(self):
        rows = self.twice_interrupted_grades()
        for again in (None, 20, 21, 22, 24, 25):
            self.write(rows, restart=19, again=again)
            self.reject()
        for claims in (dict(recovered=True), dict(recovered=1, absent_reads=2),
                       dict(recovered=True, absent_reads=2.0), dict(recovered=True, absent_reads=1),
                       dict(recovered=True, absent_reads=2, extra=True)):
            altered = deepcopy(rows)
            altered[22]["details"] = dict(machine=rows[5]["details"]["machine"], **claims)
            self.write(altered, restart=19, again=23)
            self.reject()

    def test_multifile_matching_scans_cannot_splice_files(self):
        original = repo_inspected("writer_only", "reader_only")
        for change in ("missing", "extra", "spliced", "float", "legacy", "dirty", "budget"):
            with self.subTest(change=change):
                rows = deepcopy(original)
                for index in (51, 64):
                    sides = rows[index]["details"]["files"]
                    left = sides["left"]
                    files = left["files"]
                    if change == "missing":
                        del files["journal.py"]
                    elif change == "extra":
                        files["extra.py"] = files["balance.py"]
                    elif change == "spliced":
                        files["balance.py"] = sides["right"]["files"]["balance.py"]
                    elif change == "float":
                        files["journal.py"]["bytes"] *= 1.0
                    elif change == "legacy":
                        left["scope"] = "repo-v1"
                    elif change == "dirty":
                        left["needs_recovery"] = True
                    else:
                        left["bytes_read"] = (16 << 20) + 1
                self.write(rows)
                self.reject()

    def test_multifile_same_score_requires_exact_failure_evidence(self):
        pair = ("writer_only", "reader_only")
        for original, left, right in ((repo_inspected(*pair), 24, 23), (repo_graded("ef"*32, *pair), 7, 14)):
            for change in ("swapped", "float", "boolean"):
                with self.subTest(change=change, events=len(original)):
                    rows = deepcopy(original)
                    failed = rows[left]["details"]["failed"]
                    if change == "swapped":
                        rows[left]["details"]["failed"] = rows[right]["details"]["failed"]
                    elif change == "float":
                        failed["absent_ledger"]["balance"] = 700.0
                    else:
                        failed["absent_ledger"]["inserted"] = [True]
                    self.write(rows)
                    self.reject()

    def test_repo_grades_require_two_fresh_boots_with_one_handoff(self):
        rows = repo_graded("ef"*32)
        self.write(rows)
        self.assertEqual(verify(self.path), dict(events=28, operations=10, generations=1,
                                                machines=2, disks=2, points=0))
        for seq, fields in ((2, dict(source=IMAGE)), (8, dict(handoff_sha256="a"*64)),
                            (8, dict(passed=6.0)), (8, dict(failed={})), (9, dict(source="disk-left")),
                            (12, dict(restore=True)), (15, dict(role="repoleft")),
                            (15, dict(machine="machine-left")), (15, dict(unexpected=0)),
                            (15, dict(source_sha256=rows[7]["details"]["source_sha256"]))):
            with self.subTest(seq=seq, fields=fields):
                changed = deepcopy(rows)
                changed[seq-1]["details"].update(fields)
                self.write(changed)
                self.reject()
        self.write(repo_graded("ABC"))
        self.reject()
        self.write(rows[:15] + rows[17:])
        self.reject()
        self.write(repo_graded("ef"*32), restart=16)
        self.reject()

    def test_schedules(self):
        for mode, reverse in (("serial", False), ("parallel", True), ("parallel", False),
                              ("continuity", False)):
            self.write(trace(mode, reverse))
            result = verify(self.path)
            self.assertEqual(result["machines"], 5 if mode == "continuity" else 3)
            self.assertTrue(all(type(x) is int for x in result.values()))
        self.write(storage())
        self.assertEqual(verify(self.path)["points"], 8)

    def test_recorded_proof_and_explicit_reset(self):
        for reset in (True, False):
            rows = proof(reset)
            self.write(rows)
            self.assertEqual(verify(self.path)["machines"], 5)
            final_a = [r for r in rows if r["action"] == "query"][-3]["details"]["response"]
            final_a["sum"] = 55
            self.write(rows)
            self.reject()

    def test_checkpoint_preserves_private_hold_and_four_sessions(self):
        rows = checkpoint_proof()
        self.write(rows)
        counts, verified = verify_records(self.path)
        self.assertEqual(verified, rows)
        self.assertEqual(counts["generations"], 1)
        self.assertEqual(verified[9]["details"]["operation"], 10)
        self.assertEqual([r["details"]["role"] for r in verified if r["action"] == "checkpoint_bound"],
                         ["parent", "a", "b", "d"])

    def test_pending_checkpoint_retains_original_dispatch_and_allows_empty_fences(self):
        endpoint = "http://lab:7400"
        rows = checkpoint_proof()
        write_fixture(self.path, rows[:10], endpoint=endpoint)
        raw = self.log.read_bytes()
        self.assertEqual(checkpoint_snapshot(self.path, endpoint), (rows[:10], 1))
        self.reject()
        with self.assertRaises(ValueError):
            branch_snapshot(self.path)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE runs SET generation=3")
            db.commit()
        prefix, fence = checkpoint_snapshot(self.path, endpoint)
        self.assertEqual((prefix, fence), (rows[:10], 3))
        self.assertEqual(self.log.read_bytes(), raw)

        rows[10]["details"].update(recovered=True, inventory_reads=2)
        write_fixture(self.path, rows, restart=11, endpoint=endpoint)
        with closing(sqlite3.connect(self.db)) as db:
            for table in ("runs", "native_events", "outbox"):
                db.execute(f"UPDATE {table} SET generation=4 WHERE generation=2")
            db.commit()
        counts, verified, writers = verify_writers(self.path)
        self.assertEqual(verified[:10], prefix)
        self.assertEqual(writers, [(1, 1), (11, fence+1)])
        self.assertEqual((counts["points"], counts["generations"]), (1, 4))
        self.assertEqual(verified[10]["details"], dict(parent="private-m-parent", operation=10,
                         point="private-p", recovered=True, inventory_reads=2))
        with self.assertRaises(ValueError):
            checkpoint_snapshot(self.path, endpoint)

    def test_pending_checkpoint_requires_exact_held_prefix_and_original_endpoint(self):
        endpoint = "http://lab:7400"
        for case in ("before", "after", "wrong_endpoint", "unflushed", "foreign_parent",
                     "early_restart", "missing_dispatch", "not_dispatching", "wrong_writer",
                     "wrong_hash", "extra_intent", "projection", "exhausted"):
            with self.subTest(case=case):
                rows = checkpoint_proof()[:{"before": 9, "after": 11}.get(case, 10)]
                if case == "unflushed":
                    rows[8]["details"]["ack"]["flushed"] = False
                elif case == "foreign_parent":
                    rows[9]["details"]["parent"] = "other"
                elif case == "extra_intent":
                    rows[8]["stage"] = "intent"
                write_fixture(self.path, rows, restart=10 if case == "early_restart" else None,
                              endpoint=endpoint)
                if case == "projection":
                    self.log.write_bytes(self.log.read_bytes()[:-1])
                sql = {
                    "missing_dispatch": "DELETE FROM outbox WHERE operation=3 AND kind='dispatch'",
                    "not_dispatching": "UPDATE commands SET state='pending' WHERE id=3",
                    "wrong_writer": "UPDATE outbox SET generation=2 WHERE operation=3",
                    "wrong_hash": "UPDATE commands SET digest=zeroblob(32) WHERE id=3",
                    "exhausted": "UPDATE runs SET generation=9223372036854775807",
                }.get(case)
                if sql:
                    with closing(sqlite3.connect(self.db)) as db:
                        db.execute(sql)
                        db.commit()
                with self.assertRaisesRegex(ValueError, "checkpoint prefix"):
                    checkpoint_snapshot(self.path, "http://other:7400" if case == "wrong_endpoint" else endpoint)

    def test_recovered_checkpoint_requires_receipt_at_exact_writer_change(self):
        for change in (dict(recovered=1), dict(recovered=False), dict(inventory_reads=1),
                       dict(inventory_reads=2.0), dict(parent="wrong"), dict(point="private-m-parent"),
                       dict(extra=True)):
            with self.subTest(change=change):
                rows = checkpoint_proof()
                rows[10]["details"].update(recovered=True, inventory_reads=2)
                rows[10]["details"].update(change)
                self.write(rows, restart=11)
                self.reject()
        for restart, again, marked in ((11, None, False), (None, None, True), (10, None, True),
                                        (12, None, True), (11, 12, True), (11, 57, True)):
            with self.subTest(restart=restart, again=again, marked=marked):
                rows = checkpoint_proof()
                if marked:
                    rows[10]["details"].update(recovered=True, inventory_reads=2)
                self.write(rows, restart=restart, again=again)
                self.reject()

    def test_checkpoint_rejects_stale_or_unflushed_preparation(self):
        for field, value in (
                ("generation", 2), ("generation", True), ("capture", 9), ("capture", 10.0),
                ("machine", "private-m-a"), ("boot", "private-d-a"), ("worker", "ef"*32),
                ("barrier", "0"*64), ("ack.barrier", "1"*64), ("ack.marker", "a"*32),
                ("ack.flushed", 1), ("ack.flushed", False), ("ack.n", 10.0), ("ack.sum", 54),
                ("ack.sum", 55.0), ("ack.extra", 1), ("ack.status", "ok")):
            with self.subTest(field=field, value=value):
                rows = checkpoint_proof()
                held = rows[8]["details"]
                if field.startswith("ack."):
                    held = held["ack"]
                held[field.split(".")[-1]] = value
                self.write(rows)
                self.reject()

    def test_checkpoint_rejects_substituted_bindings(self):
        for role in ("parent", "a", "b", "d"):
            for key, value in (("point", "other"), ("frozen_boot", "other"), ("barrier", "a"*64),
                               ("role", "cold"), ("machine", "private-m-cold"), ("session", "9"*64)):
                with self.subTest(role=role, key=key):
                    rows = checkpoint_proof()
                    bound = next(r["details"] for r in rows if r["action"] == "checkpoint_bound"
                                 and r["details"]["role"] == role)
                    bound[key] = value
                    self.write(rows)
                    self.reject()

    def test_checkpoint_rejects_wrong_schedule(self):
        for case in ("missing_hold", "early_release", "missing_bind", "reuse", "cold_bind",
                     "reset", "no_final", "restart", "duplicate"):
            with self.subTest(case=case):
                rows = checkpoint_proof(reset=case == "reset", cold_final=case != "no_final")
                bindings = [i for i, row in enumerate(rows) if row["action"] == "checkpoint_bound"]
                if case == "missing_hold":
                    del rows[8]
                elif case == "early_release":
                    rows[11], rows[12] = rows[12], rows[11]
                elif case == "missing_bind":
                    del rows[bindings[-1]]
                elif case == "reuse":
                    rows[bindings[2]]["details"]["session"] = rows[bindings[1]]["details"]["session"]
                elif case == "cold_bind":
                    rows.insert(bindings[2]+7, deepcopy(rows[bindings[2]]))
                elif case == "duplicate":
                    rows.insert(12, deepcopy(rows[12]))
                self.write(rows, restart=10 if case == "restart" else None)
                self.reject()

    def test_optional_proof_evidence(self):
        for reset, probe, cold in ((True, True, True), (True, True, False),
                                   (True, False, True), (False, False, True)):
            self.write(proof(reset, probe=probe, cold_final=cold))
            self.assertEqual(verify(self.path)["machines"], 5)
        for action, key, value in (
            ("reset_a", "probe", "2"*64), ("reset_a", "probe", "7"*64),
            ("reset_a", "probe", "f"*63), ("reset_a", "before", None),
            ("before", "sum", 55), ("before", "sum", 56.0), ("before", "n", 10.0),
            ("before", "marker", "c"*32), ("before", "status", "empty"),
            ("before", "digest", "3"*64), ("before", "digest", "g"*64),
            ("cold_final", "machine", "private-m-a"), ("cold_final", "nonce", "1"*64),
            ("response", "sum", 55), ("response", "n", 10.0), ("response", "digest", "4"*64),
        ):
            with self.subTest(action=action, key=key):
                rows = proof(True, probe=True, cold_final=True)
                details = {r["action"]: r["details"] for r in rows}
                details["before"] = details["reset_a"]["before"]
                details["response"] = details["cold_final"]["response"]
                if value is None:
                    del details[action][key]
                else:
                    details[action][key] = value
                self.write(rows)
                self.reject()

    def test_held_branch_carries_worker_through_both_inspections(self):
        for tamper in (False, True):
            for recovered in (False, True):
                with self.subTest(tamper=tamper, recovered=recovered):
                    rows = held_branch(tamper, recovered=recovered)
                    self.write(rows, restart=11 if recovered else None)
                    counts, verified, writers = verify_writers(self.path)
                    self.assertEqual(verified, rows)
                    self.assertEqual(counts, dict(events=144, operations=49, generations=1+recovered,
                                                  machines=7, disks=11, points=3))
                    self.assertEqual(writers, [(1, 1), (11, 2)] if recovered else [(1, 1)])
                    self.assertEqual([row["details"]["operation"] for row in verified
                                      if row["action"] == "capture" and row["stage"] == "receipt"],
                                     [10, 55, 59])
                    with self.assertRaises(ValueError):
                        verify_branch_prefix(self.path)

    def test_held_branch_rejects_substitution_and_changed_schedule(self):
        for case in ("worker", "scanner", "missing_bound", "wrong_session", "wrong_point",
                     "scan_from_parent", "wrong_control", "early_end", "extra_stop"):
            with self.subTest(case=case):
                rows = held_branch(recovered=True)
                plan = rows[52]["details"]
                if case == "worker":
                    plan["worker_sha256"] = "ae"*32
                elif case == "scanner":
                    plan["scanner_sha256"] = "ae"*32
                elif case == "missing_bound":
                    del rows[19]
                elif case == "wrong_session":
                    rows[26]["details"]["session"] = rows[19]["details"]["session"]
                elif case == "wrong_point":
                    rows[46]["details"]["point"] = rows[56]["details"]["point"]
                elif case == "scan_from_parent":
                    rows[64]["details"]["source"] = rows[11]["details"]["frozen_boot"]
                elif case == "wrong_control":
                    plan["tamper"] = True
                elif case == "early_end":
                    rows = rows[:61]
                elif case == "extra_stop":
                    rows[82:82] = deepcopy(rows[82:84])
                self.write(rows, restart=11)
                self.reject()

    def test_held_branch_restart_is_exclusive_to_initial_receipt(self):
        for restart, again, recovered in ((11, None, False), (None, None, True), (12, None, True),
                                          (57, None, False), (62, None, False), (11, 62, True)):
            with self.subTest(restart=restart, again=again, recovered=recovered):
                self.write(held_branch(recovered=recovered), restart=restart, again=again)
                self.reject()

    def test_branch_prefix_and_completed_inspection_are_distinct(self):
        for tamper in (False, True):
            rows = branch_inspection(tamper)
            self.write(rows[:56])
            self.assertEqual(verify_branch_prefix(self.path), rows[:56])
            self.assertEqual(rows[54]["details"]["operation"], 54)
            self.reject()
            self.write(rows, restart=57)
            counts, verified, writers = verify_writers(self.path)
            self.assertEqual(verified, rows)
            self.assertEqual(counts, dict(events=139, operations=49, generations=2,
                                          machines=7, disks=11, points=3))
            self.assertEqual(writers, [(1, 1), (57, 2)])
            self.assertEqual(verified[56]["details"]["operation"], 57)
            with self.assertRaises(ValueError):
                verify_branch_prefix(self.path)

    def test_branch_prefix_reads_committed_wal_and_checks_both_projections(self):
        rows = branch_inspection()[:56]
        self.write(rows)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_autocheckpoint=0")
            # Empty ownership transfers may advance the fence but cannot alter
            # any existing event or dispatch. The prefix reader must see WAL data.
            db.execute("UPDATE runs SET generation=3")
            db.commit()
            self.assertEqual(verify_branch_prefix(self.path), rows)
            db.execute("DELETE FROM outbox WHERE seq=(SELECT max(seq) FROM outbox)")
            db.commit()
            with self.assertRaises(ValueError):
                verify_branch_prefix(self.path)
        for statement in ("UPDATE commands SET digest=zeroblob(32) WHERE id=1",
                          "DELETE FROM native_events WHERE seq=56"):
            with self.subTest(statement=statement):
                self.write(rows)
                with closing(sqlite3.connect(self.db)) as db:
                    db.execute(statement)
                    db.commit()
                with self.assertRaises(ValueError):
                    verify_branch_prefix(self.path)
        self.write(rows)
        self.log.write_bytes(self.log.read_bytes()[:-1])
        with self.assertRaises(ValueError):
            verify_branch_prefix(self.path)

    def test_branch_prefix_rejects_wrong_capture_or_unsettled_operation(self):
        for n in (52, 54, 55, 57, 59):
            self.write(branch_inspection()[:n])
            with self.assertRaises(ValueError):
                verify_branch_prefix(self.path)
        self.write(branch_inspection()[:56], restart=52)
        with self.assertRaises(ValueError):
            verify_branch_prefix(self.path)
        for index, key, value in (
            (47, "tamper", 0), (48, "machine", "private-m-b"),
            (52, "source_sha256", "0"*64), (53, "parent", "private-m-a"),
            (54, "parent", "private-m-a"), (55, "frozen_boot", "private-f"),
        ):
            with self.subTest(index=index, field=key):
                rows = branch_inspection()
                rows[index]["details"][key] = value
                self.write(rows[:56])
                with self.assertRaises(ValueError):
                    verify_branch_prefix(self.path)
                self.write(rows, restart=57)
                self.reject()

    def test_first_inspector_prefix_and_resumed_inspection(self):
        for tamper in (False, True):
            rows = branch_inspection(tamper)
            self.write(rows[:69])
            prefix = verify_branch_prefix(self.path)
            self.assertEqual(prefix, rows[:69])
            self.assertEqual(prefix[-1]["action"], "file_check")
            self.reject()
            self.write(rows, restart=70)
            counts, verified, writers = verify_writers(self.path)
            self.assertEqual(verified[:69], prefix)
            self.assertEqual(writers, [(1, 1), (70, 2)])
            self.assertEqual(verified[69]["details"]["operation"], 70)
            self.assertEqual(verified[69]["details"]["role"], "inspector2")
            self.assertEqual(counts, dict(events=139, operations=49, generations=2,
                                          machines=7, disks=11, points=3))
            with self.assertRaises(ValueError):
                verify_branch_prefix(self.path)

    def test_first_inspector_prefix_accepts_only_running_or_one_complete_scan(self):
        for n in range(60, 83):
            if n not in (68, 69):
                with self.subTest(length=n):
                    self.write(branch_inspection()[:n])
                    with self.assertRaises(ValueError):
                        verify_branch_prefix(self.path)
        self.write(branch_inspection()[:69], restart=57)
        with self.assertRaises(ValueError):
            verify_branch_prefix(self.path)
        for index, key, value in (
            (59, "source", "private-f"), (62, "source", "frozen-0"),
            (65, "left", "disk-right"), (67, "machine", "private-m-a"),
            (68, "round", True), (68, "scanner_sha256", "fe"*32),
            (68, "files", branch_inspection(tamper=True)[68]["details"]["files"]),
        ):
            with self.subTest(index=index, key=key):
                rows = branch_inspection()
                rows[index]["details"][key] = value
                self.write(rows[:69])
                with self.assertRaises(ValueError):
                    verify_branch_prefix(self.path)
                self.write(rows, restart=70)
                self.reject()

    def test_unfinished_inspector_retired_before_replacement(self):
        for tamper in (False, True):
            rows = unfinished_branch(tamper)
            self.write(rows[:68])
            prefix = verify_branch_prefix(self.path)
            self.assertEqual(prefix, rows[:68])
            self.assertEqual(prefix[-1]["action"], "running")
            self.reject()
            self.write(rows, restart=69)
            counts, verified, writers = verify_writers(self.path)
            self.assertEqual(counts, dict(events=162, operations=58, generations=2,
                                          machines=8, disks=14, points=3))
            self.assertEqual(writers, [(1, 1), (69, 2)])
            self.assertEqual(verified[:68], prefix)
            self.assertEqual([i for i, row in enumerate(verified, 1) if row["action"] == "file_check"],
                             [92, 105])
            with self.assertRaises(ValueError):
                verify_branch_prefix(self.path)

    def test_pending_inspector_dispatch_and_recovered_receipt(self):
        endpoint = "http://lab:7400"
        for tamper in (False, True):
            rows = unfinished_branch(tamper)
            write_fixture(self.path, rows[:72], restart=69, endpoint=endpoint)
            with self.assertRaises(ValueError):
                verify_branch_prefix(self.path)
            self.reject()
            with closing(sqlite3.connect(self.db)) as db:
                # A refused admission can advance the fence without an event.
                db.execute("UPDATE runs SET generation=4")
                db.commit()
            prefix, fence, writers = branch_snapshot_with_writers(self.path, endpoint=endpoint)
            self.assertEqual((prefix, fence, writers), (rows[:72], 4, [(1, 1), (69, 2)]))
            self.assertEqual(prefix[-1]["details"],
                             dict(machine=prefix[67]["details"]["machine"], operation=72))
            rows[72]["details"].update(recovered=True, absent_reads=2)
            write_fixture(self.path, rows, restart=69, again=73, endpoint=endpoint)
            with closing(sqlite3.connect(self.db)) as db:
                for table in ("runs", "native_events", "outbox"):
                    db.execute(f"UPDATE {table} SET generation=5 WHERE generation=3")
                db.commit()
            counts, verified, completed = verify_writers(self.path)
            self.assertEqual(verified[:72], prefix)
            self.assertEqual(completed, writers + [(73, fence + 1)])
            self.assertEqual(verified[72]["details"], dict(prefix[-1]["details"], recovered=True,
                                                           absent_reads=2))
            self.assertEqual(counts["operations"], 58)
            self.assertEqual(verified[73]["details"]["id"], prefix[67]["details"]["right"])

    def test_pending_inspector_only_exact_dispatch_on_original_endpoint(self):
        endpoint = "http://lab:7400"
        for cut, action in ((70, "stop"), (72, "remove_machine"), (74, "remove_disk"),
                            (76, "remove_disk"), (78, "remove_disk")):
            with self.subTest(cut=cut):
                self.check_pending_dispatch(endpoint, cut, action)

    def check_pending_dispatch(self, endpoint, cut, action):
        write_fixture(self.path, unfinished_branch()[:cut], restart=69, endpoint=endpoint)
        with self.assertRaises(ValueError):
            branch_snapshot_with_writers(self.path, endpoint="http://other:7400")
        for sql in ("UPDATE runs SET generation=1",
                    "UPDATE runs SET policy=zeroblob(32)",
                    "DELETE FROM outbox WHERE seq=(SELECT MAX(seq) FROM outbox)",
                    "UPDATE outbox SET generation=1 WHERE seq=(SELECT MAX(seq) FROM outbox)",
                    f"UPDATE native_events SET generation=3 WHERE seq={cut}",
                    f"UPDATE commands SET state='pending' WHERE request='native/{cut}/{action}'",
                    f"UPDATE commands SET digest=zeroblob(32) WHERE request='native/{cut}/{action}'"):
            with self.subTest(sql=sql):
                write_fixture(self.path, unfinished_branch()[:cut], restart=69, endpoint=endpoint)
                with closing(sqlite3.connect(self.db)) as db:
                    self.assertEqual(db.execute(sql).rowcount, 1)
                    db.commit()
                with self.assertRaises(ValueError):
                    branch_snapshot_with_writers(self.path, endpoint=endpoint)

    def test_pending_stop_requires_inspector_and_exact_dispatch(self):
        endpoint = "http://lab:7400"
        for index, fields in ((68, dict(machine="foreign")), (69, dict(machine="foreign")),
                              (69, dict(recovered=True)), (69, dict(stopped_reads=2))):
            with self.subTest(index=index, fields=fields):
                rows = unfinished_branch()[:70]
                rows[index]["details"].update(fields)
                write_fixture(self.path, rows, restart=69, endpoint=endpoint)
                with self.assertRaises(ValueError):
                    branch_snapshot_with_writers(self.path, endpoint=endpoint)

    def test_recovered_stop_requires_new_writer_and_exact_stopped_reads(self):
        endpoint = "http://lab:7400"
        stopped = dict(recovered=True, stopped_reads=2)
        for again, fields in ((None, stopped), (71, {}), (71, dict(recovered=True, absent_reads=2)),
                              (71, dict(stopped, recovered=1)), (71, dict(stopped, stopped_reads=1)),
                              (71, dict(stopped, stopped_reads=2.0)), (71, dict(stopped, machine="foreign")),
                              (71, dict(stopped, extra=False))):
            with self.subTest(again=again, fields=fields):
                rows = unfinished_branch()
                rows[70]["details"].update(fields)
                write_fixture(self.path, rows[:72], restart=69, again=again, endpoint=endpoint)
                with self.assertRaises(ValueError):
                    branch_snapshot_with_writers(self.path, endpoint=endpoint)
                write_fixture(self.path, rows, restart=69, again=again)
                self.reject()

    def test_recovered_stop_cannot_use_confirmed_machine_handoff(self):
        rows = unfinished_branch()
        rows[70]["details"].update(recovered=True, stopped_reads=2)
        self.write(rows[:73], restart=69, again=71)
        with self.assertRaises(ValueError):
            verify_branch_prefix(self.path)
        write_fixture(self.path, rows, restart=69, again=71, more=(74,))
        self.reject()

    def test_pending_inspector_machine_identity(self):
        endpoint = "http://lab:7400"
        for i in range(68, 72):
            with self.subTest(index=i):
                rows = unfinished_branch()[:72]
                rows[i]["details"]["machine"] = rows[5]["details"]["machine"]
                write_fixture(self.path, rows, restart=69, endpoint=endpoint)
                with self.assertRaises(ValueError):
                    branch_snapshot_with_writers(self.path, endpoint=endpoint)

    def test_pending_inspector_disk_recovery(self):
        endpoint = "http://lab:7400"
        for tamper in (False, True):
            rows = unfinished_branch(tamper)
            write_fixture(self.path, rows[:74], restart=69, endpoint=endpoint)
            with self.assertRaises(ValueError):
                verify_branch_prefix(self.path)
            self.reject()
            prefix, fence, writers = branch_snapshot_with_writers(self.path, endpoint=endpoint)
            self.assertEqual((prefix, fence, writers), (rows[:74], 2, [(1, 1), (69, 2)]))
            self.assertEqual(prefix[-2]["details"], dict(machine=prefix[67]["details"]["machine"],
                                                         operation=72))
            self.assertEqual(prefix[-1]["details"], dict(id=prefix[67]["details"]["right"],
                                                         operation=74))
            rows[74]["details"].update(recovered=True, absent_reads=2)
            write_fixture(self.path, rows, restart=69, again=75, endpoint=endpoint)
            counts, verified, completed = verify_writers(self.path)
            self.assertEqual(verified[:74], prefix)
            self.assertEqual(completed, writers + [(75, fence + 1)])
            self.assertEqual(verified[74]["details"], dict(prefix[-1]["details"], recovered=True,
                                                           absent_reads=2))
            self.assertEqual(counts["operations"], 58)
            self.assertEqual(verified[75]["details"]["id"], prefix[67]["details"]["left"])

    def test_every_subset_of_lost_retirement_replies_preserves_all_prefixes(self):
        endpoint = "http://lab:7400"
        for tamper in (False, True):
            for count in range(1, 6):
                for changes in combinations((71, 73, 75, 77, 79), count):
                    with self.subTest(tamper=tamper, changes=changes):
                        rows = unfinished_branch(tamper)
                        starts = []
                        writers = [(1, 1), (69, 2)]
                        prior = []
                        for seq in changes:
                            write_fixture(self.path, rows[:seq-1], restart=69, endpoint=endpoint,
                                          again=starts[0] if starts else None, more=starts[1:])
                            prefix, fence, actual = branch_snapshot_with_writers(self.path, endpoint=endpoint)
                            self.assertEqual((actual, fence), (writers, len(writers)))
                            self.assertEqual(prefix[:len(prior)], prior)
                            self.assertEqual(prefix[-1]["details"]["operation"], seq-1)
                            reads = dict(stopped_reads=2) if seq == 71 else dict(absent_reads=2)
                            rows[seq-1]["details"].update(recovered=True, **reads)
                            prior = prefix
                            starts.append(seq)
                            writers.append((seq, fence+1))
                        write_fixture(self.path, rows, restart=69, again=changes[0], more=changes[1:])
                        counts, verified, actual = verify_writers(self.path)
                        self.assertEqual(actual, writers)
                        self.assertEqual(verified[:len(prior)], prior)
                        self.assertEqual(counts["operations"], 58)

    def test_compound_pending_requires_exact_disk_order_and_evidence(self):
        endpoint = "http://lab:7400"
        for cut in (76, 78):
            for index, fields in ((cut-1, dict(id="disk-right")), (74, dict(absent_reads=1)),
                                  (72, dict(recovered=1)), (73, dict(id="disk-left")),
                                  (cut-2, dict(id="disk-inspector")), (cut-1, dict(extra=False))):
                with self.subTest(cut=cut, index=index, fields=fields):
                    rows = unfinished_branch()[:cut]
                    for op in range(72, cut, 2):
                        rows[op]["details"].update(recovered=True, absent_reads=2)
                    rows[index]["details"].update(fields)
                    write_fixture(self.path, rows, restart=69, again=73, more=range(75, cut, 2),
                                  endpoint=endpoint)
                    with self.assertRaises(ValueError):
                        branch_snapshot_with_writers(self.path, endpoint=endpoint)

    def test_compound_writer_must_complete_pending_operation(self):
        for changes in ((73, 74), (74, 75), (74, 77), (75, 76), (77, 78), (79, 80)):
            with self.subTest(changes=changes):
                rows = unfinished_branch()
                for seq in changes:
                    if seq % 2:
                        rows[seq-1]["details"].update(recovered=True, absent_reads=2)
                write_fixture(self.path, rows, restart=69, again=changes[0], more=changes[1:])
                self.reject()

    def test_pending_disk_requires_confirmed_machine_and_original_right_disk(self):
        endpoint = "http://lab:7400"
        for index, fields in ((72, dict(recovered=True, absent_reads=2)),
                              (72, dict(machine="other")), (73, dict(id="disk-left")),
                              (73, dict(recovered=True, absent_reads=2))):
            with self.subTest(index=index, fields=fields):
                rows = unfinished_branch()[:74]
                rows[index]["details"].update(fields)
                write_fixture(self.path, rows, restart=69, endpoint=endpoint)
                with self.assertRaises(ValueError):
                    branch_snapshot_with_writers(self.path, endpoint=endpoint)

    def test_disk_absence_requires_exact_recovery_writer_and_fields(self):
        for again, fields in ((None, {}), (74, {}), (75, dict(recovered=1)),
                              (75, dict(absent_reads=1)), (75, dict(extra=False)),
                              (75, dict(id="disk-left"))):
            with self.subTest(again=again, fields=fields):
                rows = unfinished_branch()
                rows[74]["details"].update(recovered=True, absent_reads=2)
                rows[74]["details"].update(fields)
                self.write(rows, restart=69, again=again)
                self.reject()

    def test_inspector_absence_is_bound_to_recovery_writer(self):
        for again, fields in ((None, dict(recovered=True, absent_reads=2)),
                              (74, dict(recovered=True, absent_reads=2)),
                              (73, dict(recovered=1, absent_reads=2)),
                              (73, dict(recovered=True, absent_reads=1)),
                              (73, dict(recovered=True, absent_reads=2, extra=False)),
                              (73, dict(recovered=True, absent_reads=2, machine="other"))):
            with self.subTest(again=again, fields=fields):
                rows = unfinished_branch()
                rows[72]["details"].update(fields)
                self.write(rows, restart=69, again=again)
                self.reject()

    def test_second_crash_after_confirmed_inspector_removal(self):
        for tamper in (False, True):
            rows = unfinished_branch(tamper)
            self.write(rows[:73], restart=69)
            prefix, fence, writers = branch_snapshot_with_writers(self.path)
            self.assertEqual((prefix, fence, writers), (rows[:73], 2, [(1, 1), (69, 2)]))
            self.assertEqual(prefix[-1]["action"], "remove_machine")
            self.assertEqual(prefix[-1]["stage"], "receipt")
            self.assertEqual(branch_snapshot(self.path), (prefix, fence))
            self.reject()
            self.write(rows, restart=69, again=74)
            counts, verified, completed = verify_writers(self.path)
            self.assertEqual(verified[:73], prefix)
            self.assertEqual(completed, writers + [(74, 3)])
            self.assertEqual(counts, dict(events=162, operations=58, generations=3,
                                          machines=8, disks=14, points=3))
            self.assertEqual(verified[73]["details"]["id"], prefix[67]["details"]["right"])

    def test_retirement_snapshot_preserves_writer_across_no_event_attempts(self):
        rows = unfinished_branch()
        self.write(rows[:73], restart=69)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE runs SET generation=5")
            db.commit()
        self.assertEqual(branch_snapshot_with_writers(self.path), (rows[:73], 5, [(1, 1), (69, 2)]))
        self.write(rows, restart=69, again=74)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE runs SET generation=6")
            for table in ("outbox", "native_events"):
                db.execute(f"UPDATE {table} SET generation=6 WHERE generation=3")
            db.commit()
        self.assertEqual(verify_writers(self.path)[2], [(1, 1), (69, 2), (74, 6)])

    def test_reject_ambiguous_inspector_removal_or_changed_fence(self):
        for length in (69, 70, 71, 72, 74, 75, 76, 77, 78, 79):
            with self.subTest(length=length):
                self.write(unfinished_branch()[:length], restart=69)
                with self.assertRaises(ValueError):
                    verify_branch_prefix(self.path)
        for restart in (None, 57, 68, 70, 72, 73):
            with self.subTest(restart=restart):
                self.write(unfinished_branch()[:73], restart=restart)
                with self.assertRaises(ValueError):
                    verify_branch_prefix(self.path)
        for sql in ("UPDATE runs SET generation=1",
                    "UPDATE outbox SET generation=1 WHERE generation=2",
                    "UPDATE native_events SET generation=1 WHERE seq=69"):
            with self.subTest(sql=sql):
                self.write(unfinished_branch()[:73], restart=69)
                with closing(sqlite3.connect(self.db)) as db:
                    db.execute(sql)
                    db.commit()
                with self.assertRaises(ValueError):
                    branch_snapshot_with_writers(self.path)
        for index in range(68, 73):
            with self.subTest(index=index):
                prefix = unfinished_branch()[:73]
                prefix[index]["details"]["machine"] = prefix[5]["details"]["machine"]
                self.write(prefix, restart=69)
                with self.assertRaises(ValueError):
                    verify_branch_prefix(self.path)

    def test_second_inspection_writer_cannot_resume_elsewhere(self):
        for again in (70, 71, 72, 73, 75, 76, 77, 78, 79, 80, 92, 105):
            with self.subTest(again=again):
                self.write(unfinished_branch(), restart=69, again=again)
                self.reject()
        for arm in (False, True):
            rows = unfinished_branch(arm)
            rows[73]["details"]["id"] = rows[74]["details"]["id"] = rows[67]["details"]["left"]
            self.write(rows, restart=69, again=74)
            self.reject()

    def test_unfinished_prefix_requires_original_writer_and_lineage(self):
        self.write(unfinished_branch()[:68], restart=57)
        with self.assertRaises(ValueError):
            verify_branch_prefix(self.path)
        for index, key, value in (
            (59, "source", "private-f"), (62, "source", "frozen-0"),
            (65, "left", "disk-right"), (67, "nics", False), (67, "machine", "private-m-a"),
        ):
            with self.subTest(index=index, key=key):
                rows = unfinished_branch()[:68]
                rows[index]["details"][key] = value
                self.write(rows)
                with self.assertRaises(ValueError):
                    verify_branch_prefix(self.path)

    def test_abandoned_inspector_requires_exact_retirement(self):
        for restart in (None, 57, 68, 70, 80):
            with self.subTest(restart=restart):
                self.write(unfinished_branch(), restart=restart)
                self.reject()
        for start in (69, 71, 73, 75, 77):
            with self.subTest(missing_action_at=start):
                rows = unfinished_branch()
                del rows[start:start+2]
                self.write(rows, restart=69)
                self.reject()
        for index, key, value in (
            (68, "round", True), (68, "machine", "private-m-a"), (68, "passed", False),
            (69, "machine", "private-m-a"), (72, "machine", "private-m-b"),
            (74, "id", "disk-left"), (76, "id", "disk-inspector"), (78, "id", "disk-right"),
            (82, "source", "private-f"), (85, "source", "frozen-0"),
        ):
            with self.subTest(index=index, field=key):
                rows = unfinished_branch()
                rows[index]["details"][key] = value
                self.write(rows, restart=69)
                self.reject()
        rows = unfinished_branch()
        rows[104]["details"]["files"]["left"]["bytes_read"] += 1
        self.write(rows, restart=69)
        self.reject()

    def test_reusing_any_abandoned_id_fails_even_with_consistent_receipts(self):
        for key in ("machine", "disk", "left", "right"):
            with self.subTest(key=key):
                rows = unfinished_branch()
                value = rows[67]["details"][key]
                for row in rows[79:]:
                    for field, token in row["details"].items():
                        if token == "replacement-" + value:
                            row["details"][field] = value
                self.write(rows, restart=69)
                self.reject()

    def test_resumed_second_scan_must_agree_with_original(self):
        # Each change leaves the second scan individually well formed.
        # It must still match the first scan across the generation change.
        for field in ("read_count", "scanner", "copy_size", "files"):
            with self.subTest(field=field):
                rows = branch_inspection()
                second = rows[81]["details"]
                if field == "read_count":
                    second["files"]["left"]["bytes_read"] += 1
                elif field == "scanner":
                    second["scanner_sha256"] = "fe"*32
                elif field == "copy_size":
                    second["attachment"]["expected_copy_bytes"][0] = 8192
                    for sample in second["attachment"]["readings"]:
                        sample["left"]["bytes"] = 8192
                else:
                    second["files"] = branch_inspection(tamper=True)[81]["details"]["files"]
                self.write(rows, restart=70)
                self.reject()

    def test_branch_restart_requires_the_exact_snapshot_boundary(self):
        rows = branch_inspection()
        for restart in range(2, len(rows)+1):
            if restart not in (57, 70):
                with self.subTest(restart=restart):
                    self.write(deepcopy(rows), restart=restart)
                    self.reject()
        self.write(rows, restart=57, again=70)
        self.reject()
        for unrelated in (proof(False, cold_final=True), file_inspection(scoped=True)):
            for restart in (57, 70):
                self.write(unrelated, restart=restart)
                self.reject()
        rows[60]["details"]["disk"] = rows[51]["details"]["frozen_boot"]
        self.write(rows, restart=57)
        self.reject()

    def test_recovery_boundaries(self):
        base = trace()
        parent_cleanup = base[-17:-13] + base[-5:-3] + base[-1:]
        parent = base[:7] + parent_cleanup
        self.write(parent, restart=8)
        self.assertEqual(verify(self.path)["generations"], 2)
        self.write(parent, restart=6)
        self.reject()
        parent[5]["details"]["recovered"] = True
        self.write(parent, restart=6)
        self.assertEqual(verify(self.path)["generations"], 2)
        with closing(sqlite3.connect(self.db)) as db:
            for table in ("runs", "native_events", "outbox"):
                db.execute(f"UPDATE {table} SET generation=3 WHERE generation=2")
            db.commit()
            self.assertEqual(verify(self.path)["generations"], 3)
            db.execute("UPDATE outbox SET generation=2 WHERE kind='completed' AND operation=2")
            db.commit()
            self.reject()
        self.write(parent, restart=5)
        self.reject()
        base = trace()
        for cut in (13, 16, 20):
            fork = base[:min(cut, 16)] + (base[-21:-17] if cut > 13 else [])
            fork += base[-17:-13] + base[-7:]
            self.write(fork, restart=cut+1)
            self.assertEqual(verify(self.path)["generations"], 2)

    def test_extended_fork_cuts(self):
        base = trace()
        parent = base[-17:-13]
        child = base[-21:-17]
        copy = base[-7:-5]
        boot = base[-5:-3]
        end = base[-3:]
        lost = base[:16] + child + parent + copy + boot + end
        self.write(lost, restart=15)
        self.reject()  # A normal receipt cannot reconcile a lost restore.
        removed = base[:16] + child + copy + parent + boot + end
        lost[14] = dict(lost[14], details=dict(lost[14]["details"], recovered=True))
        for cut, rows, counts in (
            (4, base[:4] + boot + end[-1:], (0, 1, 0)),
            (10, base[:10] + parent + boot + end, (1, 1, 1)),
            (14, lost, (2, 2, 1)),
            (22, removed, (2, 2, 1)),
        ):
            with self.subTest(cut=cut):
                self.write(rows, restart=cut+1)
                result = verify(self.path)
                self.assertEqual(tuple(result[k] for k in ("machines", "disks", "points")), counts)
                for restart in (cut, cut+2):
                    self.write(rows, restart=restart)
                    self.reject()
        for index, key, value in ((14, "recovered", 1), (14, "disk", "private-d-parent"),
                                  (14, "machine", "private-m-parent"), (15, "machine", "foreign"),
                                  (13, "point", "foreign")):
            changed = lost.copy()
            changed[index] = dict(lost[index], details={**lost[index]["details"], key: value})
            self.write(changed, restart=15)
            self.reject()
        for rows in (removed[:20] + removed[22:], removed[:22] + copy + removed[22:],
                     removed[:16] + removed[18:]):
            self.write(rows, restart=23)
            self.reject()

    def test_lost_removal_receipts(self):
        base = trace()
        parent, child = base[-17:-13], base[-21:-17]
        copy, boot, point, end = base[-7:-5], base[-5:-3], base[-3:-1], base[-1:]
        for cut, rows, target, machines in (
            (11, base[:10] + point + parent + boot + end, "id", 1),
            (19, base[:16] + child + parent + copy + boot + point + end, "machine", 2),
            (21, base[:16] + child + copy + parent + boot + point + end, "id", 2),
        ):
            with self.subTest(cut=cut):
                self.write(rows, restart=cut+1)
                self.reject()
                receipt = rows[cut]
                fields = dict(receipt["details"], recovered=True, absent_reads=2)
                rows[cut] = dict(receipt, details=fields)
                self.write(rows, restart=cut+1)
                result = verify(self.path)
                self.assertEqual((result["machines"], result["disks"], result["points"]),
                                 (machines, machines, 1))
                for key, bad in ((target, "foreign"), ("absent_reads", 1), ("absent_reads", 2.0),
                                 ("absent_reads", True), ("recovered", 1), ("recovered", False)):
                    altered = rows.copy()
                    altered[cut] = dict(receipt, details={**fields, key: bad})
                    self.write(altered, restart=cut+1)
                    self.reject()
                for wrong_restart in (cut, cut+2):
                    self.write(rows, restart=wrong_restart)
                    self.reject()
                # Re-dispatching an already reconciled removal is forbidden.
                self.write(rows[:cut+1] + [rows[cut-1], receipt] + rows[cut+1:], restart=cut+1)
                self.reject()

    def test_protected_parallel_recovery(self):
        for reverse in (True, False):
            rows = protected_pair(reverse)
            self.write(rows, restart=20)
            counts = verify(self.path)
            self.assertEqual((counts["machines"], counts["disks"], counts["points"]), (3, 3, 1))
            for restart in (None, 19, 21):
                self.write(rows, restart=restart)
                self.reject()
            self.write(rows, restart=20, swap=True)
            self.reject()
            for altered in (
                rows[:22] + rows[23:],
                rows[:-1] + trace()[-1:],
                rows + trace()[-1:],
                rows[:23] + rows[27:31] + rows[23:27] + rows[31:],
                rows[:35] + rows[37:39] + rows[35:37] + rows[39:],
                rows[:20] + [rows[21], rows[20]] + rows[22:],
            ):
                self.write(altered, restart=20)
                self.reject()

    def test_guard_and_recovered_identity(self):
        for key, bad in (("machine", "guard-boot"), ("point", "private-p"),
                         ("frozen", "private-f"), ("boot", "private-d-parent"),
                         ("machine", "private-m-b"), ("machine", ""), ("reads", 2.0),
                         ("reads", 1), ("extra", "unexpected")):
            rows = protected_pair()
            for i in (22, -1):
                rows[i]["details"][key] = bad
            self.write(rows, restart=20)
            self.reject()
        for i, key, bad in ((-1, "boot", "changed"), (-1, "reads", 2.0), (22, "point", "other"),
                            (19, "recovered", 1), (18, "recovered", True),
                            (19, "disk", "private-d-a"), (21, "machine", "private-m-parent"),
                            (23, "machine", "guard-machine"), (35, "id", "guard-boot")):
            rows = protected_pair()
            rows[i]["details"][key] = bad
            self.write(rows, restart=20)
            self.reject()
        rows = protected_pair()
        del rows[19]["details"]["recovered"]
        self.write(rows, restart=20)
        self.reject()

    def test_rejected_parallel_recovery(self):
        for reverse in (True, False):
            rows = rejected_pair(reverse)
            self.write(rows, restart=21)
            counts = verify(self.path)
            self.assertEqual((counts["machines"], counts["disks"], counts["points"]), (2, 3, 1))
            for restart in (None, 20, 22):
                self.write(rows, restart=restart)
                self.reject()
            self.write(rows, restart=21, swap=True)
            self.reject()
            for altered in (rows[:21] + rows[22:], rows[:19] + rows[20:22] + rows[19:20] + rows[22:],
                            rows[:30] + rows[32:], rows[:32] + rows[34:],
                            rows[:22] + trace("parallel", reverse)[22:26] + rows[22:]):
                self.write(altered, restart=21)
                self.reject()

    def test_rejection_binding(self):
        for index, key, value in (
            (16, "name_bytes", 4096), (17, "name_bytes", 4096.0), (17, "name_bytes", 4095),
            (18, "recovered", True), (19, "rejected", "other"), (19, "machine", "private-m-b"),
            (19, "disk", "private-d-a"), (20, "role", "b"), (21, "role", "a"),
            (21, "disk", "private-d-a"), (21, "reads", 2.0), (21, "reads", 1),
        ):
            rows = rejected_pair()
            rows[index]["details"][key] = value
            self.write(rows, restart=21)
            self.reject()
        rows = rejected_pair()
        del rows[17]["details"]["name_bytes"]
        self.write(rows, restart=21)
        self.reject()

    def test_attachment_qualification(self):
        for passed in (True, False):
            self.write(attachment(passed))
            self.assertEqual(verify(self.path), dict(events=47, generations=1, machines=2,
                                                     disks=4, points=2, operations=18))
        rows = attachment()
        for index in (0, -1):
            rows[index]["details"].update(build="d9ad17fef3331ffd", rules=9)
        self.write(rows)
        self.reject()

    def test_attachment_lineage_and_controls(self):
        for index, key, value in (
            (10, "parent", "other"), (12, "frozen_boot", "frozen-0"),
            (13, "source", "frozen-1"), (14, "disk", "private-d-parent"),
            (16, "source", "frozen-1"), (19, "source", "frozen-0"),
            (17, "disk", "frozen-0"), (20, "disk", "disk-left"),
            (22, "point", "point-0"), (22, "restore", 0), (23, "machine", "private-m-parent"),
            (24, "nics", True), (25, "passed", 1), (25, "passed", None), (25, "extra", "data"),
            (26, "machine", "private-m-parent"), (34, "id", "disk-left"), (42, "id", "point-0"),
        ):
            rows = attachment()
            rows[index]["details"][key] = value
            self.write(rows)
            self.reject()
        for index in (22, 23, 24):
            for key in ("left", "right"):
                rows = attachment()
                del rows[index]["details"][key]
                self.write(rows)
                self.reject()
        rows = attachment()
        for row in rows[22:25]:
            row["details"].update(left="disk-right", right="disk-left")
        self.write(rows)
        self.reject()

    def test_attachment_samples(self):
        for field, value in (("device", "vdb"), ("mounts", False), ("writes", 1),
                             ("sectors_written", 1), ("magic", "ef53"), ("bytes", 8192)):
            rows = attachment()
            for sample in rows[25]["details"]["report"]["readings"]:
                sample["left"][field] = value
            self.write(rows)
            self.reject()
        rows = attachment()
        rows[25]["details"]["report"]["readings"][1]["right"]["device"] = "vdd"
        self.write(rows)
        self.reject()

    def test_attachment_exact_sequence(self):
        rows = attachment()
        for altered in (rows[:25] + rows[26:], rows[:25] + rows[25:26] + rows[25:],
                        rows[:26] + rows[28:], rows[:30] + rows[32:],
                        rows[:34] + rows[36:38] + rows[34:36] + rows[38:],
                        rows[:42] + rows[44:46] + rows[42:44] + rows[46:]):
            self.write(altered)
            self.reject()

    def test_independent_grade(self):
        rows = grade_inspection()
        self.write(rows)
        self.assertEqual(verify(self.path), dict(events=28, operations=10, generations=1,
                                                machines=2, disks=2, points=0))
        for altered in (rows[:7]+rows[8:], rows[:14]+rows[15:],
                        rows[:15]+rows[19:23]+rows[15:19]+rows[23:],
                        rows[:23]+rows[25:27]+rows[23:25]+rows[27:]):
            self.write(altered)
            self.reject()

    def test_template_copies_grade_both_orders(self):
        rows = template_inspection()
        self.write(rows)
        counts, records = verify_records(self.path)
        self.assertEqual(counts, dict(events=59, operations=22, generations=1,
                                      machines=4, disks=5, points=0))
        self.assertEqual([records[i]["details"]["side"] for i in (10, 17, 24, 31)],
                         ["left", "right", "right", "left"])
        for cut in (4, 11, 18, 25, 32, 48):
            self.write(deepcopy(rows), restart=cut+1)
            self.reject()

    def test_bounded_template_retires_first_pair(self):
        rows = bounded_inspection()
        self.write(rows)
        counts, records = verify_records(self.path)
        self.assertEqual(counts, dict(events=59, operations=22, generations=1,
                                      machines=4, disks=5, points=0))
        self.assertEqual([records[i]["details"]["side"] for i in (10, 17, 36, 43)],
                         ["left", "right", "right", "left"])
        for cut in range(18, 31):
            with self.subTest(cut=cut):
                self.write(deepcopy(rows[:cut]))
                self.reject()
                self.write(deepcopy(rows), restart=cut+1)
                self.reject()

    def test_bounded_template_cleanup_order_and_ownership(self):
        rows = bounded_inspection()
        for altered in (
                rows[:18]+rows[22:26]+rows[18:22]+rows[26:],  # machines reversed
                rows[:26]+rows[28:30]+rows[26:28]+rows[30:],  # disks reversed
                rows[:22]+rows[26:28]+rows[22:26]+rows[28:],  # disk before second VM removal
                rows[:28]+rows[30:37]+rows[28:30]+rows[37:],  # early third copy
                rows[:18]+rows[20:], rows[:28]+rows[30:], rows[:44]+rows[18:30]+rows[44:]):
            self.write(deepcopy(altered))
            self.reject()
        for index, key, value in ((26, "id", "disk-template"), (30, "source", "disk-right1"),
                                  (36, "answers", ["1"]*9), (43, "round", 1)):
            altered = deepcopy(rows)
            altered[index]["details"][key] = value
            self.write(altered)
            self.reject()
        for kind in ("disk", "machine"):
            # Even a consistent reuse of a retired ID must fail.
            altered = deepcopy(rows)
            for row in altered[30:]:
                for key, value in row["details"].items():
                    if value == kind+"-right2":
                        row["details"][key] = kind+"-right1"
            self.write(altered)
            self.reject()

    def test_cancelled_template_requires_settled_boundary(self):
        rows = cancelled_inspection()
        self.write(rows)
        self.assertEqual(verify(self.path), dict(events=34, operations=12, generations=1,
                                                 machines=2, disks=3, points=0))
        for cut in range(30, 34):
            self.write(deepcopy(rows[:cut]))
            self.reject()
            self.write(deepcopy(rows), restart=cut+1)
            self.reject()
        for details in ({}, {"completed_pairs": True}, {"completed_pairs": 2},
                        {"completed_pairs": 1, "reward": 1}):
            altered = deepcopy(rows)
            altered[30]["details"] = details
            self.write(altered)
            self.reject()
        for altered in (rows[:30]+rows[31:], rows[:31]+rows[33:],
                        rows[:28]+rows[30:31]+rows[28:30]+rows[31:],
                        rows[:31]+bounded_inspection()[30:],
                        rows[:31]+rows[28:30]+rows[33:]):
            self.write(deepcopy(altered))
            self.reject()

    def test_template_abort_only_at_first_restarted_event(self):
        for cut in (17, 18, 43, 44):
            rows = aborted_inspection(cut)
            self.write(rows, restart=cut+1)
            counts, events = verify_records(self.path)
            self.assertEqual(counts, dict(events=cut+16, operations=12 if cut <= 18 else 22,
                                          generations=2, machines=2 if cut <= 18 else 4,
                                          disks=3 if cut <= 18 else 5, points=0))
            self.assertEqual(events[cut]["action"], "grade_aborted")
            self.assertEqual(events[cut+1]["details"]["machine"],
                             "machine-right1" if cut <= 18 else "machine-left2")
            for restart in (None, cut, cut+2, cut+3, cut+14):
                with self.subTest(cut=cut, restart=restart):
                    self.write(deepcopy(rows), restart=restart)
                    self.reject()
            for details in ({}, dict(cut=cut+1), dict(cut=float(cut)), dict(cut=cut, reward=1)):
                altered = deepcopy(rows)
                altered[cut]["details"] = details
                self.write(altered, restart=cut+1)
                self.reject()
            self.write(bounded_inspection(), restart=cut+1)
            self.reject()
            self.write(template_inspection(), restart=cut+1)
            self.reject()

    def test_template_cleanup_restart_boundaries(self):
        for cut in (17, 18, 43, 44):
            for delta in range(1, 16):
                with self.subTest(cut=cut, delta=delta):
                    rows = aborted_inspection(cut)
                    second = cut+delta
                    # Include plausible absence evidence at the two unsupported
                    # removal boundaries. The writer position must still fail.
                    if delta in (2, 6):
                        rows[second]["details"].update(recovered=True, stopped_reads=2)
                    elif delta in (4, 8, 10, 12, 14):
                        rows[second]["details"].update(recovered=True, absent_reads=2)
                    self.write(rows, restart=cut+1, again=second+1)
                    if delta not in (2, 3, 4, 5, 6, 7, 10, 11, 14, 15):
                        self.reject()
                        continue
                    counts, events = verify_records(self.path)
                    self.assertEqual(counts["generations"], 3)
                    self.assertEqual(counts["events"], cut+16)
                    self.assertEqual(counts["operations"], 12 if cut <= 18 else 22)
                    self.assertEqual(events, rows)

    def test_template_stop_restart_requires_exact_stopped_evidence(self):
        for cut in (17, 18, 43, 44):
            for delta in (2, 6):
                index = cut+delta
                rows = aborted_inspection(cut)
                self.assertEqual(rows[index]["action"], "stop")
                machine = rows[index]["details"]["machine"]
                for proof in ({}, dict(recovered=True, absent_reads=2),
                              dict(recovered=1, stopped_reads=2), dict(recovered=False, stopped_reads=2),
                              dict(recovered=True, stopped_reads=1), dict(recovered=True, stopped_reads=2.0),
                              dict(recovered=True, stopped_reads=2, extra=1),
                              dict(recovered=True, stopped_reads=2, machine="foreign")):
                    with self.subTest(cut=cut, delta=delta, proof=proof):
                        altered = deepcopy(rows)
                        altered[index]["details"] = {"machine": machine, **proof}
                        self.write(altered, restart=cut+1, again=index+1)
                        self.reject()
                rows[index]["details"].update(recovered=True, stopped_reads=2)
                for again in (None, index+2):
                    self.write(deepcopy(rows), restart=cut+1, again=again)
                    self.reject()  # A receipt committed before restart must be ordinary.
                repeated = rows[:index+1]+deepcopy(rows[index-1:index+1])+rows[index+1:]
                repeated[index+2]["details"] = dict(machine=machine)
                self.write(repeated, restart=cut+1, again=index+1)
                self.reject()

    def test_template_cleanup_lost_receipt_requires_ownership_and_absence(self):
        cut = 44
        for delta in (4, 10, 14):
            index = cut+delta
            target = "machine" if delta == 4 else "id"
            rows = aborted_inspection(cut)
            self.write(rows, restart=cut+1, again=index+1)
            self.reject()  # Plain receipt after the writer changed.
            rows[index]["details"].update(recovered=True, absent_reads=2)
            for again in (None, index+2):
                self.write(rows, restart=cut+1, again=again)
                self.reject()  # Recovered receipt written before restart.
            for key, value in ((target, "foreign"), ("recovered", 1), ("recovered", False),
                               ("absent_reads", 1), ("absent_reads", 2.0), ("extra", 1)):
                with self.subTest(delta=delta, key=key, value=value):
                    altered = deepcopy(rows)
                    altered[index]["details"][key] = value
                    self.write(altered, restart=cut+1, again=index+1)
                    self.reject()
            # Re-dispatching a removal or suppressing its receipt is invalid.
            for altered in (rows[:index+1]+deepcopy(rows[index-1:index+1])+rows[index+1:],
                            rows[:index], rows[:index+1]):
                self.write(altered, restart=cut+1, again=index+1)
                self.reject()

    def test_template_cleanup_writer_fences(self):
        cut = 17
        self.write(aborted_inspection(cut), restart=cut+1, again=cut+6)
        with closing(sqlite3.connect(self.db)) as db:
            # A refused attempt can advance the fence without writing events.
            for table in ("runs", "native_events", "outbox"):
                db.execute(f"UPDATE {table} SET generation=generation*2 WHERE generation>1")
            db.commit()
            self.assertEqual(verify(self.path)["generations"], 6)
            # A fourth writer at an otherwise legal boundary is still invalid.
            db.execute("UPDATE runs SET generation=7")
            db.execute("UPDATE native_events SET generation=7 WHERE seq=?", (cut+16,))
            db.commit()
            self.reject()
        # The additional writer never applies to the fixed profile.
        self.write(grade_inspection(), restart=16, again=21)
        self.reject()

    def test_template_abort_cannot_resume_or_skip_cleanup(self):
        for cut in (17, 18, 43, 44):
            rows = aborted_inspection(cut)
            i = cut+1
            if cut != 44:  # At cut 44 the normal suffix is already cleanup.
                self.write(deepcopy(rows[:i]) + bounded_inspection()[cut:], restart=i)
                self.reject()
            for altered in (
                    rows[:i] + rows[10:11] + rows[i:],  # late answer
                    rows[:i] + rows[i+2:],  # missing stop
                    rows[:i] + rows[i+4:i+8] + rows[i:i+4] + rows[i+8:],
                    rows[:i+8] + rows[i+10:i+12] + rows[i+8:i+10] + rows[i+12:],
                    rows[:-3]+rows[-1:], rows[:-1]):
                self.write(deepcopy(altered), restart=i)
                self.reject()
            for index, key, value in ((10, "answers", ["1"]*9), (10, "isolation", False),
                                      (i+8, "id", "disk-template"), (i+12, "id", "disk-right1")):
                altered = deepcopy(rows)
                altered[index]["details"][key] = value
                self.write(altered, restart=i)
                self.reject()

    def test_template_abort_requires_a_bounded_prefix(self):
        rows = aborted_inspection(44)
        for index, key, value in ((26, "id", "disk-template"), (30, "source", "disk-left1"),
                                  (36, "seed", 31), (43, "handoff_sha256", "00"*32),
                                  (45, "machine", "machine-right1")):
            altered = deepcopy(rows)
            altered[index]["details"][key] = value
            self.write(altered, restart=45)
            self.reject()
        # A cancellation has no new writer, even if the restart occurs
        # after the entire first pair has finished.
        for cut in (17, 18):
            self.write(cancelled_inspection(), restart=cut+1)
            self.reject()

    def test_template_requires_isolated_seeded_repeats(self):
        for index, key, value in (
                (10, "round", True), (17, "isolation", 1), (24, "isolation", False),
                (31, "round", 1), (24, "side", "left"), (31, "handoff_sha256", "fe"*32),
                (10, "candidate_sha256", "00"*32), (17, "uid", 0), (24, "answers", ["1"]*9),
                (31, "answers", ["2"]*9), (10, "unknown", True)):
            with self.subTest(index=index, key=key):
                rows = template_inspection()
                rows[index]["details"][key] = value
                self.write(rows)
                self.reject()
        for seed in (None, 77):
            rows = template_inspection()
            other = template_inspection(seed=seed)
            rows[24:32] = other[24:32]
            self.write(rows)
            self.reject()
        self.write(template_inspection(seed=None))
        self.reject()

    def test_template_exact_lineage_and_cleanup(self):
        rows = template_inspection()
        for index, key, value in (
                (1, "source", IMAGE), (4, "source", GRADE_IMAGE), (11, "source", "disk-left1"),
                (12, "disk", "disk-left1"), (7, "disk", "disk-template"), (9, "nics", 1),
                (26, "disk", "disk-template"), (22, "machine", "machine-left1")):
            altered = deepcopy(rows)
            altered[index]["details"][key] = value
            self.write(altered)
            self.reject()
        for altered in (rows[:18]+rows[25:32]+rows[18:25]+rows[32:],
                        rows[:32]+rows[34:], rows[:32]+rows[36:40]+rows[32:36]+rows[40:],
                        rows[:48]+rows[56:58]+rows[48:56]+rows[58:],
                        rows[:56]+rows[58:]):
            self.write(deepcopy(altered))
            self.reject()

    def test_seeded_grade_vectors(self):
        for seed, pin in (
            (1, "a7c23546c83712022f2062b304d8fc5a8fc0280f62edae5d509edee4f7dd163a"),
            (42, "6caaac9293c1b421b8203579d343b8906f3a5c2e62c9b2a69c72963db0ec3639"),
            (0xffffffff, "b418893b53818fed63b61a705037bb70642af69429660aad19f027b152bbc199"),
        ):
            cases = seeded_cases(seed)
            self.assertEqual([len(case) for case in cases], [317, 318, 5, 2, 6, 14, 26, 46, 82])
            for case in cases[3:]:
                self.assertEqual(set(dict(case)), set(range(1, len(case)//2 + 1)))
                self.assertEqual(len(set(map(tuple, case))), len(case)//2)
            self.write(grade_inspection(seed=seed))
            counts, records = verify_records(self.path)
            self.assertEqual(counts["events"], 28)
            for i in (7, 14):
                details = records[i]["details"]
                self.assertEqual(details["seed"], seed)
                self.assertEqual(details["cases_sha256"], pin)
                self.assertEqual(len(details["answers"]), 9)

    def test_seeded_grade_requires_one_valid_seed_and_corresponding_cases(self):
        for wrong in (0, -1, 2**32, 1.0, True, None, "1"):
            with self.assertRaises(ValueError):
                seeded_cases(wrong)
            for index in (7, 14):
                rows = grade_inspection(seed=1)
                rows[index]["details"]["seed"] = wrong
                self.write(rows)
                self.reject()
        for key, value in (("seed", 42), ("cases_sha256", "a"*64),
                           ("answers", ["1"]*3), ("answers", ["0"]*8 + ["00"])):
            rows = grade_inspection(seed=1)
            for index in (7, 14):
                rows[index]["details"][key] = value
            self.write(rows)
            self.reject()

    def test_seeded_grade_rejects_mixed_modes_and_missing_trial(self):
        for index in (7, 14):
            for other in (None, 42):
                rows = grade_inspection(seed=1)
                rows[index] = grade_inspection(seed=other)[index]
                self.write(rows)
                self.reject()
        rows = grade_inspection(seed=1)
        del rows[14]
        self.write(rows, restart=15)
        self.reject()

    def test_seeded_grade_restart_only_after_both_trials(self):
        rows = grade_inspection(seed=2185029208)
        for cut in range(1, len(rows)):
            with self.subTest(cut=cut):
                self.write(deepcopy(rows), restart=cut+1)
                if cut == 15:
                    counts, records = verify_records(self.path)
                    self.assertEqual(counts, dict(events=28, operations=10, generations=2,
                                                  machines=2, disks=2, points=0))
                    self.assertEqual([r["action"] for r in records[14:16]], ["grade_trial", "stop"])
                else:
                    self.reject()

    def test_seeded_grade_restart_rejects_wrong_answers_and_extra_writers(self):
        for index in (7, 14):
            rows = grade_inspection(seed=42)
            rows[index]["details"]["answers"][-1] = "0"
            self.write(rows, restart=16)
            self.reject()
        self.write(grade_inspection(seed=42), restart=16)
        with closing(sqlite3.connect(self.db)) as db:
            for table in ("runs", "native_events", "outbox"):
                db.execute(f"UPDATE {table} SET generation=3 WHERE generation=2")
            db.commit()
        # A refused cleanup can acquire a generation without appending.
        self.assertEqual(verify(self.path)["generations"], 3)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE runs SET generation=4")
            db.commit()
        self.reject()
        self.write(grade_inspection(seed=42), restart=16, again=20)
        self.reject()

    def test_seeded_grade_lost_removal_writer_history(self):
        rows = grade_inspection(seed=2185029208)
        rows[18]["details"].update(recovered=True, absent_reads=2)
        self.write(rows, restart=16, again=19)
        counts, records, writers = verify_writers(self.path)
        self.assertEqual(writers, [(1, 1), (16, 2), (19, 3)])
        self.assertEqual(records, rows)
        self.assertEqual(records[18]["details"]["operation"], 18)
        self.assertEqual(counts, dict(events=28, operations=10, generations=3,
                                      machines=2, disks=2, points=0))
        with closing(sqlite3.connect(self.db)) as db:
            # Refused attempts can advance either fence without appending.
            for table in ("runs", "native_events", "outbox"):
                db.execute(f"UPDATE {table} SET generation=generation*2 WHERE generation>1")
            db.commit()
            self.assertEqual(verify_writers(self.path)[2], [(1, 1), (16, 4), (19, 6)])
            # Changing only the completing outbox writer must invalidate recovery.
            db.execute("UPDATE outbox SET generation=4 WHERE generation=6 AND kind='completed'")
            db.commit()
            self.reject()
        self.write(rows, restart=16, again=19)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE runs SET generation=4")
            db.execute("UPDATE native_events SET generation=4 WHERE seq=28")
            db.commit()
        self.reject()

    def test_seeded_grade_lost_removal_requires_exact_boundaries(self):
        rows = grade_inspection(seed=42)
        rows[18]["details"].update(recovered=True, absent_reads=2)
        for first, second in [(i, 19) for i in range(2, 19) if i != 16] + [
                (16, i) for i in range(17, 29) if i != 19] + [(16, None)]:
            with self.subTest(first=first, second=second):
                self.write(deepcopy(rows), restart=first, again=second)
                self.reject()
        fixed = grade_inspection()
        fixed[18]["details"].update(recovered=True, absent_reads=2)
        self.write(fixed, restart=16, again=19)
        self.reject()

    def test_seeded_grade_lost_removal_requires_exact_evidence(self):
        rows = grade_inspection(seed=42)
        self.write(rows, restart=16, again=19)
        self.reject()
        rows[18]["details"].update(recovered=True, absent_reads=2)
        for index, key, value in (
                (18, "machine", "machine-left"), (18, "recovered", 1),
                (18, "absent_reads", 1), (18, "absent_reads", 2.0),
                (18, "stopped_reads", 2), (16, "recovered", True),
                (7, "seed", 1), (14, "handoff_sha256", "ff"*32)):
            with self.subTest(index=index, key=key, value=value):
                altered = deepcopy(rows)
                altered[index]["details"][key] = value
                self.write(altered, restart=16, again=19)
                self.reject()
        for index in (7, 14):
            altered = deepcopy(rows)
            altered[index]["details"]["answers"][-1] = "0"
            self.write(altered, restart=16, again=19)
            self.reject()

    def test_grade_restart_boundaries(self):
        for complete in (False, True):
            rows = grade_inspection()
            if not complete:
                del rows[14]
            for cut in range(1, len(rows)):
                with self.subTest(complete=complete, cut=cut):
                    self.write(deepcopy(rows), restart=cut+1)
                    if cut in ((15, 19) if complete else (14,)):
                        self.assertEqual(verify(self.path),
                                         dict(events=len(rows), operations=10, generations=2,
                                              machines=2, disks=2, points=0))
                    else:
                        self.reject()

    def test_grade_restart_requires_exact_receipts(self):
        for cut in (14, 15, 19):
            rows = grade_inspection()
            if cut == 14:
                del rows[14]
            for index, row in enumerate(rows):
                if row["stage"] == "receipt":
                    altered = deepcopy(rows)
                    altered[index]["details"]["recovered"] = True
                    self.write(altered, restart=cut+1)
                    self.reject()
            self.write(rows, restart=cut+1)
            with closing(sqlite3.connect(self.db)) as db:
                for table in ("runs", "native_events", "outbox"):
                    db.execute(f"UPDATE {table} SET generation=3 WHERE generation=2")
                db.commit()
            self.assertEqual(verify(self.path)["generations"], 3)

        # A generation gap is allowed only if there were no intervening
        # writes. Split the first stop across two generations, making the
        # outbox consistent so it cannot independently explain the refusal.
        rows = grade_inspection()
        del rows[14]
        self.write(rows, restart=15)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE runs SET generation=3")
            db.execute("UPDATE native_events SET generation=3 WHERE seq>=16")
            db.execute("UPDATE outbox SET generation=3 WHERE operation>5 OR "
                       "(operation=5 AND kind='completed')")
            db.commit()
        self.reject()

    def test_grade_restart_scoring_gate(self):
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
            from infra.grade_evidence import closed_grade
            from infra.test_attachment_live import _encode

        handoff = dict(schema="tomo.handoff.v1", scope="task-v1")
        digest = hashlib.sha256(_encode(handoff)).hexdigest()
        for cut in (14, 15, 19):
            rows = grade_inspection(digest)
            if cut == 14:
                del rows[14]
            self.write(rows, restart=cut+1)
            with patch("infra.test_attachment_live.score", return_value={}) as score:
                with self.assertRaises(RuntimeError):
                    closed_grade(self.path, handoff, Path("grader"))
                if cut == 14:
                    with self.assertRaises(RuntimeError):
                        closed_grade(self.path, handoff, Path("grader"), repair=True)
                    score.assert_not_called()
                else:
                    result = closed_grade(self.path, handoff, Path("grader"), repair=True)
                    score.assert_called_once()
                    self.assertEqual(result["ledger"]["generations"], 2)

    def test_grade_bindings(self):
        for i, key, bad in ((1, "source", IMAGE), (8, "source", IMAGE), (4, "restore", 0),
                            (7, "uid", 65534.0), (14, "uid", 0), (7, "side", "right"),
                            (7, "cases_sha256", "a"*64), (14, "candidate_sha256", "b"*64),
                            (14, "handoff_sha256", "d"*64), (14, "extra", "untrusted"),
                            (11, "disk", "disk-left"), (13, "nics", 1), (15, "machine", "machine-left")):
            rows = grade_inspection()
            rows[i]["details"][key] = bad
            self.write(rows)
            self.reject()
        for pin in ("A"*64, "0"*63, "g"*64, None):
            self.write(grade_inspection(pin))
            self.reject()
        rows = grade_inspection()
        del rows[7]["details"]["handoff_sha256"]
        self.write(rows)
        self.reject()

    def test_grade_answer_format(self):
        for value in ([], ["1", "2"], ["1", "2", 3], ["1", "2", "-3"], ["1", "2", "03"],
                      ["1", "2", "３"], ["1", "2", str(2**64)], ["1", "2", "3\n"]):
            rows = grade_inspection()
            rows[7]["details"]["answers"] = value
            self.write(rows)
            self.reject()

    def test_scoped_tamper_requires_both_changes_in_both_rounds(self):
        rows = file_inspection(scoped=True, tamper=True)
        self.write(rows)
        self.assertEqual(verify(self.path)["events"], 70)
        self.write(file_inspection(tamper=True))
        self.reject()
        clean = file_inspection(scoped=True)
        for keys in (("test",), ("source", "source_bytes", "source_sha256")):
            altered = deepcopy(rows)
            for i in (25, 38):
                for key in keys:
                    altered[i]["details"]["files"]["right"][key] = clean[i]["details"]["files"]["right"][key]
            self.write(altered)
            self.reject()
        rows[38] = clean[38]
        self.write(rows)
        self.reject()

    def test_two_independent_file_inspections(self):
        rows = file_inspection()
        # Device order may change on another boot.
        for reading in rows[38]["details"]["attachment"]["readings"]:
            reading["left"]["device"] = "vdd"
        for index in (25, 38):
            files = rows[index]["details"]["files"]
            files["left"].update(bytes_read=1, needs_recovery=False)
            files["right"]["bytes_read"] = 16777216
        self.write(rows)
        self.assertEqual(verify(self.path), dict(events=70, generations=1, machines=3,
                                                disks=7, points=2, operations=27))

    def test_scoped_file_evidence(self):
        rows = file_inspection(scoped=True)
        self.write(rows)
        self.assertEqual(verify(self.path)["events"], 70)
        original = rows[25]["details"]["files"]["left"]
        for key, bad in (("scope", "task-v2"), ("source_sha256", "0"*64),
                         ("source_sha256", original["source_sha256"].upper()),
                         ("source_bytes", float(original["source_bytes"])),
                         ("source_bytes", original["source_bytes"] - 1),
                         ("source_bytes", True), ("extra", "unexpected")):
            altered = deepcopy(rows)
            for index in (25, 38):
                altered[index]["details"]["files"]["left"][key] = bad
            self.write(altered)
            self.reject()
        for key in ("scope", "source_sha256", "source_bytes"):
            altered = deepcopy(rows)
            for index in (25, 38):
                for entry in altered[index]["details"]["files"].values():
                    del entry[key]
            self.write(altered)
            self.reject()

    def test_scoped_file_evidence_cannot_mix_schemas(self):
        legacy = file_inspection()
        for side in ("left", "right"):
            rows = file_inspection(scoped=True)
            for index in (25, 38):
                rows[index]["details"]["files"][side] = legacy[index]["details"]["files"][side]
            self.write(rows)
            self.reject()
        for index in (25, 38):
            rows = file_inspection(scoped=True)
            rows[index] = legacy[index]
            self.write(rows)
            self.reject()

    def test_file_inspection_matches_fixture_even_for_shared_edits(self):
        for key, wrong in (("marker", "left\n"), ("source", "replacement"),
                           ("test", "assert retry_total == 50403"), ("bytes_read", 0),
                           ("bytes_read", 16777217), ("bytes_read", True),
                           ("needs_recovery", True), ("needs_recovery", 0), ("unknown", 0)):
            rows = file_inspection()
            for index in (25, 38):
                rows[index]["details"]["files"]["left"][key] = wrong
            self.write(rows)
            self.reject()
        rows = file_inspection()
        for index in (25, 38):
            rows[index]["details"]["scanner_sha256"] = "F"*64
        self.write(rows)
        self.reject()

    def test_file_inspection_rounds_must_agree(self):
        for key, value in (("bytes_read", 1), ("needs_recovery", True)):
            rows = file_inspection()
            rows[38]["details"]["files"]["right"][key] = value
            self.write(rows)
            self.reject()
        rows = file_inspection()
        report = rows[38]["details"]["attachment"]
        report["expected_copy_bytes"][0] = 8192
        for sample in report["readings"]:
            sample["left"]["bytes"] = 8192
        self.write(rows)
        self.reject()
        for index in (25, 38):
            rows = file_inspection()
            rows[index]["details"]["attachment"]["readings"][0]["left"]["writes"] = 1
            self.write(rows)
            self.reject()

    def test_file_inspection_lineage_order_and_teardown(self):
        for index, key, value in ((25, "round", True), (38, "round", 1), (38, "scanner_sha256", "f"*64),
                                  (27, "disk", "disk-inspector"), (29, "source", "frozen-1"),
                                  (32, "source", "frozen-0"), (35, "left", "disk-left"),
                                  (36, "machine", "inspector-vm"), (37, "right", "disk-right"),
                                  (39, "machine", "inspector-vm"), (51, "id", "disk-right")):
            rows = file_inspection()
            rows[index]["details"][key] = value
            self.write(rows)
            self.reject()
        rows = file_inspection()
        for altered in (rows[:25] + rows[26:], rows[:38] + rows[39:],
                        rows[:26] + rows[43:47] + rows[26:43] + rows[47:],
                        rows[:51] + rows[57:63] + rows[51:57] + rows[63:]):
            self.write(altered)
            self.reject()

    def test_correlated_tamper(self):
        self.write(trace("parallel", True), swap=True)
        self.reject()
        for index, field, value in ((-1, "rules", 9), (0, "empty_reads", 2.0),
                                    (6, "nics", False), (9, "frozen_boot", "private-d-a"),
                                    (10, "source", "bad"), (14, "disk", "private-d-b"),
                                    (-2, "id", "private-m-a"), (7, "parent", "other")):
            rows = trace()
            rows[index]["details"][field] = value
            self.write(rows)
            self.reject()
        self.write(trace()[:-1])
        self.reject()
        self.write(storage()[:10] + storage()[13:])
        self.reject()

    def test_disagreement(self):
        for change in ("UPDATE commands SET digest=zeroblob(32) WHERE id=1",
                       "UPDATE commands SET reply=x'00' WHERE id=1",
                       "DELETE FROM outbox WHERE seq=1",
                       "UPDATE runs SET generation=2",
                       "UPDATE native_events SET generation=2 WHERE seq=2",
                       "UPDATE native_events SET seq=100 WHERE seq=1",
                       "PRAGMA user_version=2"):
            self.write(trace())
            with closing(sqlite3.connect(self.db)) as db:
                db.execute(change)
                db.commit()
            self.reject()
        self.write(trace())
        raw = self.log.read_bytes()
        for changed in (raw[:-1], b" " + raw, raw + b"\n"):
            self.log.write_bytes(changed)
            self.reject()

    def test_private_and_redacted(self):
        self.write(trace())
        self.db.chmod(0o644)
        self.reject()
        cmd = [sys.executable, str(Path(__file__).with_name("check_native_ledger.py")), str(self.path)]
        result = subprocess.run(cmd, capture_output=True)
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (1, b"", b"native ledger verification failed\n"))
        self.db.chmod(0o600)
        self.assertEqual(json.loads(subprocess.check_output(cmd)), verify(self.path))
        self.log.rename(self.path / "other")
        self.log.symlink_to("other")
        self.reject()


if __name__ == "__main__":
    unittest.main()
