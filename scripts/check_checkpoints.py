"""Replay the two held-checkpoint recordings without a provider connection."""
from pathlib import Path
import hashlib
import json

if __package__:
    from . import checkpoint_review as review
else:
    import checkpoint_review as review

ROOT = Path(__file__).resolve().parents[1]
WORKER = "18718a6a44124810a2fdcbad0839f505046635825cdf633ff024b8f15da71681"
RECORDINGS = {
    4093: "e83ebb2281c976d94507616b887cb49088ec0027db289a43f9b90ef4b2329b57",
    10000: "3ebad7bf8711f4703e7a30d0b0cc12a84b18c05ef3036bb9c7b8328704f006c3",
}


def audit():
    seen = set()
    reports = []
    for n, digest in RECORDINGS.items():
        base = ROOT / "docs/runs/proof" / f"held-{n}"
        raw = review.read_file(base.with_suffix(".json"), 65536)
        review.require(hashlib.sha256(raw).hexdigest() == digest)
        bundle = json.loads(raw, object_pairs_hook=review.ledger.unique)
        result = review.check_structure(bundle, WORKER, ROOT/"target/debug/tomo")
        doc = bundle["continuity"]
        fresh = [doc["marker"], doc["point"], doc["frozen_boot"],
                 *doc["nonces"], result["barrier"], *(b["session"] for b in bundle["bindings"])]
        review.require(result["batch"] == n and len(fresh) == len(set(fresh)) and seen.isdisjoint(fresh))
        seen.update(fresh)
        reports.append(result)
    return reports


if __name__ == "__main__":
    for row in audit():
        print(f'{row["batch"]:>5} items  {row["bound_workers"]} bound workers  '
              'cold control empty  private challenge excluded')
