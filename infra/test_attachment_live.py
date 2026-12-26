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
    from .test_live_crash import cli_env, inventory, require, unique
else:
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
        scan = dict(baseline_sha256=files["left"]["source_sha256"],
                    coverage=["/testbed", "/opt/deps"], changes=[] if side == "left" else [target],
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
        cases = verdict.pop("cases_sha256")
        require(_encode(verdict) == _encode(expected) and re.fullmatch("[a-f0-9]{64}", cases),
                "unexpected grading decision")
        results[side] = dict(expected, cases_sha256=cases)
    require(results["left"]["cases_sha256"] == results["right"]["cases_sha256"],
            "grader used different cases")
    return results


def run(root, binary, scanner=None, pin=None, grader=None):
    command = ([binary, "--live-attachment-probe"] if scanner is None else
               [binary, "--live-file-probe", scanner, pin])
    private(root, directory=True)
    env = cli_env()
    with (root / "native.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(not any(inventory(env).values()), "lab is not empty")
        work = Path(tempfile.mkdtemp(prefix="attachment-", dir=root))
        try:
            with (work / "report.json").open("xb") as out, (work / "driver.log").open("xb") as log:
                done = subprocess.run(command, cwd=work, pass_fds=(lock.fileno(),),
                                      stdin=subprocess.DEVNULL, stdout=out, stderr=log, timeout=920)
            for _ in range(2):
                require(not any(inventory(env).values()), "resources remain")
            require(done.returncode == 0, "attachment probe failed")
            checked = check(work) if pin is None else stage_handoff(work, pin)
            if scanner is not None:
                checked["policy"] = policy_check(work, pin, grader)
            return dict(checked, cli_empty_reads=2)
        except Exception:
            sys.exit(f"Attachment incomplete. Inspect private {work.name} before retry.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--live-disposable", type=Path, required=True)
    parser.add_argument("--scanner", type=Path)
    parser.add_argument("--scanner-sha256", dest="pin")
    parser.add_argument("--grader", type=Path, help="trusted tomo CLI from the same build")
    args = parser.parse_args()
    if (args.grader is None) != (args.scanner is None):
        parser.error("Scoped scan requires both --scanner and --grader")
    if (args.scanner is None) != (args.pin is None) or (args.pin is not None and not re.fullmatch("[a-f0-9]{64}", args.pin)):
        parser.error("Provide both --scanner and --scanner-sha256 with a lowercase SHA-256 digest")
    if args.scanner is not None:
        args.scanner = args.scanner.resolve(strict=True)
        args.grader = args.grader.resolve(strict=True)
    if not all(os.environ.get(k) for k in ("VIRTAX_API", "VIRTAX_API_KEY")):
        parser.error("Dedicated host and credentials required")
    os.umask(0o077)
    print(json.dumps(run(args.root.resolve(strict=True), args.live_disposable.resolve(strict=True),
                         args.scanner, args.pin, args.grader)))
