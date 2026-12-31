"""Verify a fork-to-grade bundle offline or collect one on a dedicated lab."""
import argparse
from contextlib import nullcontext
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

if __package__:
    from . import branch_capture, branch_cleanup, test_seeded_grade as bench
else:
    import branch_capture
    import branch_cleanup
    import test_seeded_grade as bench
import check_native_ledger as ledger

live = bench.live
require = live.require
SEED = 2185029208
SCHEMA = "tomo.branch-grade.v1"
HELD_SCHEMA = "tomo.branch-grade.held.v1"
RECOVERED = "tomo.branch-grade.v2"
RECONCILED = "tomo.branch-grade.v3"
RESUMED = "tomo.branch-grade.v4"
INSPECTED = "tomo.branch-grade.v5"
REPLACED = "tomo.branch-grade.v6"
RETIRED = "tomo.branch-grade.v7"
RECONCILED_INSPECTOR = "tomo.branch-grade.v8"
DISK_RECONCILED = "tomo.branch-grade.v9"
STOP_RECONCILED = "tomo.branch-grade.v11"
RETIREMENT_CHAIN = "tomo.branch-grade.v10"
# A stopped and retired first inspector adds 12 launch events, one
# abandonment, and five pairs of lifecycle intents and receipts.
REPLACEMENT = dict(events=162, operations=58, generations=1, machines=8, disks=14, points=3)
BOUNDARIES = {56: ("branch", "tomo.capture-interrupted.v1"),
              68: ("scan", "tomo.scan-interrupted.v1"),
              69: ("inspection", "tomo.inspection-interrupted.v1"),
              70: ("stop-retirement", "tomo.inspector-stop-pending.v1"),
              72: ("pending-retirement", "tomo.inspector-removal-pending.v1"),
              73: ("retirement", "tomo.retirement-interrupted.v1"),
              **{cut: ("disk-retirement", "tomo.inspector-disk-pending.v1") for cut in (74, 76, 78)}}
RETIREMENT_CUTS = {
    "disconnect_stop": (70, "--disconnect-stop-retirement-"),
    "disconnect_inspector": (72, "--disconnect-retirement-"),
    "interrupt_retirement": (73, "--interrupt-retirement-"),
    "disconnect_disk": (74, "--disconnect-disk-retirement-"),
    "disconnect_left": (76, "--disconnect-left-retirement-"),
    "disconnect_boot": (78, "--disconnect-boot-retirement-"),
}
BRANCH = dict(events=139, operations=49, generations=1, machines=7, disks=11, points=3)
# One hold acknowledgment and parent, A, B and D session bindings.
HELD = dict(BRANCH, events=144)
GRADE = dict(events=28, operations=10, generations=1, machines=2, disks=2, points=0)


def details(rows, action):
    return [r["details"] for r in rows if r["action"] == action]


def aliases(rows):
    """Preserve equality within one verified run. Never export provider IDs."""
    result = deepcopy(rows)
    # Keep the original barrier and session commitments verifiable after
    # redaction by applying the worker protocol's own per-run alias function.
    marker = None
    if len(rows) == HELD["events"]:
        [prepared] = details(rows, "prepared")
        marker = ledger.hex_value(prepared["marker"])
    names = {}
    for row in result:
        d = row["details"]
        for key in sorted(d):
            if (key in ("machine", "parent", "disk", "boot", "point", "frozen_boot", "id", "left", "right")
                    or (key == "source" and row["action"] == "copy_disk")) and isinstance(d[key], str):
                identity = d[key]
                if identity not in names:
                    names[identity] = (live._digest(f"{marker}/{identity}".encode()) if marker
                                       else f"r{len(names)+1:02d}")
                d[key] = names[identity]
    return result


def protocol(rows, expected, restart=None, again=None, *more):
    held = expected == HELD
    require(len(rows) == expected["events"], "invalid public trace")
    if held:
        # Lifecycle checks every new identity's format and every subsequent
        # reference. Hashing these public aliases a second time would lose
        # the link to the barrier signed off by the worker.
        require(rows[8]["action"] == "checkpoint_held" and restart in (None, 11)
                and again is None and not more, "invalid held branch")
    else:
        require(rows == aliases(rows), "invalid public trace")
    events = []
    elapsed = operations = 0
    pending = {}
    for i, raw in enumerate(rows, 1):
        if i == restart:
            expected_pending = {10: ("capture", None)} if held else {}
            if restart == 19 and len(rows) == 28 and rows[1]["details"].get("role") == "repoleft":
                expected_pending = {18: ("remove_machine", None)}
            require(pending == expected_pending, "operation spans restart")
            elapsed = 0
        if i in (again, *more):
            if restart == 69 and i-1 in ledger.INSPECTOR_RETIREMENT:
                require(pending == {i-1: (ledger.INSPECTOR_RETIREMENT[i-1], None)},
                        "wrong pending inspector operation")
            elif (restart, i) == (19, 23) and len(rows) == 28 and rows[1]["details"].get("role") == "repoleft":
                require(pending == {22: ("remove_machine", None)}, "wrong pending left removal")
            elif (restart, i) == (69, 74):
                require(not pending, "operation spans retirement restart")
            else:
                require(pending == {18: ("remove_machine", None)}, "wrong pending removal")
            elapsed = 0
        row = ledger.parse(bench.compact(raw))
        events.append(row)
        require(row["elapsed_us"] >= elapsed, "clock reversal")
        elapsed = row["elapsed_us"]
        if row["stage"] != "observed":
            op = row["details"].pop("operation")
            require(type(op) is int, "invalid operation")
            key = (row["action"], row["details"].get("role"))
            if row["stage"] == "intent":
                require(op == i, "misnumbered intent")
                pending[i] = key
                operations += 1
            else:
                require(row["stage"] == "receipt" and pending.pop(op, None) == key, "orphan receipt")
    require(not pending and operations == expected["operations"], "unsettled operations")
    inventory = events[0]["details"]
    token = ledger.hex_value(inventory["run_token"])
    require(bench.compact(inventory) == bench.compact(dict(run_token=token, rules=10,
            build="8c7846ee18fee6db", empty_reads=2)), "unexpected lab profile")
    lifecycle = ledger.Lifecycle(events, restart, again, more, public_held=held)
    lifecycle.check(inventory)
    for kind in ("machines", "disks", "points"):
        require(len(getattr(lifecycle, kind)) == expected[kind], "unexpected resource count")
    return token


def checked_challenges(pair):
    require(type(pair) in (list, tuple) and len(pair) == 2
            and all(type(secret) is bytes and len(secret) == 32 for secret in pair)
            and pair[0] != pair[1], "expected exactly two distinct 32-byte challenges")
    return tuple(pair)


def read_challenges(stream):
    raw = stream.read(65)
    return checked_challenges((raw[:32], raw[32:]))


def check_answers(rows, secret):
    checked = 0
    require(len(secret) == 32, "invalid challenge")
    for query in details(rows, "query"):
        response = query["response"]
        if response["status"] == "ready":
            nonce = ledger.hex_value(query["nonce"], 64)
            total = response["sum"]
            require(type(total) is int and 0 <= total < 2**64, "invalid challenge sum")
            data = b"tomograph/worker/v1" + secret + bytes.fromhex(nonce) + total.to_bytes(8, "big")
            require(live._digest(data) == response["digest"], "wrong challenge response")
            checked += 1
    require(checked == 8, "incomplete challenge replies")


def pins(args):
    pair = (ledger.hex_value(args.worker_sha256, 64), ledger.hex_value(args.scanner_sha256, 64))
    require(pair[0] != pair[1], "worker and scanner pins must differ")
    return pair


def check_pins(rows, expected):
    [plan] = details(rows, "branch_plan")
    require((plan["worker_sha256"], plan["scanner_sha256"]) == expected, "wrong artifacts")


def collect_grade(work, snapshot=None):
    counts, rows, writers = ledger.verify_writers(work)
    if snapshot is not None:
        check_continuation(snapshot, rows, writers)
    if counts["generations"] > 1:
        require(counts == dict(GRADE, generations=counts["generations"]), "wrong cleanup schedule")
        report = work/"report.json"
        live.private(report)
        require(report.stat().st_size == 0, "unexpected report from interrupted grader")
        require([i for i, _ in writers] in ([1, 16], [1, 16, 19]), "wrong writer transitions")
        restart = dict(first_event=16, generation=writers[1][1])
        if len(writers) == 3:
            restart["resume"] = dict(first_event=19, generation=writers[2][1])
        return public_rows(rows), restart
    return checked_report(work, counts, rows, None), None


def check_continuation(snapshot, rows, writers):
    prefix, fence, prior = snapshot
    require(bench.compact(rows[:len(prefix)]) == bench.compact(prefix)
            and writers == prior + [(len(prefix) + 1, fence + 1)],
            "evidence changed or unexpected writer generation")


def collect_arm(work, secret, expected, snapshot=None):
    counts, rows, writers = ledger.verify_writers(work)
    branch_capture.check_refusal(work, rows[:69], writers[-1][1] - 1 if writers[-1][0] == 70 else None)
    if snapshot is not None:
        check_continuation(snapshot, rows, writers)
    markers = tuple(i-1 for i, _ in writers[1:])
    require(writers[0] == (1, 1) and valid_markers(rows, markers)
            and writers[-1][1] == counts["generations"], "invalid inspection restart")
    public = checked_report(work, counts, rows, secret)
    check_pins(public, expected)
    # Include all actual writer fences in the history bound to the grade.
    for first, generation in writers[1:]:
        public[first-1]["writer_generation"] = generation
    return public


def collect(work, secret=None):
    counts, rows = live.verify_records(work)
    return checked_report(work, counts, rows, secret)


def arm_schedule(rows):
    for schedule in (BRANCH, HELD, REPLACEMENT):
        if len(rows) == schedule["events"]:
            return schedule
    raise RuntimeError("invalid arm length")


def checked_report(work, counts, rows, secret):
    schedule = arm_schedule(rows) if secret is not None else GRADE
    expected = schedule if secret is None else dict(schedule, generations=counts["generations"])
    require(counts == expected, "wrong private lifecycle")
    if secret is None:
        wanted = dict(schema="tomo.grade.v2", trials=details(rows, "grade_trial"), inventory_empty=True)
    else:
        check_answers(rows, secret)
        wanted = dict(schema="tomo.files.v2", rounds=details(rows, "file_check"), inventory_empty=True)
    report = work/"report.json"
    live.private(report)
    require(report.stat().st_size <= 16384 and bench.compact(wanted) == bench.compact(
        json.loads(report.read_bytes(), object_pairs_hook=live.unique)), "report and ledger disagree")
    return public_rows(rows)


def public_rows(rows):
    public = aliases(rows)
    inv = public[0]["details"]
    inv["run_token"] = live._digest(inv["run_token"].encode())[:32]
    public[-1]["details"]["run_token"] = inv["run_token"]
    return public


def valid_markers(rows, markers):
    if len(rows) == HELD["events"]:
        return markers in ((), (10,))
    if len(rows) != REPLACEMENT["events"]:
        return markers in ((), (56,), (69,))
    # The confirmed VM restart is its own drill. Other writer changes
    # correspond exactly to pending operations in the retirement sequence.
    return markers == (68, 73) or (markers[:1] == (68,)
            and markers[1:] == tuple(i for i in ledger.INSPECTOR_RETIREMENT if i in markers))


def restart_indices(rows):
    arm_schedule(rows)
    markers = tuple(i for i, row in enumerate(rows) if "writer_generation" in row)
    require(valid_markers(rows, markers), "invalid branch restart")
    return markers


def restart_index(rows):
    markers = restart_indices(rows)
    return markers[0] if markers else None


def arm_protocol(rows):
    markers = restart_indices(rows)
    if not markers:
        return protocol(rows, arm_schedule(rows))
    events = rows.copy()
    previous = 1
    for index in markers:
        events[index] = dict(rows[index])
        generation = events[index].pop("writer_generation")
        require(type(generation) is int and previous < generation < 2**63, "invalid inspection writer")
        previous = generation
    return protocol(events, arm_schedule(rows), *(i+1 for i in markers))


def held_pair(arms):
    held = [len(rows) == HELD["events"] for rows in arms]
    require(len(held) == 2 and held[0] == held[1], "mixed checkpoint schedules")
    return held[0]


def resumed_schema(arms):
    histories = [restart_indices(rows) for rows in arms]
    if held_pair(arms):
        return HELD_SCHEMA
    starts = {index for markers in histories for index in markers}
    if 70 in starts:
        return STOP_RECONCILED
    if starts.intersection((76, 78)) or any(len(markers) > 2 for markers in histories):
        return RETIREMENT_CHAIN
    if 74 in starts:
        return DISK_RECONCILED
    if 72 in starts:
        return RECONCILED_INSPECTOR
    if 73 in starts:
        return RETIRED
    if 68 in starts:
        return REPLACED
    if 69 in starts:
        return INSPECTED
    return RESUMED if 56 in starts else None


def admit(positive, negative, grader, seed=SEED):
    held_pair((positive, negative))
    witnesses = set()
    bindings = []
    for tamper, rows in enumerate((positive, negative)):
        token = arm_protocol(rows)
        [prepared] = details(rows, "prepared")
        fresh = {token, prepared["marker"], *(q["nonce"] for q in details(rows, "query"))}
        require(len(fresh) == 4 and witnesses.isdisjoint(fresh), "reused run or challenge")
        witnesses.update(fresh)
        [plan] = details(rows, "branch_plan")
        require(plan["tamper"] is bool(tamper), "wrong control")
        if tamper:
            require(plan == dict(previous, tamper=True), "artifact mismatch")
        previous = plan
        report = dict(schema="tomo.files.v2", rounds=details(rows, "file_check"))
        # Only the final sibling Points feed the two inspectors.
        ancestor = next(i for i, row in enumerate(rows) if row["action"] == "point_ready")
        # Drop the abandoned inspector from file selection only. The digest
        # below still commits to every dispatch, receipt and writer change.
        sources = rows[ancestor+1:56] + rows[79:] if restart_index(rows) == 68 else rows[ancestor+1:]
        bindings.append(live._handoff(dict(report=report), sources))
    handoff, control = bindings
    handoff.update(schema="tomo.branch-handoff.v1",
                   history_sha256=live._digest(bench.compact([positive, negative])))
    for side in bench.SIDES:
        result = bench.decision(grader, handoff["bindings"][side]["grade_input"]["scan"], seed)
        require(result["policy"] == "allow" and result["reason"] == "missing_trial"
                and result["reward"] is None, "unexpected admission")
    rejection = bench.decision(grader, control["bindings"]["right"]["grade_input"]["scan"], seed)
    require(rejection["policy"] == "reject" and rejection["functional"] == "skipped"
            and rejection["reason"] == "forbidden_change" and rejection["reward"] is None,
            "tamper control admitted")
    return handoff, rejection


def evaluate(positive, negative, grade, grader, recovery=None):
    handoff, rejection = admit(positive, negative, grader)
    again = None
    if recovery is not None:
        require(not held_pair((positive, negative)), "unsupported held grade restart")
        require(type(recovery) is dict and set(recovery) in (
                {"first_event", "generation"}, {"first_event", "generation", "resume"})
                and type(recovery["first_event"]) is int and recovery["first_event"] == 16
                and type(recovery["generation"]) is int and 2 <= recovery["generation"] < 2**63,
                "invalid grade recovery")
        if "resume" in recovery:
            resume = recovery["resume"]
            require(type(resume) is dict and set(resume) == {"first_event", "generation"}
                    and type(resume["first_event"]) is int and resume["first_event"] == 19
                    and type(resume["generation"]) is int
                    and recovery["generation"] < resume["generation"] < 2**63,
                    "invalid removal recovery")
            again = 19
    token = protocol(grade, GRADE, 16 if recovery else None, again)
    require(all(token != rows[0]["details"]["run_token"] for rows in (positive, negative)),
            "reused grade run")
    trials = details(grade, "grade_trial")
    decisions = bench.evaluate(grader, handoff, SEED, trials)
    return dict(seed=SEED, cases=len(ledger.seeded_cases(SEED)), decisions=decisions,
                tamper=rejection, handoff_sha256=trials[0]["handoff_sha256"],
                grade_sha256=live._digest(bench.compact([recovery, grade] if recovery else grade)))


def replay(bundle, grader, challenges=None, expected=None):
    require((challenges is None) == (expected is None), "review requires both challenges and artifact pins")
    if challenges is not None:
        challenges = checked_challenges(challenges)
    fields = {"schema", "positive", "negative", "grade", "summary"}
    schema = resumed_schema([bundle["positive"], bundle["negative"]])
    if schema == HELD_SCHEMA:
        require(bundle["schema"] == schema and set(bundle) == fields, "invalid held bundle")
    elif schema:
        require(bundle["schema"] == schema and set(bundle) in (fields, fields | {"grade_restart"})
                and type(bundle.get("grade_restart", {})) is dict, "invalid resumed capture")
    elif bundle["schema"] in (RECOVERED, RECONCILED):
        require(set(bundle) == fields | {"grade_restart"} and type(bundle["grade_restart"]) is dict
                and (bundle["schema"] == RECONCILED) == ("resume" in bundle["grade_restart"]),
                "missing recovery boundary")
    else:
        require(set(bundle) == fields and bundle["schema"] == SCHEMA, "invalid branch bundle")
    if challenges is not None:
        for name, secret in zip(("positive", "negative"), challenges, strict=True):
            check_pins(bundle[name], expected)
            check_answers(bundle[name], secret)
    summary = evaluate(bundle["positive"], bundle["negative"], bundle["grade"], grader, bundle.get("grade_restart"))
    require(bench.compact(summary) == bench.compact(bundle["summary"]), "summary mismatch")
    if challenges is not None:
        return dict(summary, challenge_replies_verified=16)
    return summary


def held_summary(raw, grader, challenges, expected):
    """Publish only aggregate results after checking both private capture recoveries."""
    bundle = json.loads(raw, object_pairs_hook=live.unique)
    require(challenges is not None and expected is not None, "challenge review required")
    result = replay(bundle, grader, challenges, expected)
    arms = bundle["positive"], bundle["negative"]
    require(bundle["schema"] == HELD_SCHEMA and all(restart_indices(arm) == (10,) for arm in arms),
            "both held checkpoints must recover")
    cases = ledger.seeded_cases(result["seed"])
    answers = [str(sum(dict(case).values())) for case in cases]
    trials = details(bundle["grade"], "grade_trial")
    require([t["side"] for t in trials] == ["left", "right"], "wrong grade order")
    scores = [sum(a == b for a, b in zip(t["answers"], answers, strict=True)) for t in trials]
    tamper = result["tamper"]
    require(scores == [1, 9] and [result["decisions"][k]["reward"] for k in ("left", "right")] == [0, 1]
            and (tamper["functional"], tamper["policy"], tamper["reward"]) == ("skipped", "reject", None),
            "unexpected grade or protected edit")
    return dict(events=sum(map(len, arms)) + len(bundle["grade"]), original=scores[0], repair=scores[1],
                cases=len(cases), protected_edit="rejected", verified_replies=result["challenge_replies_verified"],
                sha256=live._digest(raw))


def publish_bundle(job, arms, grader, snapshot=None):
    grade, recovery = collect_grade(job/"grade", snapshot)
    bundle = dict(schema=SCHEMA, positive=arms[0], negative=arms[1], grade=grade,
                  summary=evaluate(*arms, grade, grader, recovery))
    if recovery:
        bundle.update(schema=RECONCILED if "resume" in recovery else RECOVERED, grade_restart=recovery)
    bundle["schema"] = resumed_schema(arms) or bundle["schema"]
    live.publish(job, "bundle.json", live._encode(bundle))
    return bundle


def recover(args, challenges, driver=None, *, disconnect=False, check_only=False):
    """Offline unless the operator explicitly requests active cleanup."""
    require(not (disconnect and check_only), "cannot interrupt a grade check")
    require(not (disconnect or check_only) or driver is not None, "missing live driver")
    require(re.fullmatch(r"branch-[a-z0-9_]{8}", args.recover), "invalid branch job")
    expected = pins(args)
    root = args.root.resolve(strict=True)
    live.private(root, directory=True)
    job = root/args.recover
    lock_path = root/"native.lock"
    live.private(lock_path)
    with branch_capture.private_open(lock_path, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        live.private(job, directory=True)
        arms = []
        for name, secret in zip(("positive", "negative"), challenges, strict=True):
            rows = collect_arm(job/name, secret, expected)
            arms.append(rows)
        handoff, _ = admit(*arms, args.grader)
        request = job/"request.json"
        live.private(request)
        require(stat.S_IMODE(request.stat().st_mode) == 0o400
                and request.read_bytes() == bench.compact(bench.request(handoff, SEED)),
                "grade request mismatch")
        snapshot = None
        if driver is not None:
            snapshot = branch_cleanup.reconcile(job, driver, lock, live.cli_env(), args.grader, handoff, SEED,
                                                disconnect=disconnect, check_only=check_only)
            if check_only:
                return snapshot
            if disconnect:
                return dict(schema="tomo.branch-removal-pending.v1", published=False)
        return publish_bundle(job, arms, args.grader, snapshot)


def verified_prefix(path, secret, expected, name, env):
    prefix, fence, writers = ledger.branch_snapshot_with_writers(path, endpoint="http://" + env["VIRTAX_API"] + ":7400")
    require(fence < 2**63 - 1, "writer generation exhausted")
    check_answers(prefix, secret)
    check_pins(prefix, expected)
    require(details(prefix, "branch_plan")[0]["tamper"] is (name == "negative"),
            "wrong interrupted control")
    return prefix, fence, writers


def inspection_log(path, lock, env, identity, secret, expected, *, repair, interrupt=None):
    job = path.parent
    lock_path = job.parent/"native.lock"
    report = path/"report.json"
    live.private(path, directory=True)
    live.private(report)
    prior = report.stat()

    def validate(rows):
        live.private(lock_path)
        require(os.path.samestat(os.fstat(lock.fileno()), lock_path.lstat())
                and branch_capture.pending_arm(job, identity) == path.name, "capture changed during repair")
        with branch_capture.private_open(report, "rb", prior_report=prior):
            branch_capture.check_refusal(path, rows, 1)
        check_answers(rows, secret)
        check_pins(rows, expected)
        require(details(rows, "branch_plan")[0]["tamper"] is (path.name == "negative"),
                "wrong interrupted control")

    # cli_env strips the scheme and port. Native::open binds the full SDK URL.
    endpoint = "http://" + env["VIRTAX_API"] + ":7400"
    size = ledger.inspection_projection(path, endpoint, validate,
                                        lambda rows: branch_capture.retained(rows, env),
                                        repair=repair, interrupt=interrupt)
    if not repair:
        return dict(schema="tomo.inspection-log-interrupted.v1", arm=path.name, events=69, generation=1,
                    missing_bytes=size, inventory_reads=2, challenge_replies_verified=8, published=False)
    return dict(schema="tomo.inspection-log-repair.v1", arm=path.name, events=69, generation=1,
                appended_bytes=size, inventory_reads=4, challenge_replies_verified=8, published=False)


def grade_interrupt_conflict(args):
    # Grading may be interrupted only when this invocation completes both
    # captures. A pending capture can finish with an ordinary resume.
    return args.interrupt_grade and any(getattr(args, name, False) for name in (
        "interrupt_capture", "interrupt_scan", "interrupt_inspection", "interrupt_projection",
        *RETIREMENT_CUTS, "interrupt_repair", "check_only", "refuse_inspection",
        "retire_inspector", "repair_inspection_log", "disconnect_removal"))


def run(args, challenges, *, finish_held=None, held_lock=None, pool=None):
    require(not grade_interrupt_conflict(args), "grade interruption requires a plain capture")
    check_only = getattr(args, "check_only", False)
    refuse = getattr(args, "refuse_inspection", False)
    retire = getattr(args, "retire_inspector", False)
    selected = [value for flag, value in RETIREMENT_CUTS.items() if getattr(args, flag, False)]
    require(len(selected) <= 1, "choose one retirement interruption")
    retirement_cut, retirement_flag = selected[0] if selected else (None, None)
    projection = getattr(args, "interrupt_projection", False)
    cuts = [n for n, requested in ((69, projection), (56, args.interrupt_capture), (68, getattr(args, "interrupt_scan", False)),
                                   (69, args.interrupt_inspection)) if requested]
    require(len(cuts) <= 1, "choose one interruption boundary")
    repair = getattr(args, "repair_inspection_log", False)
    repair_cut = getattr(args, "interrupt_repair", None)
    if repair_cut is not None:
        require(repair and repair_cut in ledger.REPAIR_CUTS, "repair drill requires explicit repair")
    if repair:
        require(args.resume_capture and not (check_only or refuse or retire or cuts
                or retirement_cut or args.interrupt_grade), "repair requires a separate capture resume")
    if retirement_cut:
        require(retire and not (cuts or args.interrupt_grade), "retirement interruption requires only retirement")
    if retire:
        require(args.resume_capture and not (check_only or refuse), "retirement requires an explicit resume")
    if check_only or refuse:
        require(not (check_only and refuse), "cannot inject during a read-only check")
        require(args.resume_capture and not (cuts or args.interrupt_grade), "check requires a pending capture")
    held = getattr(args, "held_checkpoint", False)
    disconnect = getattr(args, "disconnect_checkpoint", False)
    require(not disconnect or (held and not check_only), "disconnect requires a held capture")
    require(not held or not (repair or refuse or retire or cuts or args.interrupt_grade),
            "held checkpoint requires separate capture and grade workflows")
    require(pool is None or (held and held_lock is not None and (disconnect or check_only or finish_held)),
            "disk pool requires exclusive held pipeline")
    root = args.root.resolve(strict=True)
    live.private(root, directory=True)
    env = live.cli_env()
    expected = pins(args)
    binary, worker, scanner = [p.resolve(strict=True) for p in
                               (args.live_disposable, args.worker, args.scanner)]
    lock_path = root/"native.lock"
    if args.resume_capture is not None:
        require(re.fullmatch(r"branch-[a-z0-9_]{8}", args.resume_capture), "invalid capture job")
        live.private(lock_path)
    if held_lock is not None:
        require(held and os.path.samestat(os.fstat(held_lock.fileno()), lock_path.lstat()),
                "wrong pipeline lock")
    with (nullcontext(held_lock) if held_lock is not None else
          branch_capture.private_open(lock_path, "rb" if args.resume_capture else "a")) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pending = None
        if args.resume_capture:
            job = root/args.resume_capture
            identity = branch_capture.identity(job, expected, challenges, binary, args.grader, env, held=held)
            pending = branch_capture.pending_arm(job, identity)
            require(not disconnect or pending == "positive", "no remaining arm to interrupt")
        else:
            job = Path(tempfile.mkdtemp(prefix="branch-", dir=root))
            identity = branch_capture.identity(job, expected, challenges, binary, args.grader, env, held=held)
            require(live.publish(job, "capture.json", identity), "duplicate capture")
            if held_lock is not None:
                require(live.publish(job, "questions.bin", b"".join(challenges)), "duplicate questions")
            print(f"Private branch job {job.name}", file=sys.stderr, flush=True)
        arms = []
        artifacts = [worker, expected[0], scanner, expected[1]]
        for (name, side), secret in zip((("positive", "grade"), ("negative", "tamper")),
                                        challenges, strict=True):
            path = job/name
            snapshot = None
            if held and pending == name:
                snapshot, prior = branch_capture.held_snapshot(path, lock, identity, expected, secret, env, pool=pool)
                if check_only:
                    return dict(schema="tomo.held-check.v1", arm=name, events=10,
                                generation=snapshot[1], inventory_reads=2, published=False)
                branch_capture.drive(path, lock, env, [binary, "--resume-held-branch-"+side, *artifacts],
                                     secret, prior, pool=pool)
                pending = None
            elif pending == name:
                if repair:
                    return inspection_log(path, lock, env, identity, secret, expected,
                                          repair=True, interrupt=repair_cut)
                snapshot = verified_prefix(path, secret, expected, name, env)
                prefix, fence, writers = snapshot
                if retirement_cut:
                    require(len(prefix) == 68 or (retirement_cut in ledger.INSPECTOR_RETIREMENT and len(prefix) in ledger.INSPECTOR_RETIREMENT
                            and len(prefix) < retirement_cut),
                            "retirement interruption requires an unfinished scan or earlier pending removal")
                if refuse:
                    require(len(prefix) == 69 and fence == 1, "refusal requires first inspection restart")
                if not check_only:
                    require(retire == (len(prefix) in (68, 73, *ledger.INSPECTOR_RETIREMENT)),
                            "--retire-inspector required exclusively for an unfinished scan")

                def recheck(generation, history=prefix, transitions=writers):
                    require(os.path.samestat(os.fstat(lock.fileno()), lock_path.lstat())
                            and branch_capture.pending_arm(job, identity) == name
                            and bench.compact(verified_prefix(path, secret, expected, name, env))
                            == bench.compact((history, generation, transitions)), "capture changed during inventory")

                prior, observed = branch_capture.check_retained(path, prefix, env)
                with branch_capture.private_open(path/"report.json", "rb", prior_report=prior):
                    recheck(fence)
                    branch_capture.check_refusal(path, prefix, fence)
                if refuse:
                    command = [binary, "--refuse-inspection-"+side, *artifacts]
                    branch_capture.refuse(path, lock, env, command, secret, prefix, prior, observed, recheck)
                    return dict(schema="tomo.inspection-refused.v1", arm=name, events=69,
                                generation=2, next_generation=3, inventory_reads=4,
                                challenge_replies_verified=8, published=False)
                if check_only:
                    return dict(schema="tomo.capture-check.v1", arm=name, events=len(prefix),
                                generation=fence, next_generation=fence+1, inventory_reads=2,
                                challenge_replies_verified=8, published=False)
                if retirement_cut:
                    branch_capture.drive(path, lock, env, [binary, retirement_flag+side, *artifacts], secret, prior)
                    after, generation, transitions = verified_prefix(path, secret, expected, name, env)
                    require(len(after) == retirement_cut and generation == fence + 1, "wrong retirement interruption")
                    check_continuation(snapshot, after, transitions)
                    branch_capture.retained(after, env)
                    with branch_capture.private_open(path/"report.json", "rb", prior_report=prior):
                        recheck(generation, after, transitions)
                        branch_capture.check_refusal(path, after, generation)
                    return dict(schema=BOUNDARIES[retirement_cut][1], arm=name, events=retirement_cut, generation=generation,
                                next_generation=generation+1, inventory_reads=2, published=False)
                flag = "--resume-" + BOUNDARIES[len(prefix)][0] + "-"
                branch_capture.drive(path, lock, env, [binary, flag+side, *artifacts],
                                     secret, prior)
                pending = None
            elif pending is None:
                path.mkdir(mode=0o700)
                if disconnect:
                    command = [binary, "--disconnect-held-branch-"+side, *artifacts]
                    branch_capture.drive(path, lock, env, command, secret, pool=pool)
                    snapshot, _ = branch_capture.held_snapshot(path, lock, identity, expected, secret, env, pool=pool)
                    require(snapshot[1] == 1, "unexpected first writer")
                    return dict(schema="tomo.held-pending.v1", job=job.name, arm=name, events=10,
                                generation=1, published=False)
                if cuts:
                    stage, schema = BOUNDARIES[cuts[0]]
                    if projection:
                        stage = "projection"
                    flag = "--interrupt-" + stage + "-"
                    branch_capture.drive(path, lock, env, [binary, flag+side, *artifacts], secret)
                    if projection:
                        return inspection_log(path, lock, env, identity, secret, expected, repair=False)
                    prefix, _, _ = verified_prefix(path, secret, expected, name, env)
                    require(len(prefix) == cuts[0], "wrong interruption")
                    return dict(schema=schema, arm=name, published=False)
                flag = "--held-branch-" if held else "--live-branch-"
                live.execute(root, lock, env, [binary, flag+side, *artifacts],
                             secret, work=path)
            rows = collect_arm(path, secret, expected, snapshot)
            require(bool(details(rows, "checkpoint_held")) == held, "wrong checkpoint mode")
            require(details(rows, "branch_plan")[0]["tamper"] is (name == "negative"),
                    "wrong capture control")
            arms.append(rows)
        if finish_held is not None:
            require(held and args.resume_capture and not disconnect, "expected held recovery")
            return finish_held(job, lock, arms)
        handoff, _ = admit(*arms, args.grader)
        payload = bench.compact(bench.request(handoff, SEED))
        live.publish(job, "request.json", payload)
        path = job/"grade"
        path.mkdir(mode=0o700)
        attempt = branch_cleanup.identity(job, payload, binary, args.grader, env)
        require(live.publish(job, "attempt.json", attempt), "duplicate attempt")
        if args.interrupt_grade:
            branch_cleanup.interrupt(path, binary, lock, env, payload)
            return dict(schema="tomo.branch-interrupted.v1", published=False)
        live.execute(root, lock, env, [binary, "--live-seeded-grade"], payload, work=path)
        return publish_bundle(job, arms, args.grader)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--grader", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live-disposable", type=Path)
    mode.add_argument("--replay", type=Path)
    mode.add_argument("--recover", metavar="JOB", help="offline publication from closed journals")
    mode.add_argument("--resume-grade", metavar="JOB", help="clean up two retained seeded graders")
    parser.add_argument("--resume-capture", metavar="JOB", help="continue a captured fork into inspection")
    parser.add_argument("--repair-inspection-log", action="store_true",
                        help="append only missing bytes of committed first scan event 69, then stop")
    parser.add_argument("--check-only", action="store_true",
                        help="verify pending capture or grading evidence and CLI inventory without starting a driver")
    parser.add_argument("--refuse-inspection", action="store_true",
                        help="fault drill refusing the first inspection restart, leaving resources running")
    parser.add_argument("--retire-inspector", action="store_true",
                        help="retire the interrupted inspector and its disks, then run two fresh inspections")
    parser.add_argument("--held-checkpoint", action="store_true",
                        help="seal the parent and bind sessions on both grading arms")
    cut = parser.add_mutually_exclusive_group()
    cut.add_argument("--disconnect-checkpoint", action="store_true",
                     help="lose the capture reply on the next fresh held arm")
    cut.add_argument("--interrupt-repair", choices=ledger.REPAIR_CUTS,
                     help="fault drill killing this repair process during append or around fsync")
    cut.add_argument("--interrupt-projection", action="store_true",
                     help="kill after scan commit before JSONL (positive) or midway through it (negative)")
    cut.add_argument("--disconnect-stop", action="store_true",
                     help="drop the inspector stop reply before removal")
    cut.add_argument("--disconnect-disk", action="store_true",
                     help="drop the right inspector disk removal reply after confirmed VM removal")
    cut.add_argument("--disconnect-left", action="store_true",
                     help="drop the left inspector copy removal reply")
    cut.add_argument("--disconnect-boot", action="store_true",
                     help="drop the inspector boot disk removal reply")
    cut.add_argument("--disconnect-inspector", action="store_true",
                     help="drop inspector VM removal reply and kill the controller before any disk removal")
    cut.add_argument("--interrupt-retirement", action="store_true",
                     help="kill after confirmed inspector removal, before disk retirement")
    cut.add_argument("--interrupt-scan", action="store_true", help="kill during the first inspection")
    cut.add_argument("--interrupt-inspection", action="store_true", help="kill after the next first scan")
    cut.add_argument("--interrupt-capture", action="store_true", help="kill after the next sibling pair")
    parser.add_argument("--driver", type=Path, help="same live driver for --resume-grade")
    parser.add_argument("--disconnect-removal", action="store_true",
                        help="fault drill dropping the first grader removal reply and killing cleanup")
    parser.add_argument("--interrupt-grade", action="store_true", help="interrupt grading after a fresh capture or plain capture resume")
    parser.add_argument("--review-stdin", action="store_true",
                        help="read two distinct 32-byte challenges, positive then negative")
    for name in ("root", "scanner", "worker"):
        parser.add_argument("--"+name, type=Path)
    for name in ("scanner", "worker"):
        parser.add_argument("--"+name+"-sha256")
    parser.add_argument("--held-summary", action="store_true",
                        help="verify both held recoveries and print counts and the file digest only")
    args = parser.parse_args()
    if args.held_summary and not (args.replay and args.review_stdin):
        parser.error("--held-summary requires --replay and --review-stdin")
    if args.held_checkpoint and not (args.live_disposable and args.review_stdin):
        parser.error("--held-checkpoint requires --live-disposable and --review-stdin")
    if args.disconnect_checkpoint and not args.held_checkpoint:
        parser.error("--disconnect-checkpoint requires --held-checkpoint")
    os.umask(0o077)
    args.grader = args.grader.resolve(strict=True)
    interrupt = args.interrupt_capture or args.interrupt_inspection or args.interrupt_scan or args.interrupt_projection
    if args.interrupt_repair and not args.repair_inspection_log:
        parser.error("--interrupt-repair requires --repair-inspection-log")
    if args.repair_inspection_log and not args.resume_capture:
        parser.error("--repair-inspection-log requires --resume-capture")
    for flag in RETIREMENT_CUTS:
        if getattr(args, flag) and not args.retire_inspector:
            parser.error("--" + flag.replace("_", "-") + " requires --retire-inspector")
    if args.retire_inspector and (not args.resume_capture or args.check_only or args.refuse_inspection):
        parser.error("--retire-inspector requires --resume-capture without --check-only or --refuse-inspection")
    if args.refuse_inspection and (not args.resume_capture or args.check_only or interrupt):
        parser.error("--refuse-inspection requires --resume-capture without check or interruption flags")
    if args.check_only and (not (args.resume_capture or args.resume_grade)
                            or interrupt or args.disconnect_removal):
        parser.error("--check-only requires capture or grade resume without interruption flags")
    if grade_interrupt_conflict(args):
        parser.error("--interrupt-grade requires a fresh capture or plain capture resume")
    if args.resume_capture is not None or interrupt:
        if not args.live_disposable or not args.review_stdin:
            parser.error("capture recovery requires --live-disposable and --review-stdin")
    if args.disconnect_removal and args.resume_grade is None:
        parser.error("--disconnect-removal requires --resume-grade")
    if args.interrupt_grade and not (args.live_disposable and args.review_stdin):
        parser.error("interruption requires --live-disposable and --review-stdin")
    if args.resume_grade is not None:
        if not args.driver or not os.environ.get("VIRTAX_API") or not os.environ.get("VIRTAX_API_KEY"):
            parser.error("active cleanup requires --driver and dedicated credentials")
        args.recover = args.resume_grade
    elif args.driver:
        parser.error("--driver requires --resume-grade")
    if not args.live_disposable and (args.worker or args.scanner):
        parser.error("worker and scanner paths are only used for live runs")
    if args.replay and args.root:
        parser.error("replay does not use a lab root")
    if args.recover is not None and not args.review_stdin:
        parser.error("recovery requires --review-stdin")
    if args.replay and not args.review_stdin and (args.worker_sha256 or args.scanner_sha256):
        parser.error("pin verification requires --review-stdin")
    if not args.replay and not args.root:
        parser.error("a private lab root is required")
    if args.live_disposable and not (args.worker and args.scanner and os.environ.get("VIRTAX_API")
                                     and os.environ.get("VIRTAX_API_KEY")):
        parser.error("live collection requires both artifacts and dedicated credentials")
    if (args.review_stdin or not args.replay) and not (args.worker_sha256 and args.scanner_sha256):
        parser.error("both artifact pins are required")
    expected = pins(args) if args.review_stdin or not args.replay else None
    challenges = read_challenges(sys.stdin.buffer) if args.review_stdin else None
    if args.replay:
        limit = 2 << 20
        with args.replay.open("rb") as stream:
            raw = stream.read(limit + 1)
        require(len(raw) <= limit, "oversized branch recording")
        if args.held_summary:
            result = held_summary(raw, args.grader, challenges, expected)
        else:
            bundle = json.loads(raw, object_pairs_hook=live.unique)
            result = replay(bundle, args.grader, challenges, expected)
    elif args.recover is not None:
        result = recover(args, challenges, args.driver.resolve(strict=True) if args.driver else None,
                         disconnect=args.disconnect_removal, check_only=args.check_only)
    else:
        result = run(args, challenges or (os.urandom(32), os.urandom(32)))
    print(bench.compact(result).decode())


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, IndexError, TypeError, RuntimeError) as exc:
        raise SystemExit(f"Branch verification failed ({type(exc).__name__})") from None
