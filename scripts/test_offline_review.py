"""Exercise the offline test guard without changing any network settings."""
import json
import subprocess
import unittest
from unittest.mock import patch

from infra import review_offline as offline


class OfflineReview(unittest.TestCase):
    def test_single_uplink_only(self):
        with patch.object(offline.Path, "exists", return_value=True):
            offline.validate_interface("eth0", ["eth0"], [{"dev": "eth0"}])
            for name, links, routes in [
                ("eth0", ["eth0", "eth1"], [{"dev": "eth0"}]),
                ("eth0", ["eth0"], []),
                ("eth0", ["eth0"], [{"dev": "eth0"}, {"dev": "eth1"}]),
                ('a"b', ['a"b'], [{"dev": 'a"b'}]),
            ]:
                with self.assertRaises(ValueError):
                    offline.validate_interface(name, links, routes)

    def test_watchdog_before_filter_and_cleanup_on_failure(self):
        with patch.object(offline.shutil, "which", return_value="/usr/sbin/nft"), \
                patch.object(offline.subprocess, "run") as run, patch.object(offline, "output") as output:
            output.return_value = json.dumps({"nftables": [
                {"chain": {"hook": "egress", "dev": "eth0", "policy": "drop"}},
                {"rule": {"expr": [{"counter": {"packets": 4}}, {"drop": None}]}}
            ]})
            with self.assertRaisesRegex(RuntimeError, "review interrupted"):
                with offline.isolated("eth0") as drops:
                    self.assertEqual(drops(), 4)
                    raise RuntimeError("review interrupted")
            arm, create, remove, stop = run.call_args_list
            self.assertEqual(arm.args[0][0], "systemd-run")
            self.assertEqual(arm.args[0][-5:], remove.args[0])
            self.assertIn('hook egress device "eth0"', create.kwargs["input"])
            self.assertEqual(stop.args[0][-1], remove.args[0][-1] + ".timer")

    def test_long_run_requires_both_filters_and_counts_host_drops(self):
        link = {"hook": "egress", "dev": "eth0", "policy": "drop"}
        host = {"hook": "output", "policy": "accept"}
        match = {"match": {"op": "==", "left": {"meta": {"key": "oifname"}}, "right": "eth0"}}

        def table(*args):
            physical = args[-2] == "netdev"
            expr = [] if physical else [match]
            expr.extend([{"counter": {"packets": 19 if physical else 7}}, {"drop": None}])
            return json.dumps({"nftables": [{"chain": link if physical else host}, {"rule": {"expr": expr}}]})

        with patch.object(offline.shutil, "which", return_value="/usr/sbin/nft"), \
                patch.object(offline.subprocess, "run") as run, patch.object(offline, "output", table):
            with offline.isolated("eth0", host_output=True) as drops:
                self.assertEqual(drops(), 7)
                match["match"]["right"] = "lo"
                with self.assertRaises(RuntimeError):
                    drops()
                link["policy"] = "accept"
                with self.assertRaisesRegex(RuntimeError, "egress"):
                    drops()
            commands = [call.args[0] for call in run.call_args_list]
            self.assertEqual([cmd[-2] for cmd in commands if cmd[1] == "delete"], ["inet", "netdev"])
            self.assertEqual(sum(cmd[0] == "systemd-run" for cmd in commands), 2)

    def test_failed_creation_never_deletes_an_existing_table(self):
        with patch.object(offline.shutil, "which", return_value="nft"), \
                patch.object(offline.subprocess, "run", side_effect=[
                    None, subprocess.CalledProcessError(1, "nft"), None]) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                with offline.isolated("eth0"):
                    self.fail("no filter")
            self.assertEqual(run.call_args_list[-1].args[0][:2], ["systemctl", "stop"])

    def test_only_timeout_counts_as_blocked(self):
        with patch.object(offline.subprocess, "run") as run:
            for code in (0, 7, 35):
                run.return_value.returncode = code
                with self.assertRaises(RuntimeError):
                    offline.probe("192.0.2.1", True)
            run.return_value.returncode = 28
            offline.probe("192.0.2.1", True)
            with self.assertRaises(RuntimeError):
                offline.probe("192.0.2.1", False)

    def test_boot_waits_for_import_and_requires_all_checks(self):
        env = dict(LAB_ROOT="/lab", VIRTAX_API="http://10.32.0.9:7400")
        with patch.dict(offline.os.environ, env), patch.object(offline.subprocess, "Popen") as spawn:
            proc = spawn.return_value.__enter__.return_value
            proc.stdout.readline.side_effect = ["tomo-123\n", "disk-ready\n"]
            proc.returncode = 0
            proc.communicate.return_value = ("A-resume-ok\nB-resume-ok\n", None)
            with offline.prepared_smoke() as boot:
                proc.communicate.assert_not_called()
                with self.assertRaisesRegex(RuntimeError, "incomplete fork"):
                    boot()
            proc.communicate.assert_called_once_with("isolated\n")
            self.assertEqual(spawn.call_args.kwargs["env"]["VIRTAX_API"], "10.32.0.9")

    def test_replay_uses_closed_journals_without_provider_environment(self):
        import tempfile
        env = dict(VIRTAX_API="http://10.32.0.9:7400", VIRTAX_API_KEY="fixture")
        with tempfile.TemporaryDirectory() as tmp, patch.dict(offline.os.environ, env), \
                patch.object(offline.subprocess, "check_output") as call:
            root = offline.Path(tmp)
            work = root / "held-review-12345678"
            work.mkdir()
            (work / "pending.json").write_text('{"job":"branch-abcdefgh"}')
            (work / "questions.bin").write_bytes(bytes(range(64)))
            (work / "result.json").write_bytes(b"original")
            call.side_effect = [b"changed", b"original", b'{"verified_replies":16}']
            with self.assertRaises(ValueError):
                offline.replay_held(root, "../" + work.name)
            with self.assertRaisesRegex(RuntimeError, "mismatch"):
                offline.replay_held(root, work.name)
            self.assertEqual(call.call_count, 1)
            self.assertEqual(offline.replay_held(root, work.name), {"verified_replies": 16})
            self.assertIn("--held-summary", call.call_args.args[0])
            for invocation in call.call_args_list:
                for key in env:
                    self.assertNotIn(key, invocation.kwargs["env"])
