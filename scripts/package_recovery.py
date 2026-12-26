"""Create a reproducible offline reviewer kit or check it against the source tree."""
import argparse
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo

from check_recovery import verify

ROOT = Path(__file__).resolve().parents[1]
RUNS = ROOT / "docs/runs/recovery"
KIT = RUNS / "tomograph-recovery.zip"


def package():
    verify(RUNS / "replay-021.json")
    verify(RUNS / "replay-v2-021.json")
    verify(RUNS / "replay-v3-021.json")
    verify(RUNS / "replay-v4-021.json")
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        # Fixed metadata and stored bytes make the artifact reproducible
        # across machines and compression library versions.
        for name in ("docs/runs/recovery/VERIFY.md", "scripts/check_recovery.py",
                     "scripts/test_recovery.py", "docs/runs/recovery/replay-021.json",
                     "docs/runs/recovery/faults-021.json", "docs/runs/recovery/replay-v2-021.json",
                     "docs/runs/recovery/faults-v2-021.json", "docs/runs/recovery/replay-v3-021.json",
                     "docs/runs/recovery/faults-v3-021.json", "docs/runs/recovery/replay-v4-021.json",
                     "docs/runs/recovery/faults-v4-021.json"):
            entry = ZipInfo("README.md" if name.endswith("/VERIFY.md") else name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, (ROOT / name).read_bytes())
    return data.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    if parser.parse_args().check:
        if KIT.read_bytes() != package():
            raise SystemExit("Rebuild the reviewer kit with python3 scripts/package_recovery.py")
    else:
        KIT.write_bytes(package())
