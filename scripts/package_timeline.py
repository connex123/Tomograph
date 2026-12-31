"""Build a self-contained timeline from the pinned public held-checkpoint recording."""
import argparse
import base64
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
from infra import test_branch_grade as branch
from check_native_ledger import seeded_cases

TEMPLATE = HERE / "timeline.template.html"
OUTPUT = ROOT / "docs/demo/timeline.html"
RECORDING = ROOT / "docs/runs/branch-grade/held.json"
SHA256 = "54b2adbf55c24c2ae9f0104602045fda57f4be1076689ff7f1d1f6ef708f3179"
GRADER = ROOT / "target/debug/tomo"


def package():
    raw = RECORDING.read_bytes()
    if sha256(raw).hexdigest() != SHA256:
        raise ValueError("Public recording changed, review it before updating SHA256")
    if not GRADER.is_file():
        raise ValueError("Build the grader first with cargo build --locked -p tomo")
    bundle = json.loads(raw, object_pairs_hook=branch.live.unique)
    summary = branch.replay(bundle, GRADER)
    answers = [str(sum(dict(case).values())) for case in seeded_cases(summary["seed"])]
    html = TEMPLATE.read_text(encoding="utf-8")
    for marker, value in (("@@BUNDLE@@", base64.b64encode(raw).decode("ascii")),
                          ("@@SHA256@@", SHA256),
                          ("@@ANSWERS@@", json.dumps(answers, separators=(",", ":")))):
        if html.count(marker) != 1 or "<" in value:
            raise ValueError(f"Invalid timeline field {marker}")
        html = html.replace(marker, value)
    return html.encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare the generated page without writing")
    args = parser.parse_args()
    try:
        page = package()
        if args.check:
            if not OUTPUT.is_file() or OUTPUT.read_bytes() != page:
                parser.exit(1, "Rebuild the timeline with python3 scripts/package_timeline.py\n")
        else:
            OUTPUT.write_bytes(page)
    except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Timeline packaging failed ({exc})\n")


if __name__ == "__main__":
    main()
