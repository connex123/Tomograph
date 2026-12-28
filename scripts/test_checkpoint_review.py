"""Exercise a closed private ledger through public checkpoint replay."""
from copy import deepcopy
import hashlib
from pathlib import Path
import tempfile
import unittest

import checkpoint_review as cp
from test_check_native_ledger import checkpoint_proof, write_fixture

TOMO = Path(__file__).resolve().parents[1]/"target/debug/tomo"
PIN = "cd"*32
SECRET = bytes(range(32))


class CheckpointReview(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        work = Path(private.name)
        rows = checkpoint_proof()
        for row in rows:
            if row["action"] == "query":
                d = row["details"]
                r = d["response"]
                if r["sum"] is not None:
                    r["digest"] = hashlib.sha256(b"tomograph/worker/v1" + SECRET +
                        bytes.fromhex(d["nonce"]) + r["sum"].to_bytes(8, "big")).hexdigest()
        write_fixture(work, rows)
        doc = cp.reconstruct(rows, 10, False, {})
        (work/"transcript.json").write_bytes(cp.canonical(doc))
        self.work, self.rows = work, rows
        self.bundle = cp.evidence(work, 10, PIN)

    def test_replay_requires_challenge_and_pin(self):
        self.assertNotIn(b"private-", cp.canonical(self.bundle))
        result = cp.verify(self.bundle, SECRET, PIN, TOMO)
        self.assertEqual((result["bound_workers"], result["challenge_replies"]), (4, 8))
        for secret, pin in ((SECRET[::-1], PIN), (SECRET, "ab"*32)):
            with self.assertRaises(ValueError):
                cp.verify(self.bundle, secret, pin, TOMO)

    def test_rejects_unflushed_or_reordered_checkpoint(self):
        for key, value in (("generation", True), ("capture", 11),
                           ("ack", dict(self.bundle["ack"], flushed=False)),
                           ("cold_final", dict(self.bundle["cold_final"], nonce="0"*64)),
                           ("bindings", self.bundle["bindings"][::-1])):
            with self.subTest(field=key), self.assertRaises(ValueError):
                cp.verify(dict(self.bundle, **{key: value}), SECRET, PIN, TOMO)
        for i in range(4):
            changed = deepcopy(self.bundle)
            changed["bindings"][i]["session"] = changed["bindings"][i-1]["session"]
            with self.assertRaises(ValueError):
                cp.verify(changed, SECRET, PIN, TOMO)

    def test_recovered_receipt_matches_original_dispatch(self):
        prefix = deepcopy(self.rows[:10])
        self.rows[10]["details"].update(recovered=True, inventory_reads=2)
        write_fixture(self.work, self.rows, restart=11)
        bundle = cp.evidence(self.work, 10, PIN, (prefix, 1))
        self.assertEqual(cp.verify(bundle, SECRET, PIN, TOMO)["challenge_replies"], 8)
        for field, value in (("generation", True), ("point", "0"*64), ("parent", "0"*64),
                             ("inventory_reads", 1), ("operation", 11), ("first_event", 10)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                cp.verify(dict(bundle, recovery=dict(bundle["recovery"], **{field:value})), SECRET, PIN, TOMO)
        for pending in ((prefix, 2), (prefix[:-1], 1), None):
            with self.assertRaises(ValueError):
                cp.evidence(self.work, 10, PIN, pending)

    def test_manifest_requires_same_job_and_inputs(self):
        identity = dict(job="checkpoint-12345678", challenge="abc", worker=PIN, driver="def",
                        batch=10, endpoint="http://lab:7400")
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/"identity.json"
            cp.manifest(Path(temp), identity, True)
            cp.manifest(Path(temp), identity, False)
            for key in identity:
                with self.subTest(key=key), self.assertRaises(ValueError):
                    cp.manifest(Path(temp), dict(identity, **{key: "changed"}), False)

    def test_pending_inspection_refuses_changed_state(self):
        from unittest.mock import patch
        from infra.test_live_crash import Inventory
        rows = self.rows[:10]
        held = rows[8]["details"]
        token = rows[0]["details"]["run_token"].encode()
        held["ack"]["marker"] = hashlib.sha256(b"tomo-held-recovery-v1/" + token + SECRET).hexdigest()[:32]
        view = Inventory()
        view.update(machine=[held["machine"]], disk=[held["boot"]], point=["p"], network=[])
        extra = deepcopy(view)
        extra["point"].append("q")
        with patch.object(cp.ledger, "checkpoint_snapshot", return_value=(rows, 1)) as journal, \
                patch.object(cp, "cli_env"), patch.object(cp, "retained", return_value=view) as inventory:
            self.assertEqual(cp.inspect(self.work, "lab", 10, PIN, SECRET), (rows, 1))
            for n, pin, key in ((11, PIN, SECRET), (10, "aa"*32, SECRET), (10, PIN, SECRET[::-1])):
                with self.assertRaises(ValueError):
                    cp.inspect(self.work, "lab", n, pin, key)
            for views in ((view, extra), (extra, extra)):
                inventory.side_effect = views
                with self.assertRaises(ValueError):
                    cp.inspect(self.work, "lab", 10, PIN, SECRET)
            inventory.side_effect = None
            journal.side_effect = [(rows, 1), (rows, 2)]
            with self.assertRaises(ValueError):
                cp.inspect(self.work, "lab", 10, PIN, SECRET)

    def test_check_only_never_launches_driver_or_accepts_substitution(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        root = self.work
        job = root/"checkpoint-12345678"
        job.mkdir(mode=0o700)
        for name in ("transcript.json", "driver.log"):
            (job/name).touch(mode=0o600)
        worker, driver = root/"worker", root/"live"
        worker.write_bytes(b"worker")
        driver.write_bytes(b"driver")
        pin = hashlib.sha256(worker.read_bytes()).hexdigest()
        args = SimpleNamespace(root=root, worker=worker, live_disposable=driver, worker_sha256=pin,
                               batch=10, resume_capture=job.name, disconnect_capture=False, check_only=True)
        endpoint = "http://lab:7400"
        cp.manifest(job, dict(job=job.name, worker=pin, driver=hashlib.sha256(b"driver").hexdigest(),
                              challenge=hashlib.sha256(SECRET).hexdigest(), batch=10, endpoint=endpoint), True)
        with patch.dict(cp.os.environ, VIRTAX_API=endpoint), patch.object(cp.subprocess, "run") as run, \
                patch.object(cp, "inspect", return_value=(self.rows[:10], 1)) as inspect:
            self.assertFalse(cp.capture(args, SECRET)["published"])
            with self.assertRaises(ValueError):
                cp.capture(args, SECRET[::-1])
            driver.write_bytes(b"replacement")
            with self.assertRaises(ValueError):
                cp.capture(args, SECRET)
            driver.write_bytes(b"driver")
            (job/"transcript.json").write_bytes(b"already published")
            with self.assertRaises(ValueError):
                cp.capture(args, SECRET)
            args.resume_capture = "../" + job.name
            with self.assertRaises(ValueError):
                cp.capture(args, SECRET)
            inspect.assert_called_once()
            run.assert_not_called()
