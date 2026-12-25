"""Recheck the CLI against raw journal rows, independent of the exported summary."""
import json
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

cli = Path(sys.argv[1]).resolve() if len(sys.argv)>1 else Path("target/debug/tomo").resolve()


def call(*args):
    raw = subprocess.check_output([cli, *args], timeout=30)
    return json.loads(raw)


def check(root, n):
    result = call("experiment", "--local", root, str(n))
    report = json.loads((root / "report.json").read_bytes())
    assert call("replay", root / "report.json") == result
    assert not result["live_qualified"]
    total = n * (n + 1) // 2
    assert result["jobs"][0]["answers"] == [str(total), str(total + 1), "28"]
    assert result["jobs"][1]["answers"] is None
    assert result["jobs"][2]["answers"] == [str(total), str(total), "14"]
    with sqlite3.connect((root / "journal.sqlite").as_uri()+"?mode=ro", uri=True) as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        rows = db.execute("SELECT request,state,reply FROM commands ORDER BY id").fetchall()
        assert len(rows) == 3
        for (request, state, reply), expected in zip(rows, report["jobs"], strict=True):
            assert state == "completed" and request == expected["name"]
            assert json.loads(reply) == expected
            assert call("grade", root / (request + ".json")) == expected["verdict"]
        db.row_factory = sqlite3.Row
        events = db.execute("""SELECT e.seq AS sequence, e.operation, e.generation,
                            e.kind,c.request FROM outbox e JOIN commands c
                            ON c.id=e.operation AND c.run=e.run ORDER BY e.seq""")
        assert [dict(e) for e in events] == report["outbox"]
    print(f"batch {n}: SQLite, ext4-backed trials, oracle and replay agree")


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Assertions must be enabled")
    assert call("doctor")["live_qualified"] is False
    assert call("self-test")["timeout"]["group_gone"]
    for size in (2, 1000):
        with tempfile.TemporaryDirectory() as temporary:
            check(Path(temporary) / "experiment", size)
