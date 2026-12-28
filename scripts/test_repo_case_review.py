"""Verify the historical bug, both source pins and fail-closed controls."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import repo_case
else:
    import repo_case


class RepositoryRegression(unittest.TestCase):
    def test_same_cases_on_original_repair_and_checkout(self):
        report = repo_case.run()
        self.assertEqual(report["cases"], 8)
        self.assertEqual(report["before"]["passed"], 6)
        self.assertEqual(report["before"]["failed"],
                         {"partial_index": "accepted", "orphan_index": "UnboundLocalError"})
        for version in ("after", "checkout"):
            self.assertEqual(report[version]["passed"], 8)
            self.assertEqual(report[version]["failed"], {})

    def test_both_versions_pinned_before_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            changed = Path(tmp)/"source.txt"
            changed.write_bytes(b"raise AssertionError('unreviewed source ran')\n")
            for name, value in (("SOURCE", changed), ("NEW", b"")):
                with self.subTest(change=name), patch.object(repo_case, name, value), \
                        patch("builtins.compile", side_effect=AssertionError("compiled before pinning")):
                    with self.assertRaisesRegex(ValueError, "source mismatch"):
                        repo_case.run()

    def test_missing_regression_or_incorrect_repair_fails(self):
        checks = repo_case._load()
        for version in ("before", "after"):
            with self.subTest(version=version), patch.object(
                    repo_case, "_load", return_value=dict.fromkeys(checks, checks[version])):
                with self.assertRaisesRegex(ValueError, "negative control"):
                    repo_case.run()

    def test_suppressing_the_crash_does_not_repair_the_verifier(self):
        checks = repo_case._load()
        original = checks["before"]

        def suppress(*args):
            try:
                return original(*args)
            except UnboundLocalError:
                raise ValueError("rejected") from None

        checks["after"] = suppress
        with patch.object(repo_case, "_load", return_value=checks):
            with self.assertRaisesRegex(ValueError, "negative control"):
                repo_case.run()

    def test_modifying_verifier_fails_even_with_expected_result(self):
        inspect = repo_case.recovery_source.inspect_setup

        def changed(work, *args):
            result = inspect(work, *args)
            (work/"unsealed.sqlite").write_bytes(b"changed")
            return result

        with patch.object(repo_case.recovery_source, "inspect_setup", changed):
            with self.assertRaisesRegex(ValueError, "modified journal"):
                repo_case.run()
