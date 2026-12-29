"""Inspect and grade the pinned two-file ledger revisions on an exclusive Virtax lab."""
import argparse
import hashlib
import os
from pathlib import Path

import e1_archive as archive
import e1_scale
from e1_repeat import digest, publish
import multifile_case as case
import review_repo_fork as repo

require = repo.require
PAIRS = {"complete": ("before", "after"), "partials": ("writer_only", "reader_only")}
SIDES = ("left", "right")
ROOT = Path(__file__).resolve().parents[1]/"docs/runs/multifile"
PIN = "50eef4efbd77901e716fd7a72592b945f68fd016bd579b03c0e158f614af9418"


def plan(driver, scanner):
    return dict(schema="tomo.ledger-pair.v1", order=list(PAIRS), pairs=PAIRS,
                driver_sha256=repo.ledger.hex_value(driver, 64),
                scanner_sha256=repo.ledger.hex_value(scanner, 64),
                manifests={name: case.manifest(name) for name in case.VERSIONS},
                image=repo.ledger.GRADE_IMAGE)


def freeze(directory, binary, scanner_pin):
    frozen = plan(hashlib.sha256(binary.read_bytes()).hexdigest(), scanner_pin)
    directory.mkdir(mode=0o700)
    publish(directory, "plan.json", frozen)
    return digest(frozen)


def outcome(local, version):
    result = local[version]
    return dict(source_sha256=result["manifest_sha256"], passed=result["passed"], failed=result["failed"])


def admit(rows, mode, scanner_pin, local):
    repo.branch.protocol(rows, repo.INSPECTED)
    left, right = PAIRS[mode]
    expected = [dict(role=role, action=action, **outcome(local, version))
                for role, action, version in (("repo", "prepare", "before"), ("b", right, right),
                                              ("a", left, left), ("repo", "baseline", "before"))]
    expected.append(dict(role="d", action="tamper", passed=None, failed=None,
                         source_sha256=hashlib.sha256(b"unapproved").hexdigest()))
    require(digest(repo.trials(rows)) == digest(expected), "guest disagrees with local ledger")
    scans = repo.branch.details(rows, "file_check")
    require(len(scans) == 2 and all(s["scanner_sha256"] == scanner_pin for s in scans),
            "missing independent scanner observations")
    pair = {}
    for side, name in zip(SIDES, PAIRS[mode], strict=True):
        manifest = case.validate_pair(name, [s["files"][side] for s in scans])
        pair[side] = digest(manifest)
        require(pair[side] == local[name]["manifest_sha256"], "wrong candidate manifest")
    # The fork digest includes both inspectors, capture lineage and inventory closure.
    binding = dict(schema="tomo.ledger-handoff.v1", fork_sha256=digest(rows), mode=mode,
                   cases_sha256=local["cases_sha256"], **pair)
    return dict(handoff_sha256=digest(binding), **pair)


def verify(bundle, mode, scanner_pin, local, tokens):
    require(set(bundle) == {"rows", "grade"}, "wrong ledger evidence")
    rows, grade = bundle["rows"], bundle["grade"]
    request = admit(rows, mode, scanner_pin, local)
    for token in (rows[0]["details"]["run_token"], repo.branch.protocol(grade, repo.GRADE)):
        require(token not in tokens, "duplicate ledger journal")
        tokens.add(token)
    results = {}
    for side, name, observed in zip(SIDES, PAIRS[mode], repo.trials(grade, "repo_grade"), strict=True):
        expected = dict(role="repo"+side, handoff_sha256=request["handoff_sha256"], **outcome(local, name))
        require(digest(observed) == digest(expected), "clean grade disagrees with inspected branch")
        results[name] = dict(passed=observed["passed"], failed=observed["failed"],
                             manifest_sha256=observed["source_sha256"])
    return dict(mode=mode, results=results, handoff_sha256=request["handoff_sha256"],
                inspections=len(repo.branch.details(rows, "file_check")), events=len(rows)+len(grade),
                operations=repo.INSPECTED["operations"]+repo.GRADE["operations"],
                fork_us=rows[-1]["elapsed_us"], grade_us=grade[-1]["elapsed_us"])


def replay(directory, pin):
    local = case.run()
    tokens, hashes, pairs = set(), {}, []
    with archive._directory(directory) as fd:
        frozen = archive._read(fd, "plan.json", compact=True)
        scanner = frozen["scanner_sha256"]
        require(digest(frozen) == digest(plan(frozen["driver_sha256"], scanner)), "wrong ledger plan")
        for mode in PAIRS:
            bundle = archive._read(fd, mode+".json", compact=True)
            pairs.append(verify(bundle, mode, scanner, local, tokens))
            hashes[mode] = digest(bundle)
    actual = digest(dict(plan=digest(frozen), recordings=hashes))
    require(pin is None or actual == pin, "ledger recording digest mismatch")
    return dict(sha256=actual, cases=local["cases"], pairs=pairs)


def published():
    return replay(ROOT, PIN)


def capture(directory, root, binary, scanner, pin):
    repo.ledger.private(directory, directory=True)
    e1_scale.check_endpoint()
    with archive._directory(directory) as fd:
        frozen = archive._read(fd, "plan.json", pin, compact=True)
    scanner_pin = frozen["scanner_sha256"]
    require(digest(plan(hashlib.sha256(binary.read_bytes()).hexdigest(), scanner_pin)) == pin,
            "driver or ledger plan changed")
    local, tokens = case.run(), set()
    publish(directory, "started.json", dict(plan_sha256=pin))
    for mode in PAIRS:
        with repo.job(root, binary, scanner, scanner_pin) as (lab, driver, tool, env, lock, work):
            repo.live.execute(lab, lock, env, [driver, "--inspect-ledger-"+mode, tool, scanner_pin], work=work)
            rows = repo.public_journal(work, repo.INSPECTED)
            require(rows[0]["details"]["run_token"] not in tokens, "duplicate ledger journal")
            payload = repo.compact(admit(rows, mode, scanner_pin, local))
            require(repo.live.publish(work, "request.json", payload), "duplicate grading request")
            grading = work/"grade"
            grading.mkdir(mode=0o700)
            repo.live.execute(lab, lock, env, [driver, "--grade-ledger-"+mode], payload, work=grading)
            grade = repo.public_journal(grading, repo.GRADE)
            require(digest(repo.public_journal(work, repo.INSPECTED)) == digest(rows)
                    and repo.live._read_job(work/"request.json") == payload, "inspection changed during grading")
            bundle = dict(rows=rows, grade=grade)
            verify(bundle, mode, scanner_pin, local, tokens)
            publish(directory, mode+".json", bundle)
    return replay(directory, None)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(required=True, dest="mode")
    for name in ("freeze", "live-disposable", "replay"):
        sub = modes.add_parser(name)
        sub.add_argument("directory", type=Path)
        if name == "freeze":
            sub.add_argument("--scanner-pin", required=True)
        else:
            sub.add_argument("pin")
        if name != "replay":
            sub.add_argument("--binary", type=Path, required=True)
        if name == "live-disposable":
            sub.add_argument("--root", type=Path, required=True)
            sub.add_argument("--scanner", type=Path, required=True)
    os.umask(0o077)
    args = vars(parser.parse_args())
    command = {"freeze": freeze, "live-disposable": capture, "replay": replay}[args.pop("mode")]
    result = command(**args)
    print(result if isinstance(result, str) else archive.canonical(result).decode())
