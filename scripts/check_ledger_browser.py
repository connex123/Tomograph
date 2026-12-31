"""Check the standalone file offline against SQLite. Requires Chromium and Playwright."""
from pathlib import Path
import shutil

from playwright.sync_api import expect, sync_playwright

import e1_prefix

from check_handoff_browser import open_page

HTML = (Path(__file__).resolve().parents[1]/"docs/runs/siblings/ledger.html").read_text()


def exercise(browser, width, hashes):
    page, errors = open_page(browser, HTML, width)
    page.locator("summary").click()
    for mode, bad, balances in [
        (0, [], ["$76.29", "$83.29", "$73.29"]),
        (1, ["Guest B"], ["$76.29", "$83.29", "$73.30"]),
        (2, ["Parent"], ["$83.29", "$83.29", "$73.29"]),
        (0, [], ["$76.29", "$83.29", "$73.29"]),
    ]:
        page.locator("button").nth(mode).press("Enter")
        expect(page.locator("aside")).to_contain_text(f"{3-len(bad)} of 3 match")
        assert page.locator("article.bad .tag").all_text_contents() == bad
        assert page.locator("article strong").all_text_contents() == balances
        values = page.locator("#hashes code").all_text_contents()
        assert values[::2] == hashes
        if not bad:
            assert values[1::2] == hashes
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors, errors
    page.close()


if __name__ == "__main__":
    replay = e1_prefix.run(1000)
    branches = replay["branches_sha256"]["backup"]
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
        for width in (320, 390, 700, 1280):
            exercise(browser, width, [replay["prefix_sha256"], branches["A"], branches["B"]])
            print(width, "passed")
        browser.close()
