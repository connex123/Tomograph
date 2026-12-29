"""Check a closed E1 archive against the schedule, coverage and file digests.

Store plan.json, results.json, profile.json, expected.json and trials/0001.json
onward. expected.json uses the same compact, sorted encoding as the outcome
digest. Evidence files bind each trial to its observations, including failures.
The generic check verifies consistency. It cannot authenticate the collector,
interpret workload-specific observations or establish a speedup.
"""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat

if __package__:
    from . import branch_comparison as e1
else:
    import branch_comparison as e1


LIMIT = 8 << 20


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


@contextmanager
def _directory(path, parent=None):
    # Retain directory handles throughout the check. Never follow an archive
    # member into another tree, including a symlink in a parent component.
    flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW
    path = Path(path)
    fd = os.open(path.anchor or ".", flags, dir_fd=parent)
    try:
        for part in path.parts[bool(path.anchor):]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _read(directory, name, pin=None, *, compact=False):
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, dir_fd=directory), "rb") as stream:
        info = os.fstat(stream.fileno())
        e1.require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= LIMIT,
                   f"invalid archive member {name}")
        raw = stream.read(LIMIT + 1)
        e1.require(len(raw) == info.st_size, f"size changed for {name}")
    if pin is not None:
        e1.require(hashlib.sha256(raw).hexdigest() == pin, f"digest mismatch for {name}")
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=e1.unique)
    e1.require(type(value) is dict, f"expected object in {name}")
    encoded = canonical(value)  # reject NaN, infinity and overflow in nested observations
    if compact:
        e1.require(raw == encoded, f"noncanonical {name}")
    return value


def _trial(data, scheduled, row, expected):
    e1.require(set(data) == {"scheduled", "result", "outcome", "observations"}, "invalid evidence fields")
    e1.require(type(data["observations"]) is dict, "invalid observations")
    e1.require(canonical(data["scheduled"]) == canonical(scheduled), "schedule mismatch")
    result = {k: row[k] for k in e1.FIELDS - {"evidence_sha256"}}
    e1.require(canonical(data["result"]) == canonical(result), "result mismatch")
    outcome = data["outcome"]
    e1.require(outcome is None or type(outcome) is dict, "invalid outcome")
    pin = None if outcome is None else e1.digest(outcome)
    e1.require(pin == row["outcome_sha256"], "outcome digest mismatch")
    if row["status"] == "ok":
        e1.require(canonical(outcome) == canonical(expected), "unexpected branch result")


def _verify(plan, results, root, validate_observations):
    coverage = e1.check(plan, results)
    config = plan["config"]
    _read(root, "profile.json", config["profile_sha256"])
    expected = _read(root, "expected.json", config["expected_sha256"], compact=True)
    with _directory("trials", root) as trials:
        names = {f"{i:04}.json" for i in range(1, coverage["trials"] + 1)}
        with os.scandir(trials) as entries:
            for entry in entries:
                e1.require(entry.name in names, "extra trial evidence")
                names.remove(entry.name)
        e1.require(not names, "missing trial evidence")
        pairs = zip(plan["trials"], results["trials"], strict=True)
        for i, (scheduled, row) in enumerate(pairs, 1):
            try:
                data = _read(trials, f"{i:04}.json", row["evidence_sha256"])
                _trial(data, scheduled, row, expected)
                if validate_observations is not None:
                    validate_observations(**data)
            except (ValueError, OSError, RecursionError) as exc:
                raise ValueError(f"trial {i} archive check failed ({exc})") from exc
    return coverage


def verify(plan, results, directory, *, validate_observations=None):
    """Verify the supplied plan and results against archived inputs and evidence.

    A collector-specific callback may reject a trial by raising ValueError.
    It receives scheduled, result, outcome and observations as keyword arguments.
    """
    with _directory(directory) as root:
        return _verify(plan, results, root, validate_observations)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        with _directory(args.directory) as root:
            coverage = _verify(_read(root, "plan.json"), _read(root, "results.json"), root, None)
    except (OSError, TypeError, ValueError, RecursionError) as exc:
        parser.error(str(exc))
    print(json.dumps(coverage, sort_keys=True))


if __name__ == "__main__":
    main()
