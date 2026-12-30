"""Keep the published handoff page tied to the recording and its verifier."""
from html.parser import HTMLParser
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch

import delayed_review
import package_handoff as kit


class InlineScripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.data = []
        self.json_script = False
        self.external = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "script":
            self.json_script = values.get("type") == "application/json"
        if "src" in values or (tag == "link" and values.get("rel") == "stylesheet"):
            self.external.append(tag)

    def handle_endtag(self, tag):
        if tag == "script":
            self.json_script = False

    def handle_data(self, data):
        if self.json_script:
            self.data.append(data.encode("utf-8"))


class HandoffPackage(unittest.TestCase):
    def test_published_page_is_current_and_self_contained(self):
        page = kit.OUTPUT.read_bytes()
        self.assertEqual(page, kit.package(), "Run python3 scripts/package_handoff.py")
        scripts = InlineScripts()
        scripts.feed(page.decode("utf-8"))
        scripts.close()
        self.assertEqual(scripts.data, [(delayed_review.ROOT/"delayed.json").read_bytes()])
        self.assertEqual(scripts.external, [])
        self.assertIn(delayed_review.PIN.encode("ascii"), page)
        self.assertIn(kit.ENGINE.read_text(encoding="utf-8").encode("utf-8"), page)

    def test_all_edits_must_be_rejected(self):
        with patch.object(delayed_review, "challenge", wraps=delayed_review.challenge) as challenge:
            kit.package()
        report = delayed_review.recording()
        self.assertEqual(challenge.call_args_list, [call(report, case) for case in delayed_review.CHALLENGES])
        with patch.object(delayed_review, "challenge", return_value={"rejected": False}):
            with self.assertRaisesRegex(ValueError, "verifier to reject"):
                kit.package()

    def test_source_change_during_validation_stops_packaging(self):
        report = delayed_review.recording()
        with TemporaryDirectory() as tmp, patch.object(delayed_review, "ROOT", Path(tmp)), \
                patch.object(delayed_review, "recording", return_value=report):
            (Path(tmp)/"delayed.json").write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "changed recording during packaging"):
                kit.package()

    def test_check_does_not_overwrite_a_stale_file(self):
        with TemporaryDirectory() as tmp, patch.object(kit, "OUTPUT", Path(tmp)/"handoff.html"), \
                patch("sys.argv", ["package_handoff.py", "--check"]), patch("sys.stderr"):
            kit.OUTPUT.write_bytes(b"stale")
            with self.assertRaises(SystemExit) as exc:
                kit.main()
            self.assertEqual(exc.exception.code, 1)
            self.assertEqual(kit.OUTPUT.read_bytes(), b"stale")
