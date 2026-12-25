"""Exercise the actual manager, lock and subprocess boundary with a fixture driver."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
from pathlib import Path
import tempfile
import time
import unittest

if __package__:
    from .operator_console import Manager
    from .test_control_room import journal
else:
    from operator_console import Manager
    from test_control_room import journal


class Console(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.driver = self.root / "driver"
        self.install()
        self.manager = Manager(self.root, self.driver)

    def install(self, body=None):
        if body is None:
            report = json.loads((Path(__file__).parents[1] / "docs/runs/native/reports.json").read_text())[0]
            report["private"] = "private-key"
            body = f"""
import time, sys
assert sys.argv[1:] == ["--live-disposable", "17"]
open("lab.jsonl", "wb").write({b''.join(journal())!r})
time.sleep(.3)
print({json.dumps(report)!r})
"""
        self.driver.write_text("#!/usr/bin/python3\n" + body)
        self.driver.chmod(0o700)

    def finish(self):
        for _ in range(250):
            status = self.manager.status()
            if status["state"] != "running":
                return status
            time.sleep(.02)
        self.fail("worker did not finish")

    def test_concurrent_and_replay(self):
        ids = [f"{i:032x}" for i in range(10)]
        with ThreadPoolExecutor(10) as pool:
            accepted = list(pool.map(lambda k: self.manager.start("continuity", 17, k), ids))
        self.assertEqual(sum(accepted), 1)
        status = self.finish()
        self.assertEqual(status["state"], "complete")
        self.assertNotIn("private", json.dumps(status))
        restart = Manager(self.root, self.driver)
        key = ids[accepted.index(True)]
        self.assertFalse(restart.start("continuity", 17, key))
        (self.root / ("job-" + key) / "lab.jsonl").unlink()
        self.assertEqual(restart.status()["state"], "blocked")
        self.assertFalse(restart.start("continuity", 17, "b"*32))

    def test_failure_persists(self):
        self.install("raise SystemExit('private-error')")
        self.assertTrue(self.manager.start("correct", 2, "a"*32))
        status = self.finish()
        self.assertEqual(status["state"], "blocked")
        self.assertNotIn("private", json.dumps(status))
        self.assertFalse(Manager(self.root, self.driver).start("correct", 2, "b"*32))

    def test_external_lock_and_validation(self):
        with (self.root / "native.lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertFalse(self.manager.start("correct", 17, "a"*32))
        for args in [("correct", True, "a"*32), ("bad", 3, "a"*32), ("value", 4, "../")]:
            self.assertFalse(self.manager.start(*args))
        self.assertEqual(self.manager.status()["state"], "idle")
