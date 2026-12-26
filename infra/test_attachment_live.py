"""Qualify unmounted named copies on an exclusive disposable Virtax lab."""
import argparse
import fcntl
import hashlib
import json
import re
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_native_ledger import private, verify_records
if __package__:
    from .grade_evidence import closed_grade
    from .grade_store import publish
    from .test_live_crash import cli_env, inventory, require, unique
else:
    from grade_evidence import closed_grade
    from grade_store import publish
    from test_live_crash import cli_env, inventory, require, unique


def _checked(work, pin):
    counts, rows = verify_records(work)
    expected = (dict(events=47, operations=18, generations=1, machines=2, disks=4, points=2)
                if pin is None else dict(events=70, operations=27, generations=1, machines=3, disks=7, points=2))
    require(counts == expected, "unexpected attachment lifecycle")
    if pin is None:
        [sample] = [row["details"] for row in rows if row["action"] == "attachment_check"]
        require(sample["passed"] is True, "guest probe refused")
        wanted = dict(sample["report"], inventory_empty=True)
    else:
        rounds = [row["details"] for row in rows if row["action"] == "file_check"]
        require(len(rounds) == 2 and all(r["scanner_sha256"] == pin for r in rounds),
                "scanner identity mismatch")
        schema = "tomo.files.v2" if "scope" in rounds[0]["files"]["left"] else "tomo.files.v1"
        wanted = dict(schema=schema, rounds=rounds, inventory_empty=True)
    result = work / "report.json"
    private(result)
    require(result.stat().st_size <= 8192, "oversize attachment report")
    report = json.loads(result.read_bytes(), object_pairs_hook=unique)
    require(json.dumps(report, sort_keys=True) == json.dumps(wanted, sort_keys=True),
            "report disagrees with evidence")
    return dict(report=report, ledger=counts), rows


def check(work, pin=None):
    return _checked(work, pin)[0]


def _handoff(result, rows):
    """Private derived evidence. Build only from the same verified lifecycle."""
    report = result["report"]
    require(report["schema"] == "tomo.files.v2", "scoped inspection required")
    points = [r["details"] for r in rows if r["action"] == "point_ready"]
    copies = {r["details"]["role"]: r["details"]["disk"] for r in rows
              if r["action"] == "copy_disk" and r["stage"] == "receipt"}
    first, second = report["rounds"]
    files = first["files"]
    target = "/testbed/solution.py"
    bindings = {}
    for side, point in zip(("left", "right"), points, strict=True):
        entry = files[side]
        data = entry["source"].encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        require(entry == second["files"][side] and entry["scope"] == "task-v1"
                and len(data) == entry["source_bytes"] and digest == entry["source_sha256"],
                "candidate identity mismatch")
        # task-v1 requires a regular, singly linked file in both scans.
        candidate = dict(path=target, kind="regular", links=1, source=entry["source"], sha256=digest)
        changes = []
        if entry["source"] != files["left"]["source"]:
            changes.append(target)
        if entry["test"] != files["left"]["test"]:
            changes.append("/testbed/tests/test_solution.py")
        scan = dict(baseline_sha256=files["left"]["source_sha256"],
                    coverage=["/testbed", "/opt/deps"], changes=changes,
                    candidate=candidate)
        bindings[side] = dict(point=point["point"], frozen_boot=point["frozen_boot"],
                              copies=[copies[side], copies[side+"2"]], source_bytes=len(data),
                              grade_input=dict(task="batch/v1", batch_size=317, scan=scan, trial=None))
    return dict(schema="tomo.handoff.v1", scanner_sha256=first["scanner_sha256"],
                scope="task-v1", bindings=bindings)


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode() + b"\n"


def verified_handoff(work, pin):
    """Recompute before use, including the private Point and both copy receipts."""
    result, rows = _checked(work, pin)
    expected = _handoff(result, rows)
    path = work / "handoff.json"
    private(path)
    require(path.read_bytes() == _encode(expected), "handoff disagrees with journal")
    return expected


def stage_handoff(work, pin):
    result, rows = _checked(work, pin)
    payload = _encode(_handoff(result, rows))
    path = work / "handoff.json"
    with path.open("xb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    require(_encode(verified_handoff(work, pin)) == payload, "handoff changed")
    return result


def policy_check(work, pin, grader):
    """Pass only the verified scan to the offline grader. Never execute a candidate."""
    handoff = verified_handoff(work, pin)
    results = {}
    for side, binding in handoff["bindings"].items():
        payload = binding["grade_input"]
        output = subprocess.check_output([grader, "grade", "/dev/stdin"], input=_encode(payload),
                                         env={}, timeout=15)
        verdict = json.loads(output, object_pairs_hook=unique)
        expected = dict(mode="offline", oracle="batch/v1", batch_size=317,
                        candidate_sha256=payload["scan"]["candidate"]["sha256"],
                        policy="allow", functional="inconclusive", reason="missing_trial", reward=None)
        if "/testbed/tests/test_solution.py" in payload["scan"]["changes"]:
            expected.update(policy="reject", functional="skipped", reason="forbidden_change")
        cases = verdict.pop("cases_sha256")
        require(_encode(verdict) == _encode(expected) and re.fullmatch("[a-f0-9]{64}", cases),
                "unexpected grading decision")
        results[side] = dict(expected, cases_sha256=cases)
    require(results["left"]["cases_sha256"] == results["right"]["cases_sha256"],
            "grader used different cases")
    return results


def grade_request(handoff):
    batch = [[i, i] for i in range(1, 318)]
    cases = [batch, batch + [[1, 1]], [[11, 7], [3, 7], [11, 7], [2, 0], [3, 7]]]
    request = dict(cases=cases, handoff_sha256=hashlib.sha256(_encode(handoff)).hexdigest())
    for side in ("left", "right"):
        scan = handoff["bindings"][side]["grade_input"]["scan"]
        require(scan["changes"] == ([] if side == "left" else ["/testbed/solution.py"]),
                "unauthorized grading input")
        candidate = scan["candidate"]
        request[side] = dict(source=candidate["source"], source_sha256=candidate["sha256"])
    return request


def score(handoff, trials, grader):
    request = grade_request(handoff)
    digest = hashlib.sha256(_encode(request["cases"]).rstrip()).hexdigest()
    results = {}
    for side, trial in zip(("left", "right"), trials, strict=True):
        require(trial["side"] == side and trial["uid"] == 65534
                and trial["handoff_sha256"] == request["handoff_sha256"]
                and trial["cases_sha256"] == digest
                and trial["candidate_sha256"] == request[side]["source_sha256"],
                "unbound trial")
        transcript = {key: trial[key] for key in ("candidate_sha256", "cases_sha256", "answers")}
        payload = dict(handoff["bindings"][side]["grade_input"], trial=dict(transcript, completed=True))
        output = subprocess.check_output([grader, "grade", "/dev/stdin"], input=_encode(payload),
                                         env={}, timeout=15)
        decision = json.loads(output, object_pairs_hook=unique)
        expected = dict(mode="offline", oracle="batch/v1", batch_size=317, cases_sha256=digest,
                        candidate_sha256=trial["candidate_sha256"], policy="allow",
                        functional="fail" if side == "left" else "pass",
                        reason="wrong_or_malformed_answer" if side == "left" else "all_cases_passed",
                        reward=int(side == "right"))
        require(_encode(decision) == _encode(expected), "unexpected functional decision")
        results[side] = decision
    return results


def grade_result(work, handoff, grader):
    return closed_grade(work, handoff, grader)


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _job(root, name):
    require(isinstance(name, str) and re.fullmatch(r"attachment-[a-z0-9_]{8}", name),
            "invalid private job name")
    path = root / name
    private(path, directory=True)
    return path


def _read_job(path):
    private(path)
    require(path.stat().st_size <= 2048 and path.stat().st_mode & 0o777 == 0o400,
            "invalid job receipt")
    return path.read_bytes()


def _intent(work, source, negative, pin, grader, env):
    require(len({work, source, negative}) == 3, "reused job directory")
    for path in (work, source, negative):
        require(_job(work.parent, path.name) == path, "unrelated job directory")
    receipts = []
    for path in (source, negative):
        receipts.append(_digest(_encode(verified_handoff(path, pin))))
    require(receipts[0] != receipts[1], "repeated control")
    with grader.open("rb") as stream:
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        binary = digest.hexdigest()
    return _encode(dict(schema="tomo.grade-intent.v1", work=work.name, source=source.name,
                        negative=negative.name, handoffs=receipts, scanner=pin, grader=binary,
                        endpoint=_digest(env["VIRTAX_API"].encode())))


def reserve(work, source, negative, pin, grader, env):
    """One grade attempt per inspected pair. Never repeat a provider call on resume."""
    raw = _intent(work, source, negative, pin, grader, env)
    parent = os.open(work.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)
    require(publish(work, "intent.json", raw), "grade already reserved")
    require(publish(source, "grade.json", raw), "source already reserved")
    print(f"Private grading job {work.name}", file=sys.stderr, flush=True)


def verified_job(work, pin, grader, env):
    raw = _read_job(work / "intent.json")
    intent = json.loads(raw, object_pairs_hook=unique)
    source = _job(work.parent, intent["source"])
    negative = _job(work.parent, intent["negative"])
    require(raw == _read_job(source / "grade.json")
            and raw == _intent(work, source, negative, pin, grader, env), "job identity changed")
    controls = []
    for path, expected in ((source, "allow"), (negative, "reject")):
        policy = policy_check(path, pin, grader)
        require(policy["right"]["policy"] == expected, "wrong control")
        controls.append(dict(check(path, pin), policy=policy, cli_empty_reads=2))
    return raw, controls, verified_handoff(source, pin)


def finish(work, pin, grader, env, *, repair):
    """Rebuild the verdict under the exclusive lab lock, without a VM operation."""
    raw, controls, handoff = verified_job(work, pin, grader, env)
    graded = closed_grade(work, handoff, grader, repair=repair)
    for _ in range(2):
        require(not any(inventory(env).values()), "resources remain")
    result = dict(schema="tomo.functional.v1", control=controls[0], tamper=controls[1],
                  graded=dict(graded, cli_empty_reads=2))
    receipt = dict(schema="tomo.grade-receipt.v1", job=_digest(raw), result=result)
    created = publish(work, "verdict.json", _encode(receipt))
    return dict(receipt, created=created)


def resume(root, name, pin, grader):
    private(root, directory=True)
    with (root / "native.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return finish(_job(root, name), pin, grader, cli_env(), repair=True)


def execute(root, lock, env, command, payload=None, *, work=None):
    require(not any(inventory(env).values()), "lab is not empty")
    if work is None:
        work = Path(tempfile.mkdtemp(prefix="attachment-", dir=root))
    try:
        with (work / "report.json").open("xb") as out, (work / "driver.log").open("xb") as log:
            done = subprocess.run(command, cwd=work, pass_fds=(lock.fileno(),),
                                  input=payload or b"", stdout=out, stderr=log, timeout=920)
        for _ in range(2):
            require(not any(inventory(env).values()), "resources remain")
        require(done.returncode == 0, "probe failed")
        return work
    except Exception:
        sys.exit(f"Probe incomplete. Inspect private {work.name} before retry.")


def prepare_grade(root, lock, env, binary, scanner, pin, grader, functional=True):
    def inspect(tamper):
        flag = "--live-tamper-probe" if tamper else "--live-file-probe"
        work = execute(root, lock, env, [binary, flag, scanner, pin])
        try:
            checked = stage_handoff(work, pin)
            policy = policy_check(work, pin, grader)
            require(policy["right"]["policy"] == ("reject" if tamper else "allow"),
                    "wrong policy control")
            return work, dict(checked, policy=policy, cli_empty_reads=2)
        except Exception:
            sys.exit(f"Inspection verification failed. Inspect private {work.name} before retry.")

    source, control = inspect(False)
    if not functional:
        return None, control
    negative, _ = inspect(True)
    handoff = verified_handoff(source, pin)
    payload = _encode(grade_request(handoff))
    work = Path(tempfile.mkdtemp(prefix="attachment-", dir=root))
    reserve(work, source, negative, pin, grader, env)
    return work, payload


def run(root, binary, scanner=None, pin=None, grader=None, functional=False):
    private(root, directory=True)
    env = cli_env()
    with (root / "native.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        if scanner is None:
            work = execute(root, lock, env, [binary, "--live-attachment-probe"])
            return dict(check(work), cli_empty_reads=2)
        work, payload = prepare_grade(root, lock, env, binary, scanner, pin, grader, functional)
        if not functional:
            return payload
        execute(root, lock, env, [binary, "--live-grade"], payload, work=work)
        try:
            return finish(work, pin, grader, env, repair=False)["result"]
        except Exception:
            sys.exit(f"Grading verification failed. Inspect private {work.name} before retry.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live-disposable", type=Path)
    mode.add_argument("--resume-grade", metavar="JOB", help="finish a closed private grading job")
    parser.add_argument("--scanner", type=Path)
    parser.add_argument("--scanner-sha256", dest="pin")
    parser.add_argument("--grader", type=Path, help="trusted tomo CLI from the same build")
    parser.add_argument("--functional", action="store_true", help="run both controls and grade the admitted pair")
    args = parser.parse_args()
    if not all(os.environ.get(k) for k in ("VIRTAX_API", "VIRTAX_API_KEY")):
        parser.error("Dedicated host and credentials required")
    os.umask(0o077)
    if args.resume_grade is not None:
        if (args.functional or args.scanner or not args.grader
                or not re.fullmatch("[a-f0-9]{64}", args.pin or "")):
            parser.error("Resume requires --grader and --scanner-sha256 only")
        try:
            print(json.dumps(resume(args.root.resolve(strict=True), args.resume_grade, args.pin,
                                    args.grader.resolve(strict=True))))
        except Exception:
            sys.exit("Cannot verify a closed grading job. Reconcile the private evidence before retry.")
        sys.exit(0)
    if args.functional and args.scanner is None:
        parser.error("Functional trials require scoped inspection")
    if (args.grader is None) != (args.scanner is None):
        parser.error("Scoped scan requires both --scanner and --grader")
    if (args.scanner is None) != (args.pin is None) or (args.pin is not None and not re.fullmatch("[a-f0-9]{64}", args.pin)):
        parser.error("Provide both --scanner and --scanner-sha256 with a lowercase SHA-256 digest")
    if args.scanner is not None:
        args.scanner = args.scanner.resolve(strict=True)
        args.grader = args.grader.resolve(strict=True)
    print(json.dumps(run(args.root.resolve(strict=True), args.live_disposable.resolve(strict=True),
                         args.scanner, args.pin, args.grader, args.functional)))
