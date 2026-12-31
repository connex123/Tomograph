"""Rebuild the standalone archive from a pinned redacted recording."""
import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import sys
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DATA = ROOT / "docs/runs/proof/portable"
ARCHIVE = DATA / "tomograph.zip"
CHECKSUM = DATA / "tomograph.zip.sha256"
PIN = "0a3dafeeb4d11ccbff7a6782b7d02fa00017152156cbe2b530266d729dabe842"


def build():
    raw = (DATA / "recording.json").read_bytes()
    if sha256(raw).hexdigest() != PIN:
        raise ValueError("unexpected public recording")
    entries = {
        "__main__.py": (HERE / "portable_main.py").read_bytes(),
        "verify_portable.py": (HERE / "verify_portable.py").read_bytes(),
        "recording.json": raw,
        "recording.sha256": (PIN + "\n").encode(),
        "README.md": (DATA / "README.md").read_bytes(),
    }
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries.items():
            item = zipfile.ZipInfo(name)
            item.create_system = 3
            item.external_attr = 0o100644 << 16
            archive.writestr(item, data)
    return buffer.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    blob = build()
    checksum = f"{sha256(blob).hexdigest()}  {ARCHIVE.name}\n".encode("ascii")
    if args.check:
        if ARCHIVE.read_bytes() != blob or CHECKSUM.read_bytes() != checksum:
            sys.exit("archive differs from checkout")
    else:
        ARCHIVE.write_bytes(blob)
        CHECKSUM.write_bytes(checksum)
    print(sha256(blob).hexdigest(), ARCHIVE.name)
