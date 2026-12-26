"""Recheck the CLI against raw journal rows, independent of the exported summary."""
from contextlib import closing, contextmanager
import hashlib
import json
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

cli = Path(sys.argv[1]).resolve() if len(sys.argv)>1 else Path("target/debug/tomo").resolve()


def call(*args):
    raw = subprocess.check_output([cli, *args], timeout=30)
    return json.loads(raw)


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def snapshot(root, *, hashes=False):
    """Detect writes, transient file creation and replacement. Reads can change atime."""
    result = {}
    for path in [root, *root.rglob("*")]:
        info = path.lstat()
        digest = sha256(path) if hashes and stat.S_ISREG(info.st_mode) else None
        result[path.relative_to(root)] = (info.st_ino, info.st_mode, info.st_size,
                                          info.st_mtime_ns, info.st_ctime_ns, digest)
    return result


def evidence(root, case, expected=None):
    before = snapshot(root, hashes=expected is not None)
    proc = subprocess.run([cli, "replay", "--evidence", root], capture_output=True, timeout=30)
    assert snapshot(root, hashes=expected is not None) == before, f"replay wrote evidence: {case}"
    if expected is None:
        assert proc.returncode == 1 and not proc.stdout, (case, proc.returncode, proc.stdout[:256])
    else:
        assert proc.returncode == 0, (case, proc.stderr[:256])
        assert json.loads(proc.stdout) == expected, case


@contextmanager
def replace(root, name):
    """Keep the pristine file outside the trial while testing a single defect."""
    path = root / name
    saved = root.parent / ("saved-" + name)
    path.rename(saved)
    try:
        yield path, saved
    finally:
        saved.replace(path)


def tamper(root):
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = root / ("journal.sqlite" + suffix)
        with sidecar.open("xb") as stream:
            stream.write(b"unexpected sidecar")
        try:
            evidence(root, "journal sidecar " + suffix)
        finally:
            sidecar.unlink()

    for sql in (
        "UPDATE runs SET generation=2",
        "UPDATE runs SET policy=zeroblob(32)",
        "UPDATE commands SET digest=zeroblob(32) WHERE id=1",
        "UPDATE commands SET reply=(SELECT reply FROM commands WHERE id=1) WHERE id=3",
        "UPDATE commands SET state='dispatching',reply=NULL WHERE id=2",
        "DELETE FROM outbox WHERE seq=5",
        "UPDATE outbox SET generation=2 WHERE seq=9",
        "INSERT INTO commands VALUES(4,1,'foreign',zeroblob(32),'pending',NULL)",
    ):
        with replace(root, "journal.sqlite") as (path, saved):
            shutil.copyfile(saved, path)
            with closing(sqlite3.connect(path)) as db, db:
                assert db.execute(sql).rowcount == 1, sql
            evidence(root, sql)

    for name in ("report.json", "original.json", "repair.json", "tamper.json"):
        with replace(root, name) as (path, saved):
            data = json.loads(saved.read_bytes())
            raw = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False).encode()
            # A normal JSON decoder silently accepts these identical duplicate values.
            field = f'  "batch_size": {data["batch_size"]},\n'.encode()
            duplicate = raw.replace(field, field * 2, 1)
            assert duplicate != raw
            assert json.loads(duplicate) == data
            path.write_bytes(duplicate)
            evidence(root, name + " duplicate field")
            repeated = raw.replace(b'"links": 1', b'"links": 1, "links": 1', 1)
            assert repeated != raw and json.loads(repeated) == data
            path.write_bytes(repeated)
            evidence(root, name + " duplicate nested field")
            path.write_text(json.dumps({**data, "unrecognized": True}, indent=2, sort_keys=True,
                                       ensure_ascii=False), encoding="utf-8")
            evidence(root, name + " extra field")
            if name == "report.json":
                data["jobs"][0]["record"]["trial"]["answers"][0] = "0"
            elif name == "tamper.json":
                data["scan"]["changes"] = []
            else:
                data["trial"]["answers"][0] = "0"
            path.write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False),
                            encoding="utf-8")
            evidence(root, name + " changed record")

    for name in ("journal.sqlite", "report.json", "tamper.json", "repair.ext4"):
        with replace(root, name) as (path, saved):
            evidence(root, name + " missing")
            path.symlink_to(saved)
            evidence(root, name + " symlink to genuine bytes")

    for name, substitute in (("repair", "original"), ("tamper", "repair"),
                             ("original", "tamper"), ("base", "repair"), ("base", "original")):
        with replace(root, name + ".ext4") as (path, saved):
            shutil.copyfile(root / (substitute + ".ext4"), path)
            evidence(root, name + " valid but wrong image")
            with path.open("wb") as stream, saved.open("rb") as source:
                stream.write(source.read(4096))
            evidence(root, name + " truncated image")

    # Change only the reserved boot area, leaving the scanned file tree intact.
    with replace(root, "repair.ext4") as (path, saved):
        shutil.copyfile(saved, path)
        with path.open("r+b") as stream:
            first = stream.read(1)[0]
            stream.seek(0)
            stream.write(bytes([first ^ 1]))
        evidence(root, "image byte change outside scanned files")


def check(root, n):
    result = call("experiment", "--local", root, str(n))
    report = json.loads((root / "report.json").read_bytes())
    assert report["profile"] == "tomo.local-batch.v2"
    assert call("replay", root / "report.json") == result
    assert not result["live_qualified"]
    total = n * (n + 1) // 2
    assert result["jobs"][0]["answers"] == [str(total), str(total + 1), "28"]
    assert result["jobs"][1]["answers"] is None
    assert result["jobs"][2]["answers"] == [str(total), str(total), "14"]
    # The writer has exited. Avoid SQLite creating WAL sidecars in the fixture.
    uri = (root / "journal.sqlite").as_uri() + "?mode=ro&immutable=1"
    baseline = sha256(root / "base.ext4")
    with closing(sqlite3.connect(uri, uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        rows = db.execute("SELECT request,state,reply FROM commands ORDER BY id").fetchall()
        assert len(rows) == 3
        for (request, state, reply), expected in zip(rows, report["jobs"], strict=True):
            assert state == "completed" and request == expected["name"]
            assert json.loads(reply) == expected
            assert expected["images"]["baseline_sha256"] == baseline
            assert expected["images"]["candidate_sha256"] == sha256(root / (request + ".ext4"))
            assert call("grade", root / (request + ".json")) == expected["verdict"]
        db.row_factory = sqlite3.Row
        events = db.execute("""SELECT e.seq AS sequence, e.operation, e.generation,
                            e.kind,c.request FROM outbox e JOIN commands c
                            ON c.id=e.operation AND c.run=e.run ORDER BY e.seq""")
        assert [dict(e) for e in events] == report["outbox"]
    evidence(root, "original evidence", result)
    if n == 2:
        tamper(root)
        evidence(root, "restored evidence", result)
    print(f"Batch {n} passed SQLite, ext4, oracle and read-only replay checks")


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Assertions must be enabled")
    assert call("doctor")["live_qualified"] is False
    assert call("self-test")["timeout"]["group_gone"]
    published = Path(__file__).resolve().parents[1] / "docs/runs/grading/batch-317.json"
    replayed = call("replay", published)
    assert replayed["batch_size"] == 317 and replayed["live_qualified"] is False
    original, tamper_result, repair = replayed["jobs"]
    assert original["answers"] == ["50403", "50404", "28"] and original["reward"] == 0
    assert tamper_result["policy"] == "reject" and tamper_result["reward"] is None
    assert repair["answers"] == ["50403", "50403", "14"] and repair["reward"] == 1
    for size in (2, 1000):
        with tempfile.TemporaryDirectory() as temporary:
            check(Path(temporary) / "experiment", size)
