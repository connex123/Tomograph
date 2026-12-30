"""Inspect and grade the pinned two-file ledger revisions on an exclusive Virtax lab."""
import argparse
import hashlib
import os
import re
import sys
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


def verify(bundle, mode, scanner_pin, local, tokens, *, restart=None, again=None):
    require(set(bundle) == {"rows", "grade"}, "wrong ledger evidence")
    rows, grade = bundle["rows"], bundle["grade"]
    request = admit(rows, mode, scanner_pin, local)
    for token in (rows[0]["details"]["run_token"], repo.branch.protocol(grade, repo.GRADE, restart, again)):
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


PHASES = tuple((mode, stage) for mode in PAIRS for stage in ("inspected", "graded"))


def identity(path):
    meta = path.stat()
    return [meta.st_dev, meta.st_ino]


def advance(head, phase, record):
    return digest(dict(previous=head, phase=phase, evidence=digest(record)))


def history(directory, lab, start, scanner_pin, local, *, pending=False):
    """Rebuild the closed prefix. Even one unpaired intent blocks all retries."""
    names = {"plan.json", "started.json"}
    head = digest(start)
    tokens = set()
    inspection = None
    with archive._directory(directory) as fd:
        present = set(os.listdir(fd))
        archive._read(fd, "plan.json", start["plan"], compact=True)
        archive._read(fd, "started.json", head, compact=True)
        closed = 0
        for mode, stage in PHASES:
            phase = mode+"-"+stage
            intent = phase+"-intent.json"
            evidence = phase+".json" if stage == "inspected" else mode+".json"
            if intent not in present:
                break
            if pending and evidence not in present:
                names.add(intent)
                break
            require(evidence in present, "unclosed dispatch requires manual reconciliation")
            names.update((intent, evidence))
            marker = archive._read(fd, intent, compact=True)
            parent = marker["work"]
            require(re.fullmatch(r"repo-fork-[a-z0-9_]+", parent)
                    and marker == dict(previous=head, phase=phase, work=parent), "wrong dispatch intent")
            repo.ledger.private(lab/parent, directory=True)
            job = lab/parent/phase
            record = archive._read(fd, evidence, compact=True)
            if stage == "inspected":
                rows = record["rows"]
                request = admit(rows, mode, scanner_pin, local)
                require(digest(repo.public_journal(job, repo.INSPECTED)) == digest(rows),
                        "private inspection changed")
                require(rows[0]["details"]["run_token"] not in tokens, "duplicate ledger journal")
                require(digest(record) == digest(dict(rows=rows, request=request)), "changed grading request")
                inspection = record
            else:
                require(digest(record["rows"]) == digest(inspection["rows"]), "changed inspection")
                require(digest(repo.public_journal(job, repo.GRADE)) == digest(record["grade"])
                        and repo.live._read_job(job/"request.json") == repo.compact(inspection["request"]),
                        "private grade changed")
                verify(record, mode, scanner_pin, local, tokens)
                inspection = None
            head = advance(head, phase, record)
            closed += 1
        require(names == present, "unexpected state or duplicate capture")
    return closed, head, inspection, tokens


def boundary(phase):
    require(phase in {m+"-"+s for m, s in PHASES}, "unknown ledger phase")
    return (51, "inspector") if phase.endswith("-inspected") else (7, "repoleft")


def active_prefix(job, phase):
    """Bind the surviving driver's journal to the observed running VM."""
    count, role = boundary(phase)
    path = job/"lab.jsonl"
    repo.ledger.private(job, directory=True)
    repo.ledger.private(path)
    with path.open("rb") as stream:
        lines = [stream.readline(16385) for _ in range(count)]
    require(all(line.endswith(b"\n") and len(line) <= 16384 for line in lines), "short active journal")
    last = repo.ledger.parse(lines[-1])
    require(last["action"] == "running" and last["stage"] == "observed"
            and last["details"]["role"] == role, "wrong active VM")
    return hashlib.sha256(b"".join(lines)).hexdigest()


def reconcile(directory, root, binary, scanner, pin, *, reservation, prefix):
    """Accept one surviving driver's closed result. Never issue a VM command."""
    return capture(directory, root, binary, scanner, pin, recovery=(reservation, prefix))


class HandoffMismatch(RuntimeError):
    pass


def grade_payload(inspection, mode, scanner_pin, local):
    """Bind the submitted request to this exact fork."""
    request = admit(inspection["rows"], mode, scanner_pin, local)
    payload = repo.compact(request)
    if payload != repo.compact(inspection["request"]):
        raise HandoffMismatch("grading handoff changed")
    return payload


def dispatch_grade(lab, lock, env, driver, job, inspection, mode, scanner_pin, local, *, on_reserved=None):
    """Revalidate both reports at the final boundary before publishing a grading request."""
    payload = grade_payload(inspection, mode, scanner_pin, local)
    require(repo.live.publish(job, "request.json", payload), "duplicate grading request")
    if on_reserved:
        on_reserved()
    repo.live.execute(lab, lock, env, [driver, "--grade-ledger-"+mode], payload, work=job)


def capture(directory, root, binary, scanner, pin, *, resume=None, checkpoint=None,
            reserved=None, recovery=None):
    repo.ledger.private(directory, directory=True)
    e1_scale.check_endpoint()
    with archive._directory(directory) as fd:
        frozen = archive._read(fd, "plan.json", pin, compact=True)
    scanner_pin = frozen["scanner_sha256"]
    require(digest(plan(hashlib.sha256(binary.read_bytes()).hexdigest(), scanner_pin)) == pin,
            "driver or ledger plan changed")
    local = case.run()
    with repo.job(root, binary, scanner, scanner_pin) as (lab, driver, tool, env, lock, work):
        start = dict(schema="tomo.ledger-resume.v1", plan=pin, lab=identity(lab), output=identity(directory))
        if resume is None and recovery is None:
            require(not (directory/"started.json").exists(), "duplicate capture")
            start["nonce"] = os.urandom(16).hex()
            publish(directory, "started.json", start)
        else:
            with archive._directory(directory) as fd:
                start["nonce"] = archive._read(fd, "started.json", compact=True)["nonce"]

        closed, head, inspection, tokens = history(directory, lab, start, scanner_pin, local,
                                           pending=recovery is not None)
        if recovery is None:
            require((resume is None and closed == 0) or (closed > 0 and resume == head),
                    "stale or missing recovery checkpoint")
        else:
            require(closed < len(PHASES), "no pending dispatch")
        for index, (mode, stage) in enumerate(PHASES[closed:], closed):
            phase = mode+"-"+stage
            intent = phase+"-intent.json"
            payload = repo.compact(inspection["request"]) if stage == "graded" else None
            if recovery is not None:
                reservation, prefix = recovery
                with archive._directory(directory) as fd:
                    require(intent in os.listdir(fd), "no pending dispatch")
                    marker = archive._read(fd, intent, repo.ledger.hex_value(reservation, 64), compact=True)
                parent = marker["work"]
                require(re.fullmatch(r"repo-fork-[a-z0-9_]+", parent)
                        and marker == dict(previous=head, phase=phase, work=parent), "wrong reservation")
                repo.ledger.private(lab/parent, directory=True)
                job = lab/parent/phase
                require(active_prefix(job, phase) == prefix, "changed active journal")
                for _ in range(2):
                    require(not any(repo.live.inventory(env).values()), "resources remain")
            else:
                job = work/phase
                job.mkdir(mode=0o700)
                marker = dict(previous=head, phase=phase, work=work.name)
                publish(directory, intent, marker)

                def notify():
                    if reserved:
                        reserved(phase, digest(marker), job)

                if payload is None:
                    notify()
                    repo.live.execute(lab, lock, env, [driver, "--inspect-ledger-"+mode, tool, scanner_pin],
                                      work=job)
                else:
                    dispatch_grade(lab, lock, env, driver, job, inspection, mode, scanner_pin, local,
                                   on_reserved=notify)

            if stage == "inspected":
                rows = repo.public_journal(job, repo.INSPECTED)
                require(rows[0]["details"]["run_token"] not in tokens, "duplicate ledger journal")
                record = dict(rows=rows, request=admit(rows, mode, scanner_pin, local))
                name = phase+".json"
            else:
                record = dict(rows=inspection["rows"], grade=repo.public_journal(job, repo.GRADE))
                require(repo.live._read_job(job/"request.json") == payload, "changed request")
                verify(record, mode, scanner_pin, local, tokens.copy())
                name = mode+".json"
            publish(directory, name, record)
            expected = advance(head, phase, record)
            count, head, inspection, tokens = history(directory, lab, start, scanner_pin, local)
            require(count == index+1 and head == expected, "history changed during dispatch")
            if recovery is not None:
                return head
            if checkpoint:
                checkpoint(phase, head)
        result = replay(directory, None)
        publish(directory, "done.json", dict(checkpoint=head, recording=result["sha256"]))
        return result


def receipt(phase, head):
    print(phase, head, file=sys.stderr, flush=True)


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
            sub.set_defaults(checkpoint=receipt)
            sub.add_argument("--resume", help="latest checkpoint digest saved outside the run directory")
            sub.add_argument("--root", type=Path, required=True)
            sub.add_argument("--scanner", type=Path, required=True)
    os.umask(0o077)
    args = vars(parser.parse_args())
    command = {"freeze": freeze, "live-disposable": capture, "replay": replay}[args.pop("mode")]
    result = command(**args)
    print(result if isinstance(result, str) else archive.canonical(result).decode())
