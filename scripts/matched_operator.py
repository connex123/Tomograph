"""Inspect a fork once and grade each admitted patch alongside a clean original."""
import matched_verify as verify
import review_repo_fork as repo

compact, live, require = repo.compact, repo.live, repo.require


def capture(root, binary, scanner, scanner_pin, *, mode, order):
    require(scanner is not None and scanner_pin is not None, "matched reviews require a pinned scanner")
    require(mode in repo.VERSIONS and (order in verify.ORDERS if mode == "shared" else order == (mode,)),
            "invalid grade order")
    with repo.job(root, binary, scanner, scanner_pin) as (root, binary, scanner, env, lock, work):
        live.execute(root, lock, env, [binary, "--inspect-" + repo.COMMANDS[mode], scanner, scanner_pin],
                     work=work)
        rows = repo.public_journal(work, repo.INSPECTED)
        requests = verify.requests(rows, scanner_pin, mode, order)
        tokens = {rows[0]["details"]["run_token"]}
        grades = []
        for candidate, request in zip(order, requests, strict=True):
            name = f"request-{candidate}.json"
            payload = compact(request)
            require(live.publish(work, name, payload), "duplicate grading request")
            grading = work/f"grade-{candidate}"
            grading.mkdir(mode=0o700)
            require(compact(repo.public_journal(work, repo.INSPECTED)) == compact(rows)
                    and live._read_job(work/name) == payload, "inspection changed before grading")
            live.execute(root, lock, env, [binary, "--grade-" + repo.COMMANDS[candidate]],
                         payload, work=grading)
            grade = repo.public_journal(grading, repo.GRADE)
            token = verify.check_grade(grade, request)
            require(token not in tokens, "reused matched journal")
            tokens.add(token)
            grades.append(grade)
        # The first grade and its request must also survive the second dispatch unchanged.
        require(compact(repo.public_journal(work, repo.INSPECTED)) == compact(rows),
                "inspection changed during grading")
        for candidate, request, grade in zip(order, requests, grades, strict=True):
            require(live._read_job(work/f"request-{candidate}.json") == compact(request)
                    and compact(repo.public_journal(work/f"grade-{candidate}", repo.GRADE)) == compact(grade),
                    "matched grade changed")
        verify.check(rows, grades, scanner_pin, mode, order)
        bundle = dict(rows=rows, grades=grades)
        require(live.publish(work, "bundle.json", live._encode(bundle)), "duplicate publication")
        return bundle
