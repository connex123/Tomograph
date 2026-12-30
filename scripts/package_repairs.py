"""Build the offline repair comparison from the verified two-file ledger run."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

import multifile_case as case
import review_multifile
from review_proof import read_file

HERE = Path(__file__).resolve().parent
TEMPLATE = HERE/"repairs.template.html"
ENGINE = HERE/"repairs_engine.js"
OUTPUT = review_multifile.ROOT/"repairs.html"


def recording():
    evidence = review_multifile.published()
    # Replay reads the fixture separately. Pin the exact bytes copied into the page too.
    data = {}
    for name, pin in case.PINS.items():
        raw = read_file(case.ROOT/name, 8192)
        if sha256(raw).hexdigest() != pin:
            raise ValueError(f"changed fixture during packaging: {name}")
        data[name] = raw.decode("utf-8")
    sources = {
        version: {name: data[f"{version}/{name}.txt"] for name in ("journal.py", "balance.py")}
        for version in ("before", "after")
    }
    report = dict(schema="tomo.repairs.v1", evidence=evidence, cases=json.loads(data["cases.json"]),
                  sources=sources, cases_sha256=case.PINS["cases.json"])
    # Preserve case order and prevent HTML parsing of source text inside the script.
    return json.dumps(report, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")


def package():
    payload = recording()
    pin = sha256(payload.encode("utf-8")).hexdigest()
    engine = ENGINE.read_text(encoding="utf-8")
    if "</script" in engine.lower() or "__RECORDING__" in engine:
        raise ValueError("unsafe inline script data")
    template = TEMPLATE.read_text(encoding="utf-8")
    if template.count("__RECORDING__") != 1 or template.count("__ENGINE__") != 1 or "__PIN__" not in template:
        raise ValueError("missing or duplicate repairs template markers")
    return (template.replace("__PIN__", pin)
            .replace("__ENGINE__", engine)
            .replace("__RECORDING__", payload).encode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="check the published file without writing")
    args = parser.parse_args()
    try:
        page = package()
        if args.check:
            if not OUTPUT.is_file() or OUTPUT.read_bytes() != page:
                parser.exit(1, "Rebuild the repair comparison with python3 scripts/package_repairs.py\n")
        else:
            OUTPUT.write_bytes(page)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Repair packaging failed ({exc})\n")


if __name__ == "__main__":
    main()
