"""A synthetic 347-event package exercises both public verifiers without cloud access."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from infra import review_pipeline as pipeline, test_branch_grade as branch
import test_check_native_ledger as fixtures
from test_grade_flow import CLI


def make_bundle(seed=123456789):
    """Reuse two public histories with new fixture bindings, never as a live recording."""
    path = Path(__file__).resolve().parents[1] / "docs/runs/branch-grade/held.json"
    recording = json.loads(path.read_bytes())
    positive, negative = recording["positive"], recording["negative"]
    worker, scanner = pipeline.REVIEW_WORKER, pipeline.grade.SCANNER_PIN
    for arm in (positive, negative):
        [held] = branch.details(arm, "checkpoint_held")
        held["worker"] = worker
        ack = held["ack"]
        barrier = branch.ledger.checkpoint_barrier(ack["marker"], ack["n"], held["machine"],
                                                   held["boot"], worker)
        held["barrier"] = ack["barrier"] = barrier
        for bound in branch.details(arm, "checkpoint_bound"):
            bound["barrier"] = barrier
            bound["session"] = branch.ledger.checkpoint_session(
                barrier, bound["point"], bound["frozen_boot"], bound["role"], bound["machine"])
        [plan] = branch.details(arm, "branch_plan")
        plan.update(worker_sha256=worker, scanner_sha256=scanner)
        for scan in branch.details(arm, "file_check"):
            scan["scanner_sha256"] = scanner

    handoff, _ = branch.admit(positive, negative, CLI, seed)
    digest = branch.bench.request(handoff, seed)["handoff_sha256"]
    with TemporaryDirectory() as work:
        fixtures.write_fixture(Path(work), fixtures.bounded_inspection(digest, seed))
        _, rows = branch.live.verify_records(Path(work))
        grade = branch.public_rows(rows)
    jobs = dict(positive=positive, negative=negative, grade=grade)
    copies = {}
    for name, rows in jobs.items():
        source = "python" if name == "grade" else "busybox"
        copies[name] = [dict(source=source, role=d["role"], disk=d["disk"])
                        for d in branch.details(rows, "import_image") if "disk" in d]
    return dict(schema="tomo.public-pool.v1", seed=seed, copies=copies, **jobs)


class PortableEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = make_bundle()

    def verify(self, bundle):
        from infra import public_pool
        return public_pool.verify(bundle, CLI)

    def test_reconstruct_scores(self):
        result = self.verify(self.bundle)
        self.assertEqual(result["seed"], self.bundle["seed"])
        self.assertEqual(result["events"], 347)
        self.assertEqual((result["original"], result["repair"], result["cases"]), (1, 9, 9))
        self.assertEqual(result["protected_edit"], "rejected")

    def reject(self, bundle):
        with self.assertRaises((RuntimeError, ValueError)):
            self.verify(bundle)

    def test_reject_coordinated_alias_changes_and_incomplete_scans(self):
        self.reject(json.loads(json.dumps(self.bundle).replace('"r01"', '"r99"')))
        changed = deepcopy(self.bundle)
        changed["negative"][73]["details"]["attachment"]["readings"] = []
        # Rebuild the handoff so the invalid scan itself must be detected.
        import verify_portable as portable
        snapshots, copies = portable.inspect(portable.Journal(changed, "positive"), False)
        history = portable.sha256(portable.encode([changed["positive"], changed["negative"]])).hexdigest()
        for trial in branch.details(changed["grade"], "grade_trial"):
            trial["handoff_sha256"] = portable.handoff(history, snapshots, copies)
        self.reject(changed)

    def test_all_streams_required(self):
        for name in ("positive", "negative", "grade"):
            with self.subTest(stream=name):
                changed = deepcopy(self.bundle)
                changed[name].pop()
                self.reject(changed)
        self.reject(dict(self.bundle, private="dsk_foreign"))
        self.reject(dict(self.bundle, seed=self.bundle["seed"] + 1))

    def test_recovery_and_inspection(self):
        for name in ("positive", "negative"):
            for index, key, bad in ((10, "inventory_reads", 1), (19, "session", "00"*32)):
                with self.subTest(stream=name, field=key):
                    changed = deepcopy(self.bundle)
                    changed[name][index]["details"][key] = bad
                    self.reject(changed)
            with self.subTest(stream=name, field="writer"):
                changed = deepcopy(self.bundle)
                changed[name][10]["writer_generation"] = 3
                self.reject(changed)
            with self.subTest(stream=name, field="scan"):
                changed = deepcopy(self.bundle)
                changed[name][86]["details"]["files"]["right"]["test"] = "assert True\n"
                self.reject(changed)

    def test_source_receipts_bind_the_specific_copies(self):
        for name, copies in self.bundle["copies"].items():
            for index, item in enumerate(copies):
                for field, bad in (("disk", "dsk_foreign"),
                                   ("source", "python" if item["source"] == "busybox" else "busybox")):
                    with self.subTest(stream=name, index=index, field=field):
                        changed = deepcopy(self.bundle)
                        changed["copies"][name][index][field] = bad
                        self.reject(changed)
        changed = deepcopy(self.bundle)
        changed["copies"]["positive"] = changed["copies"]["negative"]
        self.reject(changed)

    def test_each_grading_vm_is_checked(self):
        for index in range(4):
            for field, bad in (("isolation", False), ("handoff_sha256", "00"*32),
                               ("candidate_sha256", "00"*32), ("round", 3)):
                with self.subTest(trial=index, field=field):
                    changed = deepcopy(self.bundle)
                    branch.details(changed["grade"], "grade_trial")[index][field] = bad
                    self.reject(changed)

    def test_consistent_wrong_answers_even_when_scores_do_not_change(self):
        # Both original trials already fail case 2. Neither matching answers
        # across rounds nor a recomputation of pass counts catches this edit.
        changed = deepcopy(self.bundle)
        trials = branch.details(changed["grade"], "grade_trial")
        for trial in trials:
            if trial["side"] == "left":
                self.assertEqual(trial["answers"][1], "50404")
                trial["answers"][1] = "50405"
        self.reject(changed)
        for index in range(4):
            with self.subTest(trial=index):
                changed = deepcopy(self.bundle)
                branch.details(changed["grade"], "grade_trial")[index]["answers"][0] = "50404"
                self.reject(changed)


class StandaloneEvidence(PortableEvidence):
    def verify(self, bundle):
        import verify_portable
        return verify_portable.verify(bundle)


class ExportBoundary(unittest.TestCase):
    def test_projection_uses_verified_aliases_and_rejects_mismatched_receipts(self):
        from infra.export_pool import project_copies
        sources = dict(python="dsk_private1", busybox="dsk_private2")
        receipt = dict(role="gradetemplate", source=sources["python"], disk="dsk_private3")
        raw = [dict(stage="receipt", action="import_image",
                    details=dict(role="gradetemplate", disk=receipt["disk"]))]
        public = deepcopy(raw)
        public[0]["details"]["disk"] = "r01"
        self.assertEqual(project_copies("grade", sources, raw, public, [receipt]),
                         [dict(role="gradetemplate", source="python", disk="r01")])
        for changes in (dict(role="parent"), dict(disk="dsk_other"), dict(source=sources["busybox"])):
            with self.assertRaises(RuntimeError):
                project_copies("grade", sources, raw, public, [dict(receipt, **changes)])
        with self.assertRaises(ValueError):
            project_copies("grade", sources, raw, public, [])
