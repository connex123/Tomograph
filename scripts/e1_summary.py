"""Replay the published E1 pilot and summarize only complete matched blocks."""
from pathlib import Path
from statistics import median

import e1_repo as pilot

ROOT = Path(__file__).resolve().parents[1]/"docs/runs/e1/sqlite"
PLAN = "d9a98f14c3b44853b04df6e49f5b29ed29101feaf32a01a8a222414b3fab70b9"
RESULTS = "0423413856b90909801d015e08413d8db234325996cace6cb76c9acb6050ec51"


def review(directory=ROOT):
    coverage = pilot.replay(directory, PLAN)
    with pilot.archive._directory(directory) as fd:
        data = pilot.archive._read(fd, "results.json", RESULTS)
    complete = {}
    failures = []
    for n, trial in enumerate(data["trials"], 1):
        if trial["status"] != "ok":
            failures.append(dict(trial=n, strategy=trial["strategy"], block=trial["block"],
                                 zero_counters=[k for k in ("cpu_us", "peak_memory_bytes")
                                                if trial["metrics"][k] == 0]))
        if trial["block"] not in coverage["incomplete_blocks"]:
            complete.setdefault(trial["block"], {})[trial["strategy"]] = trial["metrics"]
    pilot.require(complete, "no complete pilot blocks")
    metrics = {name: {key: median(block[name][key] for block in complete.values())
                      for key in pilot.e1.METRICS} for name in pilot.e1.STRATEGIES}
    changes = [block["tomograph"]["elapsed_us"] - block["direct-virtax"]["elapsed_us"]
               for block in complete.values()]
    return dict(coverage=coverage, failures=failures, medians=metrics, paired_minus_serial_us=changes)


if __name__ == "__main__":
    print(pilot.canonical(review()).decode())
