"""Offline checks for the disposable grading guest. No VM or external access."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "adapters/virtax/src/bin/live/grade_guest.py"
SPEC = importlib.util.spec_from_file_location("grade_guest", SCRIPT)
guest = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(guest)
EXPECTED = {"original": ["50403", "50404", "28"], "repair": ["50403", "50403", "14"]}


def request(name="original"):
    source = (ROOT / "crates/grader/fixtures" / (name + ".py")).read_text()
    base = [[i, i] for i in range(1, 318)]
    cases = [base, base + [[1, 1]], [[11, 7], [3, 7], [11, 7], [2, 0], [3, 7]]]
    return dict(source=source, source_sha256=hashlib.sha256(source.encode()).hexdigest(), cases=cases)


def launch(raw):
    return subprocess.run([sys.executable, "-I", "-S", "-B", "-c", SCRIPT.read_text()],
                          input=raw, capture_output=True, timeout=15)


class GradeGuest(unittest.TestCase):
    def test_pinned_cases_fresh_processes(self):
        for name, expected in EXPECTED.items():
            doc = request(name)
            source, digest, cases, isolated = guest.decode(guest.compact(doc))
            self.assertIs(isolated, False)
            self.assertEqual(digest, doc["source_sha256"])
            with patch.object(guest.subprocess, "run", wraps=subprocess.run) as spawn:
                self.assertEqual([guest.run_case(source, case) for case in cases], expected)
                self.assertEqual(spawn.call_count, 3)
                for call in spawn.call_args_list:
                    self.assertEqual(call.args[0][1:5], ["-I", "-S", "-B", "-c"])
                    self.assertEqual(call.kwargs["env"], {})
                    self.assertTrue(call.kwargs["close_fds"])

    def test_pins_and_shape_before_execution(self):
        doc = request()
        source = doc["source"] + "\n"
        changed = dict(doc, source=source, source_sha256=hashlib.sha256(source.encode()).hexdigest())
        reordered = list(reversed(doc["cases"]))
        for invalid in (changed, dict(doc, source=source), dict(doc, source_sha256="0"*64),
                        dict(doc, cases=reordered), dict(doc, cases=doc["cases"][:2]),
                        dict(doc, answers=[]), dict(doc, source=None), {}, []):
            with self.assertRaises(ValueError):
                guest.decode(guest.compact(invalid))
        valid = guest.compact(doc)
        for raw in (b"", b"\xff", valid + b"{}", valid + b" "*guest.MAX_INPUT,
                    b'{"source":"other",' + valid[1:], valid.replace(b"[1,1]", b"[true,1]", 1)):
            with self.assertRaises(ValueError):
                guest.decode(raw)

    def test_seeded_vectors(self):
        for name, extra in (("original", ["866", "1840", "8360", "13701", "19175", "42597"]),
                            ("repair", ["433", "709", "3851", "6888", "10581", "20566"])):
            doc = request(name)
            doc["cases"].extend(guest.seeded_tail(42))
            fingerprint = "6caaac9293c1b421b8203579d343b8906f3a5c2e62c9b2a69c72963db0ec3639"
            doc.update(seed=42, cases_sha256=fingerprint)
            raw = guest.compact(doc)
            source, digest, cases, isolated = guest.decode(raw)
            self.assertIs(isolated, False)
            self.assertEqual([len(case) for case in cases], [317, 318, 5, 2, 6, 14, 26, 46, 82])
            answers = EXPECTED[name] + extra
            self.assertEqual([guest.run_case(source, case) for case in cases], answers)
            if os.geteuid() == 0:
                result = launch(raw)
                self.assertEqual((result.returncode, result.stderr), (0, b""))
                self.assertEqual(json.loads(result.stdout), dict(candidate_sha256=digest,
                                 cases_sha256=fingerprint, answers=answers, uid=65534))

    def test_seeded_tamper_rejected_even_with_recomputed_digest(self):
        doc = request()
        cases = doc["cases"] + guest.seeded_tail(1)
        for i, v in ((0, 999), (3, True), (4, 1.0), (5, 0), (8, 50)):
            changed = json.loads(guest.compact(cases))
            changed[i][0][0] = v
            digest = hashlib.sha256(guest.compact(changed)).hexdigest()
            with self.assertRaises(ValueError):
                guest.decode(guest.compact(dict(doc, cases=changed, seed=1, cases_sha256=digest)))
        digest = hashlib.sha256(guest.compact(cases)).hexdigest()
        payload = dict(doc, seed=1, cases=cases, cases_sha256=digest)
        guest.decode(guest.compact(payload))
        for invalid in (dict(doc, cases=cases), dict(doc, cases=cases, seed=1),
                        dict(doc, cases=cases, cases_sha256=digest),
                        dict(payload, cases_sha256=guest.CASES), dict(payload, cases=cases[:-1]),
                        *(dict(payload, seed=s) for s in (None, 0, -1, True, 1.0, 2, 2**32))):
            with self.assertRaises(ValueError):
                guest.decode(guest.compact(invalid))

    def test_isolation_only_for_valid_seeded_requests(self):
        doc = request()
        cases = doc["cases"] + guest.seeded_tail(42)
        payload = dict(doc, seed=42, cases=cases, cases_sha256=hashlib.sha256(guest.compact(cases)).hexdigest())
        self.assertIs(guest.decode(guest.compact(dict(payload, isolation=True)))[3], True)
        for invalid in (dict(doc, isolation=True), dict(payload, isolation=True, path="bad"),
                        *(dict(payload, isolation=v) for v in (False, None, 0, 1, "true"))):
            with self.assertRaises(ValueError):
                guest.decode(guest.compact(invalid))

    def test_boot_marker_requires_private_fresh_file(self):
        with tempfile.TemporaryDirectory() as root, patch.object(guest.os, "geteuid", return_value=0):
            path = Path(root) / "marker"
            with patch.object(guest, "SENTINEL", str(path)):
                guest.mark_boot()
                first = path.read_bytes()
                self.assertEqual(len(first), 32)
                with self.assertRaises(FileExistsError):
                    guest.mark_boot()
                self.assertEqual(path.read_bytes(), first)
                path.unlink()
                target = Path(root) / "foreign"
                path.symlink_to(target)
                with self.assertRaises(FileExistsError):
                    guest.mark_boot()
                self.assertFalse(target.exists())
                path.unlink()
                with patch.object(guest.os, "pread", return_value=b"wrong"), self.assertRaises(ValueError):
                    guest.mark_boot()

    def test_isolation_entrypoint_order(self):
        # Execute in a subprocess, always replacing the marker path before main.
        # Model the privilege transition for non-root CI. Exercise real limits.
        with tempfile.TemporaryDirectory() as root:
            marker = Path(root) / "marker"
            code = SCRIPT.read_text() + """
SENTINEL = sys.argv[1]
root = os.geteuid() == 0
if not root:
    os.geteuid = lambda: 0
real_drop = drop_privileges
def drop_privileges():
    assert os.path.exists(SENTINEL)
    if root:
        real_drop()
    else:
        os.geteuid = os.getuid = lambda: UID
real_case = run_case
def run_case(source, case):
    assert os.geteuid() == UID
    return real_case(source, case)
main()
"""
            def invoke(payload):
                return subprocess.run([sys.executable, "-I", "-S", "-B", "-c",
                                       "__name__='probe'\n" + code, str(marker)],
                                      input=guest.compact(payload), capture_output=True, timeout=15)

            doc = request("repair")
            doc["cases"].extend(guest.seeded_tail(42))
            doc.update(seed=42, cases_sha256=hashlib.sha256(guest.compact(doc["cases"])).hexdigest(),
                       isolation=True)
            for invalid in (dict(doc, seed=41), dict(doc, source_sha256="0"*64)):
                self.assertNotEqual(invoke(invalid).returncode, 0)
                self.assertFalse(marker.exists())
            result = invoke(doc)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIs(json.loads(result.stdout)["isolation"], True)
            repeated = invoke(doc)
            self.assertNotEqual(repeated.returncode, 0)
            self.assertEqual(repeated.stdout, b"")

    def test_strict_answer(self):
        for output, err, code in ((b"1\n", b"", 1), (b"2\n", b"unexpected", 0),
                                  *((bad, b"", 0) for bad in (
                                      b"", b"1", b"01\n", b"-1\n", b"1.0\n", b"0\n1\n",
                                      b" 1\n", b"1\r\n", b"12345678901\n", b"\xff\n"))):
            with patch.object(guest.subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], code, output, err)), self.assertRaises(ValueError):
                guest.run_case("", [])

    def test_identity_transition_order(self):
        calls = []
        with patch.object(guest, "os") as system:
            system.geteuid.return_value = 0
            system.getresuid.return_value = system.getresgid.return_value = (65534,)*3
            system.getgroups.return_value = []
            for name in ("setgroups", "setresgid", "setresuid"):
                getattr(system, name).side_effect = lambda *args, name=name: calls.append((name, args))
            guest.drop_privileges()
            self.assertEqual(calls, [("setgroups", ([],)), ("setresgid", (65534,)*3),
                                     ("setresuid", (65534,)*3)])
            system.getgroups.return_value = [0]
            with self.assertRaises(ValueError):
                guest.drop_privileges()

    @unittest.skipUnless(sys.platform == "linux", "Linux prctl")
    def test_limits_in_disposable_process(self):
        # Run real limit installation as the CI user, outside the test runner.
        code = SCRIPT.read_text() + """
restrict()
assert resource.getrlimit(resource.RLIMIT_FSIZE) == (0,0)
assert resource.getrlimit(resource.RLIMIT_NOFILE)[1] <= 32
source, _, cases, _ = decode(sys.stdin.buffer.read())
assert run_case(source, cases[0]) == '50403'
"""
        subprocess.run([sys.executable, "-I", "-S", "-B", "-c", "__name__='probe'\n" + code],
                       input=guest.compact(request()), check=True, timeout=10)

    def test_actual_guest_entrypoint(self):
        bad = launch(b'{"unexpected":true}')
        self.assertEqual((bad.returncode, bad.stdout, bad.stderr), (1, b"", b""))
        for name, answers in EXPECTED.items():
            doc = request(name)
            result = launch(guest.compact(doc))
            if os.geteuid() != 0:
                # Non-root CI must fail closed, with no test-only guest switch.
                self.assertEqual((result.returncode, result.stdout, result.stderr), (1, b"", b""))
            else:
                self.assertEqual((result.returncode, result.stderr), (0, b""))
                self.assertEqual(json.loads(result.stdout), dict(candidate_sha256=doc["source_sha256"],
                                 cases_sha256=guest.CASES, answers=answers, uid=65534))


if __name__ == "__main__":
    unittest.main()
