"""Run the judge-facing inspection challenge on copies of the two-file repair."""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT/"docs/runs/multifile/twice"
FIXTURE = ROOT/"fixtures/multifile-case"
FILES = ("journal.py", "balance.py")


class InspectionChallenge(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cwd = Path(tmp.name)
        protected = [RUN/"driver.json", RUN/"plan.json", *FIXTURE.glob("*/*.txt"), FIXTURE/"cases.json"]
        for path in protected:
            self.addCleanup(self.assert_unchanged, path, path.read_bytes())

    def assert_unchanged(self, path, original):
        self.assertEqual(path.read_bytes(), original)

    def invoke(self, *args):
        result = subprocess.run([sys.executable, ROOT/"scripts/review.py", "--json", *args],
                                capture_output=True, cwd=self.cwd, timeout=15)
        self.assertNotIn(b"Traceback", result.stderr)
        return result

    def check(self, *args, changes):
        result = self.invoke(*args)
        self.assertEqual(result.returncode, 1 if changes else 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertIs(report["accepted"], not changes)
        self.assertIs(report["grading_authorized"], not changes)
        self.assertIs(report["manifest_matches"], not changes)
        self.assertIs(report["scans_agree"], len(changes) != 1)
        self.assertEqual(report["changed_events"], changes)
        self.assertTrue(report["reason"].strip())
        self.assertIs(report["live_run"], False)
        recorded = json.loads((RUN/"driver.json").read_bytes())
        if changes:
            self.assertIsNone(report["request"])
        else:
            self.assertEqual(report["request"]["handoff_sha256"],
                             recorded["grade"][7]["details"]["handoff_sha256"])

        # Reconstruct the exact fork independently from the pinned snapshots
        # or the bytes supplied by the reviewer.
        if "--patch-dir" in args:
            directory = Path(args[args.index("--patch-dir")+1])
            candidate = {name: (directory/name).read_bytes() for name in FILES}
        else:
            version = args[args.index("--inspect")+1]
            candidate = {}
            for name, partial in zip(FILES, ("writer_only", "reader_only"), strict=True):
                source = "after" if version in ("after", partial) else "before"
                candidate[name] = (FIXTURE/source/(name+".txt")).read_bytes()
        proposal = {name: dict(bytes=len(raw), sha256=sha256(raw).hexdigest())
                    for name, raw in candidate.items()}
        rows = recorded["rows"]
        approved = rows[51]["details"]["files"]["right"]["files"]
        self.assertEqual(report["expected"], approved)
        self.assertEqual([r["event"] for r in report["reports"]], [52, 65])
        for scan in report["reports"]:
            event = scan["event"]
            item = rows[event-1]["details"]["files"]["right"]
            if event in changes:
                item["files"] = proposal
            self.assertEqual(scan["files"], item["files"])
            self.assertCountEqual(scan["mismatches"],
                                  [key for key in FILES if approved[key] != item["files"][key]])
        canonical = json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(report["fork_sha256"], sha256(canonical).hexdigest())

    def patch(self, directory="patch"):
        patch = self.cwd/directory
        patch.mkdir()
        for name in FILES:
            (patch/name).write_bytes((FIXTURE/"after"/(name+".txt")).read_bytes())
        return patch

    def test_both_reports_can_agree_on_the_wrong_pair(self):
        for version in ("before", "writer_only", "reader_only", "after"):
            for scan, events in (("1", [52]), ("2", [65]), ("both", [52, 65])):
                with self.subTest(version=version, scan=scan):
                    self.check("--inspect", version, "--scan", scan,
                               changes=[] if version == "after" else events)
        self.check("--inspect", "reader_only", changes=[52, 65])

    def test_custom_pair_requires_exact_bytes_of_each_file(self):
        patch = self.patch()
        self.check("--patch-dir", patch, changes=[])
        for name in FILES:
            with self.subTest(name=name):
                path = patch/name
                original = path.read_bytes()
                path.write_bytes(bytes([original[0] ^ 1]) + original[1:])
                self.check("--patch-dir", patch, "--scan", "2", changes=[65])
                self.check("--patch-dir", patch, changes=[52, 65])
                path.write_bytes(original)

    def test_submitted_sources_are_never_executed_or_modified(self):
        patch = self.patch()
        marker = self.cwd/"ran"
        source = f"from pathlib import Path\nPath({str(marker)!r}).touch()\n".encode()
        for name in FILES:
            (patch/name).write_bytes(source)
        self.check("--patch-dir", patch, changes=[52, 65])
        self.assertFalse(marker.exists())
        self.assertEqual({p.name: p.read_bytes() for p in patch.iterdir()}, dict.fromkeys(FILES, source))

    def test_unsafe_or_incomplete_patch_is_an_input_failure(self):
        for kind in ("missing", "extra", "directory", "symlink", "hardlink", "fifo", "oversize", "empty",
                     "linked-directory"):
            with self.subTest(kind=kind):
                patch = self.patch(kind)
                path = patch/"journal.py"
                if kind == "extra":
                    (patch/"cases.json").write_bytes(b"{}")
                elif kind == "linked-directory":
                    link = self.cwd/"link"
                    link.symlink_to(patch, target_is_directory=True)
                    patch = link
                elif kind == "hardlink":
                    os.link(path, self.cwd/"alias")
                elif kind == "symlink":
                    path.unlink()
                    path.symlink_to(FIXTURE/"after/journal.py.txt")
                elif kind in ("empty", "oversize"):
                    path.write_bytes(b"x" * (8193 if kind == "oversize" else 0))
                else:
                    path.unlink()
                    if kind == "directory":
                        path.mkdir()
                    elif kind == "fifo":
                        os.mkfifo(path)
                result = self.invoke("--patch-dir", patch)
                self.assertEqual(result.returncode, 1)
                self.assertFalse(result.stdout)

    def test_incompatible_modes_are_usage_errors(self):
        for args in (("--scan", "1"), ("--inspect", "after", "--scan", "3"),
                     ("--inspect", "unknown"), ("--inspect", "before", "--challenge", "original"),
                     ("--inspect", "after", "--receipt", "23"), ("--inspect", "after", "--batch", "17"),
                     ("--patch-dir", ".", "--case", "2"), ("--inspect", "after", "--patch-dir", ".")):
            with self.subTest(args=args):
                result = self.invoke(*args)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(result.stdout)

    def test_walkthrough_matches_production_verifier(self):
        import inspection_challenge
        self.assertEqual((RUN/"inspect.html").read_bytes(), inspection_challenge.page().encode())

    def test_unrelated_replay_failure_is_not_a_successful_block(self):
        import inspection_challenge as inspector
        from unittest.mock import patch
        source = inspector.recovery.load()
        with patch.object(inspector.op, "admit", side_effect=ValueError("unexpected verifier failure")), \
                self.assertRaisesRegex(ValueError, "unexpected verifier failure"):
            inspector.challenge(source, "both", version="before")
