"""Real-browser acceptance for the shared shell, dossier charts and one-click sample.

Run it beside ui_smoke.py. It starts its own loopback server on a new index.
"""
import os
from pathlib import Path
import re
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import VisionServer  # noqa: E402
from store import DEMO_ADDRESS, Store, TREASURY  # noqa: E402

PAGES = ("/", "/dossier", "/dossier?address=bad", "/watch/", "/replay/", "/replay/atlas.html")


def luminance(color):
    channels = [int(v) / 255 for v in re.findall(r"\d+", color)[:3]]
    linear = [c / 12.92 if c <= .03928 else ((c + .055) / 1.055) ** 2.4 for c in channels]
    return sum(a * b for a, b in zip((.2126, .7152, .0722), linear))


def check_contrast(page, selector, minimum=4.5):
    """Compare each visible text color with the nearest solid background."""
    pairs = page.evaluate("""selector => [...document.querySelectorAll(selector)].filter(e => e.offsetParent && e.textContent.trim()).map(e => {
        let box = e;
        while (box.parentElement && getComputedStyle(box).backgroundColor === 'rgba(0, 0, 0, 0)') box = box.parentElement;
        const ground = getComputedStyle(box).backgroundColor;
        return [getComputedStyle(e).color, ground === 'rgba(0, 0, 0, 0)' ? getComputedStyle(document.documentElement).backgroundColor : ground, e.textContent.trim().slice(0, 40)];
    })""", selector)
    assert pairs, "Nothing to compare: " + selector
    for text, ground, sample in pairs:
        light, dark = sorted((luminance(text), luminance(ground)), reverse=True)
        ratio = (light + .05) / (dark + .05)
        assert ratio >= minimum, f"{page.url}: {sample!r} has contrast {ratio:.2f} ({text} on {ground})"


def exercise(page, expect, base):
    # An address search names the address, shows the direction and links onward.
    page.goto(base)
    expect(page.locator("#address-panel")).to_be_hidden()
    page.goto(base + "/?q=" + DEMO_ADDRESS)
    expect(page.locator("#address-name")).to_have_text("Atlas sample wallet")
    first = page.locator("#event-rows tr").first
    expect(first).to_contain_text("7.25 UNIT")
    expect(first.locator(".flow-out")).to_have_text("Out")
    expect(page.locator("#event-rows tr").nth(1).locator(".flow-in")).to_have_text("In")
    page.locator("#event-rows .party").filter(has_text="Sample treasury").first.click()
    expect(page.locator("#address-value")).to_have_text(TREASURY)
    expect(page.locator("#event-rows tr")).to_have_count(3)

    # Switching views on a linked search keeps the results.
    page.goto(base + "/?q=" + DEMO_ADDRESS)
    page.get_by_role("link", name="Label directory").click()
    page.get_by_role("link", name="Chain explorer").click()
    expect(page.locator("#query")).to_have_value(DEMO_ADDRESS)
    expect(page.locator("#event-rows tr")).to_have_count(6)
    page.locator("#event-rows .party").filter(has_text="Sample treasury").first.click()
    expect(page.locator("#address-value")).to_have_text(TREASURY)

    # The dossier opens in scope, and every drilldown keeps that scope.
    page.locator("#open-dossier").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Address flow dossier")
    expect(page.locator('input[name="address"]')).to_have_value(TREASURY)
    expect(page.locator(".asset-panel")).to_have_count(2)
    expect(page.locator(".flow svg").first).to_be_visible()
    page.get_by_role("link", name="Unit token (UNIT)").first.click()
    expect(page.locator(".asset-panel")).to_have_count(1)
    expect(page.locator(".chips")).to_contain_text("All assets")
    page.get_by_role("link", name="All assets").click()
    expect(page.locator(".asset-panel")).to_have_count(2)
    page.locator('input[name="address"]').fill("not an address")
    page.get_by_role("button", name="Build dossier").click()
    expect(page.get_by_role("alert")).to_contain_text("Your entries are kept")
    expect(page.locator('input[name="address"]')).to_have_value("not an address")

    # One click builds a complete investigation on the fictional sample.
    page.get_by_role("link", name="Watch investigations").click()
    page.locator("#sample-setup").click()
    expect(page.locator("#message")).to_contain_text("Sample ready")
    expect(page.locator("#progress")).to_have_text("8 / 8")
    expect(page.locator("#alerts > li")).to_have_count(4)
    expect(page.locator("#alerts")).to_contain_text("0.125 ETH (125000000000000000 raw)")
    expect(page.locator("#first-run")).to_be_hidden()
    page.locator("#min-raw").fill("2500000000000000000")
    expect(page.locator("#min-hint")).to_have_text("Minimum: 2.5 ETH (2500000000000000000 raw)")

    # Without labels the page still lists its alerts, in raw units.
    page.route("**/api/labels", lambda route: route.fulfill(status=500, json={"error": "Fixture directory paused."}))
    page.reload()
    expect(page.locator("#alerts > li")).to_have_count(4)
    expect(page.locator("#alerts")).to_contain_text("12000000 raw")
    page.unroute("**/api/labels")

    # A link from another page prefills a live watch and saves nothing.
    page.goto(base + "/watch/?source=rpc&address=" + TREASURY)
    expect(page.locator("#watch-address")).to_have_value(TREASURY)
    expect(page.locator("#watch-source")).to_have_value("rpc")
    expect(page.locator("#watches option")).to_have_count(1)

    # The report pages lead back to the workbench when it serves them.
    page.goto(base + "/replay/")
    page.get_by_role("link", name="Workbench", exact=True).click()
    expect(page.locator("#explore-title")).to_be_visible()

    for scheme in ("light", "dark"):
        page.emulate_media(color_scheme=scheme)
        for path in ("/?q=" + DEMO_ADDRESS, "/dossier", "/watch/"):
            page.goto(base + path)
            expect(page.locator("body")).not_to_contain_text("Reading the local index")
            check_contrast(page, "h1, h2, h3, p, label, a, button:enabled, td, th, dt, dd, small, summary, .pill, option")
    for width in (1440, 1000, 768, 390, 320):
        page.set_viewport_size({"width": width, "height": 800})
        for path in PAGES:
            page.goto(base + path)
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"Overflow: {path}, {width}px"


def main():
    from playwright.sync_api import expect, sync_playwright
    with tempfile.TemporaryDirectory(prefix="vision-shell-") as folder, sync_playwright() as playwright:
        server = VisionServer(0, Store(Path(folder) / "test.sqlite3"))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        browser = playwright.chromium.launch(executable_path=os.getenv("VISION_TEST_CHROMIUM"))
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.set_default_timeout(10000)
            problems = []
            page.on("pageerror", lambda error: problems.append(str(error)))
            page.on("response", lambda r: problems.append(f"{r.status} {r.url}") if r.status == 404 else None)
            exercise(page, expect, f"http://127.0.0.1:{server.server_port}")
            assert not problems, problems
        finally:
            browser.close()
            server.shutdown()
            thread.join()
            server.server_close()
    print("PASS: shared navigation, address panel, dossier charts and errors, one-click sample, contrast in both themes and five widths.")


if __name__ == "__main__":
    main()
