"""Publish a verified public projection of a closed, private two-source lab."""
import argparse
import json
from pathlib import Path
import subprocess

if __package__:
    from . import public_pool, replay_pool
else:
    import public_pool
    import replay_pool

pipeline = public_pool.pipeline
branch, live = pipeline.branch, pipeline.live
require = live.require


def project_copies(name, sources, raw, public, receipts):
    """Check physical IDs before replacing them with role and journal aliases."""
    role = "python" if name == "grade" else "busybox"

    def imports(rows):
        return [row["details"] for row in rows
                if row["action"] == "import_image" and row["stage"] == "receipt"]

    result = []
    for original, alias, copy in zip(imports(raw), imports(public), receipts, strict=True):
        require(copy == dict(role=original["role"], disk=original["disk"], source=sources[role])
                and original["role"] == alias["role"], "wrong source receipt")
        result.append(dict(role=alias["role"], disk=alias["disk"], source=role))
    return result


def export(job, work, seed):
    summary = replay_pool.replay(job, work, seed)
    sources, source_hash = replay_pool.sources_for(job, work)
    require(summary["sources_sha256"] == source_hash, "changed source manifest")
    questions = live._read_job(job / "questions.bin")
    keys = branch.checked_challenges((questions[:32], questions[32:]))
    pins = pipeline.REVIEW_WORKER, pipeline.grade.SCANNER_PIN
    bundle = dict(schema=public_pool.SCHEMA, seed=seed, copies={})
    tokens = []
    for index, name in enumerate(public_pool.STREAMS):
        path = job / name
        _, raw = live.verify_records(path)
        tokens.append(raw[0]["details"]["run_token"])
        rows = (branch.public_rows(raw) if name == "grade" else
                branch.collect_arm(path, keys[index], pins))
        receipts, _ = replay_pool.review.pool_receipts._copies(path)
        bundle[name] = rows
        bundle["copies"][name] = project_copies(name, sources, raw, rows, receipts)

    public = public_pool.verify(bundle, pipeline.grade.ROOT / "target/debug/tomo")
    for field in ("seed", "events", "recovered_checkpoints", "copy_receipts", "protected_edit",
                  "original", "repair", "cases", "history_sha256", "handoff_sha256", "peak"):
        require(public[field] == summary[field], "public and private replay disagree")
    payload = live._encode(bundle)
    require(all(value.encode() not in payload for value in (*tokens, *sources.values()))
            and all(key.hex().encode() not in payload for key in keys), "private material in projection")
    require(replay_pool.replay(job, work, seed) == summary, "private recording changed during export")
    return payload


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", type=Path)
    parser.add_argument("sources", type=Path)
    parser.add_argument("--seed", type=int, required=True)
    args = parser.parse_args()
    try:
        data = export(args.job, args.sources, args.seed)
        live.publish(args.job, "public.json", data)
    except (ValueError, RuntimeError, OSError, LookupError, TypeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Export refused ({type(exc).__name__})\n")
    print(json.dumps({"bytes": len(data), "sha256": live._digest(data)}, sort_keys=True))
