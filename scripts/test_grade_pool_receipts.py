"""Check prepared disk lineage against real SQLite lifecycle fixtures."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from infra import pool_receipts as pool
import test_check_native_ledger as fixtures


def journal(name, recovered=True, seed=42):
    rows = (fixtures.bounded_inspection(seed=seed) if name == "grade" else
            fixtures.held_branch(name == "negative", recovered=recovered))
    # Give each synthetic private journal a distinct Virtax disk namespace.
    identities = {}
    for row in rows:
        d = row["details"]
        if row["action"] == "point_ready":
            identities[d["frozen_boot"]] = f"dsk_{name}{len(identities)}"
        if row["stage"] == "receipt" and row["action"] in ("copy_disk", "import_image"):
            identities[d["disk"]] = f"dsk_{name}{len(identities)}"
    for row in rows:
        for key, value in row["details"].items():
            if isinstance(value, str) and value in identities:
                row["details"][key] = identities[value]
    if name != "grade":
        held = rows[8]["details"]
        marker = held["ack"]["marker"]

        def alias(value):
            return hashlib.sha256(f"{marker}/{value}".encode()).hexdigest()

        barrier = pool.ledger.checkpoint_barrier(marker, 317, alias(held["machine"]),
                                                 alias(held["boot"]), held["worker"])
        held["barrier"] = held["ack"]["barrier"] = barrier
        for row in rows:
            if row["action"] == "checkpoint_bound":
                d = row["details"]
                d["barrier"] = barrier
                d["session"] = pool.ledger.checkpoint_session(
                    barrier, alias(d["point"]), alias(d["frozen_boot"]), d["role"], alias(d["machine"]))
    return rows


class PoolReceipts(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.job = Path(temp.name)
        self.sources = dict(busybox="dsk_busybox", python="dsk_python")
        for name in ("positive", "negative", "grade"):
            path = self.job / name
            path.mkdir(mode=0o700)
            rows = journal(name)
            fixtures.write_fixture(path, rows, restart=11 if name != "grade" else None)
            source = self.sources["python" if name == "grade" else "busybox"]
            copies = path / "pool.jsonl"
            copies.touch(mode=0o600)
            with copies.open("w") as stream:
                for row in rows:
                    if row["action"] == "import_image" and row["stage"] == "receipt":
                        d = row["details"]
                        print(json.dumps(dict(source=source, role=d["role"], disk=d["disk"])), file=stream)

    def verify(self):
        return pool.verify(self.job, self.sources)

    def test_bind_all_raw_bytes_and_support_pregrade_check(self):
        digest = self.verify()
        self.assertRegex(digest, r"^[a-f0-9]{64}$")
        for name in ("positive", "negative", "grade"):
            path = self.job / name / "pool.jsonl"
            saved = path.read_bytes()
            path.write_bytes(b" " + saved)
            self.assertNotEqual(self.verify(), digest)
            path.write_bytes(saved)
        fixtures.write_fixture(self.job / "grade", journal("grade", seed=71))
        self.assertNotEqual(self.verify(), digest)
        fixtures.write_fixture(self.job / "grade", fixtures.bounded_inspection())
        self.assertRegex(pool.verify_arms(self.job, self.sources), r"^[a-f0-9]{64}$")
        with self.assertRaises(ValueError):
            self.verify()

    def test_source_and_disk_identity(self):
        for name in ("busybox", "python"):
            for other in ("dsk_foreign", "dsk_positive0", "dsk_busybox", "bad"):
                if self.sources[name] != other:
                    with self.assertRaises(ValueError):
                        pool.verify(self.job, dict(self.sources, **{name: other}))
        path = self.job / "negative" / "pool.jsonl"
        a, b, c = path.read_bytes().splitlines(keepends=True)
        for raw in (b+a+c, a+a+c, a+b, a+b+c+c, (a+b+c)[:-1],
                    a.replace(b"{", b'{"role":"parent",')+b+c,
                    (a+b+c).replace(b"dsk_negative", b"dsk_positive"),
                    (a+b+c).replace(b"dsk_busybox", b"dsk_python")):
            path.write_bytes(raw)
            with self.assertRaises(ValueError):
                self.verify()

    def test_source_cannot_alias_an_ordinary_copy(self):
        self.sources["busybox"] = "dsk_positive2"
        for name in ("positive", "negative"):
            path = self.job / name / "pool.jsonl"
            path.write_bytes(path.read_bytes().replace(b"dsk_busybox", b"dsk_positive2"))
        with self.assertRaises(ValueError):
            self.verify()

    def test_private_files_and_writer_boundary(self):
        path = self.job / "positive" / "pool.jsonl"
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            self.verify()
        path.chmod(0o600)
        fixtures.write_fixture(path.parent, journal("positive", recovered=False))
        pool.ledger.verify_records(path.parent)
        with self.assertRaises(ValueError):
            self.verify()

    def test_template_gate_before_boot(self):
        work = self.job / "grade"
        path = work / "pool.jsonl"
        disk = "dsk_grade0"
        pool.verify_template(work, self.sources, disk)
        for bad in ("dsk_foreign", "dsk_busybox", "dsk_python", None):
            with self.assertRaises(ValueError):
                pool.verify_template(work, self.sources, bad)
        raw = path.read_bytes()
        for changed in (raw * 2, raw[:-1], raw.replace(b"dsk_python", b"dsk_busybox"),
                        raw.replace(b"gradetemplate", b"parent")):
            path.write_bytes(changed)
            with self.assertRaises(ValueError):
                pool.verify_template(work, self.sources, disk)
