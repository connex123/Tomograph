"""Verify the pinned public held-branch run and extract its recorded outcomes."""
import hashlib
import json
from pathlib import Path
import sys

if __package__:
    from .review_proof import read_file
else:
    from review_proof import read_file

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from infra import test_branch_grade as branch

RECORDING = Path("docs/runs/branch-grade/held.json")
SHA256 = "54b2adbf55c24c2ae9f0104602045fda57f4be1076689ff7f1d1f6ef708f3179"
PINS = ("bc6510a6bae11315bb4f2c503e50bd1dc8df6e77d4a783fb53ee360142cbe23e",
        "cf79cebd9d0f8cf9f60b15d0a31d3d9c9321c352cc3c78bd58512a911498c744")


def _arm(rows):
    branch.check_pins(rows, PINS)
    [restart] = branch.restart_indices(rows)
    receipt = rows[restart]
    branch.require(receipt["action"] == "capture" and receipt["details"]["recovered"] is True,
                   "missing recovered capture")

    # The last query for each participant follows both writes. The disk-only
    # control reports its second observation in a dedicated cold_final event.
    roles = {row["machine"]: row["role"] for row in branch.details(rows, "running")}
    final = branch.details(rows, "query") + branch.details(rows, "cold_final")
    sums = {roles[row["machine"]]: row["response"]["sum"] for row in final}
    return dict(events=len(rows), restart_event=restart + 1, generation=receipt["writer_generation"],
                operation=receipt["details"]["operation"], inspections=len(branch.details(rows, "file_check")),
                bound_workers=len(branch.details(rows, "checkpoint_bound")), sums=sums)


def review(root: Path, grader: Path, case: int = 2) -> dict:
    """Regrade the recording offline. The two private challenges are unavailable."""
    raw = read_file(root / RECORDING, 2 << 20)
    digest = hashlib.sha256(raw).hexdigest()
    branch.require(digest == SHA256, "held recording digest mismatch")
    data = json.loads(raw, object_pairs_hook=branch.live.unique)
    branch.require(data["schema"] == branch.HELD_SCHEMA, "unexpected held recording schema")
    summary = branch.replay(data, grader)
    arms = {name: _arm(data[name]) for name in ("positive", "negative")}
    [prepared] = branch.details(data["positive"], "prepared")
    cases = branch.ledger.seeded_cases(summary["seed"])
    branch.require(type(case) is int and 1 <= case <= len(cases), "invalid seeded case")
    expected = [sum(dict(events).values()) for events in cases]
    answers = {trial["side"]: list(map(int, trial["answers"]))
               for trial in branch.details(data["grade"], "grade_trial")}
    scores = {side: sum(got == want for got, want in zip(values, expected, strict=True))
              for side, values in answers.items()}
    i = case - 1
    selected = dict(number=case, events=len(cases[i]), unique_ids=len(dict(cases[i])),
                    expected=expected[i], original=answers["left"][i], repair=answers["right"][i])
    grade_events = len(data["grade"])
    return dict(sha256=digest, events=grade_events + sum(a["events"] for a in arms.values()),
                grade_events=grade_events, batch=prepared["n"], arms=arms, scores=scores, case=selected,
                cases=len(cases), test_edit=summary["tamper"]["reason"], challenge_replies_verified=0)
