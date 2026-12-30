"""Recalculate published pilot arithmetic. This does not replay private journals."""
import json
from pathlib import Path

import e1_candidates as lab

ROOT = lab.ROOT.parent/"balanced"


def summarize(data):
    result = {}
    for key in ("elapsed_us", "cpu_us"):
        fresh, shared = (data[workflow][key] for workflow in ("fresh", "shared"))
        lab.require(len(fresh) == len(shared) == 4 and all(type(n) is int and n > 0 for n in fresh+shared),
                    "invalid four-block measurements")
        delta = [a-b for a, b in zip(fresh, shared, strict=True)]
        result[key] = dict(separate=sum(fresh), shared=sum(shared), differences=delta,
                           combined_pct=100*sum(delta)/sum(fresh))
    phases = {}
    for name in ("fresh", "shared"):
        arm = data[name]
        setup, fork, grade = (arm[k] for k in ("preparation_us", "fork_us", "grade_us"))
        overhead = sum(arm["elapsed_us"])-fork-grade
        lab.require(all(type(n) is int for n in (setup, fork, grade))
                    and 0 < setup <= fork and grade > 0 and overhead >= 0, "invalid phase totals")
        phases[name] = dict(preparation=setup, remaining_fork=fork-setup,
                            grading=grade, outside_drivers=overhead)
    result["phases_us"] = phases
    return result


if __name__ == "__main__":
    print(__doc__)
    print(json.dumps(summarize(json.loads((ROOT/"summary.json").read_bytes())), indent=2))
