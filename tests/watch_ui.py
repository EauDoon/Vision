"""Real-browser acceptance for a persistent synthetic watch and its investigation."""
import json
from pathlib import Path
import subprocess
import sys


def exercise_watch(page, expect, base, root):
    page.goto(base)
    page.get_by_role("link", name="Watch investigations").click()
    page.get_by_label("Watch name", exact=True).first.fill("Treasury sample")
    page.get_by_role("button", name="Save watch").click()
    expect(page.locator("#watch-heading")).to_have_text("Treasury sample")
    expect(page.locator("#progress")).to_have_text("0 / 8")
    page.locator("#rule-name").fill("Incoming ETH")
    page.get_by_role("button", name="Save rule").click()
    expect(page.locator("#rules")).to_contain_text("Incoming ETH")
    page.get_by_role("button", name="Collect next window").click()
    expect(page.locator("#progress")).to_have_text("4 / 8")
    expect(page.locator("#alerts")).to_contain_text("Incoming ETH · new")
    page.locator("#alerts summary").first.click()
    page.get_by_label("New case title").fill("Treasury review")
    page.get_by_role("button", name="Open case", exact=True).click()
    expect(page.locator("#case-heading")).to_contain_text("Treasury review")
    page.get_by_role("button", name="Collect next window").click()
    expect(page.locator("#progress")).to_have_text("8 / 8")
    expect(page.locator("#alerts > li")).to_have_count(2)
    page.locator("#alerts summary").first.click()
    page.get_by_role("button", name="Attach to selected case", exact=False).click()
    expect(page.locator("#case-meta")).to_contain_text("2 linked alert")
    page.locator("#seek-start").fill("1100007")
    page.locator("#seek-end").fill("1100007")
    page.get_by_role("button", name="Replay saved blocks").click()
    expect(page.locator("#replay-output")).to_contain_text("1 of 1 blocks observed · 0 saved events")
    page.locator("#case-note").fill("Verified both incoming fixture records.")
    page.get_by_role("button", name="Add note").click()
    expect(page.locator("#history")).to_contain_text("Verified both incoming fixture records.")
    page.get_by_role("button", name="Close case").click()
    expect(page.get_by_role("button", name="Reopen case")).to_be_visible()
    page.reload()
    expect(page.locator("#case-heading")).to_contain_text("Treasury review")
    expect(page.locator("#watch-state")).to_have_text("complete")
    with page.expect_download() as downloaded:
        page.get_by_role("link", name="Download case packet").click()
    path = Path(downloaded.value.path())
    case = json.loads(path.read_text())["case"]
    assert case["status"] == "closed" and len(case["alerts"]) == 2
    subprocess.run([sys.executable, str(root / "watch_cases.py"), "--verify", str(path)], check=True)
    page.get_by_role("button", name="Reopen case").click()
    expect(page.locator("#history")).to_contain_text("reopened")
    page.locator("#selected summary").first.click()
    page.get_by_role("button", name="Archive watch").click()
    expect(page.locator("#watch-state")).to_have_text("Archived")
    page.get_by_role("button", name="Restore watch").click()
    expect(page.locator("#watch-state")).to_have_text("complete")
    for width in (1440, 768, 390, 320):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"Watch page overflow at {width}px"
