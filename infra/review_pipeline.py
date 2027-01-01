"""Recover and inspect both forks online, then grade their exact candidates offline."""
import argparse
import secrets

if __package__:
    from . import review_grade as grade, test_branch_grade as branch
else:
    import review_grade as grade
    import test_branch_grade as branch
from run_review import REVIEW_WORKER

live, bench = grade.live, grade.bench
require = live.require


def verify_pair(arms, grader, challenges, pins, seed):
    require(branch.held_pair(arms) and all(branch.restart_indices(rows) == (10,) for rows in arms),
            "expected two recovered checkpoints")
    for rows, secret in zip(arms, branch.checked_challenges(challenges), strict=True):
        branch.check_pins(rows, pins)
        branch.check_answers(rows, secret)
    return branch.admit(*arms, grader, seed)[0]


def check_artifacts(worker, scanner):
    pins = (REVIEW_WORKER, grade.SCANNER_PIN)
    for binary, pin in zip((worker, scanner), pins, strict=True):
        require(live._digest(binary.read_bytes()) == pin, "unexpected review artifact")


def run(root, lock, device, address, seed, *, outer_guard=None, pool=None):
    require(pool is None or outer_guard is not None, "pool requires continuous isolation")
    grader = grade.ROOT / "target/debug/tomo"
    bins = grade.ROOT / "target/x86_64-unknown-linux-musl/release"
    pins = (REVIEW_WORKER, grade.SCANNER_PIN)
    args = argparse.Namespace(root=root, live_disposable=grade.ROOT / "adapters/virtax/target/debug/live",
                              grader=grader, worker=bins / "tomo-worker", scanner=bins / "tomo-scan",
                              worker_sha256=pins[0], scanner_sha256=pins[1], held_checkpoint=True,
                              interrupt_grade=False, interrupt_capture=False, interrupt_inspection=False,
                              resume_capture=None)
    check_artifacts(args.worker, args.scanner)
    challenges = branch.checked_challenges((secrets.token_bytes(32), secrets.token_bytes(32)))
    for name in ("positive", "negative"):
        args.disconnect_checkpoint, args.check_only = True, False
        pending = branch.run(args, challenges, pool=pool, held_lock=lock)
        if args.resume_capture is None:
            args.resume_capture = pending["job"]
        expected = dict(arm=name, events=10, generation=1, published=False)
        require(pending == dict(expected, schema="tomo.held-pending.v1", job=args.resume_capture),
                "wrong pending checkpoint")
        args.disconnect_checkpoint, args.check_only = False, True
        require(branch.run(args, challenges, pool=pool, held_lock=lock) ==
                dict(expected, schema="tomo.held-check.v1", inventory_reads=2), "wrong checkpoint state")

    def finish(job, held, arms):
        binding = pool.verify_arms(job) if pool else None
        handoff = verify_pair(arms, grader, challenges, pins, seed)
        request = bench.request(handoff, seed)
        payload = bench.compact(request)
        require(live.publish(job, "request.json", payload), "duplicate request")
        work = job / "grade"
        work.mkdir(mode=0o700)

        def read_admission():
            if pool:
                require(pool.verify_arms(job) == binding, "copy receipts changed")
            rows = [branch.collect_arm(job / name, secret, pins)
                    for name, secret in zip(("positive", "negative"), challenges, strict=True)]
            current = verify_pair(rows, grader, challenges, pins, seed)
            require(current == handoff and (job / "request.json").read_bytes() == payload
                    and (job / "questions.bin").read_bytes() == b"".join(challenges), "capture changed")
            return current["history_sha256"], current, "rejected"

        summary = grade.grade_prepared(work, held, device, address, seed, read_admission,
                                       outer_guard=outer_guard, pool=pool)
        read_admission()
        replay = grade.grade_result(work, grader, handoff, seed)
        require((work / "offline-request.json").read_bytes() == payload
                and all(summary[k] == v for k, v in replay.items()), "grade replay mismatch")
        count = sum(map(len, arms))
        result = dict(summary, schema="tomo.pipeline.v1", branch_events=count,
                      events=count + summary["grade_events"], verified_replies=16, recovered_checkpoints=2,
                      history_sha256=handoff["history_sha256"], handoff_sha256=request["handoff_sha256"])
        if outer_guard is not None:
            return job, result
        require(live.publish(job, "pipeline.json", live._encode(result)), "duplicate pipeline result")
        return result

    args.check_only = False
    return branch.run(args, challenges, pool=pool, held_lock=lock, finish_held=finish)


if __name__ == "__main__":
    grade.main(run, __doc__)
