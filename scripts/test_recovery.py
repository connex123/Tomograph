"""Exercise the public recovery verifier against independent single-field corruptions."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

if __package__:
    from .check_recovery import verify
else:
    from check_recovery import verify


RUNS = Path(__file__).resolve().parents[1] / "docs/runs/recovery"



class Recovery(unittest.TestCase):
    replay = RUNS / "replay-021.json"
    summary = RUNS / "faults-021.json"
    cuts = ["timeout", "full", "restore"]

    def setUp(self):
        self.recording = json.loads(self.replay.read_bytes())
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / self.replay.name

    def reject(self, data):
        self.path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
        with self.assertRaises(ValueError):
            verify(self.path)

    def mutations(self, cases):
        for path, value in cases:
            with self.subTest(path=path, value=value):
                doc = deepcopy(self.recording)
                item = doc
                for key in path[:-1]:
                    item = item[key]
                # JSON comparison distinguishes 1, true and 1.0.
                if not isinstance(item, dict) or path[-1] in item:
                    self.assertNotEqual(json.dumps(item[path[-1]]), json.dumps(value))
                item[path[-1]] = value
                self.reject(doc)

    def test_published_summary(self):
        verify(self.replay)
        summary = json.loads(self.summary.read_bytes())
        for key in ("build", "rules"):
            self.assertEqual(self.recording[key], summary[key])
        trials = self.recording["trials"]
        self.assertEqual([t["cut"] for t in trials], self.cuts)
        for trial, published in zip(trials, summary["trials"], strict=True):
            cut = trial["cut"]
            rows = trial["events"]
            receipts = [r["action"] for r in rows if r["stage"] == "receipt"]
            ledger = dict(machines=receipts.count("boot") + receipts.count("restore"),
                          disks=receipts.count("import_image") + receipts.count("copy_disk"),
                          points=receipts.count("capture"), events=len(rows),
                          generations=max(r["generation"] for r in rows),
                          operations=sum(r[3] == "dispatch" for r in trial["native_outbox"]))
            self.assertEqual(json.dumps(ledger, sort_keys=True),
                             json.dumps(published["ledger"], sort_keys=True))
            intents = [r["action"] for r in rows if r["stage"] == "intent"]
            restore_op = intents.index("restore") + 1
            dispatches = sum(r[1] == restore_op and r[3] == "dispatch" for r in trial["native_outbox"])
            report = dict(schema="tomo.unsealed.v1", cut=cut, generation=rows[-1]["generation"],
                          sigkill=cut in ("restore", "hidden", "twice", "receipt", "cleanup"), response_timeout=cut == "timeout",
                          projection_repaired=cut == "full", restore_dispatches=dispatches,
                          armed_log_lines=trial["prefix_lines"],
                          armed_events=sum(r["generation"] == 1 for r in rows),
                          inventory_empty=rows[-1]["details"]["empty_reads"] == 2,
                          child_responsive=True, replay_refused=True, cli_inventory_empty=True)
            if cut in ("sqlite", "transport"):
                report.update(sqlite_full=cut == "sqlite", transport_disconnected=cut == "transport")
            if cut in ("hidden", "twice", "receipt", "cleanup"):
                report.update(hidden_child_refused=cut == "hidden", second_sigkill=cut != "hidden",
                              first_recovery_events=sum(r["generation"] <= 2 for r in rows),
                              retained_unchanged=cut != "cleanup")
            if cut == "cleanup":
                report.update(parent_responsive=True, child_removed=True,
                              disposal_dispatches=trial["setup_outbox"].count([5, 2, 2, "dispatch"]))
            # Fault causes, guest responsiveness and replay refusal come from the harness.
            self.assertEqual(json.dumps(report, sort_keys=True),
                             json.dumps(published["report"], sort_keys=True))

    def test_envelope(self):
        trials = self.recording["trials"]
        self.mutations([
            (("schema",), "tomo.recovery.invalid"), (("build",), "d9ad17fef3331ffd"),
            (("rules",), 10.0), (("metadata",), "private"),
            (("trials",), trials[:-1]), (("trials",), trials[::-1]),
            (("trials",), [trials[0], trials[0], *trials[2:]]),
            (("trials", 0, "cut"), "unknown"), (("trials", 1, "prefix_lines"), 16),
            (("trials", -1, "prefix_lines"), 15), (("trials", 0, "prefix_lines"), 14.0),
            (("trials", 1, "events"), None), (("trials", 0, "endpoint"), "private"),
        ])
        raw = json.dumps(self.recording).encode()
        repeated = raw.replace(b'"seq": 1', b'"seq": 1, "seq": 1', 1)
        for data in (b"", b"null", b"[]", raw[:-1], raw + b"{}", b'{"rules":10,' + raw[1:], repeated):
            with self.subTest(sample=data[:24]):
                self.reject(data)

    def test_file_boundary(self):
        raw = self.replay.read_bytes()
        self.reject(raw + b" " * (256 * 1024))
        self.reject(raw + b"\xff")
        self.path.unlink()
        self.path.symlink_to(self.replay)
        with self.assertRaises(ValueError):
            verify(self.path)

    def test_boundary_and_projection(self):
        for i, trial in enumerate(self.recording["trials"]):
            rows = trial["events"]
            end = 16 if trial["cut"] == "full" else 14
            p = ("trials", i, "events")
            self.mutations([
                (p, rows[:end-1] + rows[end:]), (p, rows + [rows[-1]]),
                (p + (0, "seq"), True), (p + (end, "seq"), end),
                (p + (end-1, "generation"), 2), (p + (end, "generation"), 1),
                (p + (0, "generation"), True), (p + (0, "elapsed_us"), -1),
                (p + (3, "elapsed_us"), rows[2]["elapsed_us"] - 1),
                (p + (30, "elapsed_us"), 2**53), (p + (6, "elapsed_us"), False),
                (p + (end, "stage"), "intent" if end == 14 else "receipt"),
                (p + (14, "details", "recovered"), end == 16),
                (p + (15, "details", "recovered"), True),
                (p + (30, "details", "empty_reads"), 1),
            ])

    def test_lineage_and_disposal(self):
        # Event positions below are one-based positions from the drill protocol.
        changes = [
            (1, "run_token", "trial-2"), (1, "rules", 9), (1, "build", "d9ad17fef3331ffd"),
            (2, "source", "docker.io/library/busybox:latest"), (3, "disk", "d3"),
            (5, "restore", True), (6, "machine", "m2"), (7, "nics", False),
            (8, "parent", "m2"), (9, "point", "p2"), (10, "frozen_boot", "d1"),
            (11, "source", "d1"), (12, "disk", "d2"), (13, "role", "b"),
            (14, "restore", 1), (14, "point", None), (14, "operation", 13),
            (15, "operation", 15), (15, "machine", "m1"), (15, "disk", "d1"),
            (16, "nics", 1), (16, "machine", "m1"), (17, "machine", "m1"),
            (20, "machine", "m1"), (22, "machine", "m2"), (25, "id", "d2"),
            (28, "id", "d3"), (30, "id", "p2"), (31, "run_token", "trial-3"),
        ]
        self.mutations([(("trials", 0, "events", n-1, "details", key), value)
                        for n, key, value in changes])

    def test_outbox_replay_or_omission(self):
        for i, trial in enumerate(self.recording["trials"]):
            for table in ("native_outbox", "setup_outbox"):
                p = ("trials", i, table)
                rows = trial[table]
                # Native command 5 is the restore. Setup command 1 spans the interruption.
                index = 13 if table == "native_outbox" else 1
                self.assertEqual(rows[index][3], "dispatch")
                self.mutations([
                    (p, rows[:index] + rows[index+1:]),
                    (p, rows[:index] + [rows[index]] + rows[index:]),
                    (p + (0, 0), True), (p + (index, 1), 99),
                    (p + (index, 2), 2), (p + (index, 3), "intent"),
                    (p + (index+1, 2), 3 - rows[index+1][2]),
                    (p + (index+1, 3), "dispatch"), (p + (index,), rows[index][:3]),
                ])

    def test_retained_inventory(self):
        for i, trial in enumerate(self.recording["trials"]):
            retained = trial["retained"]
            p = ("trials", i, "retained")
            self.mutations([
                (p, retained[:1]), (p + (1, "machine"), ["m1"]),
                (p + (0, "point"), []), (p + (1, "network"), ["n1"]),
            ])
            # Two matching reads still fail if both show the same wrong identities.
            for key, wrong in (("machine", ["m1", "m1"]), ("disk", ["d1", "d2"]),
                               ("point", ["p2"]), ("network", ["n1"])):
                self.mutations([(p, [{**r, key: wrong} for r in retained])])

    def test_cli_frozen_disk_visibility(self):
        for disks in (["d1", "d3"], ["d1", "d2", "d3"]):
            doc = deepcopy(self.recording)
            for trial in doc["trials"]:
                for snapshot in trial["retained"]:
                    snapshot["disk"] = disks
            self.path.write_text(json.dumps(doc))
            verify(self.path)


class RecoveryFaults(Recovery):
    replay = RUNS / "replay-v2-021.json"
    summary = RUNS / "faults-v2-021.json"
    cuts = ["sqlite", "transport"]


class RepeatedRecovery(Recovery):
    replay = RUNS / "replay-v3-021.json"
    summary = RUNS / "faults-v3-021.json"
    cuts = ["hidden", "twice"]

    def test_reconciliation_ownership(self):
        self.mutations([
            (("trials", 0, "events", 14, "generation"), 2),
            (("trials", 1, "events", 14, "generation"), 3),
            (("trials", 1, "events", 15, "generation"), 3),
            (("trials", 1, "events", 16, "generation"), 2),
            (("trials", 0, "native_outbox", 14, 2), 2),
            (("trials", 1, "native_outbox", 14, 2), 3),
            (("trials", 1, "setup_outbox", 2, 2), 2),
        ])


class InterruptedRecovery(Recovery):
    replay = RUNS / "replay-v4-021.json"
    summary = RUNS / "faults-v4-021.json"
    cuts = ["receipt", "cleanup"]

    def test_disposal_ownership(self):
        self.mutations([
            (("trials", 0, "events", 14, "generation"), 3),
            (("trials", 0, "events", 15, "generation"), 2),
            (("trials", 1, "events", 19, "generation"), 3),
            (("trials", 1, "events", 20, "generation"), 2),
            (("trials", 1, "events", 19, "details", "machine"), "m1"),
            (("trials", 1, "native_outbox", 20, 2), 3),
            (("trials", 1, "native_outbox", 21, 2), 2),
            (("trials", 1, "setup_outbox", 4, 2), 3),
            (("trials", 1, "setup_outbox", 5, 2), 2),
        ])


if __name__ == "__main__":
    unittest.main()
