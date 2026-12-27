"""Verify a fork-to-grade bundle offline or collect one on a dedicated lab."""
import argparse
from copy import deepcopy
import fcntl
import json
import os
from pathlib import Path
import tempfile

if __package__:
    from . import test_seeded_grade as bench
else:
    import test_seeded_grade as bench
import check_native_ledger as ledger

live = bench.live
require = live.require
SEED = 2185029208
SCHEMA = "tomo.branch-grade.v1"
BRANCH = dict(events=139, operations=49, generations=1, machines=7, disks=11, points=3)
GRADE = dict(events=28, operations=10, generations=1, machines=2, disks=2, points=0)


def details(rows, action):
    return [r["details"] for r in rows if r["action"] == action]


def aliases(rows):
    """Preserve equality within one verified run. Never export provider IDs."""
    result = deepcopy(rows)
    names = {}
    for row in result:
        d = row["details"]
        for key in sorted(d):
            if (key in ("machine", "parent", "disk", "point", "frozen_boot", "id", "left", "right")
                    or (key == "source" and row["action"] == "copy_disk")) and isinstance(d[key], str):
                d[key] = names.setdefault(d[key], f"r{len(names)+1:02d}")
    return result


def protocol(rows, expected):
    require(len(rows) == expected["events"] and rows == aliases(rows), "invalid public trace")
    events = []
    elapsed = operations = 0
    pending = {}
    for i, raw in enumerate(rows, 1):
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
                require(row["stage"] == "receipt" and pending.pop(op) == key, "orphan receipt")
    require(not pending and operations == expected["operations"], "unsettled operations")
    inventory = events[0]["details"]
    token = ledger.hex_value(inventory["run_token"])
    require(bench.compact(inventory) == bench.compact(dict(run_token=token, rules=10,
            build="8c7846ee18fee6db", empty_reads=2)), "unexpected lab profile")
    lifecycle = ledger.Lifecycle(events, None)
    lifecycle.check(inventory)
    for kind in ("machines", "disks", "points"):
        require(len(getattr(lifecycle, kind)) == expected[kind], "unexpected resource count")
    return token


def collect(work, secret=None):
    counts, rows = live.verify_records(work)
    require(counts == (GRADE if secret is None else BRANCH), "wrong private lifecycle")
    if secret is None:
        wanted = dict(schema="tomo.grade.v2", trials=details(rows, "grade_trial"), inventory_empty=True)
    else:
        require(len(secret) == 32, "invalid challenge")
        for query in details(rows, "query"):
            response = query["response"]
            if response["status"] == "ready":
                data = (b"tomograph/worker/v1" + secret + bytes.fromhex(query["nonce"])
                        + response["sum"].to_bytes(8, "big"))
                require(live._digest(data) == response["digest"], "wrong challenge response")
        wanted = dict(schema="tomo.files.v2", rounds=details(rows, "file_check"), inventory_empty=True)
    report = work/"report.json"
    live.private(report)
    require(report.stat().st_size <= 16384 and bench.compact(wanted) == bench.compact(
        json.loads(report.read_bytes(), object_pairs_hook=live.unique)), "report and ledger disagree")
    public = aliases(rows)
    inv = public[0]["details"]
    inv["run_token"] = live._digest(inv["run_token"].encode())[:32]
    public[-1]["details"]["run_token"] = inv["run_token"]
    return public


def admit(positive, negative, grader):
    witnesses = set()
    bindings = []
    for tamper, rows in enumerate((positive, negative)):
        token = protocol(rows, BRANCH)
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
        bindings.append(live._handoff(dict(report=report), rows[ancestor+1:]))
    handoff, control = bindings
    handoff.update(schema="tomo.branch-handoff.v1",
                   history_sha256=live._digest(bench.compact([positive, negative])))
    for side in bench.SIDES:
        result = bench.decision(grader, handoff["bindings"][side]["grade_input"]["scan"], SEED)
        require(result["policy"] == "allow" and result["reason"] == "missing_trial"
                and result["reward"] is None, "unexpected admission")
    rejection = bench.decision(grader, control["bindings"]["right"]["grade_input"]["scan"], SEED)
    require(rejection["policy"] == "reject" and rejection["functional"] == "skipped"
            and rejection["reason"] == "forbidden_change" and rejection["reward"] is None,
            "tamper control admitted")
    return handoff, rejection


def evaluate(positive, negative, grade, grader):
    handoff, rejection = admit(positive, negative, grader)
    token = protocol(grade, GRADE)
    require(all(token != rows[0]["details"]["run_token"] for rows in (positive, negative)),
            "reused grade run")
    trials = details(grade, "grade_trial")
    decisions = bench.evaluate(grader, handoff, SEED, trials)
    return dict(seed=SEED, cases=len(ledger.seeded_cases(SEED)), decisions=decisions,
                tamper=rejection, handoff_sha256=trials[0]["handoff_sha256"],
                grade_sha256=live._digest(bench.compact(grade)))


def replay(bundle, grader):
    require(set(bundle) == {"schema", "positive", "negative", "grade", "summary"}
            and bundle["schema"] == SCHEMA, "invalid branch bundle")
    summary = evaluate(bundle["positive"], bundle["negative"], bundle["grade"], grader)
    require(bench.compact(summary) == bench.compact(bundle["summary"]), "summary mismatch")
    return summary


def run(args):
    root = args.root.resolve(strict=True)
    live.private(root, directory=True)
    env = live.cli_env()
    pins = [ledger.hex_value(pin, 64) for pin in (args.worker_sha256, args.scanner_sha256)]
    binary, worker, scanner = [p.resolve(strict=True) for p in
                               (args.live_disposable, args.worker, args.scanner)]
    with (root/"native.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        job = Path(tempfile.mkdtemp(prefix="branch-", dir=root))
        arms = []
        for name, flag in (("positive", "--live-branch-grade"), ("negative", "--live-branch-tamper")):
            secret = os.urandom(32)
            path = job/name
            path.mkdir(mode=0o700)
            live.execute(root, lock, env, [binary, flag, worker, pins[0], scanner, pins[1]],
                         secret, work=path)
            rows = collect(path, secret)
            [plan] = details(rows, "branch_plan")
            require([plan["worker_sha256"], plan["scanner_sha256"]] == pins, "wrong artifacts")
            arms.append(rows)
        handoff, _ = admit(*arms, args.grader)
        payload = bench.compact(bench.request(handoff, SEED))
        live.publish(job, "request.json", payload)
        path = job/"grade"
        path.mkdir(mode=0o700)
        live.execute(root, lock, env, [binary, "--live-seeded-grade"], payload, work=path)
        grade = collect(path)
        bundle = dict(schema=SCHEMA, positive=arms[0], negative=arms[1], grade=grade,
                      summary=evaluate(*arms, grade, args.grader))
        live.publish(job, "bundle.json", live._encode(bundle))
        return bundle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--grader", type=Path, required=True)
    for name in ("replay", "root", "live-disposable", "scanner", "worker"):
        parser.add_argument("--"+name, type=Path)
    for name in ("scanner", "worker"):
        parser.add_argument("--"+name+"-sha256")
    args = parser.parse_args()
    os.umask(0o077)
    args.grader = args.grader.resolve(strict=True)
    if args.replay:
        result = replay(json.loads(args.replay.read_bytes(), object_pairs_hook=live.unique), args.grader)
    else:
        if not all(value for key, value in vars(args).items() if key != "replay") or not all(
                os.environ.get(k) for k in ("VIRTAX_API", "VIRTAX_API_KEY")):
            parser.error("live collection requires all paths, both pins and dedicated credentials")
        result = run(args)
    print(bench.compact(result).decode())


if __name__ == "__main__":
    main()
