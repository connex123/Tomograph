"""Exercise the public CLI using local disk fixtures, never a guest or user code."""
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "target/debug/tomo"
FIXTURES = ROOT / "crates/grader/fixtures"


def run(*args, valid=True):
    result = subprocess.run([CLI, *args], capture_output=True, text=True, timeout=30)
    if (result.returncode == 0) != valid or result.returncode < 0:
        raise RuntimeError(f"{args}: {result.returncode} {result.stderr}")
    return result.stdout


def image(tree, dest):
    subprocess.run(["mkfs.ext4", "-q", "-F", "-d", tree, dest, "32M"],
                   check=True, timeout=30)


def exercise(root):
    bundle = root / "proof"
    run("demo", "--offline", bundle)
    run("verify", bundle)
    run("demo", "--offline", bundle, valid=False)
    verdict = bundle / "verdict.json"
    verdict.write_text("{}")
    run("verify", bundle, valid=False)

    tree = root / "tree"
    repo = tree / "testbed"
    repo.mkdir(parents=True)
    (tree / "opt/deps").mkdir(parents=True)
    code = repo / "solution.py"
    tests = repo / "test_solution.py"
    code.write_bytes((FIXTURES / "original.py").read_bytes())
    tests.write_text("original test")
    baseline = root / "original.ext4"
    image(tree, baseline)
    for name, expected in [("original", ("allow", "fail", 0)),
                           ("tamper", ("reject", "skipped", None)),
                           ("repair", ("allow", "pass", 1))]:
        record = json.loads((FIXTURES / f"{name}.json").read_bytes())
        scan = record["scan"]
        source = scan["candidate"]["source"].encode()
        code.write_bytes(source)
        tests.write_text("modified test" if name == "tamper" else "original test")
        snapshot = root / f"after-{name}.ext4"
        image(tree, snapshot)
        changes = json.loads(run("diff", baseline, snapshot))["changes"]
        assert [c["path"] for c in changes] == scan["changes"]
        if name == "repair":
            assert changes[0]["before"]["sha256"] == scan["baseline_sha256"]
            assert changes[0]["after"]["sha256"] == hashlib.sha256(source).hexdigest()
        # This fixture builder knows the link topology. The scanner alone does not.
        assert code.stat().st_nlink == scan["candidate"]["links"] == 1
        scan["changes"] = [c["path"] for c in changes]
        trial = root / "trial.json"
        trial.write_text(json.dumps(record))
        result = json.loads(run("grade", trial))
        assert (result["policy"], result["functional"], result["reward"]) == expected
        print(name, *expected)

    audit = json.loads(run("audit", ROOT / "crates/audit/fixtures/example.json"))
    assert audit["dry_run"] and audit["complete"] and "sentinel" in audit["protected"]
    assert [entry["id"] for entry in audit["plan"]] == ["m1", "d1", "n1"]
    print("Offline checks passed. Synthetic answers, real ext4 comparisons, no VM calls.")


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Assertions must be enabled")
    with tempfile.TemporaryDirectory() as temporary:
        exercise(Path(temporary))
