"""Swap grading requests between two independent forks with identical files."""
import dispatch_audit
import inspection_gate as gate
import review_multifile as op

repo, require = op.repo, op.require
SCHEMA = "tomo.fork-swap.v1"
SCHEDULE = [(0, 1), (1, 0), (0, 0), (1, 1)]


def plan(driver, scanner):
    return dict(schema=SCHEMA, workload=op.plan(driver, scanner), schedule=SCHEDULE,
                grading_flag="--grade-ledger-complete")


def freeze(directory, binary, scanner_pin):
    frozen = plan(repo.live._digest(binary.read_bytes()), scanner_pin)
    directory.mkdir(mode=0o700)
    op.publish(directory, "plan.json", frozen)
    return op.digest(frozen)


def requests(rows, scanner, local):
    first, second = [op.admit(r, "complete", scanner, local) for r in rows]
    require(rows[0][0]["details"]["run_token"] != rows[1][0]["details"]["run_token"], "reused inspection")
    require(all(first[s] == second[s] for s in op.SIDES), "different files")
    require(first["handoff_sha256"] != second["handoff_sha256"], "same handoff")
    return first, second


def attempt(inspection, published, events):
    gate.validate_trace(published, events)
    return dict(fork_sha256=op.digest(inspection["rows"]), request_sha256=op.digest(inspection["request"]),
                request_published=published, events=events)


def verify(recording, scanner, local):
    require(set(recording) == {"bundles", "attempts"}, "unexpected swap fields")
    bundles, attempts = recording["bundles"], recording["attempts"]
    require(type(bundles) is list and len(bundles) == 2 and type(attempts) is list
            and len(attempts) == len(SCHEDULE), "incomplete swap")
    tokens = set()
    pairs = [op.verify(b, "complete", scanner, local, tokens) for b in bundles]
    rows = [b["rows"] for b in bundles]
    submitted = requests(rows, scanner, local)
    for (i, j), saved in zip(SCHEDULE, attempts, strict=True):
        inspection = dict(rows=rows[i], request=submitted[j])
        try:
            op.grade_payload(inspection, "complete", scanner, local)
            approved = True
        except op.HandoffMismatch:
            approved = False
        require(approved == (i == j), "wrong swap decision")
        expected = attempt(inspection, approved, saved["events"])
        require(op.digest(saved) == op.digest(expected), "changed swap evidence")
    blocked = [a for a in attempts if not a["request_published"]]
    boots = sum(r["action"] == "boot" and r["stage"] == "receipt" for b in bundles for r in b["grade"])
    return dict(pairs=pairs, blocked=len(blocked), approved_boots=boots,
                blocked_launches=sum(a["events"].count("driver") for a in blocked),
                approved_launches=sum(a["events"].count("driver") for a in attempts if a["request_published"]))


def replay(directory, pin):
    frozen = gate.read(directory, "plan.json")
    workload = frozen["workload"]
    scanner = workload["scanner_sha256"]
    require(op.digest(frozen) == op.digest(plan(workload["driver_sha256"], scanner)), "wrong swap plan")
    recording = gate.read(directory, "swap.json")
    require(op.digest(dict(plan=op.digest(frozen), recording=op.digest(recording))) == pin, "wrong swap pin")
    return dict(sha256=pin, **verify(recording, scanner, op.case.run()))


def capture(directory, root, binary, scanner, pin):
    repo.ledger.private(directory, directory=True)
    op.e1_scale.check_endpoint()
    frozen = gate.read(directory, "plan.json", pin)
    workload = frozen["workload"]
    scanner_pin = workload["scanner_sha256"]
    require(op.digest(plan(repo.live._digest(binary.read_bytes()), scanner_pin)) == pin, "driver or plan changed")
    local = op.case.run()
    with repo.job(root, binary, scanner, scanner_pin) as (lab, driver, tool, env, lock, work):
        op.publish(directory, "started.json", dict(plan=pin))
        rows = []
        for i in range(2):
            job = work/f"inspect-{i}"
            job.mkdir(mode=0o700)
            repo.live.execute(lab, lock, env, [driver, "--inspect-ledger-complete", tool, scanner_pin], work=job)
            rows.append(repo.public_journal(job, repo.INSPECTED))
        submitted = requests(rows, scanner_pin, local)
        attempts, bundles = [], []
        for index, (i, j) in enumerate(SCHEDULE):
            job = work/f"grade-{index}"
            job.mkdir(mode=0o700)
            inspection = dict(rows=rows[i], request=submitted[j])
            op.publish(work, f"attempt-{index}.json", dict(fork=i, request=submitted[j]))
            with dispatch_audit.observe(driver, frozen["grading_flag"]) as events:
                require(not any(repo.live.inventory(env).values()), "lab occupied")
                try:
                    op.dispatch_grade(lab, lock, env, driver, job, inspection, "complete", scanner_pin, local)
                    approved = True
                except op.HandoffMismatch:
                    approved = False
                require(approved == (i == j), "unexpected swap decision")
                require(not any(repo.live.inventory(env).values()), "resources remain")
            if approved:
                require(repo.live._read_job(job/"request.json") == repo.compact(submitted[j]), "changed request")
                bundles.append(dict(rows=rows[i], grade=repo.public_journal(job, repo.GRADE)))
            else:
                require(not any(job.iterdir()), "rejected attempt wrote files")
            attempts.append(attempt(inspection, approved, events))
        for i, original in enumerate(rows):
            require(op.digest(repo.public_journal(work/f"inspect-{i}", repo.INSPECTED)) == op.digest(original),
                    "inspection changed")
        recording = dict(bundles=bundles, attempts=attempts)
        verify(recording, scanner_pin, local)
        op.publish(directory, "swap.json", recording)
    return replay(directory, op.digest(dict(plan=pin, recording=op.digest(recording))))


def published():
    return replay(op.ROOT/"swap", "abfd56db798eababa1355115dcc4c16afb437f1314e38d230c99dcd1412ff48e")


if __name__ == "__main__":
    gate.cli(__doc__, freeze, capture, replay)
