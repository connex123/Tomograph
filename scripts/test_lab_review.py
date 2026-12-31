"""Keep the offline lab and its manifest in lockstep with the four reviewed pages."""
from base64 import b64decode
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import package_lab as lab

ROOT = Path(__file__).resolve().parents[1]
PAGES = {
    "repairs": "docs/runs/multifile/repairs.html",
    "inspection": "docs/runs/multifile/twice/inspect.html",
    "ledger": "docs/runs/siblings/ledger.html",
    "handoff": "docs/runs/siblings/identity/handoff.html",
}


class LabPage(HTMLParser):
    def __init__(self):
        super().__init__()
        self.blocks = {}
        self.external = []
        self.current = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if "src" in attrs or (tag == "link" and attrs.get("rel") == "stylesheet"):
            self.external.append(tag)
        if tag == "script" and attrs.get("type") == "application/json":
            self.current = attrs["id"]
            self.blocks.setdefault(self.current, []).append("")

    def handle_endtag(self, tag):
        if tag == "script":
            self.current = None

    def handle_data(self, data):
        if self.current is not None:
            self.blocks[self.current][-1] += data


class LabReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html, cls.manifest = lab.package()

    def test_reproducible_published_files(self):
        self.assertEqual(lab.OUTPUT, ROOT/"docs/demo/lab.html")
        self.assertEqual(lab.MANIFEST, ROOT/"docs/demo/lab.manifest.json")
        expected = self.html, self.manifest
        self.assertEqual(expected, lab.package())
        self.assertEqual(expected, (lab.OUTPUT.read_bytes(), lab.MANIFEST.read_bytes()),
                         "Run python3 scripts/package_lab.py")

    def test_embedded_pages_are_exact_and_manifest_matches(self):
        parser = LabPage()
        parser.feed(self.html.decode("utf-8"))
        parser.close()
        self.assertEqual(parser.external, [])
        self.assertEqual(parser.blocks["inventory"], [self.manifest.decode("utf-8")])
        self.assertEqual(len(parser.blocks["payload"]), 1)
        payload = json.loads(parser.blocks["payload"][0])
        self.assertEqual(payload.keys(), PAGES.keys())
        pages = {}
        for name, path in PAGES.items():
            with self.subTest(name=name):
                raw = (ROOT/path).read_bytes()
                self.assertEqual(b64decode(payload[name], validate=True), raw)
                pages[name] = dict(path=path, bytes=len(raw), sha256=sha256(raw).hexdigest())
        self.assertEqual(json.loads(self.manifest), dict(schema="tomo.lab.v1", pages=pages))

    def test_changed_ledger_requires_review(self):
        with TemporaryDirectory() as tmp:
            changed = Path(tmp) / "ledger.html"
            changed.write_bytes(lab.LEDGER.read_bytes() + b" ")
            with patch.object(lab, "LEDGER", changed), self.assertRaisesRegex(ValueError, "viewer changed"):
                lab.ledger_page()

    def test_rejects_stale_ledger_results(self):
        run = lab.e1_prefix.run(1000)
        run["branches_sha256"]["replay"]["B"] = "0" * 64
        with patch.object(lab.e1_prefix, "run", return_value=run), self.assertRaisesRegex(ValueError, "SQLite"):
            lab.ledger_page()

    def test_check_rejects_either_stale_file_without_writing(self):
        with TemporaryDirectory() as tmp, patch.object(lab, "OUTPUT", Path(tmp)/"lab.html"), \
                patch.object(lab, "MANIFEST", Path(tmp)/"lab.manifest.json"), \
                patch("sys.argv", ["package_lab.py", "--check"]), patch("sys.stderr"):
            for stale in (lab.OUTPUT, lab.MANIFEST):
                with self.subTest(stale=stale.name):
                    lab.OUTPUT.write_bytes(self.html)
                    lab.MANIFEST.write_bytes(self.manifest)
                    stale.write_bytes(stale.read_bytes() + b" ")
                    before = lab.OUTPUT.read_bytes(), lab.MANIFEST.read_bytes()
                    with self.assertRaises(SystemExit) as exc:
                        lab.main()
                    self.assertEqual(exc.exception.code, 1)
                    self.assertEqual((lab.OUTPUT.read_bytes(), lab.MANIFEST.read_bytes()), before)
