"""Rebuild and exercise the downloadable package with no project imports at runtime."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from zipfile import ZipFile

import package_portable as package
from infra import public_pool


class PublishedReplay(unittest.TestCase):
    def test_archive_matches_checkout_and_runs_in_empty_directory(self):
        self.assertEqual(package.ARCHIVE.read_bytes(), package.build())
        digest = sha256(package.build()).hexdigest()
        self.assertEqual(package.CHECKSUM.read_bytes(), f"{digest}  tomograph.zip\n".encode())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tomograph.zip"
            path.write_bytes(package.ARCHIVE.read_bytes())
            output = subprocess.check_output([sys.executable, "-I", "-S", path.name],
                                             cwd=tmp, timeout=15, text=True)
            self.assertEqual(output.count("Rejected   /"), 3)
            self.assertIn("347 recorded events", output)
            self.assertIn("PASS   /", output)
            self.assertEqual(list(Path(tmp).iterdir()), [path])

    def test_recording_matches_rust_replay(self):
        with ZipFile(package.ARCHIVE) as archive:
            raw = archive.read("recording.json")
        recording = package.DATA / "recording.json"
        self.assertEqual(raw, recording.read_bytes())
        result = public_pool.verify(json.loads(raw), package.ROOT / "target/debug/tomo")
        command = [sys.executable, "-I", "-S", package.HERE / "verify_portable.py",
                   recording, "--sha256"]
        standalone = json.loads(subprocess.check_output(command + [package.PIN], timeout=15))
        self.assertEqual(standalone.pop("sha256"), package.PIN)
        self.assertEqual(standalone, {k: result[k] for k in standalone})
        bad = subprocess.run(command + ["0"*64], capture_output=True, timeout=15)
        self.assertEqual(bad.returncode, 1)
        self.assertFalse(bad.stdout)
