"""Print the license declarations from both locked sets of crates.io archives.

Maintainer tool, Python 3.11+. Read only the normalized package manifests.
This inventory includes optional targets and makes no redistribution decision.
"""
import csv
import hashlib
import io
import os
from pathlib import Path
import sys
import tarfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
LOCKS = {"workspace": ROOT / "Cargo.lock", "adapter": ROOT / "adapters/virtax/Cargo.lock"}
REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"


def declarations(cache):
    packages = {}
    for group, lock in LOCKS.items():
        for item in tomllib.loads(lock.read_text(encoding="utf-8"))["package"]:
            if "source" not in item:
                continue
            if item["source"] != REGISTRY:
                raise ValueError(f"unreviewed source for {item['name']}")
            key = item["name"], item["version"]
            checksum, groups = packages.setdefault(key, (item["checksum"], []))
            if checksum != item["checksum"]:
                raise ValueError(f"conflicting checksums for {key}")
            groups.append(group)

    for (name, version), (checksum, groups) in sorted(packages.items()):
        stem = f"{name}-{version}"
        paths = sorted(cache.glob(f"*/{stem}.crate"))
        if not paths:
            raise FileNotFoundError(f"missing {stem}, run cargo fetch --locked for both workspaces")
        data = paths[0].read_bytes()
        if hashlib.sha256(data).hexdigest() != checksum:
            raise ValueError(f"archive checksum mismatch for {stem}")
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            member = archive.getmember(f"{stem}/Cargo.toml")
            if not member.isfile():
                raise ValueError(f"invalid manifest for {stem}")
            package = tomllib.load(archive.extractfile(member))["package"]
        if (package["name"], package["version"]) != (name, version):
            raise ValueError(f"unexpected manifest identity for {stem}")
        yield name, version, "+".join(groups), package["license"], checksum


if __name__ == "__main__":
    home = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo"))
    rows = list(declarations(home / "registry/cache"))
    writer = csv.writer(sys.stdout, delimiter="\t", lineterminator="\n")
    writer.writerow(("crate", "version", "lockfiles", "declared_license", "archive_sha256"))
    writer.writerows(rows)
