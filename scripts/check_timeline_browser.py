"""Check the offline timeline against the repository verifier in Chromium."""
from copy import deepcopy
import json
import shutil

from playwright.sync_api import expect, sync_playwright

from check_handoff_browser import open_page
from test_timeline_review import RECORDING, ROOT, replay

PAGE = ROOT / "docs/demo/timeline.html"


def download(page, selector):
    with page.expect_download() as event:
        page.locator(selector).click()
    return event.value.path()


def exercise(browser, width):
    page, errors = open_page(browser, PAGE.read_text(), width)
    expect(page.locator("#state")).to_have_text("Recording verified")
    expect(page.locator("#seek")).to_have_value("11")
    for step in (49, 87, 231, 306, 325, 11):
        page.locator("#guide").click()
        expect(page.locator("#seek")).to_have_value(str(step))
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (width, step)
    page.locator("#verify").click()
    expect(page.locator("dialog")).to_be_visible()
    page.keyboard.press("Escape")
    page.locator("#prev").click()
    expect(page.locator("#headline")).to_have_text("The capture reply was lost")
    page.locator("#next").click()
    page.locator("#play").click()
    expect(page.locator("#play")).to_have_attribute("aria-label", "Pause timeline")
    page.locator("#play").click()
    for event, score in ((299, 1), (306, 9), (325, 9), (332, 1)):
        page.locator("#jump").select_option(str(event))
        expect(page.locator("#seek")).to_have_value(str(event))
        expect(page.locator("#stats")).to_contain_text(f"{score} / 9")
        expect(page.locator("#compare td.match")).to_have_count(10)
        expect(page.locator("#compare td.bad")).to_have_count(8)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (width, event)
    page.locator("#jump").select_option("87")
    expect(page.locator("#compare code").last).to_contain_text("sum(dict(entries).values())")
    page.locator("#seek").press("End")
    expect(page.locator("#seek")).to_have_value("347")
    expect(page.locator("#next")).to_be_disabled()
    page.locator("#seek").press("Home")
    expect(page.locator("#prev")).to_be_disabled()
    page.locator('[data-jump="11"]:visible').press("Enter")
    expect(page.locator("#headline")).to_have_text("Checkpoint recovered")
    page.locator("summary").click()
    original = json.loads(RECORDING.read_bytes())
    rows = original["positive"] + original["negative"] + original["grade"]
    viewed = page.evaluate("""() => Array.from({length:347},(_,i)=>{
        const input=document.querySelector('#seek');
        input.value=i+1;
        input.dispatchEvent(new Event('input'));
        return JSON.parse(document.querySelector('#raw').textContent);
    })""")
    assert rows == viewed
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if width >= 900:
        assert page.evaluate("""() => {
          const labels=[...document.querySelectorAll('#nodes text')].map(t=>t.getBoundingClientRect());
          return labels.every((a,i)=>labels.slice(i+1).every(b=>
            a.bottom<b.top || b.bottom<a.top || a.right<b.left || b.right<a.left));
        }""")
    for index, event in enumerate((11, 231, 325)):
        page.locator(f'[data-fault="{index}"]').click()
        expect(page.locator("#state")).to_have_text("Simulation rejected")
        expect(page.locator("#reason")).to_contain_text(f"#{event:03}")
        expected = deepcopy(original)
        if index == 0:
            expected["positive"][10]["details"]["inventory_reads"] = 1
        elif index == 1:
            expected["negative"][86]["details"]["files"]["right"]["test"] = "assert retry_total == 50403\n"
        else:
            expected["grade"][36]["details"]["answers"][0] = "50404"
            expect(page.locator("#compare td.bad")).to_have_count(9)
            page.locator("#jump").select_option("306")
            expect(page.locator("#compare td.bad")).to_have_count(8)
        changed = download(page, "#save")
        assert json.loads(changed.read_bytes()) == expected
        rejected = replay(changed)
        assert rejected.returncode == 1 and "Public pool verification failed" in rejected.stderr
        assert download(page, "#original").read_bytes() == RECORDING.read_bytes()
    page.locator("#reset").click()
    expect(page.locator("#state")).to_have_text("Recording verified")
    clean = download(page, "#save")
    assert clean.read_bytes() == RECORDING.read_bytes() and replay(clean).returncode == 0
    assert not errors, errors
    page.close()


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=shutil.which("chromium"))
        for width in (1280, 900, 390, 320):
            exercise(browser, width)
        start, data = PAGE.read_text().split('type="application/octet-stream">')
        corrupt = start + 'type="application/octet-stream">' + ('B' if data[0] == 'A' else 'A') + data[1:]
        page, errors = open_page(browser, corrupt, 900)
        expect(page.locator("#state")).to_contain_text("Cannot verify")
        expect(page.locator("#app")).to_be_hidden()
        expect(page.locator("#save")).to_be_disabled()
        assert not errors, errors
        browser.close()
    print("All 347 events, guided tour, both grading orders, three exported faults, original replay and corrupt input checked.")


if __name__ == "__main__":
    main()
