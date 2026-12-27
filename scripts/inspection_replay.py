"""Build the offline judge view from one pinned recording after full replay."""
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from infra import test_branch_grade as branch

DIGEST = "92b91e7dcb9c790515cf99a3fda57cd2a6f2db39647c3fae758a08bd46017cec"
PINS = ("21607ea668593fed464d241f083b74b2d8289337707aadf30c9fdf839d7f9e38",
        "cf79cebd9d0f8cf9f60b15d0a31d3d9c9321c352cc3c78bd58512a911498c744")


def build(root=ROOT):
    base = root/"docs/runs/branch-grade"
    raw = (base/"inspection.json").read_bytes()
    branch.require(hashlib.sha256(raw).hexdigest() == DIGEST, "unreviewed recording")
    bundle = json.loads(raw, object_pairs_hook=branch.live.unique)
    pair = bytes.fromhex((base/"inspection.hex").read_text())
    branch.require(len(pair) == 64 and pair[:32] != pair[32:], "invalid reviewer inputs")
    summary = branch.replay(bundle, root/"target/debug/tomo", (pair[:32], pair[32:]), PINS)
    branch.require(bundle["schema"] == branch.INSPECTED and
                   all(branch.restart_index(bundle[k]) == 69 for k in ("positive", "negative")),
                   "requires two interrupted inspections")
    data = dict(bundle=bundle, digest=DIGEST, verified=summary["challenge_replies_verified"],
                expected=[str(sum(dict(case).values())) for case in branch.ledger.seeded_cases(branch.SEED)])
    template = (root/"scripts/inspection.template.html").read_text()
    return template.replace("/*RECORDING*/", branch.bench.compact(data).decode().replace("<", r"\u003c"))


if __name__ == "__main__":
    (ROOT/"docs/demo/inspection.html").write_text(build())
