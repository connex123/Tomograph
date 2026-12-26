"""Build private fixtures from the journal migrations, never from the public replay."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

if __package__:
    from .check_recovery import check, verify
    from .export_recovery import BUILD, CUTS, export
    from .test_check_native_ledger import SCHEMA, IMAGE, trace, write_fixture
else:
    from check_recovery import check, verify
    from export_recovery import BUILD, CUTS, export
    from test_check_native_ledger import SCHEMA, IMAGE, trace, write_fixture

ENDPOINT = "http://192.0.2.1:7400"


def digest(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).digest()


def make_trial(root, number, cut):
    work = root / cut
    work.mkdir(mode=0o700)
    base = trace()
    rows = base[:16] + base[-21:-13] + base[-7:]
    token = f"{number:032x}"
    rows[0]["details"]["run_token"] = rows[-1]["details"]["run_token"] = token
    if cut != "full":
        rows[14]["details"]["recovered"] = True
    write_fixture(work, rows, restart=17 if cut == "full" else 15)
    with closing(sqlite3.connect(work / "native.sqlite")) as db, db:
        db.execute("UPDATE runs SET name=?,policy=?",
                   (token, digest(["native-v1", ENDPOINT, BUILD, 10, IMAGE])))
    lines = (work / "lab.jsonl").read_bytes().splitlines(keepends=True)
    prefix = hashlib.sha256(b"".join(lines[:15 if cut == "full" else 14])).digest()
    policy = digest(["unsealed-v1", ENDPOINT, BUILD, 10, IMAGE, cut, "exec sleep 1800", 512, 1])
    path = work / "unsealed.sqlite"
    path.touch(mode=0o600)
    with closing(sqlite3.connect(path)) as db, db:
        for name in ("schema.sql", "effects.sql", "native.sql"):
            db.executescript((SCHEMA / name).read_text())
        db.execute("INSERT INTO runs VALUES(1,'tomograph-lab','unsealed-v1',?,3)", (policy,))
        setup = hashlib.sha256(policy + token.encode()).digest()
        db.execute("INSERT INTO commands VALUES(1,1,'setup',?,'completed',?)", (setup, prefix))
        db.execute("INSERT INTO commands VALUES(2,1,'dispose',?,'completed',?)", (prefix, b"empty"))
        for i, kind in enumerate(["intent", "dispatch", "completed"] * 2, 1):
            db.execute("INSERT INTO outbox VALUES(1,?,?,?,?)", (i, 1+(i>3), 1+(i>2), kind))
    snapshot = dict(machine=["private-m-a", "private-m-parent"], point=["private-p"],
                    disk=["private-d-a", "private-d-parent"], network=[])
    path = work / "retained.json"
    path.touch(mode=0o600)
    path.write_text(json.dumps([snapshot, snapshot]))
    return work


class Export(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "native.lock").touch(mode=0o600)
        self.paths = [make_trial(root, i, cut) for i, cut in enumerate(CUTS, 1)]

    def test_redaction_and_order(self):
        bundle = export(self.paths[::-1], ENDPOINT)
        self.assertEqual(tuple(t["cut"] for t in bundle["trials"]), CUTS)
        for secret in ("private-", ENDPOINT, "00000000000000000000000000000001"):
            self.assertNotIn(secret, json.dumps(bundle))

    def test_native_policy_binding(self):
        with closing(sqlite3.connect(self.paths[1] / "native.sqlite")) as db, db:
            db.execute("UPDATE runs SET policy=zeroblob(32)")
        with self.assertRaises(ValueError):
            export(self.paths, ENDPOINT)

    def test_repeated_trial_or_changed_inventory(self):
        with self.assertRaises(ValueError):
            export(self.paths[:2] + self.paths[:1], ENDPOINT)
        path = self.paths[0] / "retained.json"
        path.write_text(path.read_text().replace("private-m-a", "private-m-parent"))
        with self.assertRaises(ValueError):
            export(self.paths, ENDPOINT)

    def pair(self):
        root = self.paths[0].parent
        return [make_trial(root, i, cut) for i, cut in enumerate(("sqlite", "transport"), 4)]

    def test_v2_private_to_public(self):
        paths = self.pair()
        bundle = export(paths[::-1], ENDPOINT)
        self.assertEqual(bundle["schema"], "tomo.recovery.v2")
        self.assertEqual([t["cut"] for t in bundle["trials"]], ["sqlite", "transport"])
        raw = json.dumps(bundle)
        for secret in ("private-", ENDPOINT, f"{4:032x}", f"{5:032x}"):
            self.assertNotIn(secret, raw)
        public = paths[0].parent / "replay.json"
        public.write_text(raw)
        self.assertEqual(verify(public), bundle)
        for i, trial in enumerate(bundle["trials"], 1):
            self.assertEqual(trial["prefix_lines"], 14)
            self.assertEqual([e["generation"] for e in trial["events"]], [1]*14 + [2]*17)
            self.assertEqual(trial["events"][0]["details"]["run_token"], f"trial-{i}")
            self.assertIs(trial["events"][14]["details"]["recovered"], True)

    def test_profiles_cannot_mix_or_repeat(self):
        pair = self.pair()
        for paths in (pair[:1], pair[:1]*2, self.paths[:2], pair + self.paths[:1],
                      self.paths[:1] + pair[1:], self.paths + pair):
            with self.assertRaises(ValueError):
                export(paths, ENDPOINT)
        bundle = export(pair, ENDPOINT)
        first, second = bundle["trials"]
        for altered in (dict(bundle, schema="tomo.recovery.v1"),
                        dict(bundle, trials=[second, first]),
                        dict(bundle, trials=[first, first]),
                        dict(bundle, trials=[dict(first, cut="timeout"), second]),
                        dict(bundle, trials=[first, dict(second, prefix_lines=15)])):
            with self.assertRaises(ValueError):
                check(altered)
        second["events"][14]["generation"] = 1
        with self.assertRaises(ValueError):
            check(bundle)

    def test_v2_cut_cannot_be_inferred_from_folder(self):
        pair = self.pair()
        pair = [path.rename(path.with_name(f"trial-{i}")) for i, path in enumerate(pair)]
        self.assertEqual(export(pair, ENDPOINT)["schema"], "tomo.recovery.v2")
        with closing(sqlite3.connect(pair[0] / "unsealed.sqlite")) as db, db:
            db.execute("UPDATE runs SET policy=zeroblob(32)")
        with self.assertRaises(ValueError):
            export(pair, ENDPOINT)
