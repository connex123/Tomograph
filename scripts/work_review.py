"""Recompute sibling A's recorded batches offline. No claim of live execution."""
import argparse
import hashlib
import json
from pathlib import Path
import re

import identity_review
from sibling_review import number, require

STAGES = ("before", "paused", "resumed")
EVENTS = 128


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate JSON key")
    return obj


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique)


def analyze(report):
    require(type(report) is dict and set(report) == {"schema", "identity", "batches"}
            and report["schema"] == "tomo.work.v1", "wrong work recording")
    identity = report["identity"]
    try:
        identity_review.analyze(identity, 2)
        steps = identity["steps"]
        for step in steps.values():
            # Empty holder lists must also be arrays in setup and cleanup.
            require(type(step.get("host", step)["holders"]) is list, "invalid holder list")
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("malformed identity recording") from exc

    batches = report["batches"]
    require(type(batches) is list and len(batches) == len(STAGES), "expected three batches")
    seen = set()
    totals = [0] * 4
    previous = steps["cold"]
    for stage, batch in zip(STAGES, batches, strict=True):
        require(type(batch) is dict and set(batch) == {"stage", "nonce", "start_ns", "end_ns", "totals"}
                and batch["stage"] == stage, "wrong batch or stage")
        current = steps[stage]["host"]
        require(previous["end_ns"] < number(batch["start_ns"]) < number(batch["end_ns"])
                < current["start_ns"], "batch outside sample interval")
        previous = current
        nonce = batch["nonce"]
        require(type(nonce) is str and re.fullmatch("[0-9a-f]{32}", nonce) and nonce not in seen,
                "invalid or repeated nonce")
        seen.add(nonce)
        for i in range(EVENTS):
            digest = hashlib.sha256(f"{nonce}:{i}".encode()).digest()
            totals[digest[0] % 4] += int.from_bytes(digest[1:3], "big") % 2001 - 1000
        recorded = batch["totals"]
        require(type(recorded) is list and len(recorded) == 4
                and all(type(n) is int for n in recorded) and recorded == totals,
                "wrong cumulative totals")
    return dict(batches=len(batches), events=len(batches) * EVENTS, totals=totals, enforcement=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("filename", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(analyze(load(args.filename)), indent=2))
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))
