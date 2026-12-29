"""Driver-clock breakdown of the pinned repair, inspection and grading run.

The two journals have independent zero points. Their sum omits the handoff
and external checks. Imports overlap the named phases and must not be added
again. None of the intervals measures CPU use or predicts realized savings.
"""
import hashlib
import json
from pathlib import Path

if __package__:
    from . import review_repo_fork as repo
else:
    import review_repo_fork as repo

RECORDING = Path(__file__).resolve().parents[1]/"docs/runs/repository/inspected.json"

# Inclusive end events in the public journals, numbered from one.
FORK = (
    ("prepare_parent", 11, "point_ready"),
    ("restore_pair", 23, "running"),
    ("repair_and_recheck", 26, "repo_trial"),
    ("late_control", 33, "repo_trial"),
    ("freeze_children", 39, "point_ready"),
    ("first_inspection", 52, "file_check"),
    ("second_inspection", 65, "file_check"),
    ("cleanup", 116, "final_inventory"),
)
GRADE = (
    ("clean_original", 8, "repo_grade"),
    ("clean_repair", 15, "repo_grade"),
    ("cleanup", 28, "final_inventory"),
)


def _split(rows, boundaries):
    phases = {}
    start = 0
    for name, event, action in boundaries:
        row = rows[event-1]
        repo.require(row["stage"] == "observed" and row["action"] == action
                     and row["elapsed_us"] >= start, "unexpected phase boundary")
        phases[name] = row["elapsed_us"] - start
        start = row["elapsed_us"]
    repo.require(len(rows) == boundaries[-1][1], "incomplete phase coverage")
    return phases


def _imports(rows):
    # The verified lifecycle sequences each import before its disk observation.
    for index, row in enumerate(rows):
        if row["stage"] == "intent" and row["action"] == "import_image":
            role = row["details"]["role"]
            disk = rows[index+2]  # intent, receipt, disk_ready
            repo.require(disk["action"] == "disk_ready" and disk["details"]["role"] == role,
                         "missing imported disk")
            yield role, disk["elapsed_us"] - row["elapsed_us"]


def published():
    # Check both reads against the same pin so a changed path cannot substitute
    # different timings after lifecycle, scanner and local regression checks.
    repo.replay(RECORDING, digest=repo.INSPECTED_PIN, scanner_pin=repo.SCANNER_PIN)
    raw = repo.read_file(RECORDING, 2 << 20)
    repo.require(hashlib.sha256(raw).hexdigest() == repo.INSPECTED_PIN, "recording changed")
    bundle = json.loads(raw, object_pairs_hook=repo.ledger.unique)
    fork, grade = bundle["rows"], bundle["grade"]
    imports = dict(_imports(fork))
    imports.update(_imports(grade))
    return dict(fork_us=_split(fork, FORK), grade_us=_split(grade, GRADE),
                driver_us=fork[-1]["elapsed_us"] + grade[-1]["elapsed_us"],
                imports_us=imports, import_us=sum(imports.values()))


if __name__ == "__main__":
    print(json.dumps(published(), sort_keys=True))
