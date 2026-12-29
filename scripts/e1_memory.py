"""Describe sampled host RAM changes without attributing them to a VM.

The baseline counts toward the peak. A zero peak delta can coexist with
substantial changes below baseline or activity between samples.
"""
from itertools import pairwise

if __package__:
    from . import e1_meter
else:
    import e1_meter


def diagnose(report):
    """Validate the host report and preserve each signed change at whole elapsed ms."""
    metrics = e1_meter.validate(report)
    rows = report["samples"]
    baseline = rows[0][2]
    return dict(
        baseline_bytes=baseline,
        minimum_bytes=min(row[2] for row in rows),
        maximum_bytes=max(row[2] for row in rows),
        end_bytes=rows[-1][2],
        peak_delta_bytes=metrics["peak_memory_bytes"],
        max_gap_ns=max(current[0] - previous[0] for previous, current in pairwise(rows)),
        samples=len(rows),
        series=[[ns // 1_000_000, used - baseline] for ns, _, used, _ in rows],
    )
