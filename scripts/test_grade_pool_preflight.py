"""Reject unusable pooled labs before the operator can import a source disk."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from infra import check_pool, review_pooled

ENDPOINT = "http://10.22.0.10:7400"
REJECT = b'{"policy":"reject","reason":"forbidden_change","functional":"skipped","reward":null}'


class PoolPreflight(unittest.TestCase):
    def test_storage_probe_leaves_no_job(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            check_pool.check_storage(root)
            self.assertEqual(list(root.iterdir()), [])

    def test_socket_failure_precedes_source_import(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, VIRTAX_API=ENDPOINT), \
                patch.object(check_pool, "check_build"), patch.object(review_pooled, "Pool") as pool:
            root = Path(tmp) / ("x" * 90)
            root.mkdir(mode=0o700)
            with self.assertRaisesRegex(OSError, "path too long"):
                review_pooled.run(root, None, "unused", "unused", 1)
            pool.assert_not_called()
            self.assertEqual(list(root.iterdir()), [])

    def test_writable_by_group_refused(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            root.chmod(0o770)
            with self.assertRaises(ValueError):
                check_pool.check_storage(root)

    def test_incorrect_artifacts_precede_source_import(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, VIRTAX_API=ENDPOINT), \
                patch.object(check_pool.grade, "ROOT", Path(tmp)), \
                patch.object(review_pooled, "Pool") as pool, \
                patch.object(check_pool.subprocess, "check_output",
                             side_effect=[b"tomo.pool-build.v1\n", REJECT]) as run:
            bins = Path(tmp) / "target/x86_64-unknown-linux-musl/release"
            bins.mkdir(parents=True)
            (bins / "tomo-worker").write_bytes(b"wrong build")
            with self.assertRaisesRegex(RuntimeError, "unexpected review artifact"):
                review_pooled.run(Path(tmp), None, "unused", "unused", 1)
            pool.assert_not_called()
            self.assertEqual([c.kwargs["env"] for c in run.call_args_list], [{"VIRTAX_API": ENDPOINT}, {}])

    def test_driver_and_grader_must_explicitly_pass(self):
        for outputs in ([b""], [b"tomo.pool-build.v1\n", REJECT.replace(b"reject", b"accept")]):
            with self.subTest(outputs=outputs), patch.object(check_pool.subprocess, "check_output",
                                                              side_effect=outputs), \
                    self.assertRaises(RuntimeError):
                check_pool.check_build(ENDPOINT)

    def test_missing_firewall_tool_precedes_import(self):
        with patch.dict(os.environ, VIRTAX_API=ENDPOINT), patch.object(check_pool, "check"), \
                patch.object(review_pooled.shutil, "which", side_effect=["/bin/vx", None]), \
                patch.object(review_pooled, "Pool") as pool:
            with self.assertRaisesRegex(RuntimeError, "missing pooled review tool: nft"):
                review_pooled.run(None, None, "unused", "unused", 1)
            pool.assert_not_called()

    def test_failed_publication_cleans_up_probe(self):
        with TemporaryDirectory() as tmp, patch.object(check_pool.live, "publish", side_effect=OSError):
            with self.assertRaises(OSError):
                check_pool.check_storage(Path(tmp))
            self.assertEqual(list(Path(tmp).iterdir()), [])
