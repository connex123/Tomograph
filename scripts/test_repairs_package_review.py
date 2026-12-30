"""Check the offline repair comparison against the replay and every fixture byte."""
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import multifile_case as case
import package_repairs as kit
import review_multifile


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.payloads = []
        self.external = []
        self.in_json = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script":
            self.in_json = attrs.get("type") == "application/json"
        if "src" in attrs or (tag == "link" and attrs.get("rel") == "stylesheet"):
            self.external.append(tag)

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_json = False

    def handle_data(self, data):
        if self.in_json:
            self.payloads.append(data.encode("utf-8"))


class RepairsPackage(unittest.TestCase):
    def test_published_page_is_current_and_self_contained(self):
        page = kit.OUTPUT.read_bytes()
        self.assertEqual(page, kit.package(), "Run python3 scripts/package_repairs.py")
        parser = Page()
        parser.feed(page.decode("utf-8"))
        parser.close()
        self.assertEqual(parser.external, [])
        self.assertEqual(len(parser.payloads), 1)
        payload = parser.payloads[0]
        self.assertIn(sha256(payload).hexdigest().encode("ascii"), page)
        self.assertIn(kit.ENGINE.read_text(encoding="utf-8").encode("utf-8"), page)
        report = json.loads(payload)
        self.assertEqual(report["schema"], "tomo.repairs.v1")
        self.assertEqual(report["evidence"], review_multifile.published())
        raw = (case.ROOT/"cases.json").read_bytes()
        self.assertEqual(report["cases_sha256"], sha256(raw).hexdigest())
        self.assertEqual(list(report["cases"].items()), list(json.loads(raw).items()))
        sources = {f"{version}/{name}.txt": text.encode("utf-8")
                   for version, files in report["sources"].items() for name, text in files.items()}
        self.assertEqual(sources, {name: (case.ROOT/name).read_bytes()
                                   for name in case.PINS if name != "cases.json"})

    def test_changed_bytes_after_replay_stop_packaging(self):
        original = kit.read_file
        for changed in case.PINS:
            def reread(path, limit):
                raw = original(path, limit)
                return raw + b" " if path == case.ROOT/changed else raw

            with self.subTest(changed=changed), patch.object(kit, "read_file", reread):
                with self.assertRaisesRegex(ValueError, "changed fixture during packaging"):
                    kit.package()

    def test_inline_json_cannot_close_the_script(self):
        evidence = {"text": "</ScRiPt>\r\n<!--"}
        with patch.object(review_multifile, "published", return_value=evidence):
            payload = kit.recording()
        self.assertNotIn("<", payload)
        self.assertEqual(json.loads(payload)["evidence"], evidence)

    def test_check_does_not_overwrite_a_stale_file(self):
        with TemporaryDirectory() as tmp, patch.object(kit, "OUTPUT", Path(tmp)/"repairs.html"), \
                patch("sys.argv", ["package_repairs.py", "--check"]), patch("sys.stderr"):
            kit.OUTPUT.write_bytes(b"stale")
            with self.assertRaises(SystemExit) as exc:
                kit.main()
            self.assertEqual(exc.exception.code, 1)
            self.assertEqual(kit.OUTPUT.read_bytes(), b"stale")
