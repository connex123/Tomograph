"""Offline integration checks for all embedded labs. Requires Playwright and Chromium."""
from hashlib import sha256
import json
from pathlib import Path
import shutil
import struct

from playwright.sync_api import expect, sync_playwright

import e1_prefix
from check_handoff_browser import open_page

ROOT = Path(__file__).resolve().parents[1] / "docs/demo"
LABS = ("repairs", "inspection", "handoff", "ledger")


def check_ledger(frame):
    replay = e1_prefix.run(1000)
    branches = replay["branches_sha256"]["backup"]
    parent, a, b = replay["prefix_sha256"], branches["A"], branches["B"]
    original = [parent, a, b]
    # Independently compute the changed posting, so a generic mismatch won't pass.
    edited = sha256()
    for row in e1_prefix.entries(1000):
        edited.update(struct.pack(">qqq", *row))
    edited.update(struct.pack(">qqq", 1001, 42, -299))

    frame.locator("summary").click()
    for mode, bad, balances, hashes in [
        (0, [], ["$76.29", "$83.29", "$73.29"], original),
        (1, ["Guest B"], ["$76.29", "$83.29", "$73.30"], [parent, a, edited.hexdigest()]),
        (2, ["Parent"], ["$83.29", "$83.29", "$73.29"], [a, a, b]),
    ]:
        if mode:
            frame.locator("button").nth(mode).press("Enter")
        expect(frame.locator("aside")).to_contain_text(f"{3-len(bad)} of 3 match")
        assert frame.locator("article.bad .tag").all_text_contents() == bad
        assert frame.locator("article strong").all_text_contents() == balances
        values = frame.locator("#hashes code").all_text_contents()
        assert values[::2] == original and values[1::2] == hashes
        assert frame.locator("body").evaluate("e => e.scrollWidth <= e.clientWidth")


def exercise(browser, html, width):
    page, errors = open_page(browser, html, width)

    def select(name, *, initial=False):
        if not initial:
            page.locator(f'button[data-lab="{name}"]').click()
        page.locator("iframe#" + name).wait_for()
        assert page.locator("iframe:visible").count() == 1
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (width, name)
        source = "Local replay" if name == "ledger" else "Recorded run"
        assert page.locator("#tip").inner_text().startswith(source)
        frame = page.frame_locator("iframe#" + name)
        assert frame.locator("body").evaluate("e => e.scrollWidth <= e.clientWidth"), (width, name)
        return frame

    repairs = select("repairs", initial=True)
    assert page.locator("#state").text_content() == f"{len(LABS)}/{len(LABS)} page hashes matched"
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

    check_ledger(select("ledger"))
    assert select("repairs").locator("#score").inner_text() == "8/8"
    assert select("inspection").locator('[data-choice="reader_only"]').get_attribute("aria-pressed") == "true"
    assert select("handoff").locator("#verdict").inner_text() == "Edit rejected"
    ledger = select("ledger")
    assert ledger.locator("article.bad .tag").all_text_contents() == ["Parent"]
    assert ledger.locator("details").get_attribute("open") is not None
    ledger.locator("button").first.click()
    expect(ledger.locator("aside")).to_contain_text("3 of 3 match")
    assert not ledger.locator("article.bad").count()

    with page.expect_download() as download:
        page.locator("#manifest").click()
    assert download.value.path().read_bytes() == (ROOT / "lab.manifest.json").read_bytes()
    payload = json.loads(page.locator("#payload").text_content())
    assert set(payload) == set(LABS)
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
            print(f"{width}px passed all {len(LABS)} labs, state retention and manifest export", flush=True)
        for name in LABS:
            reject_changed(browser, html, payload[name])
            print(f"Refused altered {name} before mounting any lab", flush=True)
        reject_bundle(browser, html.replace(b'data-lab="ledger"', b'data-lab="repairs"', 1))
        manifest = (ROOT / "lab.manifest.json").read_bytes()
        assert html.count(manifest) == 1
        reject_bundle(browser, html.replace(manifest, manifest + b" ", 1))
        print("Refused changed manifest before mounting any lab")
        browser.close()


if __name__ == "__main__":
    main()
