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
    from .test_check_native_ledger import IMAGE, TOKEN, write_fixture
    from .test_control_room import journal
else:
    from operator_console import Manager
    from test_check_native_ledger import IMAGE, TOKEN, write_fixture
    from test_control_room import journal


class Console(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.driver = self.root / "driver"
        self.install()
        self.manager = Manager(self.root, self.driver)

    def install(self, body=None, *, report_build="d9ad17fef3331ffd", receipts=None):
        if body is None:
            report = json.loads((Path(__file__).parents[1] / "docs/runs/native/reports.json").read_text())[0]
            report["private"] = "private-key"
            report["build"] = report_build
            report["sdk"] = "0.1.21"
            receipts = journal() if receipts is None else receipts
            rows = list(map(json.loads, receipts))
            rows[0]["details"]["run_token"] = rows[-1]["details"]["run_token"] = TOKEN
            rows[1]["details"]["source"] = IMAGE
            write_fixture(self.root, rows)
            body = f"""
import time, sys
assert sys.argv[1:] == ["--live-disposable", "17"]
import shutil
for name in ("native.sqlite", "lab.jsonl"):
    shutil.copy("../" + name, name)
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

    def test_current_build_and_journal_replacement(self):
        new = "8c7846ee18fee6db"
        self.install(report_build=new, receipts=journal(build=new, rules=10))
        key = "c"*32
        self.assertTrue(self.manager.start("continuity", 17, key))
        status = self.finish()
        self.assertEqual(status["state"], "complete")
        self.assertEqual(status["result"]["build"], new)
        self.assertEqual(status["progress"]["rules"], 10)
        # A valid historical journal is still wrong for the current report.
        (self.root / ("job-" + key) / "lab.jsonl").write_bytes(b"".join(journal()))
        restart = Manager(self.root, self.driver)
        self.assertEqual(restart.status()["state"], "blocked")
        self.assertIsNone(restart.status()["result"])
        self.assertFalse(restart.start("continuity", 17, "d"*32))

    def test_mismatched_report_blocked_before_persistence(self):
        self.install(receipts=journal(build="8c7846ee18fee6db", rules=10))
        self.assertTrue(self.manager.start("continuity", 17, "e"*32))
        status = self.finish()
        self.assertEqual(status["state"], "blocked")
        self.assertIsNone(status["result"])
        self.assertEqual(Manager(self.root, self.driver).status()["state"], "blocked")

    def test_missing_ledger_blocks_replay(self):
        key = "f"*32
        self.assertTrue(self.manager.start("continuity", 17, key))
        self.assertEqual(self.finish()["state"], "complete")
        (self.root / ("job-" + key) / "native.sqlite").unlink()
        self.assertEqual(Manager(self.root, self.driver).status()["state"], "blocked")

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
