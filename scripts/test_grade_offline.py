"""Check the pre-boot boundary and four-copy results against real private journals."""
from io import BytesIO
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch

from infra import review_grade as grade
from test_check_native_ledger import bounded_inspection, write_fixture
from test_grade_flow import CLI, grade_request, prepare, record


class OfflineGrade(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.inventory = dict(machine=[], disk=["disk-template"], point=[], network=[])

    def test_peer_identity_and_ready_message(self):
        pid, uid = os.getpid(), os.geteuid()
        for peer_pid, peer_uid, message in ((pid, uid, b"ready\n"), (pid + 1, uid, b"ready\n"),
                                             (pid, uid + 1, b"ready\n"), (pid, uid, b"ready"),
                                             (pid, uid, b"ready\nx")):
            with self.subTest(peer_pid=peer_pid, peer_uid=peer_uid, message=message):
                peer = Mock()
                peer.getsockopt.return_value = struct.pack("3i", peer_pid, peer_uid, os.getegid())
                peer.makefile.return_value = BytesIO(message)
                if (peer_pid, peer_uid, message) == (pid, uid, b"ready\n"):
                    grade.check_peer(peer, pid)
                else:
                    with self.assertRaises(RuntimeError):
                        grade.check_peer(peer, pid)

    def test_only_the_prepared_template_may_exist(self):
        write_fixture(self.root, bounded_inspection()[:4])
        with patch.object(grade.live, "inventory", return_value=self.inventory) as inventory:
            grade.verify_template(self.root, {})
            inventory.assert_called()
            for kind, ids in (("machine", ["booted"]), ("point", ["foreign"]),
                              ("network", ["nic"]), ("disk", []), ("disk", ["wrong"]),
                              ("disk", ["disk-template", "extra"])):
                inventory.return_value = dict(self.inventory, **{kind: ids})
                with self.subTest(kind=kind, ids=ids), self.assertRaises(RuntimeError):
                    grade.verify_template(self.root, {})

    def test_gate_requires_exact_import_boundary(self):
        for fault in ("unfinished", "copy_started", "wrong_image", "wrong_receipt", "wrong_ready"):
            rows = bounded_inspection()[:{"unfinished": 3, "copy_started": 5}.get(fault, 4)]
            if fault == "wrong_image":
                rows[1]["details"]["source"] = "unreviewed"
            if fault == "wrong_receipt":
                rows[2]["details"]["disk"] = "other"
            if fault == "wrong_ready":
                rows[3]["details"]["disk"] = "other"
            write_fixture(self.root, rows)
            with self.subTest(fault=fault), patch.object(grade.live, "inventory", return_value=self.inventory), \
                    self.assertRaises(RuntimeError):
                grade.verify_template(self.root, {})

    def test_scores_and_isolation_must_hold_in_both_rounds(self):
        handoff, _ = prepare(self.root / "control")
        digest = grade_request(handoff)["handoff_sha256"]
        seed = 42
        for fault in ("valid", "wrong_answer", "unisolated", "swapped"):
            work = self.root / fault
            rows = bounded_inspection("00"*32 if fault == "swapped" else digest, seed)
            trials = [r["details"] for r in rows if r["action"] == "grade_trial"]
            if fault == "wrong_answer":
                trials[2]["answers"][1] = "50404"
            if fault == "unisolated":
                trials[3]["isolation"] = False
            record(work, rows, dict(schema="tomo.grade-template.v2", trials=trials, inventory_empty=True))
            with self.subTest(fault=fault):
                if fault == "valid":
                    result = grade.grade_result(work, CLI, handoff, seed)
                    self.assertEqual([result[k] for k in ("original", "repair", "cases", "grade_events")],
                                     [1, 9, 9, 59])
                    self.assertEqual(result["peak"], dict(machines=2, disks=3))
                else:
                    with self.assertRaises((RuntimeError, ValueError)):
                        grade.grade_result(work, CLI, handoff, seed)
