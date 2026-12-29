"""Run or replay six fixed prefix qualification trials. No statistical speed claims."""
import argparse
import hashlib
import json
import os
from pathlib import Path

import e1_compare as operator

ORDER = [(1000, "cold-replay"), (1000, "disk-copy"), (1000, "paired-restore"),
         (100000, "paired-restore"), (100000, "disk-copy"), (100000, "cold-replay")]


def name(size, strategy):
    return f"{size}-{strategy}.json"


def replay(directory, pin=None):
    """Bind the file order, six complete histories and outcome pairs to one digest."""
    digest = hashlib.sha256()
    tokens = set()
    trials = []
    expected = {}
    for size, strategy in ORDER:
        path = directory/name(size, strategy)
        raw = operator.repo.read_file(path, 2 << 20)
        digest.update(hashlib.sha256(raw).digest())
        summary = operator.compare(path, digest=hashlib.sha256(raw).hexdigest())
        operator.require((summary["rows"], summary["strategy"]) == (size, strategy), "wrong trial slot")
        rows = json.loads(raw)["rows"]
        token = rows[0]["details"]["run_token"]
        operator.require(token not in tokens, "reused trial")
        tokens.add(token)
        states = (summary["prefix_sha256"], summary["branches_sha256"])
        operator.require(states == expected.setdefault(size, states), "different logical states")
        ready = [r["elapsed_us"] for r in rows if r["action"] == "prefix_trial"]
        # Every strategy first constructs one database. Only replay builds it twice.
        second_ready = ready[1] if strategy == "cold-replay" else max(
            r["elapsed_us"] for r in rows if r["action"] == "running")
        operator.require(0 < ready[0] <= second_ready <= summary["elapsed_us"], "invalid driver timing")
        trials.append(dict(summary, first_prepared_us=ready[0], branch_setup_us=second_ready-ready[0]))
    actual = digest.hexdigest()
    operator.require(pin is None or pin == actual, "wrong series digest")
    return dict(schema="tomo.prefix.series.v1", sha256=actual, trials=trials)


def capture(directory, root, binary):
    directory.mkdir(mode=0o700)
    for size, strategy in ORDER:
        bundle = operator.capture(root, binary, strategy, size)
        operator.require(operator.live.publish(directory, name(size, strategy), operator.live._encode(bundle)),
                         "duplicate trial")
    return replay(directory)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live-disposable", type=Path)
    mode.add_argument("--replay", metavar="SHA256")
    parser.add_argument("--root", type=Path)
    args = parser.parse_args()
    if bool(args.root) != bool(args.live_disposable):
        parser.error("--root only with live mode and required there")
    os.umask(0o077)
    result = (capture(args.directory, args.root, args.live_disposable) if args.live_disposable
              else replay(args.directory, args.replay))
    print(operator.compact(result).decode())
