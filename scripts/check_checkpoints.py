"""Replay the held-checkpoint recordings without a provider connection."""
from pathlib import Path
import hashlib
import json

if __package__:
    from . import checkpoint_review as review
else:
    import checkpoint_review as review

ROOT = Path(__file__).resolve().parents[1]
WORKER = "18718a6a44124810a2fdcbad0839f505046635825cdf633ff024b8f15da71681"
RECOVERY_WORKER = "bc6510a6bae11315bb4f2c503e50bd1dc8df6e77d4a783fb53ee360142cbe23e"
RECORDINGS = {
    ("held", 4093): "e83ebb2281c976d94507616b887cb49088ec0027db289a43f9b90ef4b2329b57",
    ("held", 10000): "3ebad7bf8711f4703e7a30d0b0cc12a84b18c05ef3036bb9c7b8328704f006c3",
    ("recovered", 4093): "a9d5c2511209d51131204728444507a16d0fa0a576d8c28ecca92651ae0ee9b3",
}


def audit():
    seen = set()
    reports = []
    for (kind, n), digest in RECORDINGS.items():
        base = ROOT / "docs/runs/proof" / f"{kind}-{n}"
        raw = review.read_file(base.with_suffix(".json"), 65536)
        review.require(hashlib.sha256(raw).hexdigest() == digest)
        bundle = json.loads(raw, object_pairs_hook=review.ledger.unique)
        recovered = kind == "recovered"
        worker = RECOVERY_WORKER if recovered else WORKER
        result = review.check_structure(bundle, worker, ROOT/"target/debug/tomo")
        review.require(("recovery" in bundle) == recovered)
        if recovered:
            review.require(bundle["recovery"]["generation"] == 2)
        result["kind"] = kind
        doc = bundle["continuity"]
        fresh = [doc["marker"], doc["point"], doc["frozen_boot"],
                 *doc["nonces"], result["barrier"], *(b["session"] for b in bundle["bindings"])]
        review.require(result["batch"] == n and len(fresh) == len(set(fresh)) and seen.isdisjoint(fresh))
        seen.update(fresh)
        reports.append(result)
    return reports


if __name__ == "__main__":
    for row in audit():
        print(f'{row["kind"]:>9}  {row["batch"]:>5} items  {row["bound_workers"]} bound workers  '
              'cold control empty  private challenge excluded')
