"""Exercise the concatenated guest payload without changing host credentials."""
from contextlib import closing
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SOURCE = (HERE/"e1_prefix.py").read_text().split('if __name__ == "__main__":')[0] + "\n" + (HERE/"e1_guest.py").read_text()


class Guest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.parent = self.root/"parent"
        self.parent.mkdir(mode=0o700)
        self.scope = {"__name__": "guest"}
        exec(compile(SOURCE, "prefix-guest", "exec"), self.scope)
        self.guest = self.scope["run"]

    def test_isolated_branches(self):
        for n in (1000, 100000):
            parent = self.root/str(n)
            parent.mkdir(mode=0o700)
            pins = self.scope["DIGESTS"][n]
            self.assertEqual(self.guest(parent, n, "prepare"), dict(action="prepare", sha256=pins["prefix"]))
            for action in ("A", "B"):
                child = shutil.copytree(parent, self.root/f"{n}-{action}")
                self.assertEqual(self.guest(child, n, action), dict(action=action, sha256=pins[action]))
                self.assertEqual(self.guest(parent, n, "check"), dict(action="check", sha256=pins["prefix"]))
                for repeat in ("A", "B", "check", "prepare"):
                    with self.assertRaises(ValueError):
                        self.guest(child, n, repeat)

    def test_wrong_pin_before_commit_and_wrong_branch_after(self):
        self.guest(self.parent, 1000, "prepare")
        db = self.parent/"state"/"ledger.db"
        original = db.read_bytes()
        pins = self.scope["DIGESTS"][1000]
        pins["prefix"], pins["A"] = pins["A"], pins["prefix"]
        with self.assertRaisesRegex(ValueError, "unapproved"):
            self.guest(self.parent, 1000, "A")
        self.assertEqual(original, db.read_bytes())
        pins["prefix"] = pins["A"]
        with self.assertRaisesRegex(ValueError, "unexpected branch"):
            self.guest(self.parent, 1000, "A")

    def test_altered_contents_refused_before_write(self):
        self.guest(self.parent, 1000, "prepare")
        path = self.parent/"state"/"ledger.db"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("DELETE FROM postings WHERE seq=17")
        original = path.read_bytes()
        for action in ("A", "B", "check"):
            with self.assertRaisesRegex(ValueError, "prefix diverged"):
                self.guest(self.parent, 1000, action)
            self.assertEqual(original, path.read_bytes())

    def test_no_symlinks_hardlinks_or_sidecars(self):
        self.guest(self.parent, 1000, "prepare")
        db = self.parent/"state"/"ledger.db"
        for path in (db, db.parent, self.parent):
            saved = path.rename(self.root/"saved")
            path.symlink_to(saved)
            with self.assertRaises(ValueError):
                self.guest(self.parent, 1000, "A")
            path.unlink()
            saved.rename(path)
        sidecar = db.parent/"ledger.db-journal"
        sidecar.touch()
        with self.assertRaises(ValueError):
            self.guest(self.parent, 1000, "A")
        sidecar.unlink()
        (self.root/"extra").hardlink_to(db)
        with self.assertRaises(ValueError):
            self.guest(self.parent, 1000, "A")

    def test_invalid_options_cannot_stage_data(self):
        for size, action in ((1, "prepare"), (1000.0, "prepare"), (1000, "unknown")):
            with self.assertRaises(ValueError):
                self.guest(self.parent, size, action)
        self.assertEqual(list(self.parent.iterdir()), [])
