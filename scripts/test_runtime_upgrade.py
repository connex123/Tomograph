"""Check the published release comparison without requiring a running lab."""
import hashlib
import json
import subprocess
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "docs/runs/virtax-021"


class RuntimeQualification(unittest.TestCase):
    def test_witness_outcomes(self):
        for name, digest in [
            ("proof", "b89c595393fbe60a990b0ec14120e401a7c6fef2187ad478d3f4c7e928283410"),
            ("reset", "8f6e16191c46bea19ad886f7873d8cda952e514f40d88e4dd529d5440bd8fb8c"),
        ]:
            path = DATA / (name + ".json")
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)
            data = json.loads(path.read_bytes())
            self.assertEqual((data["source"], data["n"]), ("recorded", 997))
            for cmd in ("verify", "verify-reset"):
                result = subprocess.run([ROOT / "target/debug/tomo", cmd, path],
                                        timeout=10, capture_output=True)
                expected = (name == "reset") == (cmd == "verify-reset")
                self.assertEqual(result.returncode, 0 if expected else 1)
                if name == "reset" and not expected:
                    self.assertIn(b"A observation 45: lost volatile continuity", result.stderr)

    def test_storage_series(self):
        for version, build, rules in [("020", "d9ad17fef3331ffd", 9), ("021", "8c7846ee18fee6db", 10)]:
            record = json.loads((DATA / f"pool-{version}.json").read_text())
            self.assertEqual(record["schema"], "tomo.pool.v1")
            self.assertEqual(record["sdk"], "0.1.21")
            self.assertEqual((record["build"], record["rules"]), (build, rules))
            self.assertIs(record["inventory_empty"], True)
            self.assertIs(record["parent_files_checked"], True)
            self.assertEqual(len(record["captures"]), 8)
            previous = None
            for i, row in enumerate(record["captures"], 1):
                self.assertEqual(row["capture"], i)
                self.assertEqual(row["write_mib"], 16 if i in (1, 5) else 0)
                self.assertGreater(row["ready_us"], 0)
                used = row["pool_used_bytes"]
                self.assertGreaterEqual(used, 0)
                self.assertEqual(row["delta_bytes"], None if previous is None else used - previous)
                previous = used

    def test_controls_and_recovery(self):
        record = json.loads((DATA / "regression.json").read_text())
        api = record["operator"]
        self.assertEqual((api["unauthenticated"], api["concurrent"], api["replay"]), (401, 409, 409))
        self.assertIs(api["replay_after_reopen"], False)
        rows = api["runs"]
        self.assertEqual([r["mode"] for r in rows], ["continuity", "correct", "buggy", "value"])
        self.assertEqual([r["passed"] for r in rows], [None, 4, 1, 3])
        self.assertIs(rows[0]["continuity_verified"], True)
        self.assertTrue(all(r["inventory_empty"] is True for r in rows))
        recovery = record["recovery"]
        self.assertEqual(len(recovery), 5)
        self.assertEqual([r["cut"] for r in recovery[:3]], ["copy", "running", "removed"])
        for r in recovery:
            for key in ("inventory_empty", "sigkill", "replay_refused"):
                self.assertIs(r[key], True)
            if "cut" in r:
                self.assertEqual((r["setup_dispatches"], r["cleanup_dispatches"]), (1, 1))
                self.assertIs(r["paired"], True)
            else:
                self.assertEqual(r["launch_dispatches"], 1)
                self.assertIs(r["reconciled"], True)


if __name__ == "__main__":
    unittest.main()
