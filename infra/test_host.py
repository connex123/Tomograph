import ipaddress
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch, call

here = Path(__file__).parent
spec = importlib.util.spec_from_file_location("probe", here / "host-check.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class ProbeTests(unittest.TestCase):
    def test_descriptor_cleanup(self):
        for sequence, closed, ok in [
            ([11], [8], False),
            ([12, PermissionError(1, "denied")], [8], False),
            ([12, 9], [9, 8], True),
        ]:
            with patch.object(probe.os, "open", return_value=8), \
                    patch.object(probe.os, "close") as close, \
                    patch.object(probe.os, "fstat") as info, \
                    patch.object(probe.fcntl, "ioctl", side_effect=sequence):
                info.return_value.st_mode = probe.stat.S_IFCHR
                self.assertEqual(probe.kvm_probe()["empty_vm_closed"], ok)
                self.assertEqual(close.call_args_list, [call(fd) for fd in closed])

    def test_lab_boundary(self):
        resources = json.loads((here / "host.json").read_text())["Resources"]
        vpc = ipaddress.ip_network(resources["Network"]["Properties"]["CidrBlock"])
        self.assertFalse(vpc.overlaps(ipaddress.ip_network("10.64.0.0/10")))
        kinds = [r["Type"] for r in resources.values()]
        self.assertEqual(kinds.count("AWS::EC2::Instance"), 1)
        self.assertNotIn("AWS::EC2::SecurityGroupIngress", kinds)
        self.assertFalse(resources["Closed"]["Properties"].get("SecurityGroupIngress"))
        data = resources["Config"]["Properties"]["LaunchTemplateData"]
        self.assertEqual(data["MetadataOptions"]["HttpTokens"], "required")
        self.assertEqual(data["CpuOptions"]["NestedVirtualization"], "enabled")
        self.assertEqual(data["InstanceInitiatedShutdownBehavior"], "stop")
        self.assertIn("OnBootSec=60min", data["UserData"]["Fn::Base64"])
        disk = data["BlockDeviceMappings"][0]["Ebs"]
        self.assertTrue(disk["Encrypted"] and disk["DeleteOnTermination"])


if __name__ == "__main__":
    unittest.main()
