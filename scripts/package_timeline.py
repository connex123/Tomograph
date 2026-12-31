"""Build a self-contained timeline from the pinned public pooled recording."""
import argparse
import base64
from hashlib import sha256
import json
from pathlib import Path
import sys
from package_portable import DATA, PIN
import verify_portable

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent

TEMPLATE = HERE / "timeline.template.html"
OUTPUT = ROOT / "docs/demo/timeline.html"
RECORDING = DATA / "recording.json"


def package():
    raw = RECORDING.read_bytes()
    if sha256(raw).hexdigest() != PIN:
        raise ValueError("Public recording changed, review it before updating PIN")
    bundle = json.loads(raw, object_pairs_hook=verify_portable.unique)
    summary = verify_portable.verify(bundle)
    answers = [str(sum(dict(case).values())) for case in verify_portable.cases(summary["seed"])]
    html = TEMPLATE.read_text(encoding="utf-8")
    for marker, value in (("@@BUNDLE@@", base64.b64encode(raw).decode("ascii")),
                          ("@@SHA256@@", PIN),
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
    except (ValueError, RuntimeError, OSError) as exc:
        parser.exit(1, f"Timeline packaging failed ({exc})\n")


if __name__ == "__main__":
    main()
