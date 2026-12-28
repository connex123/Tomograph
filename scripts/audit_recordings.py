"""Verify sixteen recorded reviewer drills together without a live lab."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from infra import test_branch_grade as branch

RECORDINGS = {
    "review": "c050ce5a59af768df8073a4e7e4304c27aed059ca0c2b0e790455f31f675c987",
    "active": "77898a8e079573dc96e1e08e366a79f19f2e3a8fd55eba8da9d7056843f5f616",
    "removal": "1a4ac99419696bf48e511a4e2fd75709e512560e957807440c60f7460f7ee588",
    "capture": "035e42cf644dda7d185d83b8156fbc8fbd1c1764ad0272502ec3330f4d86a7ad",
    "inspection": "92b91e7dcb9c790515cf99a3fda57cd2a6f2db39647c3fae758a08bd46017cec",
    "refusal": "3b4895154783c85653cc983a2d59f5c819f2fc4599f9fb43b81d3f5bd338e50a",
    "unfinished": "881191db230beeed0ab6989f9005bbc8188e675c9fb462bf470f72988b6fbefa",
    "retirement": "29be53aacfa6c01822d8284ede3ba1516f1a9e33951ff7795c20c8a608202f79",
    "projection": "3b027e20add7ba3b6045863ac311ef5a1255826f2a0d4f5cd53566e72d9882ca",
    "retry": "62d7a3ee0bca45fc1acceda44b798e631418b0d81cee6dca954cb999d10c64ec",
    "preflight": "233048a91e9afba528df711d7633ddfacec4e17f64cf26f91d4f07ac41f69409",
    "combined": "73428e4a1dc58e72fbfd9bdb9c74ccc3d54bd42e884ec692eb0555e2e9d9c13d",
    "lost": "33f502ba9e8310f5aeb70230a864b22395a15ea8805a552709b2b44bfc496159",
    "disk": "a28ec7a754e59b5cdb4011a9f48028618737ce0f0a4ef5fb9c4223ded14451a6",
    "chain": "526783b99f82bb6f7978ba4f95ef4c51015881f841283a0ec23611479c3dbe2c",
    "stop": "5ad4c6dd5533c51c0819b967f97a7f8badbfd67ce14bc4b7fa5eb7f7334b22bb",
}
PINS = ("21607ea668593fed464d241f083b74b2d8289337707aadf30c9fdf839d7f9e38",
        "cf79cebd9d0f8cf9f60b15d0a31d3d9c9321c352cc3c78bd58512a911498c744")
DRILL_PINS = (PINS[0], "515e26f39798c9208be54baa992a0b71ee729a68a13b86656870235ab0386f07")


def verify(name, root=ROOT):
    base = root/"docs/runs/branch-grade"
    raw = (base/(name+".json")).read_bytes()
    branch.require(hashlib.sha256(raw).hexdigest() == RECORDINGS[name], "unreviewed recording")
    bundle = json.loads(raw, object_pairs_hook=branch.live.unique)
    inputs = base/("challenges.hex" if name == "review" else name+".hex")
    pair = bytes.fromhex(inputs.read_text())
    challenges = branch.checked_challenges((pair[:32], pair[32:]))
    pins = DRILL_PINS if name in ("unfinished", "retirement", "projection", "retry", "preflight", "combined", "lost", "disk", "chain", "stop") else PINS
    summary = branch.replay(bundle, root/"target/debug/tomo", challenges, pins)
    return bundle, challenges, summary


def check_freshness(seen, bundle, challenges):
    """Nonces repeat within a fork by design. Reject reuse across forks or recordings."""
    def remember(values, label):
        branch.require(seen.isdisjoint(values), "reused "+label)
        seen.update(values)

    for key in ("positive", "negative", "grade"):
        rows = bundle[key]
        remember({rows[0]["details"]["run_token"]}, "run token")
        if key != "grade":
            remember({branch.details(rows, "prepared")[0]["marker"]}, "marker")
            remember({q["nonce"] for q in branch.details(rows, "query")}, "nonce")
    for value in challenges:
        remember({value.hex()}, "reviewer input")


def audit(root=ROOT):
    seen, results = set(), []
    for name in RECORDINGS:
        try:
            bundle, challenges, summary = verify(name, root)
            check_freshness(seen, bundle, challenges)
            expected = [str(sum(dict(case).values())) for case in branch.ledger.seeded_cases(summary["seed"])]
            scores = {trial["side"]: sum(a == b for a, b in zip(trial["answers"], expected, strict=True))
                      for trial in branch.details(bundle["grade"], "grade_trial")}
            restarts, generations = {}, {}
            for key in ("positive", "negative"):
                indices = branch.restart_indices(bundle[key])
                if indices:
                    restarts[key] = [index + 1 for index in indices]
                    generations[key] = [bundle[key][index]["writer_generation"] for index in indices]
            if "grade_restart" in bundle:
                restart = bundle["grade_restart"]
                restarts["grade"] = [restart["first_event"]]
                generations["grade"] = [restart["generation"]]
                if "resume" in restart:
                    restarts["grade"].append(restart["resume"]["first_event"])
                    generations["grade"].append(restart["resume"]["generation"])
            results.append(dict(name=name, sha256=RECORDINGS[name], restarts=restarts,
                                writer_generations=generations,
                                events=sum(len(bundle[k]) for k in ("positive", "negative", "grade")),
                                replies=summary["challenge_replies_verified"], cases=len(expected),
                                scores=scores, test_edit=summary["tamper"]["reason"]))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"{name} failed verification ({exc})") from exc
    return dict(schema="tomo.recording-audit.v1", recordings=results,
                events=sum(r["events"] for r in results), replies=sum(r["replies"] for r in results))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit a machine-readable report")
    args = parser.parse_args()
    if not (ROOT/"target/debug/tomo").is_file():
        parser.error("build the grader first with cargo build --locked -p tomo")
    try:
        report = audit()
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
    if args.json:
        print(json.dumps(report, sort_keys=True))
        return
    print("Recording    Original  Repair  Test edit         Restart events (writer generation)")
    for row in report["recordings"]:
        events = ", ".join(f"{key} {n} (g{generation})"
                           for key, nums in row["restarts"].items()
                           for n, generation in zip(nums, row["writer_generations"][key], strict=True))
        print(f"{row['name']:12} {row['scores']['left']}/{row['cases']}       "
              f"{row['scores']['right']}/{row['cases']}     {row['test_edit']:17} {events or 'none in journals'}")
    print(f"Verified {report['events']} recorded events and {report['replies']} challenge replies.")
    print("Offline consistency only. Host identity and live inventory require independent checks.")


if __name__ == "__main__":
    main()
