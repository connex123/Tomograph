import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

import sibling_probe as probe


class Holders(unittest.TestCase):
    def test_exact_kvm_descriptors(self):
        with TemporaryDirectory() as tmp:
            proc = Path(tmp)
            (proc/"fd").mkdir()
            for i, target in enumerate(("anon_inode:kvm-vm", "anon_inode:kvm-vcpu:0",
                                        "anon_inode:kvm-vcpu:1", "/dev/kvm", "/tmp/kvm-vm")):
                (proc/"fd"/str(i)).symlink_to(target)
            self.assertEqual(probe.handles(proc), (1, 2))

    def test_reuse_changes_alias(self):
        ids = {}
        self.assertEqual(probe.alias(ids, "7/13"), probe.alias(ids, "7/13"))
        self.assertNotEqual(probe.alias(ids, "7/14"), probe.alias(ids, "7/13"))

    @unittest.skipUnless(sys.platform == "linux", "Linux process clocks")
    def test_process_clock(self):
        self.assertGreater(probe.process_clock(os.getpid()), 0)
