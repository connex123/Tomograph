"""The qualification series cannot drop, duplicate or relabel any trial."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import e1_series as series
import test_e1_compare_review as fixtures
import test_check_native_ledger as ledger


class Series(unittest.TestCase):
    def test_closed_series(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root/"results"
            calls = []

            def simulate(base, binary, strategy, size):
                calls.append((size, strategy))
                work = base/str(len(calls))
                work.mkdir(mode=0o700)
                with patch.object(ledger, "TOKEN", f"{len(calls):032x}"):
                    fixtures.stage(work, strategy, size)
                    return series.operator.collect(work, strategy, size)

            with patch.object(series.operator, "capture", simulate):
                report = series.capture(directory, root, Path("driver"))
                with self.assertRaises(FileExistsError):
                    series.capture(directory, root, Path("driver"))
            self.assertEqual(calls, series.ORDER)
            self.assertEqual(report, series.replay(directory, report["sha256"]))
            with self.assertRaisesRegex(RuntimeError, "wrong series digest"):
                series.replay(directory, "a"*64)
            first, second = [directory/series.name(*slot) for slot in calls[:2]]
            first.chmod(0o600)
            first.write_bytes(second.read_bytes())
            with self.assertRaisesRegex(RuntimeError, "wrong trial slot"):
                series.replay(directory)
