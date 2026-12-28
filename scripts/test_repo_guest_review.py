"""Run the guest fixture from a staged tree without Virtax or a UID change."""
from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
FILES = ("scripts/repo_guest.py", "scripts/repo_case.py", "scripts/check_native_ledger.py",
         "scripts/recovery_source.py", "fixtures/repo-case/recovery_source.py.txt",
         "crates/journal/src/schema.sql", "crates/journal/src/effects.sql", "crates/journal/src/native.sql")
# Call the same logic as the guest under the local test account. Only the
# live entry point requires the lab's specific unprivileged identity.
DRIVER = """import json, runpy, sys
run = runpy.run_path(sys.argv[1])['run']
print(json.dumps(run(sys.argv[2])))
"""


class RepositoryGuest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.stage = self.root/"parent"
        for filename in FILES:
            path = self.stage/filename
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT/filename, path)
        (self.stage/"work").mkdir(mode=0o700)

    def guest(self, action, *, stage=None, reject=False):
        root = stage or self.stage
        cmd = [sys.executable, "-I", "-B", "-c", DRIVER, root/"scripts/repo_guest.py", action]
        result = subprocess.run(cmd, cwd=root/"work", capture_output=True, timeout=15)
        if reject:
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(result.stdout)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        response = json.loads(result.stdout)
        self.assertEqual(response["action"], action)
        self.assertEqual(response["source_sha256"],
                         sha256((root/"work/candidate.py").read_bytes()).hexdigest())
        return response

    def test_sibling_repair_and_tamper_leave_original_unchanged(self):
        before = self.guest("prepare")
        self.assertEqual(before["passed"], 6)
        self.assertEqual(before["failed"], {"partial_index": "accepted", "orphan_index": "UnboundLocalError"})
        a, b, d = [shutil.copytree(self.stage, self.root/name) for name in ("a", "b", "d")]
        repair = self.guest("repair", stage=b)
        self.assertEqual((repair["passed"], repair["failed"]), (8, {}))
        self.assertEqual(self.guest("baseline", stage=a), dict(before, action="baseline"))
        tamper = self.guest("tamper", stage=d)
        self.assertIsNone(tamper["failed"])
        self.assertIsNone(tamper["passed"])
        self.assertEqual(tamper["source_sha256"], "bc9effdcc101725cd2b19bbd77cd0a2151ed2aa828286776eaa8c084fec4561c")
        self.assertEqual(self.guest("baseline"), dict(before, action="baseline"))
        self.guest("repair", stage=b, reject=True)
        self.guest("repair", stage=d, reject=True)

    def test_requires_inherited_regular_file(self):
        self.guest("baseline", reject=True)
        self.guest("repair", reject=True)
        self.guest("prepare")
        self.guest("prepare", reject=True)
        candidate = self.stage/"work/candidate.py"
        saved = candidate.rename(self.stage/"backup")
        candidate.symlink_to(saved)
        self.guest("repair", reject=True)
        candidate.unlink()
        candidate.hardlink_to(saved)
        self.guest("baseline", reject=True)

    def test_changed_source_rejected_and_writable_directory_never_imported(self):
        work = self.stage/"work"
        changed = b"open('unexpected', 'w').close()\n"
        (work/"check_native_ledger.py").write_bytes(changed)
        (work/"repo_case.py").write_bytes(changed)
        self.guest("prepare")
        (work/"candidate.py").write_bytes(changed)
        self.guest("baseline", reject=True)
        self.guest("repair", reject=True)
        self.assertFalse((work/"unexpected").exists())

    def test_modified_fixture_never_staged(self):
        (self.stage/FILES[4]).write_bytes(b"raise RuntimeError('changed')\n")
        self.guest("prepare", reject=True)
        self.assertFalse((self.stage/"work/candidate.py").exists())

    def test_clean_graders_reproduce_only_the_approved_versions(self):
        right = shutil.copytree(self.stage, self.root/"fresh-right")
        self.assertEqual(self.guest("repoleft")["passed"], 6)
        self.assertEqual(self.guest("reporight", stage=right)["passed"], 8)
        self.guest("reporight", reject=True)
        self.guest("repoleft", stage=right, reject=True)
