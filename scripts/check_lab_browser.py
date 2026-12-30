"""Offline integration checks for the three embedded labs. Requires Playwright and Chromium."""
import json
from pathlib import Path
import shutil

from playwright.sync_api import sync_playwright

from check_handoff_browser import open_page

ROOT = Path(__file__).resolve().parents[1] / "docs/demo"
LABS = ("repairs", "inspection", "handoff")


def exercise(browser, html, width):
    page, errors = open_page(browser, html, width)

    def select(name, *, initial=False):
        if not initial:
            page.locator(f'button[data-lab="{name}"]').click()
        page.locator("iframe#" + name).wait_for()
        assert page.locator("iframe:visible").count() == 1
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (width, name)
        frame = page.frame_locator("iframe#" + name)
        assert frame.locator("body").evaluate("e => e.scrollWidth <= e.clientWidth"), (width, name)
        return frame

    repairs = select("repairs", initial=True)
    repairs.locator("#app").wait_for()
    assert repairs.locator("#score").inner_text() == "6/8"
    repairs.locator("#reader").press("Space")
    assert repairs.locator("#score").inner_text() == "8/8"
    assert repairs.locator("#observed").inner_text() == "700¢"

    inspection = select("inspection")
    inspection.locator('[data-choice="after"]').click()
    assert inspection.locator("#verdict").text_content() == "Grading allowed"
    inspection.locator('[data-choice="reader_only"]').click()
    inspection.locator('[data-choice="1"]').click()
    assert inspection.locator("#agree").text_content() == "Disagree"
    inspection.locator('[data-choice="both"]').click()
    assert inspection.locator("#agree").text_content() == "Agree"
    assert inspection.locator("#verdict").text_content() == "Grading blocked"

    handoff = select("handoff")
    handoff.locator("#app").wait_for()
    assert handoff.locator("#verdict").inner_text() == "Trace verified"
    handoff.locator('[data-case="duplicate-wake"]').click()
    assert handoff.locator("#verdict").inner_text() == "Edit rejected"

    assert select("repairs").locator("#score").inner_text() == "8/8"
    assert select("inspection").locator('[data-choice="reader_only"]').get_attribute("aria-pressed") == "true"
    assert select("handoff").locator("#verdict").inner_text() == "Edit rejected"

    with page.expect_download() as download:
        page.locator("#manifest").click()
    assert download.value.path().read_bytes() == (ROOT / "lab.manifest.json").read_bytes()
    payload = json.loads(page.locator("#payload").text_content())
    assert not errors, errors
    page.close()
    return payload


def reject_changed(browser, html, encoded):
    # Keep the base64 valid and decoded length constant while changing one byte.
    original = encoded.encode("ascii")
    assert html.count(original) == 1
    changed = (b"A" if original[0] != ord("A") else b"B") + original[1:]
    reject_bundle(browser, html.replace(original, changed, 1))


def reject_bundle(browser, html):
    page, errors = open_page(browser, html, 960)
    page.locator("#error").wait_for()
    assert page.locator("#error").inner_text().strip()
    assert page.locator("iframe").count() == 0
    assert not errors, errors
    page.close()


def main():
    html = (ROOT / "lab.html").read_bytes()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
        for width in (1366, 768, 390, 320):
            payload = exercise(browser, html, width)
            print(f"{width}px passed all three labs, state retention and manifest export", flush=True)
        for name in LABS:
            reject_changed(browser, html, payload[name])
            print(f"Refused altered {name} before mounting any lab", flush=True)
        manifest = (ROOT / "lab.manifest.json").read_bytes()
        assert html.count(manifest) == 1
        reject_bundle(browser, html.replace(manifest, manifest + b" ", 1))
        print("Refused changed manifest before mounting any lab")
        browser.close()


if __name__ == "__main__":
    main()
