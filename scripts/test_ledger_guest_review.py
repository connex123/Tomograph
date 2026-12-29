"""Exercise the two-file guest in an isolated process under the local test UID."""
from hashlib import sha256
import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

if __package__:
    from . import multifile_case
else:
    import multifile_case

ROOT = Path(__file__).resolve().parents[1]
FILES = ["scripts/ledger_guest.py", *("fixtures/multifile-case/"+name for name in multifile_case.PINS)]
# Preserve bootstrap payload handling but never request a UID change locally.
BOOT = (ROOT/"adapters/virtax/src/bin/live/repo_bootstrap.py").read_text()
BOOT = BOOT.replace('Path("/tomo-repository")', 'Path.cwd()/"repo"')
BOOT = BOOT.replace('    os.chown(root/"work", 65534, 65534)', '').replace('    os.sync()', '')
BOOT = BOOT.split("resource.setrlimit", 1)[0] + """
import runpy
run = runpy.run_path(str(root/guest))["run"]
print(json.dumps(run(action)))
"""


class LedgerGuest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.parent = self.root/"parent"
        self.parent.mkdir()
        self.expected = multifile_case.run()
        self.payload = json.dumps({name: (ROOT/name).read_text() for name in FILES},
                                  sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        self.pin = sha256(self.payload).hexdigest()

    def run_guest(self, action, *, stage=None, reject=False):
        stage = stage or self.parent
        payload = self.payload if action == "prepare" or action.startswith("grade_") else b""
        result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", BOOT, action, self.pin],
                                cwd=stage, input=payload, capture_output=True, timeout=15)
        if reject:
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(result.stdout)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        if action == "tamper":
            self.assertEqual(report, dict(action=action, source_sha256=sha256(b"unapproved").hexdigest(),
                                          passed=None, failed=None))
            return
        version = "before" if action in ("prepare", "baseline") else action.removeprefix("grade_")
        expected = self.expected[version]
        self.assertEqual(report, dict(action=action, source_sha256=expected["manifest_sha256"],
                                      passed=expected["passed"], failed=expected["failed"]))
        work = stage/"repo/work"
        self.assertEqual({p.name for p in work.iterdir()}, {"journal.py", "balance.py"})
        for path in work.iterdir():
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(sha256(path.read_bytes()).hexdigest(), expected["sha256"][path.name])

    def test_siblings_and_clean_grades(self):
        self.run_guest("prepare")
        for version in multifile_case.VERSIONS:
            child = shutil.copytree(self.parent, self.root/version)
            self.run_guest(version, stage=child)
            fresh = self.root/("clean-"+version)
            fresh.mkdir()
            self.run_guest("grade_"+version, stage=fresh)
            self.run_guest("grade_"+version, stage=fresh, reject=True)
        other = shutil.copytree(self.parent, self.root/"negative")
        self.run_guest("tamper", stage=other)
        self.run_guest("after", stage=other, reject=True)
        self.run_guest("baseline")

    def test_partial_or_substituted_source_cannot_be_overwritten(self):
        self.run_guest("prepare")
        work = self.parent/"repo/work"
        source = work/"journal.py"
        backup = source.rename(self.parent/"backup")
        self.run_guest("after", reject=True)
        source.symlink_to(backup)
        self.run_guest("after", reject=True)
        source.unlink()
        source.hardlink_to(backup)
        self.run_guest("after", reject=True)
        source.unlink()
        backup.rename(source)
        extra = work/"extra.py"
        extra.touch()
        self.run_guest("after", reject=True)
        extra.unlink()
        source.write_bytes(b"unapproved")
        self.run_guest("after", reject=True)

    def test_wrong_payload_or_changed_protected_cases(self):
        self.pin = "0"*64
        self.run_guest("prepare", reject=True)
        self.assertFalse((self.parent/"repo").exists())
        self.pin = sha256(self.payload).hexdigest()
        self.run_guest("prepare")
        protected = self.parent/"repo/fixtures/multifile-case/cases.json"
        protected.write_bytes(b"{}")
        self.run_guest("baseline", reject=True)
