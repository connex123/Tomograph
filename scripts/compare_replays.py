"""Compare the outcomes of two public Tomograph pooled recordings offline."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import verify_portable as replay

DATA = HERE.parent / "docs/runs/proof"
FIRST = DATA / "portable/recording.json"
SECOND = DATA / "rehearsal/recording.json"


def read(path):
    with path.open("rb") as stream:
        raw = stream.read(1_048_577)
    replay.check(len(raw) <= 1_048_576, "oversize recording")
    bundle = json.loads(raw.decode(), object_pairs_hook=replay.unique)
    return bundle, dict(replay.verify(bundle), sha256=sha256(raw).hexdigest())


def observations(bundle):
    identities, events, probes, scans, trials = set(), [], [], [], []
    for journal in ("positive", "negative", "grade"):
        for row in bundle[journal]:
            action, d = row["action"], row["details"]
            events.append((journal, action, row["stage"], row.get("writer_generation")))
            if action == "inventory":
                identities.add(d["run_token"])
            elif action == "checkpoint_bound":
                identities.update((d["session"], d["point"], d["machine"], d["barrier"]))
            elif action in ("query", "cold_final"):
                response = d["response"]
                probes.append((response["status"], response.get("n"), response.get("sum")))
            elif action == "file_check":
                scans.append(d)
            elif action == "grade_trial":
                trials.append({k: v for k, v in d.items() if k != "handoff_sha256"})
    return identities, events, probes, scans, trials


def compare(first, second):
    a, left = read(first)
    b, right = read(second)
    replay.check(left["seed"] == right["seed"], "different workloads")
    for key in ("history_sha256", "handoff_sha256"):
        replay.check(left[key] != right[key], "duplicate history or handoff")
    ids, events, probes, scans, trials = observations(a)
    other, steps, readings, inspections, grades = observations(b)
    replay.check(ids.isdisjoint(other), "shared run or checkpoint identity")
    replay.check(events == steps, "event sequences differ")
    replay.check(probes == readings, "guest observations differ")
    replay.check(scans == inspections, "disk inspections differ")
    replay.check(trials == grades, "grading trials differ")
    return dict(recordings=[left, right], matching_events_by_action_and_stage=len(events),
                matching_guest_observations=len(probes), matching_inspections=len(scans),
                matching_answers=sum(len(t["answers"]) for t in trials))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repeat", nargs="?", type=Path, default=SECOND)
    parser.add_argument("--reference", type=Path, default=FIRST)
    parser.add_argument("--summary", action="store_true", help="show a short human-readable verdict")
    args = parser.parse_args()
    try:
        result = compare(args.reference, args.repeat)
    except (ValueError, TypeError, LookupError, RecursionError, OSError, OverflowError) as exc:
        parser.exit(1, f"Comparison refused ({exc if type(exc) is ValueError else 'invalid recording'})\n")
    if args.summary:
        first, second = result["recordings"]
        print(f"Seed {first['seed']}   |   {first['events']} events per recording")
        for label, run in (("Reference", first), ("Repeat   ", second)):
            print(f"{label}   history {run['history_sha256'][:16]}   handoff {run['handoff_sha256'][:16]}")
        print(f"Matched   {result['matching_guest_observations']} guest observations, "
              f"{result['matching_inspections']} inspections, {result['matching_answers']} answers")
        print(f"Original  {first['original']}/{first['cases']}   |   Repair  {first['repair']}/{first['cases']}"
              f"   |   Protected edit  {first['protected_edit']}")
        print("PASS   Distinct recorded histories agree on the workload outcomes.")
    else:
        print(json.dumps(result, indent=2, sort_keys=True))
