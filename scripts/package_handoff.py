"""Build the offline handoff reviewer from the verified delayed recovery run."""
import argparse
from hashlib import sha256
from pathlib import Path

import delayed_review

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE/"handoff.template.html"
ENGINE = HERE/"handoff_engine.js"
OUTPUT = delayed_review.ROOT/"handoff.html"


def package():
    report = delayed_review.recording()
    delayed_review.analyze(report)
    for case in delayed_review.CHALLENGES:
        if not delayed_review.challenge(report, case)["rejected"]:
            raise ValueError(f"expected the verifier to reject {case}")

    # Preserve the pinned bytes, including JSON field order. Check the bytes
    # actually embedded in case the file changed during validation.
    raw = (delayed_review.ROOT/"delayed.json").read_bytes()
    if sha256(raw).hexdigest() != delayed_review.PIN:
        raise ValueError("changed recording during packaging")
    recording = raw.decode("utf-8")
    engine = ENGINE.read_text(encoding="utf-8")
    if "<" in recording or "\r" in recording or "</script" in engine.lower():
        raise ValueError("unsafe inline script data")
    template = TEMPLATE.read_text(encoding="utf-8")
    if template.count("__RECORDING__") != 1 or template.count("__ENGINE__") != 1 or "__PIN__" not in template:
        raise ValueError("missing or duplicate handoff template markers")
    return (template.replace("__PIN__", delayed_review.PIN)
            .replace("__ENGINE__", engine)
            .replace("__RECORDING__", recording).encode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="check the published file without writing")
    args = parser.parse_args()
    try:
        page = package()
        if args.check:
            if not OUTPUT.is_file() or OUTPUT.read_bytes() != page:
                parser.exit(1, "Rebuild the handoff reviewer with python3 scripts/package_handoff.py\n")
        else:
            OUTPUT.write_bytes(page)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Handoff packaging failed ({exc})\n")


if __name__ == "__main__":
    main()
