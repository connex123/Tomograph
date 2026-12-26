"""Offline setup verification against the writer's SQLite migrations."""
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

if __package__:
    from .check_native_ledger import IMAGE
    from .recovery_source import inspect_setup
else:
    from check_native_ledger import IMAGE
    from recovery_source import inspect_setup

TOKEN = "abc12345" * 4
ENDPOINT = "http://192.0.2.1:7400"
SCHEMA = Path(__file__).resolve().parents[1] / "crates/journal/src"
OUTBOX = [[1, 1, 1, "intent"], [2, 1, 1, "dispatch"], [3, 1, 2, "completed"],
          [4, 2, 2, "intent"], [5, 2, 2, "dispatch"], [6, 2, 2, "completed"]]


class RecoverySource(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.path = self.work / "unsealed.sqlite"
        first = dict(stage="observed", action="inventory", elapsed_us=0, details=dict(
            build="8c7846ee18fee6db", rules=10, run_token=TOKEN, empty_reads=2))
        self.lines = [json.dumps(first).encode()+b"\n"] + [
            b'{"row":%d}\n' % i for i in range(2, 32)]

    def fixture(self, cut="restore"):
        self.path.unlink(missing_ok=True)
        self.path.touch(mode=0o600)
        spec = f'["unsealed-v1","{ENDPOINT}","8c7846ee18fee6db",10,"{IMAGE}","{cut}","exec sleep 1800",512,1]'
        policy = sha256(spec.encode()).digest()
        setup = sha256(policy + TOKEN.encode()).digest()
        prefix = sha256(b"".join(self.lines[:15 if cut == "full" else 14])).digest()
        with closing(sqlite3.connect(self.path)) as db:
            for script in ("schema.sql", "effects.sql", "native.sql"):
                db.executescript((SCHEMA/script).read_text())
            db.execute("INSERT INTO runs VALUES(1,'tomograph-lab','unsealed-v1',?,3)", (policy,))
            db.execute("INSERT INTO commands VALUES(1,1,'setup',?,'completed',?)", (setup, prefix))
            db.execute("INSERT INTO commands VALUES(2,1,'dispose',?,'completed',?)", (prefix,b"empty"))
            db.executemany("INSERT INTO outbox VALUES(1,?,?,?,?)", OUTBOX)
            db.commit()

    def inspect(self):
        return inspect_setup(self.work, ENDPOINT, self.lines, TOKEN)

    def test_all_cuts_identified_without_modifying_evidence(self):
        for cut, size in (("timeout",14), ("restore",14), ("full",15)):
            self.fixture(cut)
            before = self.path.read_bytes()
            self.assertEqual(self.inspect(), (cut, size, OUTBOX))
            self.assertEqual(self.path.read_bytes(), before)
            self.assertEqual(list(self.work.iterdir()), [self.path])

    def test_closed_wal_after_read_only_harness_check(self):
        self.fixture()
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA journal_mode=WAL").fetchone()
        with closing(sqlite3.connect(self.path.as_uri()+"?mode=ro", uri=True)) as db:
            db.execute("SELECT * FROM commands").fetchall()
        before = {p.name: p.read_bytes() for p in self.work.iterdir()}
        self.assertEqual(self.inspect(), ("restore", 14, OUTBOX))
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.work.iterdir()})

    def test_wrong_endpoint_token_and_prefix(self):
        self.fixture("full")
        for endpoint, token in [(ENDPOINT+"/", TOKEN), (ENDPOINT, "0"*32)]:
            with self.assertRaises(ValueError):
                inspect_setup(self.work, endpoint, self.lines, token)
        self.lines[14] = b'{"row":15} \n'
        with self.assertRaises(ValueError):
            self.inspect()

    def test_changed_setup_completion_or_outbox(self):
        for mutation in (
            "UPDATE runs SET generation=2", "UPDATE runs SET policy=zeroblob(32)",
            "UPDATE commands SET digest=zeroblob(32) WHERE id=1",
            "UPDATE commands SET digest=zeroblob(32) WHERE id=2",
            "UPDATE commands SET reply=zeroblob(32) WHERE id=1",
            "UPDATE commands SET state='dispatching',reply=NULL WHERE id=2",
            "UPDATE outbox SET generation=1 WHERE seq=3", "DELETE FROM outbox WHERE seq=6",
            "INSERT INTO outbox VALUES(1,7,2,3,'retry')",
        ):
            with self.subTest(mutation=mutation):
                self.fixture()
                with closing(sqlite3.connect(self.path)) as db:
                    db.execute(mutation)
                    db.commit()
                with self.assertRaises(ValueError):
                    self.inspect()

    def test_closed_wal_after_drill_read_only_replay(self):
        self.fixture()
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=wal").fetchone(), ("wal",))
        with closing(sqlite3.connect(self.path.as_uri()+"?mode=ro", uri=True)) as db:
            db.execute("SELECT * FROM commands").fetchall()
        before = {p.name: p.read_bytes() for p in self.work.iterdir()}
        self.assertEqual(self.inspect(), ("restore", 14, OUTBOX))
        self.assertEqual({p.name: p.read_bytes() for p in self.work.iterdir()}, before)

    def test_private_checkpointed_source_required(self):
        self.fixture()
        for suffix in ("-wal", "-journal"):
            sidecar = self.work / (self.path.name + suffix)
            sidecar.touch(mode=0o600)
            sidecar.write_bytes(b"pending")
            with self.assertRaises(ValueError):
                self.inspect()
            sidecar.unlink()
        self.path.chmod(0o644)
        with self.assertRaises(ValueError):
            self.inspect()
        self.path.chmod(0o600)
        (self.work/"alias").hardlink_to(self.path)
        with self.assertRaises(ValueError):
            self.inspect()


if __name__ == "__main__":
    unittest.main()
