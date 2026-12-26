"""Offline checks using public observation vectors with synthetic private identities."""
from contextlib import closing
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

if __package__:
    from .review_proof import review
    from .test_check_native_ledger import proof, write_fixture
else:
    from review_proof import review
    from test_check_native_ledger import proof, write_fixture

ROOT = Path(__file__).resolve().parents[1]


def fixture(reset=False):
    # Public captures preserve driver sequence positions and digest test vectors.
    # Their original private IDs are intentionally unavailable.
    path = ROOT / "docs/runs/proof" / ("reset-137.json" if reset else "batch-137.json")
    doc = json.loads(path.read_bytes())
    rows = proof(reset)

    def alias(resource):
        return hashlib.sha256(f"{doc['marker']}/{resource}".encode()).hexdigest()

    doc["point"] = alias("private-p")
    doc["frozen_boot"] = alias("private-f")
    for role, machine in zip(("parent", "a", "b", "cold", "d"), doc["machines"], strict=True):
        machine.update(id=alias("private-m-" + role), boot=alias("private-d-" + role))
        if role != "parent":
            machine["copied_from"] = doc["frozen_boot"]
        if role in ("a", "b", "d"):
            machine["point"] = doc["point"]
    prepared = next(r for r in rows if r["action"] == "prepared")
    prepared["details"].update(n=doc["n"], marker=doc["marker"])
    for observation in doc["observations"]:
        row = rows[observation["seq"] - 1]
        if row["action"] != "query":
            raise AssertionError("public observation sequence drift")
        observation["machine"] = alias(row["details"]["machine"])
        row["details"].update(nonce=observation["nonce"], response=deepcopy(observation["response"]))
    return doc, rows


class ProofReview(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.path = self.work / "transcript.json"
        self.path.touch(mode=0o600)

    def save(self, doc):
        self.path.write_text(json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n")

    def test_positive_and_explicit_reset_are_not_interchangeable(self):
        for reset in (False, True):
            with self.subTest(reset=reset):
                doc, rows = fixture(reset)
                write_fixture(self.work, rows)
                self.save(doc)
                self.assertEqual(review(self.work, 137, reset), doc)
                with self.assertRaises(ValueError):
                    review(self.work, 137, not reset)
                with self.assertRaises(ValueError):
                    review(self.work, 138, reset)

    def test_public_edits_cannot_pass_as_private_observations(self):
        doc, rows = fixture()
        write_fixture(self.work, rows)
        for keys, replacement in (
            (("source",), "synthetic"),
            (("expired_waits",), False),
            (("point_ready",), 12),
            (("write_b",), 35),
            (("marker",), "c" * 32),
            (("inventory", "cleanup_complete"), 1),
            (("machines", 2, "boot"), doc["machines"][1]["boot"]),
            (("machines", 3, "point"), doc["point"]),
            (("machines", 4, "created"), 12),
            (("observations", 3, "response", "sum"), 0),
            (("observations", 6, "response", "sum"), 9454.0),
            (("observations", 8, "seq"), 45),
            (("observations", 8, "machine"), doc["machines"][0]["id"]),
            (("observations", 1, "nonce"), doc["nonces"][1]),
            (("expected", 0), "a" * 64),
            (("unexpected",), "private-m-parent"),
        ):
            with self.subTest(path=keys):
                altered = deepcopy(doc)
                target = altered
                for key in keys[:-1]:
                    target = target[key]
                target[keys[-1]] = replacement
                self.save(altered)
                with self.assertRaises(ValueError):
                    review(self.work, 137, False)

    def test_consistent_public_rewrite_must_still_match_ledger(self):
        doc, rows = fixture()
        write_fixture(self.work, rows)
        # Internal comparisons alone cannot catch a coordinated rewrite.
        doc["expected"][2] = doc["observations"][6]["response"]["digest"] = "d" * 64
        self.save(doc)
        with self.assertRaises(ValueError):
            review(self.work, 137, False)

    def test_reject_inconsistent_sqlite_event_with_intact_projection(self):
        doc, rows = fixture()
        write_fixture(self.work, rows)
        self.save(doc)
        with closing(sqlite3.connect(self.work / "native.sqlite")) as db:
            db.execute("DELETE FROM native_events WHERE seq=44")
            db.commit()
        with self.assertRaises(ValueError):
            review(self.work, 137, False)

    def test_reject_previous_runtime_even_with_consistent_ledger(self):
        doc, rows = fixture()
        for event in (rows[0], rows[-1]):
            event["details"].update(build="d9ad17fef3331ffd", rules=9)
        write_fixture(self.work, rows)
        self.save(doc)
        with self.assertRaises(ValueError):
            review(self.work, 137, False)

    def test_unobserved_reset_answer_requires_distinct_well_formed_digest(self):
        doc, rows = fixture(True)
        write_fixture(self.work, rows)
        for invalid in ("not a digest", doc["expected"][1], doc["nonces"][0]):
            doc["expected"][2] = invalid
            self.save(doc)
            with self.assertRaises(ValueError):
                review(self.work, 137, True)

    def test_transcript_must_be_a_bounded_regular_file(self):
        doc, rows = fixture()
        write_fixture(self.work, rows)
        self.save(doc)
        with self.path.open("ab") as output:
            output.write(b" " * 65536)
        with self.assertRaises(ValueError):
            review(self.work, 137, False)
        self.save(doc)
        alternate = self.work / "alternate"
        self.path.rename(alternate)
        self.path.symlink_to(alternate)
        with self.assertRaises(ValueError):
            review(self.work, 137, False)

    def test_reject_duplicate_keys_and_partial_json(self):
        doc, rows = fixture()
        write_fixture(self.work, rows)
        text = json.dumps(doc)
        for raw in (text[:-1], '{"n": 137,' + text[1:], text + text):
            self.path.write_text(raw)
            with self.assertRaises(ValueError):
                review(self.work, 137, False)


if __name__ == "__main__":
    unittest.main()
