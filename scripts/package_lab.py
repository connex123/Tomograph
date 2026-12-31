"""Bundle three Tomograph recordings and a local SQLite replay into one portable HTML file."""
import argparse
import base64
from hashlib import sha256
import json
from pathlib import Path

import e1_prefix
import inspection_challenge
import package_handoff
import package_repairs

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TEMPLATE = HERE / "lab.template.html"
OUTPUT = ROOT / "docs/demo/lab.html"
MANIFEST = OUTPUT.with_suffix(".manifest.json")
LEDGER = ROOT / "docs/runs/siblings/ledger.html"
LEDGER_SHA256 = "630fa75375481e52d0a53b747b9246da72beddaded3f655efc2265a20631b4e9"


def ledger_page():
    # This standalone viewer is hand-written. Check both the reviewed source
    # and the expected results of a fresh SQLite run before bundling it.
    raw = LEDGER.read_bytes()
    if sha256(raw).hexdigest() != LEDGER_SHA256:
        raise ValueError("Ledger viewer changed, review it before updating LEDGER_SHA256")
    run = e1_prefix.run(1000)
    branches = run["branches_sha256"]["replay"]
    expected = [run["prefix_sha256"], branches["A"], branches["B"]]
    line = "const expected=[" + ",".join(f"'{digest}'" for digest in expected) + "];"
    if line.encode() not in raw.splitlines():
        raise ValueError("Ledger viewer disagrees with SQLite replay")
    return raw


def package():
    pages = {
        "repairs": (package_repairs.OUTPUT, package_repairs.package()),
        "inspection": (inspection_challenge.recovery.ROOT / "inspect.html",
                       inspection_challenge.page().encode("utf-8")),
        "handoff": (package_handoff.OUTPUT, package_handoff.package()),
        "ledger": (LEDGER, ledger_page()),
    }
    records, payload = {}, {}
    for key, (path, page) in pages.items():
        if path.read_bytes() != page:
            raise ValueError(f"Stale viewer, rebuild {path.relative_to(ROOT)} first")
        records[key] = dict(path=path.relative_to(ROOT).as_posix(), bytes=len(page),
                            sha256=sha256(page).hexdigest())
        payload[key] = base64.b64encode(page).decode("ascii")
    manifest = json.dumps(dict(schema="tomo.lab.v1", pages=records), indent=2) + "\n"
    html = TEMPLATE.read_text(encoding="utf-8")
    for marker, content in [("__INVENTORY__", manifest),
                            ("__PIN__", sha256(manifest.encode()).hexdigest()),
                            ("__PAYLOAD__", json.dumps(payload, separators=(",", ":")))]:
        if html.count(marker) != 1 or "<" in content:
            raise ValueError(f"Invalid bundle field {marker}")
        html = html.replace(marker, content)
    return html.encode("utf-8"), manifest.encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare both files without writing")
    args = parser.parse_args()
    try:
        for path, content in zip((OUTPUT, MANIFEST), package(), strict=True):
            if args.check:
                if not path.is_file() or path.read_bytes() != content:
                    parser.exit(1, "Rebuild the offline lab with python3 scripts/package_lab.py\n")
            else:
                path.write_bytes(content)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Lab packaging failed ({exc})\n")


if __name__ == "__main__":
    main()
