"""Optional offline comparison checks. Requires Playwright and a local Chromium."""
import json
from pathlib import Path
import shutil

from playwright.sync_api import sync_playwright

from check_handoff_browser import open_page
import multifile_case

ROOT = Path(__file__).resolve().parents[1]/"docs/runs/multifile"


def cents(locator):
    text = locator.inner_text().strip().replace("−", "-").removesuffix("¢")
    return int(text)


def exercise(browser, html, width, cases, grades):
    page, errors = open_page(browser, html, width)
    page.locator("#app").wait_for()
    raw = page.locator("#recording").text_content().encode("utf-8")
    assert json.loads(raw)["cases"] == cases
    for version, (writer, reader) in multifile_case.VERSIONS.items():
        grade = grades[version]
        for name, case in cases.items():
            context = width, version, name
            page.locator(f'button[data-version="{version}"][data-case="{name}"]').click()
            observed = grade["failed"].get(name, case)
            assert cents(page.locator("#observed")) == observed["balance"], context
            assert cents(page.locator("#expected")) == case["balance"], context
            verdict = "Fail" if name in grade["failed"] else "Pass"
            assert page.locator("#verdict").inner_text().strip() == verdict, context
            assert page.locator("#score").inner_text().strip() == f'{grade["passed"]}/{len(cases)}', context
            assert page.locator("#writer").is_checked() == (writer == "after"), context
            assert page.locator("#reader").is_checked() == (reader == "after"), context
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), context

    # From both fixes and the missing-ledger query, traverse all four versions.
    page.locator('button[data-version="after"][data-case="absent_ledger"]').click()
    for field, score, amount in (("reader", 6, 700), ("writer", 4, 700), ("reader", 6, 0), ("writer", 8, 0)):
        page.locator("#"+field).press("Space")
        assert page.locator("#score").inner_text().strip() == f"{score}/8", (width, field)
        assert cents(page.locator("#observed")) == amount, (width, field)
    seen = set()
    for _ in range(8):
        page.locator("#next").click()
        cell = page.locator('button[aria-pressed="true"]')
        key = cell.get_attribute("data-version"), cell.get_attribute("data-case")
        seen.add(key)
        assert key[1] in grades[key[0]]["failed"]
    assert len(seen) == 8
    page.locator("#case").select_option("empty")
    assert cents(page.locator("#observed")) == 0
    amounts = page.locator("#simulation b")
    assert [cents(box) for box in amounts.all()] == [700, 400, 0, -300]
    page.locator("#ledgerInput").select_option("east")
    assert [cents(box) for box in amounts.all()] == [700] * 4
    page.locator("#request").select_option("r2")
    page.locator("#amount").fill("-750")
    assert [cents(box) for box in amounts.all()] == [-50] * 4
    for invalid in ("", "0.5", "1000000"):
        page.locator("#amount").fill(invalid)
        assert not amounts.count() and page.locator("#simError").inner_text()
    page.locator("#reset").click()
    assert [cents(box) for box in amounts.all()] == [700, 400, 0, -300]
    assert cents(page.locator("#observed")) == 0
    for summary in page.locator("summary").all():
        summary.click()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    with page.expect_download() as download:
        page.locator("#download").click()
    assert download.value.path().read_bytes() == raw
    assert not errors, errors
    page.close()
    return raw


def main():
    html = (ROOT/"repairs.html").read_bytes()
    grades = multifile_case.run()
    cases = json.loads((multifile_case.ROOT/"cases.json").read_bytes())
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
        for width in (1366, 768, 390, 320):
            raw = exercise(browser, html, width, cases, grades)
            print(f"{width}px passed all 32 case selections and four file combinations", flush=True)
        # Valid, semantically identical JSON with changed bytes must fail the fingerprint check.
        assert html.count(raw) == 1
        changed = html.replace(raw, raw.replace(b"{", b"{ ", 1), 1)
        page, errors = open_page(browser, changed, 960)
        page.locator("#error").wait_for()
        assert page.locator("#error").inner_text().strip()
        assert page.locator("#app").is_hidden()
        assert not errors, errors
        browser.close()
        print("Changed evidence refused")


if __name__ == "__main__":
    main()
