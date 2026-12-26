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
    # Event and outbox positions differ: running has no command of its own.
    boundaries = {"hidden": (15, 15), "twice": (17, 16), "receipt": (16, 16), "cleanup": (21, 22)}
    final = 3 if cut in boundaries else 2
    with closing(sqlite3.connect(work / "native.sqlite")) as db, db:
        if final == 3:
            db.execute("UPDATE runs SET generation=3")
            event, operation = boundaries[cut]
            db.execute("UPDATE native_events SET generation=3 WHERE seq>=?", (event,))
            db.execute("UPDATE outbox SET generation=3 WHERE seq>=?", (operation,))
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
        db.execute("INSERT INTO runs VALUES(1,'tomograph-lab','unsealed-v1',?,?)", (policy, final+1))
        setup = hashlib.sha256(policy + token.encode()).digest()
        db.execute("INSERT INTO commands VALUES(1,1,'setup',?,'completed',?)", (setup, prefix))
        db.execute("INSERT INTO commands VALUES(2,1,'dispose',?,'completed',?)", (prefix, b"empty"))
        for i, kind in enumerate(["intent", "dispatch", "completed"] * 2, 1):
            generation = 1 if i <= 2 else final
            if cut == "cleanup" and i in (3, 4, 5):
                generation = 2
            db.execute("INSERT INTO outbox VALUES(1,?,?,?,?)", (i, 1+(i>3), generation, kind))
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

    def v3(self):
        root = self.paths[0].parent
        return [make_trial(root, i, cut) for i, cut in enumerate(("hidden", "twice"), 6)]

    def test_v3_export_from_policy(self):
        paths = [p.rename(p.with_name(f"unknown-{i}")) for i, p in enumerate(self.v3())]
        bundle = export(paths[::-1], ENDPOINT)
        self.assertEqual(bundle["schema"], "tomo.recovery.v3")
        self.assertEqual([t["cut"] for t in bundle["trials"]], ["hidden", "twice"])
        public = paths[0].parent / "v3.json"
        public.write_text(json.dumps(bundle))
        self.assertEqual(verify(public), bundle)
        for number, trial in enumerate(bundle["trials"], 1):
            self.assertEqual(trial["prefix_lines"], 14)
            self.assertEqual(trial["events"][0]["details"]["run_token"], f"trial-{number}")
            self.assertIs(trial["events"][14]["details"]["recovered"], True)
            recovered = 3 if number == 1 else 2
            self.assertEqual([e["generation"] for e in trial["events"]], [1]*14+[recovered]*2+[3]*15)
            self.assertEqual([e[2] for e in trial["native_outbox"]], [1]*14+[recovered]+[3]*21)
            self.assertEqual([e[2] for e in trial["setup_outbox"]], [1, 1, 3, 3, 3, 3])
        with self.assertRaises(ValueError):
            export(paths[:1] + self.pair()[1:], ENDPOINT)

    def test_v3_public_generation_and_outbox_tamper(self):
        raw = json.dumps(export(self.v3(), ENDPOINT))
        for index, stream, position, wrong in (
            (0, "events", 14, 2), (1, "events", 14, 3), (1, "events", 15, 3),
            (1, "events", 16, 2), (0, "native_outbox", 14, 2), (1, "native_outbox", 14, 3),
            (1, "native_outbox", 15, 2), (0, "setup_outbox", 2, 2), (1, "setup_outbox", 3, 2),
        ):
            bundle = json.loads(raw)
            bundle["trials"][index][stream][position]["generation" if stream == "events" else 2] = wrong
            with self.assertRaises(ValueError):
                check(bundle)

    def test_v3_private_fences_and_transitions(self):
        hidden, twice = self.v3()
        for path, database, mutation in (
            (hidden, "unsealed", "UPDATE runs SET generation=3"),
            (twice, "unsealed", "UPDATE outbox SET generation=2 WHERE seq=3"),
            (twice, "native", "UPDATE native_events SET generation=3 WHERE seq=16"),
            (hidden, "native", "UPDATE native_events SET generation=2 WHERE seq=15"),
            (twice, "native", "UPDATE outbox SET generation=3 WHERE seq=15"),
        ):
            dbpath = path / (database+".sqlite")
            original = dbpath.read_bytes()
            with closing(sqlite3.connect(dbpath)) as db, db:
                db.execute(mutation)
            with self.assertRaises(ValueError):
                export([hidden, twice], ENDPOINT)
            dbpath.write_bytes(original)
        # The hidden schedule is valid in isolation but cannot replace twice.
        with closing(sqlite3.connect(twice / "native.sqlite")) as db, db:
            db.execute("UPDATE native_events SET generation=3 WHERE seq IN (15,16)")
            db.execute("UPDATE outbox SET generation=3 WHERE seq=15")
        with self.assertRaises(ValueError):
            export([hidden, twice], ENDPOINT)

    def v4(self):
        root = self.paths[0].parent
        return [make_trial(root, i, cut) for i, cut in enumerate(("receipt", "cleanup"), 8)]

    def test_v4_policy_schedules(self):
        paths = [p.rename(p.with_name(f"unknown-{i}")) for i, p in enumerate(self.v4())]
        bundle = export(paths[::-1], ENDPOINT)
        self.assertEqual(bundle["schema"], "tomo.recovery.v4")
        self.assertEqual([t["cut"] for t in bundle["trials"]], ["receipt", "cleanup"])
        public = paths[0].parent / "v4.json"
        public.write_text(json.dumps(bundle))
        self.assertEqual(verify(public), bundle)
        for t, events, commands, setup in zip(bundle["trials"], (1, 6), (1, 7),
                                               ([1,1,3,3,3,3], [1,1,2,2,2,3]), strict=True):
            self.assertEqual(t["prefix_lines"], 14)
            self.assertEqual([e["generation"] for e in t["events"]], [1]*14+[2]*events+[3]*(17-events))
            self.assertEqual([e[2] for e in t["native_outbox"]], [1]*14+[2]*commands+[3]*(22-commands))
            self.assertEqual([e[2] for e in t["setup_outbox"]], setup)
        with self.assertRaises(ValueError):
            export(paths[:1] + self.v3()[1:], ENDPOINT)

    def test_v4_public_wrong_boundary(self):
        raw = json.dumps(export(self.v4(), ENDPOINT))
        for index, stream, position, wrong in (
            (0, "events", 15, 2), (1, "events", 19, 3), (1, "events", 20, 2),
            (0, "native_outbox", 14, 3), (1, "native_outbox", 20, 3), (1, "native_outbox", 21, 2),
            (0, "setup_outbox", 2, 2), (1, "setup_outbox", 2, 3), (1, "setup_outbox", 4, 3),
            (1, "setup_outbox", 5, 2),
        ):
            bundle = json.loads(raw)
            bundle["trials"][index][stream][position]["generation" if stream == "events" else 2] = wrong
            with self.assertRaises(ValueError):
                check(bundle)

    def test_v4_private_wrong_boundary(self):
        receipt, cleanup = self.v4()
        for path, database, mutation in (
            (receipt, "unsealed", "UPDATE runs SET generation=3"),
            (cleanup, "unsealed", "UPDATE outbox SET generation=3 WHERE seq IN (3,4,5)"),
            (cleanup, "unsealed", "UPDATE outbox SET generation=2 WHERE seq=6"),
            (cleanup, "native", "UPDATE native_events SET generation=3 WHERE seq=20"),
            (receipt, "native", "UPDATE native_events SET generation=2 WHERE seq=16"),
        ):
            dbpath = path / (database+".sqlite")
            original = dbpath.read_bytes()
            with closing(sqlite3.connect(dbpath)) as db, db:
                db.execute(mutation)
            with self.assertRaises(ValueError):
                export([receipt, cleanup], ENDPOINT)
            dbpath.write_bytes(original)
