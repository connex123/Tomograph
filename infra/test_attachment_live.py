"""Qualify unmounted named copies on an exclusive disposable Virtax lab."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_native_ledger import private, verify
if __package__:
    from .test_live_crash import cli_env, inventory, require, unique
else:
    from test_live_crash import cli_env, inventory, require, unique


def check(work):
    counts = verify(work)
    require(counts == dict(events=47, operations=18, generations=1, machines=2, disks=4, points=2),
            "unexpected attachment lifecycle")
    rows = [json.loads(line, object_pairs_hook=unique)
            for line in (work / "lab.jsonl").read_bytes().splitlines()]
    [sample] = [row["details"] for row in rows if row["action"] == "attachment_check"]
    require(sample["passed"] is True, "guest probe refused")
    result = work / "report.json"
    private(result)
    require(result.stat().st_size <= 8192, "oversize attachment report")
    report = json.loads(result.read_bytes(), object_pairs_hook=unique)
    wanted = dict(sample["report"], inventory_empty=True)
    require(json.dumps(report, sort_keys=True) == json.dumps(wanted, sort_keys=True),
            "report disagrees with evidence")
    return dict(report=report, ledger=counts)


def run(root, binary):
    private(root, directory=True)
    env = cli_env()
    with (root / "native.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        require(not any(inventory(env).values()), "lab is not empty")
        work = Path(tempfile.mkdtemp(prefix="attachment-", dir=root))
        try:
            with (work / "report.json").open("xb") as out, (work / "driver.log").open("xb") as log:
                done = subprocess.run([binary, "--live-attachment-probe"], cwd=work, pass_fds=(lock.fileno(),),
                                      stdin=subprocess.DEVNULL, stdout=out, stderr=log, timeout=735)
            for _ in range(2):
                require(not any(inventory(env).values()), "resources remain")
            require(done.returncode == 0, "attachment probe failed")
            return dict(check(work), cli_empty_reads=2)
        except Exception:
            sys.exit(f"Attachment incomplete. Inspect private {work.name} before retry.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--live-disposable", type=Path, required=True)
    args = parser.parse_args()
    if not all(os.environ.get(k) for k in ("VIRTAX_API", "VIRTAX_API_KEY")):
        parser.error("Dedicated host and credentials required")
    os.umask(0o077)
    print(json.dumps(run(args.root.resolve(strict=True), args.live_disposable.resolve(strict=True))))
