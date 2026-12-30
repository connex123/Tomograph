"""Optional offline Chromium smoke test. Requires Playwright and a local chromium."""
from pathlib import Path
import shutil

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]/"docs/runs/siblings/identity"
URL = "https://offline.test/"


def open_page(browser, html, width):
    page = browser.new_page(viewport=dict(width=width, height=860), offline=True)
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("request", lambda req: errors.append(req.url) if req.url != URL else None)
    # Serve the local bytes directly in a secure context with networking disabled.
    page.route(URL, lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=html))
    page.goto(URL)
    return page, errors


def exercise(browser, html, width):
    page, errors = open_page(browser, html, width)
    for case in ("original", "duplicate-wake", "busy-read", "early-release"):
        page.locator(f'[data-case="{case}"]').click()
        expected = "Trace verified" if case == "original" else "Edit rejected"
        assert page.locator("#verdict").inner_text() == expected
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (width, case)
        if case != "original":
            assert page.locator("#reason").inner_text()
    # Download always retains the unedited evidence, even during a challenge.
    with page.expect_download() as download:
        page.locator("#download").click()
    assert download.value.path().read_bytes() == (ROOT/"delayed.json").read_bytes()
    page.locator("#reset").click()
    assert page.locator("#action").inner_text() == "vx machine wake"
    for index, count in enumerate((1, 16, 0, 15)):
        page.locator("#person").select_option(str(index))
        rows = page.locator("#calls button")
        assert rows.count() == count
        for j in range(count):
            rows.nth(j).click()
            assert rows.nth(j).get_attribute("aria-pressed") == "true"
    page.locator("#prev").click()
    page.locator("#next").click()
    page.locator("#seek").press("Home")
    page.locator("#play").click()
    page.wait_for_function("Number(document.querySelector('#seek').value) > 0")
    page.locator("#play").click()
    page.locator("#seek").press("End")
    assert page.locator("#action").inner_text() == "Recovery complete"
    assert not errors, errors
    page.close()


def main():
    html = (ROOT/"handoff.html").read_bytes()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
        for width in (1366, 768, 390, 320):
            exercise(browser, html, width)
            print(f"{width}px passed")
        changed = html.replace(b"tomo.delayed.v1", b"tomo.changed.v1", 1)
        page, errors = open_page(browser, changed, 960)
        page.locator("#error").wait_for()
        assert "mismatch" in page.locator("#error").inner_text()
        assert page.locator("#app").is_hidden() and page.locator("#download").is_disabled()
        assert not errors, errors
        browser.close()
        print("Changed recording refused")


if __name__ == "__main__":
    main()
