"""Replay the private copy lineage and grades without a provider connection."""
import argparse
import json
from pathlib import Path

if __package__:
    from . import review_pooled as review
else:
    import review_pooled as review

pipeline, live, require = review.pipeline, review.live, review.require


def read(path):
    live.private(path)
    return path.read_bytes()


def sources_for(job, work):
    live.private(work, directory=True)
    raw = live._read_job(job / "sources.json")
    require(raw == live._read_job(work / "sources.json"), "source manifest mismatch")
    manifest = json.loads(raw, object_pairs_hook=live.unique)
    require(set(manifest) == {"pins", "sources", "receipts"} and manifest["pins"] == review.PINS
            and set(manifest["receipts"]) == set(manifest["sources"]) == set(review.PINS),
            "unexpected source manifest")
    for role, disk in manifest["sources"].items():
        data = read(work / (role + ".json"))
        require(live._digest(data) == manifest["receipts"][role]
                and json.loads(data, object_pairs_hook=live.unique)["id"] == disk,
                "source receipt mismatch")
    return manifest["sources"], live._digest(raw)


def replay(job, work, seed):
    live.private(job, directory=True)
    require(type(seed) is int and 1 <= seed <= 0xffffffff, "invalid seed")
    sources, manifest_hash = sources_for(job, work)
    binding = review.pool_receipts.verify(job, sources)
    raw = live._read_job(job / "questions.bin")
    challenges = pipeline.branch.checked_challenges((raw[:32], raw[32:]))
    pins = (pipeline.REVIEW_WORKER, review.grade.SCANNER_PIN)
    arms = [pipeline.branch.collect_arm(job / name, secret, pins)
            for name, secret in zip(review.pool_receipts.ARMS, challenges, strict=True)]
    grader = review.grade.ROOT / "target/debug/tomo"
    handoff = pipeline.verify_pair(arms, grader, challenges, pins, seed)
    request = pipeline.bench.request(handoff, seed)
    grade = job / "grade"
    require(read(job / "request.json") == pipeline.bench.compact(request)
            == read(grade / "offline-request.json"), "grade input mismatch")
    scores = review.grade.grade_result(grade, grader, handoff, seed)
    count = sum(map(len, arms))
    expected = dict(scores, schema="tomo.pooled.v1", branch_events=count, events=count + scores["grade_events"],
                    copy_sha256=binding, sources_sha256=manifest_hash, copy_receipts=7, prepared_sources=2,
                    history_sha256=handoff["history_sha256"], handoff_sha256=request["handoff_sha256"],
                    recovered_checkpoints=2, verified_replies=16, protected_edit="rejected")
    receipt = json.loads(live._read_job(job / "pipeline.json"), object_pairs_hook=live.unique)
    require(live._encode(expected) == live._encode({key: receipt[key] for key in expected}),
            "published result disagrees with replay")
    # External connectivity and host cleanup are live observations only.
    return dict(expected, schema="tomo.pooled-replay.v1")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", type=Path)
    parser.add_argument("sources", type=Path)
    parser.add_argument("--seed", type=int, required=True)
    args = parser.parse_args()
    print(json.dumps(replay(args.job, args.sources, args.seed), sort_keys=True))
