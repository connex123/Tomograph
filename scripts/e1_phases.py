"""Disjoint driver phases for the pinned SQLite pilot. All intervals are microseconds."""
from statistics import median

import e1_summary
from e1_repo import archive, require


def split(rows, metrics, strategy):
    """Called after lifecycle validation. Measure overlapping restores as one interval."""
    def times(action, stage="observed"):
        return [r["elapsed_us"] for r in rows if r["action"] == action and r["stage"] == stage]

    cold = strategy == "cold-replay"
    imports = times("import_image", "intent")
    disks = times("disk_ready")
    boots = times("boot", "intent")
    running = times("running")
    trials = times("repo_trial")
    require(len(imports) == len(boots) == (2 if cold else 1)
            and len(disks) == len(running) == (2 if cold else 3)
            and len(trials) == (4 if cold else 3), "incorrect phase counts")
    ready = trials[1] if cold else running[-1]
    end, = times("final_inventory")
    boundaries = [0, imports[0], disks[0], boots[0], running[0], trials[0],
                  ready, trials[-2], trials[-1], end, metrics["elapsed_us"]]
    require(boundaries == sorted(boundaries) and running[0] == metrics["setup_us"]
            and end-trials[-1] == metrics["cleanup_us"], "inconsistent pilot clocks")
    phases = dict(import_us=disks[0]-imports[0], boot_us=running[0]-boots[0],
                  prefix_us=trials[0]-running[0], branch_us=ready-trials[0],
                  grade_us=trials[-1]-ready, cleanup_us=end-trials[-1])
    # The host timer encloses the driver. Its unassigned duration has no
    # known location relative to the driver clock, so keep it separate.
    phases["other_us"] = metrics["elapsed_us"]-sum(phases.values())
    require(phases["other_us"] >= 0, "overlapping phases")
    return phases


def records(directory=e1_summary.ROOT):
    summary = e1_summary.review(directory)
    excluded = summary["coverage"]["incomplete_blocks"]
    with archive._directory(directory) as root, archive._directory("trials", root) as folder:
        results = archive._read(root, "results.json", e1_summary.RESULTS)
        for index, row in enumerate(results["trials"], 1):
            raw = archive._read(folder, f"{index:04}.json", row["evidence_sha256"])
            observations = raw["observations"]
            yield dict(index=index, block=row["block"], included=row["block"] not in excluded,
                       strategy=row["strategy"], status=row["status"], metrics=row["metrics"],
                       phases=split(observations["rows"], row["metrics"], row["strategy"])), observations


def summarize(directory=e1_summary.ROOT):
    trials = [trial for trial, _ in records(directory) if trial["included"]]
    groups = {}
    for strategy in sorted({trial["strategy"] for trial in trials}):
        rows = [r for r in trials if r["strategy"] == strategy]
        groups[strategy] = {k: median(row["phases"][k] for row in rows) for k in rows[0]["phases"]}
    return dict(trials=len(trials), medians=groups,
                import_us=median(r["phases"]["import_us"] for r in trials),
                boot_us=median(r["phases"]["boot_us"] for r in trials),
                import_share=median(r["phases"]["import_us"]/r["metrics"]["elapsed_us"] for r in trials))


if __name__ == "__main__":
    print(archive.canonical(summarize()).decode())
