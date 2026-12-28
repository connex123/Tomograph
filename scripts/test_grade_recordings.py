"""Regression tests for the offline campaign audit."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from audit_recordings import ROOT, audit, branch, check_freshness, verify


class RecordingAudit(unittest.TestCase):
    def test_cli_replays_all_sixteen_drills(self):
        output = subprocess.check_output([sys.executable, ROOT/"scripts/audit_recordings.py", "--json"])
        report = json.loads(output)
        self.assertEqual((report["events"], report["replies"]), (5172, 256))
        rows = {row["name"]: row for row in report["recordings"]}
        self.assertEqual(set(rows), {
            "review", "active", "removal", "capture", "inspection", "refusal",
            "unfinished", "retirement", "projection", "retry", "preflight", "combined", "lost", "disk", "chain", "stop",
        })
        self.assertEqual(rows["combined"]["restarts"], {"positive": [70], "negative": [70], "grade": [16, 19]})
        self.assertEqual(rows["combined"]["writer_generations"], {"positive": [2], "negative": [2], "grade": [2, 3]})
        self.assertEqual(rows["review"]["restarts"], {})
        self.assertEqual(rows["active"]["restarts"], {"grade": [16]})
        for name in ("removal", "preflight"):
            self.assertEqual(rows[name]["restarts"], {"grade": [16, 19]})
            self.assertEqual(rows[name]["writer_generations"], {"grade": [2, 3]})
        for name, n in (("capture", 57), ("inspection", 70), ("projection", 70), ("retry", 70), ("refusal", 70), ("unfinished", 69)):
            self.assertEqual(rows[name]["restarts"], {"positive": [n], "negative": [n]})
        for name, gen in (("inspection", 2), ("projection", 2), ("retry", 2), ("refusal", 3), ("unfinished", 2)):
            self.assertEqual(rows[name]["writer_generations"], {"positive": [gen], "negative": [gen]})
        for key in ("positive", "negative"):
            self.assertEqual(rows["lost"]["restarts"][key], [69, 73])
            self.assertEqual(rows["lost"]["writer_generations"][key], [2, 3])
            self.assertEqual(rows["disk"]["restarts"][key], [69, 75])
            self.assertEqual(rows["disk"]["writer_generations"][key], [2, 3])
            self.assertEqual(rows["chain"]["restarts"][key], [69, 73, 75, 77, 79])
            self.assertEqual(rows["chain"]["writer_generations"][key], [2, 3, 4, 5, 6])
            self.assertEqual(rows["stop"]["restarts"][key], [69, 71, 73, 75, 77, 79])
            self.assertEqual(rows["stop"]["writer_generations"][key], [2, 3, 4, 5, 6, 7])
            self.assertEqual(rows["retirement"]["restarts"][key], [69, 74])
            self.assertEqual(rows["retirement"]["writer_generations"][key], [2, 3])
        for row in rows.values():
            self.assertEqual(row["scores"], {"left": 1, "right": 9})
            self.assertEqual(row["test_edit"], "forbidden_change")

    def test_removal_replay_requires_the_original_target_and_absence(self):
        for name in ("removal", "preflight", "combined"):
            with self.subTest(name=name):
                bundle, _, _ = verify(name)
                rows = bundle["grade"]
                target = rows[12]["details"]["machine"]
                intents = [r["details"] for r in rows if r["stage"] == "intent"
                           and r["action"] == "remove_machine" and r["details"]["machine"] == target]
                self.assertEqual(intents, [dict(machine=target, operation=18)])
                self.assertEqual(rows[18]["details"], dict(machine=target, operation=18,
                                                          recovered=True, absent_reads=2))
                rows[18]["details"]["absent_reads"] = 1
                with self.assertRaises(ValueError):
                    branch.replay(bundle, ROOT/"target/debug/tomo")

    def test_combined_replay_binds_both_kinds_of_restart(self):
        for key in ("positive", "negative", "grade"):
            with self.subTest(journal=key):
                bundle, _, _ = verify("combined")
                if key == "grade":
                    del bundle["grade_restart"]
                else:
                    del bundle[key][69]["writer_generation"]
                with self.assertRaises((ValueError, RuntimeError)):
                    branch.replay(bundle, ROOT/"target/debug/tomo")

    def test_projection_replay_binds_the_recovered_first_scan(self):
        for name in ("projection", "retry", "combined"):
            for arm in ("positive", "negative"):
                with self.subTest(name=name, arm=arm):
                    bundle, _, _ = verify(name)
                    rows = bundle[arm]
                    self.assertEqual([i for i, row in enumerate(rows, 1) if row["action"] == "file_check"], [69, 82])
                    self.assertEqual(rows[68]["details"]["files"], rows[81]["details"]["files"])
                    self.assertEqual(rows[69]["details"]["role"], "inspector2")
                    del rows[68]
                    with self.assertRaises(RuntimeError):
                        branch.replay(bundle, ROOT/"target/debug/tomo")

    def test_lost_inspector_reply_cannot_be_recast_as_a_normal_removal(self):
        for arm in ("positive", "negative"):
            with self.subTest(arm=arm):
                bundle, _, _ = verify("lost")
                rows = bundle[arm]
                old = rows[67]["details"]
                self.assertEqual(rows[72]["details"], dict(machine=old["machine"], operation=72,
                                                          recovered=True, absent_reads=2))
                self.assertEqual([rows[i]["details"]["id"] for i in (74, 76, 78)],
                                 [old[k] for k in ("right", "left", "disk")])
                rows[72]["details"] = rows[71]["details"].copy()
                with self.assertRaises((ValueError, RuntimeError, KeyError)):
                    branch.replay(bundle, ROOT/"target/debug/tomo")

    def test_right_disk_reply_cannot_be_recast_as_a_normal_removal(self):
        for arm in ("positive", "negative"):
            with self.subTest(arm=arm):
                bundle, _, _ = verify("disk")
                rows = bundle[arm]
                old = rows[67]["details"]
                self.assertEqual(rows[74]["details"], dict(id=old["right"], operation=74,
                                                          recovered=True, absent_reads=2))
                self.assertEqual([rows[i]["details"]["id"] for i in (74, 76, 78)],
                                 [old[k] for k in ("right", "left", "disk")])
                rows[74]["details"] = rows[73]["details"].copy()
                with self.assertRaises((ValueError, RuntimeError, KeyError)):
                    branch.replay(bundle, ROOT/"target/debug/tomo")

    def test_chain_binds_each_recovered_receipt_to_its_writer(self):
        for arm in ("positive", "negative"):
            for previous, op in ((68, 72), (72, 74), (74, 76), (76, 78)):
                with self.subTest(arm=arm, operation=op):
                    bundle, _, _ = verify("chain")
                    rows = bundle[arm]
                    self.assertEqual(rows[op]["details"], dict(rows[op-1]["details"], recovered=True, absent_reads=2))
                    rows[op]["writer_generation"] = rows[previous]["writer_generation"]
                    with self.assertRaises(RuntimeError):
                        branch.replay(bundle, ROOT/"target/debug/tomo")

    def test_stop_needs_two_stopped_observations_before_deletion(self):
        for arm in ("positive", "negative"):
            with self.subTest(arm=arm):
                bundle, _, _ = verify("stop")
                rows = bundle[arm]
                self.assertEqual(rows[70]["details"], dict(rows[69]["details"], recovered=True, stopped_reads=2))
                self.assertEqual(rows[71]["details"]["machine"], rows[70]["details"]["machine"])
                rows[70]["details"] = dict(rows[69]["details"], recovered=True, absent_reads=2)
                with self.assertRaises(ValueError):
                    branch.replay(bundle, ROOT/"target/debug/tomo")

    def test_retirement_requires_both_writer_transitions(self):
        for arm in ("positive", "negative"):
            with self.subTest(arm=arm):
                bundle, _, _ = verify("retirement")
                rows = bundle[arm]
                self.assertEqual([row["action"] for row in rows[72:75]],
                                 ["remove_machine", "remove_disk", "remove_disk"])
                self.assertEqual(rows[72]["stage"], "receipt")
                self.assertEqual(rows[73]["stage"], "intent")
                del rows[73]["writer_generation"]
                with self.assertRaises(RuntimeError):
                    branch.replay(bundle, ROOT/"target/debug/tomo")

    def test_refusal_resumes_only_the_second_inspector(self):
        bundle, _, _ = verify("refusal")
        for key in ("positive", "negative"):
            with self.subTest(arm=key):
                rows = bundle[key]
                self.assertEqual([n for n, r in enumerate(rows, 1) if r["action"] == "file_check"], [69, 82])
                self.assertEqual(rows[68]["details"]["files"], rows[81]["details"]["files"])
                self.assertEqual(rows[69]["details"]["role"], "inspector2")
                self.assertEqual(rows[69]["writer_generation"], 3)
                self.assertFalse(any(r["action"] in ("capture", "restore") for r in rows[69:]))

    def test_unfinished_scan_retired_before_replacement(self):
        bundle, _, _ = verify("unfinished")
        for key in ("positive", "negative"):
            with self.subTest(arm=key):
                rows = bundle[key]
                old = rows[67]["details"]
                self.assertEqual(len(rows), 162)
                self.assertEqual(rows[68]["action"], "scan_abandoned")
                self.assertEqual(rows[68]["details"]["machine"], old["machine"])
                receipts = [r for r in rows[69:79] if r["stage"] == "receipt"]
                self.assertEqual([r["action"] for r in receipts],
                                 ["stop", "remove_machine"] + ["remove_disk"] * 3)
                self.assertEqual([r["details"]["machine"] for r in receipts[:2]], [old["machine"]] * 2)
                self.assertEqual([r["details"]["id"] for r in receipts[2:]],
                                 [old[k] for k in ("right", "left", "disk")])
                self.assertEqual(rows[79]["action"], "import_image")
                self.assertEqual([n for n, r in enumerate(rows, 1) if r["action"] == "file_check"], [92, 105])
                self.assertEqual(rows[91]["details"]["files"], rows[104]["details"]["files"])
                self.assertFalse(any(r["action"] in ("restore", "capture") for r in rows[68:]))

    def test_reuse_across_individually_valid_recordings(self):
        first, pair, _ = verify("capture")
        second, other, _ = verify("inspection")
        seen = set()
        check_freshness(seen, first, pair)
        check_freshness(seen.copy(), second, other)
        with self.assertRaisesRegex(RuntimeError, "reviewer input"):
            check_freshness(seen.copy(), second, (other[0], pair[0]))
        with self.assertRaisesRegex(RuntimeError, "run token"):
            check_freshness(seen.copy(), first, pair)
        for action, field in (("prepared", "marker"), ("query", "nonce")):
            with self.subTest(field=field):
                value = next(r["details"][field] for r in second["negative"] if r["action"] == action)
                with self.assertRaisesRegex(RuntimeError, field):
                    check_freshness(seen | {value}, second, other)

    def test_changed_recording_stops_before_grading(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)/"docs/runs/branch-grade"
            base.mkdir(parents=True)
            (base/"review.json").write_bytes(b"{}")
            with self.assertRaisesRegex(RuntimeError, "review failed verification .*unreviewed"):
                audit(Path(temp))
