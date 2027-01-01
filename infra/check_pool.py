"""Exercise the pooled review build and private storage without a provider or credentials."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import tempfile

if __package__:
    from . import review_pipeline as pipeline
else:
    import review_pipeline as pipeline

grade, live, require = pipeline.grade, pipeline.live, pipeline.require


def check_storage(root):
    live.private(root, directory=True)
    require(root.stat().st_mode & 0o7777 == 0o700, "expected mode 0700 on the lab directory")
    # Same prefix length as branch-xxxxxxxx, outside the job discovery namespace.
    with tempfile.TemporaryDirectory(dir=root, prefix="probe--") as tmp:
        work = Path(tmp) / "grade"
        work.mkdir(mode=0o700)
        with socket.socket(socket.AF_UNIX) as gate:
            gate.bind(str(work / "gate.sock"))
            gate.listen(1)
        require(live.publish(work, "probe", b"test"), "first publication failed")
        require(not live.publish(work, "probe", b"test"), "identical publication failed")
        with closing(sqlite3.connect(work / "probe.sqlite")) as db:
            require(db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",), "SQLite WAL unavailable")
            with db:
                db.execute("CREATE TABLE probe(value INTEGER)")
                db.execute("INSERT INTO probe VALUES(1)")
            with closing(sqlite3.connect(work / "probe.sqlite")) as reader:
                require(reader.execute("SELECT value FROM probe").fetchall() == [(1,)], "WAL read failed")


def check_build(endpoint):
    driver = grade.ROOT / "adapters/virtax/target/debug/live"
    output = subprocess.check_output([driver, "--check-pool-build"], timeout=15,
                                     env={"VIRTAX_API": endpoint})
    require(output == b"tomo.pool-build.v1\n", "unexpected pooled driver")
    grader = grade.ROOT / "target/debug/tomo"
    fixture = grade.ROOT / "crates/grader/fixtures/tamper.json"
    verdict = json.loads(subprocess.check_output([grader, "grade", fixture], timeout=15, env={}),
                         object_pairs_hook=live.unique)
    require(verdict["policy"] == "reject" and verdict["reason"] == "forbidden_change"
            and verdict["functional"] == "skipped" and verdict["reward"] is None,
            "grader failed the protected-edit control")
    bins = grade.ROOT / "target/x86_64-unknown-linux-musl/release"
    pipeline.check_artifacts(bins / "tomo-worker", bins / "tomo-scan")


def check(root, endpoint):
    check_build(endpoint)
    check_storage(root.resolve(strict=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="existing private lab directory")
    parser.add_argument("--endpoint", required=True, help="exact endpoint pinned at driver build time")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        check(args.root, args.endpoint)
    except (OSError, RuntimeError, ValueError, KeyError, sqlite3.Error, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Local pool preflight failed ({exc})\n")
    print("PASS  Pooled driver, grader, artifact pins, Unix socket, publication and SQLite WAL")
