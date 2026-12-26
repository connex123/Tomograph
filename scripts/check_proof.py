"""Replay the reviewed Rust witness captures using a second implementation and the CLI."""
import hashlib
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
RUNS = [
    ("batch-137", 137, False, "474f094cc37adab5bfeb21d8e511ebc769cca4f08706314f8043bc568afe4557"),
    ("batch-4093", 4093, False, "166e53414dbc8240ab85718edcc83fa2d0dbfa6ab433c015d31ca6aba231317d"),
    ("reset-137", 137, True, "506ffe626fc322ead9a0c9849f1aa8bdd820baca9dd354e73c343737e750bf8e"),
    ("reset-6841", 6841, True, "76edd5ed13eef536e7ee668f2491088c7845eea64a516d442c3f47070aa4e5b4"),
    ("batch-6841", 6841, False, "a7a84fd6af343b6d32b670e1d5e0be2a5ce7e417f2a67fe175c7d36bd91f308d"),
    ("batch-317", 317, False, "a20da92c2063b5e56a92e84b673fcda08ea550a9c7de68cbc311be583e44e083"),
    ("reset-317", 317, True, "72539701e7e373955e6c26b9de8856aa7db4927c5fe0de8c8ac439536efff8b5"),
]


def require(condition):
    if not condition:
        raise ValueError("witness replay mismatch")


def check():
    report = (ROOT / "docs/runs/operator/proof-021.json").read_bytes()
    require(hashlib.sha256(report).hexdigest() == "6cae2898960ff981f20d6bfc7d5891c1112c050a5cd353d61cea271bf8cd14f2")
    pair = json.loads(report)["runs"]
    require([(r["batch"], r["reset"], r["transcript_sha256"]) for r in pair] ==
            [(batch, reset, digest) for _, batch, reset, digest in RUNS if batch == 317])
    values = set()
    for name, n, reset, expected in RUNS:
        path = ROOT / "docs/runs/proof" / (name + ".json")
        raw = path.read_bytes()
        require(hashlib.sha256(raw).hexdigest() == expected)
        doc = json.loads(raw)
        require(doc["source"] == "recorded" and doc["n"] == n)
        require(doc["inventory"] == dict(source="external", before=[], after=[], cleanup_complete=True))
        machines = doc["machines"]
        roles = ["parent", "A", "B", "C", "D"]
        require([m["role"] for m in machines] == roles)
        for m in machines:
            require(m["copied_from"] == (None if m["role"] == "parent" else doc["frozen_boot"]))
            require(m["point"] == (None if m["role"] in ("parent", "C") else doc["point"]))
        # Catch repeated questions, identity reuse and duplicate captures across trials.
        for key in [doc["marker"], doc["point"], doc["frozen_boot"], *doc["nonces"],
                    *doc["expected"], *(m[k] for m in machines for k in ("id", "boot"))]:
            require(key not in values)
            values.add(key)
        total = sum(range(1, n + 1))
        for i, (o, role) in enumerate(zip(doc["observations"],
                                        ["parent", "A", "B", "C", "B", "parent", "A", "B", "D"],
                                        strict=True)):
            require(o["machine"] == machines[roles.index(role)]["id"])
            second = i >= 5
            require(o["nonce"] == doc["nonces"][int(second)])
            marker = doc["marker"] + ("-" + role if second and role in ("A", "B") else "")
            empty = role == "C" or (reset and i == 6)
            answer = doc["expected"][int(second) + int(i == 6)]
            require(o["response"] == dict(n=n, marker=marker, status="empty" if empty else "ready",
                                          sum=None if empty else total + int(i == 6),
                                          digest=None if empty else answer))
        for cmd in ("verify", "verify-reset"):
            result = subprocess.run([ROOT / "target/debug/tomo", cmd, path],
                                    capture_output=True, timeout=10)
            require(result.returncode == int((cmd == "verify-reset") != reset))
            if reset and cmd == "verify":
                require(b"A observation 45: lost volatile continuity" in result.stderr)
        print(name, "matched both verifier outcomes")


if __name__ == "__main__":
    check()
