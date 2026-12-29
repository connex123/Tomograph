"""Ensure that two independent defects and both partial repairs remain observable."""
from copy import deepcopy
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import multifile_case as fixture
else:
    import multifile_case as fixture


class MultiFile(unittest.TestCase):
    def test_paired_sources_and_independent_defects(self):
        result = fixture.run()
        self.assertEqual(json.loads(json.dumps(result)), fixture.run())
        self.assertIs(result["live_run"], False)
        self.assertEqual(result["cases"], 8)
        self.assertEqual([result[v]["passed"] for v in ("before", "writer_only", "reader_only", "after")],
                         [4, 6, 6, 8])
        self.assertEqual(set(result["writer_only"]["failed"]), {"shared_account_name", "absent_ledger"})
        self.assertEqual(set(result["reader_only"]["failed"]),
                         {"same_request_different_ledgers", "retry_after_ledger_switch"})
        self.assertEqual(result["after"]["failed"], {})
        for version, changed in (("writer_only", {"journal.py"}), ("reader_only", {"balance.py"}),
                                 ("after", {"journal.py", "balance.py"})):
            self.assertEqual({k for k, v in result[version]["sha256"].items()
                              if v != result["before"]["sha256"][k]}, changed)

    def test_changed_tests_or_either_file_stop_before_compile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/"case"
            shutil.copytree(fixture.ROOT, root)
            for name in fixture.PINS:
                path = root/name
                original = path.read_bytes()
                path.write_bytes(original + b" ")
                with self.subTest(name=name), patch.object(fixture, "ROOT", root), \
                        patch("builtins.compile", side_effect=AssertionError("compiled before validation")):
                    with self.assertRaisesRegex(ValueError, "digest mismatch"):
                        fixture.run()
                path.write_bytes(original)

    def test_missing_negative_control_is_rejected(self):
        with patch.dict(fixture.VERSIONS, writer_only=("after", "after")):
            with self.assertRaisesRegex(ValueError, "writer_only"):
                fixture.run()

    def test_reports_must_each_cover_the_same_complete_pair(self):
        expected = fixture.manifest("after")
        good = dict(scope="repo-pair-v1", files=expected["files"], bytes_read=8192, needs_recovery=False)
        self.assertEqual(fixture.validate_pair("after", [good, dict(good, bytes_read=16384)]), expected)
        for version in ("before", "writer_only", "reader_only"):
            other = dict(good, files=fixture.manifest(version)["files"])
            with self.assertRaises(ValueError):
                fixture.validate_pair("after", [good, other])
        left, right = deepcopy(good), deepcopy(good)
        del left["files"]["balance.py"]
        del right["files"]["journal.py"]
        for reports in ([left, right], [good], [good, good, good],
                        [good, dict(good, needs_recovery=True)], [good, dict(good, bytes_read=1 << 25)],
                        [good, dict(good, files={**good["files"], "extra": {}})]):
            with self.assertRaises(ValueError):
                fixture.validate_pair("after", reports)
        malformed = deepcopy(good)
        malformed["files"]["journal.py"]["bytes"] *= 1.0
        with self.assertRaises(ValueError):
            fixture.validate_pair("after", [good, malformed])

    def test_boolean_result_cannot_masquerade_as_zero(self):
        cases, modules = fixture._load()
        modules["after/balance.py.txt"]["balance"] = lambda *_: False
        with patch.object(fixture, "_load", return_value=(cases, modules)):
            with self.assertRaisesRegex(ValueError, "non-integer"):
                fixture.run()
