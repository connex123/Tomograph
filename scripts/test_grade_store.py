"""Publication survives concurrent writers, conflicts and process death."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import signal
import stat
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

from infra.grade_store import publish


class GradeStore(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.path = self.work / "grade.json"

    def test_idempotent_and_private(self):
        self.assertIs(publish(self.work, self.path.name, b"yes"), True)
        metadata = self.path.stat()
        self.assertEqual(stat.S_IMODE(metadata.st_mode), 0o400)
        self.assertIs(publish(self.work, self.path.name, b"yes"), False)
        for changed in (b"nay", b"yes\n", b""):
            with self.assertRaises(ValueError):
                publish(self.work, self.path.name, changed)
        self.assertEqual(metadata.st_ino, self.path.stat().st_ino)
        self.assertEqual(self.path.read_bytes(), b"yes")

    def test_invalid_targets(self):
        for name in ("", ".", "..", "../other", "x/y", "/absolute", "x\0y"):
            with self.assertRaises(ValueError):
                publish(self.work, name, b"yes")
        self.work.chmod(0o750)
        with self.assertRaises(ValueError):
            publish(self.work, self.path.name, b"yes")
        self.work.chmod(0o700)
        publish(self.work, self.path.name, b"yes")
        for mode in (0o600, 0o440, 0o444, 0o500):
            self.path.chmod(mode)
            with self.assertRaises(ValueError):
                publish(self.work, self.path.name, b"yes")
        self.path.chmod(0o400)
        owner = os.geteuid()
        with patch("infra.grade_store.os.geteuid", side_effect=[owner, owner + 1]):
            with self.assertRaises(ValueError):
                publish(self.work, self.path.name, b"yes")
        (self.work/"sym").symlink_to(self.path)
        os.mkfifo(self.work/"fifo")
        (self.work/"dir").mkdir()
        for name in ("sym", "fifo", "dir"):
            with self.assertRaises(ValueError):
                publish(self.work, name, b"yes")
        os.link(self.path, self.work/"alias")
        with self.assertRaises(ValueError):
            publish(self.work, self.path.name, b"yes")

    def test_racing_publishers(self):
        # Force every writer to observe an absent entry before the first link.
        ready = Barrier(8)
        link = os.link

        def together(*args, **kwargs):
            ready.wait(timeout=10)
            link(*args, **kwargs)

        def race(payload):
            try:
                return publish(self.work, self.path.name, payload)
            except ValueError:
                return "conflict"

        inputs = [b"yes", b"nay"] * 4
        with patch("infra.grade_store.os.link", together), ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(race, inputs))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 3)
        winner = self.path.read_bytes()
        self.assertEqual(winner, inputs[results.index(True)])
        for data, result in zip(inputs, results, strict=True):
            self.assertEqual(data != winner, result == "conflict")
        self.assertEqual(list(self.work.iterdir()), [self.path])

    def test_sigkill_before_and_after_link(self):
        payload = b"a" * 100_000
        for linked in (False, True):
            pid = os.fork()
            if pid == 0:
                link = os.link

                def interrupt(*args, **kwargs):
                    if linked:
                        link(*args, **kwargs)
                    os.kill(os.getpid(), signal.SIGKILL)

                try:
                    with patch("infra.grade_store.os.link", interrupt):
                        publish(self.work, self.path.name, payload)
                finally:
                    os._exit(2)
            _, status = os.waitpid(pid, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGKILL)
            self.assertEqual(list(self.work.iterdir()), [self.path] if linked else [])
        self.assertEqual(self.path.read_bytes(), payload)
        self.assertIs(publish(self.work, self.path.name, payload), False)

    def test_uncertain_directory_sync_requires_successful_retry(self):
        sync = os.fsync
        calls = []

        def fail_directory(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                calls.append("directory")
                raise OSError("directory sync failed")
            calls.append("file")
            sync(fd)

        with patch("infra.grade_store.os.fsync", fail_directory):
            for _ in range(2):
                with self.assertRaises(OSError):
                    publish(self.work, self.path.name, b"yes")
        self.assertEqual(calls, ["file", "directory"] * 2)
        self.assertIs(publish(self.work, self.path.name, b"yes"), False)
