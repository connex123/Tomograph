"""Verify one or two clean baseline-versus-candidate jobs per inspected fork."""
import review_repo_fork as repo

require = repo.require
ORDERS = (("mask", "repair"), ("repair", "mask"))


def requests(rows, scanner_pin, mode, order):
    """Bind each clean grade to the fork, inspected side, and candidate order."""
    require(mode in repo.VERSIONS and
            (order in ORDERS if mode == "shared" else order == (mode,)), "invalid grade order")
    repo.ledger.hex_value(scanner_pin, 64)
    inspection, _, local = repo.admit(rows, scanner_pin, mode=mode)
    result = []
    for candidate in order:
        side = "left" if mode == "shared" and candidate == "mask" else "right"
        original = local["before"]["sha256"]
        source = inspection[side]
        require(source == local[repo.VERSIONS[candidate][1]]["sha256"], "candidate missing from scan")
        # The shared fork's original is a pinned control verified on the
        # parent. Only the two candidate disks were independently scanned.
        binding = dict(schema="tomo.matched.grade.v1", fork=inspection["handoff_sha256"],
                       mode=mode, order=order, side=side, original=original, candidate=source)
        result.append(dict(left=original, right=source,
                           handoff_sha256=repo.live._digest(repo.compact(binding))))
    return result


def check_grade(grade, request):
    token = repo.branch.protocol(grade, repo.GRADE)
    require(request["left"] == repo.ledger.REPO_ORIGINAL and
            request["right"] in (repo.ledger.REPO_MASK, repo.ledger.REPO_REPAIR), "invalid grade sources")
    for side, row in zip(("left", "right"), repo.trials(grade, "repo_grade"), strict=True):
        source = request[side]
        _, _, passed, failed = repo.ledger.REPO_SOURCES[source]
        expected = dict(role="repo"+side, source_sha256=source, passed=passed, failed=failed,
                        handoff_sha256=request["handoff_sha256"])
        require(repo.compact(row) == repo.compact(expected), "grade disagrees with candidate handoff")
    return token


def check(rows, grades, scanner_pin, mode, order):
    wanted = requests(rows, scanner_pin, mode, order)
    require(type(grades) is list and len(grades) == len(wanted), "missing or extra clean grades")
    tokens = {rows[0]["details"]["run_token"]}
    outcomes = []
    for name, grade, request in zip(order, grades, wanted, strict=True):
        token = check_grade(grade, request)
        require(token not in tokens, "repeated journal")
        tokens.add(token)
        left, right = repo.trials(grade, "repo_grade")
        outcomes.append(dict(candidate=name, baseline=left["passed"], passed=right["passed"],
                             failed=right["failed"], handoff_sha256=request["handoff_sha256"]))
    counts = {k: repo.INSPECTED[k]+len(grades)*repo.GRADE[k] for k in ("events", "operations", "machines")}
    parent = next(e for e in rows if e["action"] == "point_ready")
    return dict(mode=mode, outcomes=outcomes, preparation_us=parent["elapsed_us"],
                fork_us=rows[-1]["elapsed_us"], grade_us=sum(g[-1]["elapsed_us"] for g in grades),
                **counts)
