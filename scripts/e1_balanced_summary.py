"""Recalculate published pilot arithmetic. This does not replay private journals."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]/"docs/runs/e1/balanced"
SUMMARY_SHA256 = "f9e869d2b9d1c1a18d893893232a79645f1c2bde9a55ffae95833b0bd40963e6"
METADATA = {
    "scope": "Aggregate observations only. Host replay passed. Raw journals remain private.",
    "collector": "028485dcf74c4b3df9893b527e94bfcea3063abb",
    "plan_sha256": "40eda60b58524221e2f2cc83cc98e6a266f10870dcafdde4950b07591d07a109",
    "recording_sha256": "22141659506f68a7ace399b28f6aca74e33f993346bb091845d3854f6870db5e",
}
# Four blocks. Separate reviews run two forks per block, shared reviews
# run one. Both workflows add two baseline/candidate grading jobs per block.
COUNTS = {
    "fresh": dict(machines=64, operations=432, events=1152),
    "shared": dict(machines=40, operations=256, events=688),
}
MEASURES = ("elapsed_us", "cpu_us")
PHASES = ("preparation_us", "fork_us", "grade_us")


def _positive(n):
    return type(n) is int and 0 < n < 2**63


def _validate(data):
    if type(data) is not dict or set(data) != {*METADATA, *COUNTS}:
        raise RuntimeError("missing or unexpected summary fields")
    for key, value in METADATA.items():
        if data[key] != value:
            raise RuntimeError(f"incorrect summary {key}")
    for name, counts in COUNTS.items():
        arm = data[name]
        if type(arm) is not dict or set(arm) != {*MEASURES, *PHASES, *counts}:
            raise RuntimeError(f"missing or unexpected {name} fields")
        for key, count in counts.items():
            if type(arm[key]) is not int or arm[key] != count:
                raise RuntimeError(f"incorrect {name} {key}")
        for key in MEASURES:
            values = arm[key]
            if type(values) is not list or len(values) != 4 or not all(map(_positive, values)):
                raise RuntimeError(f"invalid four-block measurements for {name} {key}")
        setup, fork, grade = (arm[k] for k in PHASES)
        if (not all(map(_positive, (setup, fork, grade))) or setup > fork
                or fork + grade > sum(arm["elapsed_us"])):
            raise RuntimeError(f"invalid phase totals for {name}")


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise RuntimeError(f"duplicate summary field {key!r}")
        obj[key] = value
    return obj


def load_summary(path=ROOT/"summary.json"):
    """Check the exact published bytes, including field order and whitespace."""
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(8193)
        if len(raw) > 8192:
            raise RuntimeError("summary exceeds 8192 bytes")
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (OSError, ValueError, RecursionError) as exc:
        raise RuntimeError(f"cannot read summary JSON ({exc})") from exc
    _validate(data)
    if sha256(raw).hexdigest() != SUMMARY_SHA256:
        raise RuntimeError("published summary SHA-256 mismatch")
    return data


def summarize(data):
    """Validate and recalculate a parsed observation. Use load_summary for the file pin."""
    _validate(data)
    result = {}
    for key in MEASURES:
        fresh, shared = (data[workflow][key] for workflow in ("fresh", "shared"))
        delta = [a-b for a, b in zip(fresh, shared, strict=True)]
        result[key] = dict(separate=sum(fresh), shared=sum(shared), differences=delta,
                           combined_pct=100*sum(delta)/sum(fresh))
    phases = {}
    for name in COUNTS:
        arm = data[name]
        setup, fork, grade = (arm[k] for k in PHASES)
        overhead = sum(arm["elapsed_us"])-fork-grade
        phases[name] = dict(preparation=setup, remaining_fork=fork-setup,
                            grading=grade, outside_drivers=overhead)
    result["phases_us"] = phases
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", type=Path, default=ROOT/"summary.json")
    try:
        report = summarize(load_summary(parser.parse_args().path))
    except RuntimeError as exc:
        parser.exit(1, f"Summary check failed ({exc})\n")
    print(__doc__)
    print(json.dumps(report, indent=2))
