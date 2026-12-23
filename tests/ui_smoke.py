"""Optional real-browser test. Run from repository root: python tests/ui_smoke.py.

Uses a temporary SQLite database and a loopback server with RPC explicitly disabled.
Never reads the operator's database or calls a live RPC. See docs/UI-TESTS.md.
"""
from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]


def exercise_index_states(page, expect, base):
    """Use only the local fixture and intercepted responses for transient states."""
    sample = page.request.get(base + "/api/status").json()["demo_address"]
    page.locator("#load-demo").click()
    expect(page.locator("#source-mix")).to_have_text("6 fictional")
    export = page.locator("#export-search")
    expect(export).to_be_enabled()

    page.locator("#query").fill("fixture-pending")
    expect(export).to_be_disabled()
    held = []
    pending_url = "**/api/search?q=fixture-pending"
    def hold(route):
        held.append(route)
    page.route(pending_url, hold)
    with page.expect_request(lambda request: request.url.endswith("q=fixture-pending")):
        page.locator("#query").press("Enter")
    expect(page.locator("#result-count")).to_have_text("Searching…")
    expect(page.locator("#event-rows tr")).to_have_count(0)
    expect(export).to_be_hidden()
    expect(page.locator("#no-events")).to_be_hidden()
    held[0].fulfill(status=503, json={"error": "Fixture index paused."})
    expect(page.locator("#result-count")).to_have_text("Search unavailable")
    expect(page.locator("#coverage")).to_contain_text("Fixture index paused.")
    expect(export).to_be_hidden()
    page.unroute(pending_url, hold)

    # Model one indexed chain observation sharing a fictional address. All values
    # originate in the synthetic fixture; no RPC or external address is queried.
    preview = page.request.get(base + "/api/search?q=" + sample).json()
    mixed = copy.deepcopy(preview)
    mixed["events"] = mixed["events"][:2]
    mixed["events"][1]["dataset"] = "live"
    url = "**/api/search?q=" + sample
    page.route(url, lambda route: route.fulfill(json=mixed))
    page.locator("#load-demo").click()
    expect(page.locator("#source-mix")).to_have_text("1 fictional · 1 live")
    expect(page.locator("#coverage")).to_contain_text("fictional sample address")
    expect(page.locator("#event-rows")).to_contain_text("Live")

    # The export endpoint sees the original fixture, unlike the displayed result.
    downloads = []
    page.on("download", lambda item: downloads.append(item))
    export.click()
    expect(page.locator("#export-help")).to_contain_text("index changed")
    expect(export).to_be_disabled()
    assert not downloads
    page.unroute(url)
    page.locator("#query").fill("")
    page.locator("#query").press("Enter")
    expect(page.locator("#source-mix")).to_have_text("6 fictional")
    with page.expect_download() as downloaded:
        export.click()
    data = json.loads(Path(downloaded.value.path()).read_text())
    assert data["query"] == ""
    assert data["snapshot"] == page.request.get(base + "/api/search?q=").json()

    expect(page.locator("#ledger-peer")).to_be_hidden()
    page.locator("#filter-panel summary").click()
    page.locator("#ledger-source").select_option("live")
    expect(page.locator("#no-events")).to_be_visible()
    # Shorten only the first page. The next page and export use the actual local index.
    scoped = base + "/api/search?q=&dataset=synthetic"
    first = page.request.get(scoped).json()
    first.update(events=first["events"][:1], truncated=True, next_after="synthetic:" + first["events"][0]["id"])
    page.route(scoped, lambda route: route.fulfill(json=first))
    page.locator("#ledger-source").select_option("synthetic")
    expect(page.locator("#event-rows tr")).to_have_count(1)
    page.route(re.compile(r"/api/search[?].*after="), lambda route: route.fulfill(
        status=503, json={"error": "Fixture page interrupted."}), times=1)
    page.locator("#next-page").click()
    retry = page.locator("#retry-search")
    expect(retry).to_have_text("Retry page 2")
    expect(retry).to_be_visible()
    expect(export).to_be_hidden()
    page.locator("#ledger-start").fill("1100002")
    expect(retry).to_be_hidden()
    page.locator("#ledger-start").fill("")
    retry.click()
    expect(retry).to_be_hidden()
    expect(page.locator("#result-count")).to_contain_text("Page 2")
    expect(page.locator("#event-rows tr")).to_have_count(5)
    with page.expect_download() as older:
        export.click()
    snapshot = json.loads(Path(older.value.path()).read_text())["snapshot"]
    assert snapshot["after"] == first["next_after"] and snapshot["dataset"] == "synthetic"
    assert len(snapshot["events"]) == 5
    page.locator("#previous-page").click()
    expect(page.locator("#event-rows tr")).to_have_count(1)
    page.unroute(scoped)
    page.locator("#ledger-source").select_option("")
    expect(page.locator("#event-rows tr")).to_have_count(6)

    page.locator("#load-demo").click()
    expect(page.locator("#event-rows tr")).to_have_count(6)
    page.locator("#ledger-start").fill("1100002")
    page.locator("#ledger-end").fill("1100004")
    page.locator("#ledger-direction").select_option("in")
    expect(export).to_be_disabled()
    page.get_by_role("button", name="Apply filters", exact=True).click()
    expect(page.locator("#event-rows tr")).to_have_count(1)
    with page.expect_download() as filtered:
        export.click()
    selected = json.loads(Path(filtered.value.path()).read_text())["snapshot"]
    assert selected["direction"] == "in" and selected["events"][0]["block_number"] == 1100003
    page.locator("#ledger-reset").click()
    expect(page.locator("#event-rows tr")).to_have_count(6)

    page.locator("#ledger-since").fill("2025-03-17T09:30:00Z")
    page.get_by_role("button", name="Apply filters", exact=True).click()
    expect(page.locator("#no-events")).to_contain_text("Clear filters")
    page.locator("#ledger-since").fill("2025-03-12T09:30:00Z")
    page.locator("#ledger-until").fill("2025-03-15T09:30:00Z")
    page.get_by_role("button", name="Apply filters", exact=True).click()
    expect(page.locator("#event-rows tr")).to_have_count(3)
    page.locator("#ledger-reset").click()
    expect(page.locator("#event-rows tr")).to_have_count(6)
    # Order applies at once, unlike the typed filters.
    page.locator("#ledger-order").select_option("oldest")
    expect(page.locator("#event-rows tr").first).to_contain_text("11 Mar 2025")
    expect(page.locator("#event-rows tr")).to_have_count(6)
    with page.expect_download() as chronological:
        export.click()
    ordered = json.loads(Path(chronological.value.path()).read_text())["snapshot"]
    assert ordered["order"] == "oldest"
    assert [row["block_number"] for row in ordered["events"]] == list(range(1100001, 1100007))
    page.locator("#ledger-order").select_option("largest")
    expect(page.locator("#ledger-asset")).to_be_focused()
    expect(page.locator("#export-help")).to_contain_text("compares one asset")
    page.locator("#ledger-asset").fill("native")
    expect(page.locator("#filter-count")).to_have_text("1")
    page.get_by_role("button", name="Apply filters", exact=True).click()
    expect(page.locator("#event-rows tr")).to_have_count(3)
    with page.expect_download() as ranked:
        export.click()
    ranked_view = json.loads(Path(ranked.value.path()).read_text())["snapshot"]
    assert [row["block_number"] for row in ranked_view["events"]] == [1100001, 1100002, 1100005]
    page.locator("#ledger-reset").click()
    expect(page.locator("#event-rows tr")).to_have_count(6)
    page.locator("#ledger-peer").fill("0x" + "33" * 20)
    expect(export).to_be_disabled()
    page.get_by_role("button", name="Apply filters", exact=True).click()
    expect(page.locator("#event-rows tr")).to_have_count(3)
    page.locator("#ledger-asset").fill("0x" + "44" * 20)
    page.locator("#ledger-min_raw").fill("7250000")
    page.locator("#ledger-max_raw").fill("12000000")
    page.get_by_role("button", name="Apply filters", exact=True).click()
    expect(page.locator("#event-rows tr")).to_have_count(1)
    with page.expect_download() as scoped_export:
        export.click()
    view = json.loads(Path(scoped_export.value.path()).read_text())["snapshot"]
    assert view["events"][0]["block_number"] == 1100006 and view["min_raw"] == "7250000"
    page.locator("#ledger-reset").click()
    expect(page.locator("#event-rows tr")).to_have_count(6)

    # A provider-availability fixture enables the normal import button. The
    # actual loopback server still has RPC off and returns its real 503 response.
    status = page.request.get(base + "/api/status").json()
    status["rpc_configured"] = True
    page.route("**/api/status", lambda route: route.fulfill(json=status))
    page.reload()
    page.locator("#jump-import").focus()
    page.keyboard.press("Enter")
    expect(page.locator("#crawl-address")).to_be_focused()
    page.locator("#crawl-address").fill(sample)
    page.locator("#crawl-button").click()
    expect(page.locator("#crawl-result")).to_contain_text("No provider configured")
    expect(page.locator("#crawl-button")).to_be_enabled()
    page.unroute("**/api/status")
    page.reload()


def exercise_transfer_review(page, expect, app_root, screenshot_dir):
    url = "**/api/transfer-review"
    page.route(url, lambda route: route.fulfill(status=503, json={"error": "Fixture paused."}))
    page.get_by_role("link", name="Vault transfer review").click()
    expect(page.locator("#transfer-review-title")).to_be_focused()
    expect(page.locator("#transfer-review-status")).to_contain_text("Fixture paused")
    expect(page.locator("#download-transfer-review")).to_be_hidden()
    page.unroute(url)
    with page.expect_response(url) as loaded:
        page.get_by_role("button", name="Retry review").click()
    blocks = page.locator(".review-block")
    expect(blocks).to_have_count(3)
    expect(blocks.locator(".pill")).to_have_text(["Matched", "Matched", "Verified zero"])
    expect(blocks.last).to_contain_text("93 archived receipts and 208 logs")
    expect(blocks.last).to_contain_text("Archive expected 0 · Importer observed 0")
    if screenshot_dir:
        capture_screens(page, Path(screenshot_dir), prefix="vault-")
    blocks.last.locator("summary").click()
    expect(blocks.last).to_contain_text("Sender filter: 0 · Recipient filter: 0 · Final block header: checked")
    blocks.first.locator("summary").focus()
    page.keyboard.press("Enter")
    columns = blocks.first.locator(".review-sides section")
    expect(columns).to_have_count(2)
    for column in columns.all():
        expect(column).to_contain_text("Log 138 · WETH in")
        expect(column).to_contain_text("433410975363818")
        expect(column).to_contain_text("Log 139 · rETH out")
        expect(column).to_contain_text("381986670507558")

    # The handoff must work from the displayed snapshot even once the API goes offline.
    page.route(url, lambda route: route.abort())
    page.get_by_text("View the exact JSON", exact=True).click()
    with page.expect_download() as event:
        page.get_by_role("button", name="Download JSON").click()
    assert event.value.suggested_filename == "vision-balancer-vault-review.json"
    path = Path(event.value.path())
    data = path.read_bytes()
    assert data == loaded.value.body() == page.locator("#transfer-review-json").text_content().encode()
    assert json.loads(data)["sha256"] == page.locator("#transfer-review-digest").inner_text()
    subprocess.run([sys.executable, str(app_root / "transfer_review.py"), "--verify", str(path)], check=True)
    page.unroute(url)


def exercise_replay_dashboard(page, expect, base, app_root, screenshot_dir):
    url = "**/replay/packet.json"
    scans_before = page.request.get(base + "/api/scans").json()
    requests = []
    page.on("request", lambda req: requests.append(req.url))
    page.route(url, lambda route: route.fulfill(status=503, body="Packet unavailable"))
    page.get_by_role("link", name="Replay dashboard").first.click()
    expect(page.locator("#retry-packet")).to_be_visible()
    expect(page.locator("#results details.observation")).to_have_count(0)
    page.unroute(url)
    with page.expect_response(url) as response:
        page.locator("#retry-packet").click()
    data = response.value.body()
    packet = json.loads(data)
    cards = page.locator("#results details.observation")
    expect(cards).to_have_count(9)
    expect(page.locator('#results [data-source="diagnostic"]')).to_have_count(0)
    block, source, state = (page.locator("#" + key + "-filter") for key in ("block", "source", "state"))
    if screenshot_dir:
        capture_screens(page, Path(screenshot_dir), prefix="replay-")

    source.select_option("publicnode")
    for height, evidence in (("22431084", "transport"), ("17034870", "not_run")):
        block.select_option(height)
        expect(cards).to_have_count(1)
        cards.first.locator(":scope > summary").click()
        expect(cards.first).to_contain_text(evidence)
        expect(cards.first).to_contain_text("Observed unavailable")

    block.select_option("")
    source.select_option("fixture")
    expect(cards).to_have_count(3)
    block.select_option("22431084")
    state.select_option("matched")
    expect(cards).to_have_count(1)
    cards.first.locator(":scope > summary").focus()
    page.keyboard.press("Enter")
    for text in ("433410975363818", "381986670507558"):
        expect(cards.first).to_contain_text(text)
    block.select_option("17034869")
    state.select_option("verified_zero")
    expect(cards).to_have_count(1)
    cards.first.locator(":scope > summary").click()
    expect(cards.first).to_contain_text("93")
    expect(cards.first).to_contain_text("208")

    # Diagnostic cases remain identifiable when filtered to a single example.
    page.locator("#show-diagnostics").check()
    state.select_option("")
    source.select_option("diagnostic")
    block.select_option("22431084")
    state.select_option("disagreement")
    expect(cards).to_have_count(1)
    cards.first.locator(":scope > summary").click()
    examples = next(s["blocks"] for s in packet["sources"] if s["kind"] == "diagnostic")
    cases = {b["block_number"]: b for b in examples}
    difference, = cases[22431084]["diff"]["changed"]
    for amount in (difference["expected"]["raw_amount"], difference["observed"]["raw_amount"]):
        expect(cards.first).to_contain_text(amount)
    block.select_option("17034870")
    cards.first.locator(":scope > summary").click()
    for key in ("missing", "extra"):
        row, = cases[17034870]["diff"][key]
        expect(cards.first).to_contain_text(str(row["log_index"]))
    state.select_option("incomplete")
    block.select_option("17034869")
    expect(cards).to_have_count(1)
    cards.first.locator(":scope > summary").click()
    expect(cards.first).to_contain_text(re.compile("recipient", re.I))
    if screenshot_dir:
        capture_screens(page, Path(screenshot_dir), prefix="replay-detail-")
    for width in (1440, 768, 390, 320):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"Replay detail overflow at {width}px"

    # Changing filters cannot change, re-fetch or truncate the reviewed packet.
    shared = page.url
    page.goto(shared)
    expect(cards).to_have_count(1)
    expect(cards.first).to_have_attribute("data-source", "diagnostic")
    expect(cards.first).to_have_attribute("data-state", "incomplete")
    # Clear must be offered even while a filtered view still has results.
    expect(page.get_by_role("button", name="Clear filters")).to_be_visible()
    page.get_by_role("button", name="Clear filters").click()
    expect(cards).to_have_count(9)
    expect(page.locator("#show-diagnostics")).not_to_be_checked()
    page.goto(shared)
    expect(cards).to_have_count(1)
    # Clearing an empty view also works and restores the default evidence-only set.
    state.select_option("matched")
    page.locator("#reset-filters").click()
    expect(cards).to_have_count(9)
    expect(page.locator("#show-diagnostics")).not_to_be_checked()
    assert "diagnostics=" not in page.url and "source=" not in page.url
    expect(page.locator("#reset-filters")).to_be_hidden()

    # A write failure may leave the address unchanged but must not freeze the
    # evidence view or leave an accessible announcement claiming it is shareable.
    page.evaluate("""() => {
      const original = history.replaceState;
      history.replaceState = () => { throw new DOMException("Unavailable", "SecurityError"); };
      window.restoreHistory = () => { history.replaceState = original; };
    }""")
    source.select_option("fixture")
    block.select_option("17034869")
    expect(cards).to_have_count(1)
    expect(cards.first).to_have_attribute("data-state", "verified_zero")
    expect(page.locator("#view-link-unavailable")).to_be_visible()
    assert "source=" not in page.url
    with page.expect_download() as selected:
        page.locator("#download-selection").click()
    assert json.loads(Path(selected.value.path()).read_bytes())["filters"] == {
        "block": "17034869", "source": "fixture", "state": "", "diagnostics": False}
    page.evaluate("window.restoreHistory()")
    block.select_option("17034870")
    expect(cards.first).to_have_attribute("data-state", "matched")
    expect(page.locator("#view-link-unavailable")).to_be_hidden()
    assert "block=17034870" in page.url and "source=fixture" in page.url
    page.route(url, lambda route: route.abort())
    page.get_by_text("View the exact JSON", exact=True).click()
    expect(page.locator("#packet-json")).to_be_visible()
    with page.expect_download() as event:
        page.locator("#download-packet").click()
    downloaded = event.value
    assert downloaded.suggested_filename == "vision-replay-review.json"
    path = Path(downloaded.path())
    assert path.read_bytes() == data == page.locator("#packet-json").text_content().encode("utf-8")
    body = {key: value for key, value in packet.items() if key != "sha256"}
    encoded = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    assert hashlib.sha256(encoded).hexdigest() == packet["sha256"]
    expect(page.locator("#packet-digest")).to_have_text(packet["sha256"])
    subprocess.run([sys.executable, str(app_root / "replay_compare.py"), "--verify", str(path)], check=True)
    assert scans_before == page.request.get(base + "/api/scans").json()
    assert all(url.startswith(base + "/") or url.startswith("blob:") for url in requests), requests
    page.unroute(url)


def exercise_capture_time(page, expect, base, app_root):
    """A compact UTC capture must remain readable without rewriting the evidence."""
    if sys.version_info < (3, 11):  # Earlier Python cannot import basic ISO timestamps.
        return
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "capture.json"
        capture = json.loads((app_root / "fixtures/balancer-vault/provider-capture.json").read_bytes())
        url = "**/replay/packet.json"
        for stamp, clock in (("20261120T081754Z", "08:17:54"), ("20261120T0818Z", "08:18:00"),
                             ("2026-11-20T0818+0000", "08:18:00"), ("20261120T09Z", "09:00:00")):
            capture["captured_at"] = stamp
            source.write_text(json.dumps(capture), encoding="utf-8")
            data = subprocess.check_output([sys.executable, str(app_root / "replay_compare.py"), "--capture", str(source)])
            page.route(url, lambda route: route.fulfill(body=data, content_type="application/json"))
            try:
                page.goto(base + "/replay/")
                expect(page.locator("#captured-at")).to_have_text(f"2026-11-20 {clock} UTC")
                expect(page.locator("#results details.observation")).to_have_count(9)
                with page.expect_download() as event:
                    page.locator("#download-packet").click()
                assert Path(event.value.path()).read_bytes() == data
            finally:
                page.unroute(url)
        invalid = json.loads(data)
        for stamp in ("20260230T081754Z", "20261120T0818:00Z", "20261120T09"):
            invalid["capture"]["captured_at"] = stamp
            page.route(url, lambda route: route.fulfill(json=invalid))
            try:
                page.reload()
                expect(page.locator("#load-status")).to_contain_text("no valid capture time")
                expect(page.locator("#report")).to_be_hidden()
            finally:
                page.unroute(url)


def exercise_attempt_summary(page, expect, base, app_root):
    """An unavailable flag must not count as a confirmed provider attempt."""
    capture = json.loads((app_root / "fixtures/balancer-vault/provider-capture.json").read_bytes())
    capture["providers"][0]["blocks"][1]["attempted"] = "false"
    capture["providers"][1]["blocks"][2].pop("attempted")
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "capture.json"
        source.write_text(json.dumps(capture), encoding="utf-8")
        data = subprocess.check_output([sys.executable, str(app_root / "replay_compare.py"), "--capture", str(source)])
    url = "**/replay/packet.json"
    page.route(url, lambda route: route.fulfill(body=data, content_type="application/json"))
    try:
        page.goto(base + "/replay/?source=publicnode&block=17034870")
        expect(page.locator("#capture-summary")).to_have_text(
            "0 of 6 provider comparisons completed. 2 attempted during this capture. Attempt status unknown for 2.")
        card = page.locator("#results .observation")
        expect(card).to_have_attribute("data-state", "incomplete")
        card.locator(":scope > summary").click()
        expect(card.locator("dt").filter(has_text="Attempted").locator("xpath=following-sibling::dd[1]")).to_have_text(
            "Unavailable")
        with page.expect_download() as event:
            page.locator("#download-packet").click()
        assert Path(event.value.path()).read_bytes() == data
    finally:
        page.unroute(url)


def exercise_transfer_directions(page, expect, base, app_root):
    """An incomplete observation can retain rows unrelated to the Vault."""
    sys.path.insert(0, str(app_root))
    try:
        from test_replay_compare import FIRST, observed
        from transfer_review import build_packet, VAULT
    finally:
        sys.path.pop(0)
    first = next(b for b in build_packet()["blocks"] if b["block_number"] == FIRST)
    a, b = "0x" + "3a" * 20, "0x" + "4b" * 20
    endpoints = [(a, b), (VAULT, b), (a, VAULT), (VAULT, VAULT), ("", b)]
    rows = [dict(first["expected"]["rows"][0], log_index=i, from_address=sender, to_address=recipient)
            for i, (sender, recipient) in enumerate(endpoints)]
    capture = json.loads((app_root / "fixtures/balancer-vault/provider-capture.json").read_bytes())
    next(p for p in capture["providers"] if p["id"] == "publicnode")["blocks"][0] = observed(first, rows=rows)
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "capture.json"
        source.write_text(json.dumps(capture), encoding="utf-8")
        data = subprocess.check_output([sys.executable, str(app_root / "replay_compare.py"), "--capture", str(source)])
    url = "**/replay/packet.json"
    page.route(url, lambda route: route.fulfill(body=data, content_type="application/json"))
    try:
        page.goto(base + f"/replay/?source=publicnode&block={FIRST}")
        card = page.locator("#results .observation")
        expect(card).to_have_attribute("data-state", "incomplete")
        card.locator(":scope > summary").click()
        expect(card.locator(".issue-list")).to_contain_text("does not involve the scoped Vault")
        events = card.locator(".side-grid .side").last.locator(".event")
        directions = ("outside Vault scope", "out", "in", "self-transfer", "direction unavailable")
        expect(events).to_have_count(len(directions))
        for i, direction in enumerate(directions):
            expect(events.nth(i).locator("strong")).to_have_text(re.compile(" " + direction + "$"))
        expect(events.first).to_contain_text(a)
        expect(events.first).to_contain_text(b)
        with page.expect_download() as event:
            page.locator("#download-packet").click()
        assert Path(event.value.path()).read_bytes() == data
    finally:
        page.unroute(url)


def exercise_incomplete_selections(page, expect, base, app_root):
    """An incomplete capture can contain count evidence that is not a row count."""
    capture = json.loads((app_root / "fixtures/balancer-vault/provider-capture.json").read_bytes())
    counts = [{"value": 2}, 0, 2]
    for block, count in zip(capture["providers"][0]["blocks"], counts):
        block["count"] = count
    first, second, third = capture["providers"][0]["blocks"]
    first["witness"]["receipts"] = [{"log_count": None, "rows": None}]
    second["witness"]["receipts"] = [{"log_count": 0, "rows": []}]
    third["witness"]["receipts"] = None
    third["witness"]["requested_block_number"] = third["block_number"]
    third["witness"]["end_block_number"] = third["block_number"] + 1
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "capture.json"
        source.write_text(json.dumps(capture), encoding="utf-8")
        packet = subprocess.check_output([sys.executable, str(app_root / "replay_compare.py"), "--capture", str(source)])
    url = "**/replay/packet.json"
    page.route(url, lambda route: route.fulfill(body=packet, content_type="application/json"))

    def reopen(data):
        page.locator("#open-selection").set_input_files({
            "name": "selection.json", "mimeType": "application/json", "buffer": data
        })

    try:
        page.goto(base + "/replay/?source=publicnode")
        expect(page.locator("#results .observation")).to_have_count(3)
        expect(page.locator(".summary-counts").first).to_contain_text("Observed unavailable")
        cards = page.locator("#results .observation")

        def values(label):
            return cards.locator("dt").filter(has_text=re.compile("^" + label + "$")).evaluate_all(
                "(terms) => terms.map(term => term.nextElementSibling.textContent)")

        assert values("Receipt requests") == ["1", "1", "Unavailable"]
        assert values("Receipts with log lists") == ["0", "1", "Unavailable"]
        assert values("Requested block height")[-1] == str(third["block_number"])
        assert values("Initial header height")[-1] == str(third["block_number"])
        assert values("Final header height")[-1] == str(third["block_number"] + 1)
        with page.expect_download() as event:
            page.locator("#download-selection").click()
        raw = Path(event.value.path()).read_bytes()
        rows = json.loads(raw)["comparisons"]
        assert [row["observed_count"] for row in rows] == [None, 0, 2]
        assert all(row["decision"] == "incomplete" for row in rows)
        page.locator("#reset-filters").click()
        reopen(raw)
        status = page.locator("#selection-status")
        expect(status).to_contain_text("Selection restored. 3 comparisons")
        expect(page.locator("#source-filter")).to_have_value("publicnode")
        legacy = json.loads(raw)
        legacy["comparisons"][0]["observed_count"] = counts[0]
        page.locator("#reset-filters").click()
        reopen(json.dumps(legacy).encode())
        expect(status).to_contain_text("Selection restored. 3 comparisons")
        legacy["comparisons"][0]["observed_count"] = {"value": 3}
        reopen(json.dumps(legacy).encode())
        expect(status).to_contain_text("do not match")
        expect(page.locator("#source-filter")).to_have_value("publicnode")
        with page.expect_download() as event:
            page.locator("#download-packet").click()
        assert Path(event.value.path()).read_bytes() == packet
    finally:
        page.unroute(url)


def exercise_saved_selections(page, expect, base):
    def download(selector="#download-selection"):
        with page.expect_download() as event:
            page.locator(selector).click()
        return Path(event.value.path()).read_bytes()

    def spreadsheet():
        rows = csv.DictReader(download("#download-comparisons").decode().splitlines())
        assert rows.fieldnames == ["block", "source", "kind", "decision", "archive_count",
                                   "observed_count", "packet_sha256"]
        return list(rows)

    def choose(record):
        page.locator("#open-selection").set_input_files({
            "name": "selected.json", "mimeType": "application/json", "buffer": json.dumps(record).encode()
        })

    def visit_atlas():
        page.get_by_role("link", name="Evidence atlas").click()
        page.get_by_label("Inspect", exact=True).select_option("verify")
        page.reload()
        expect(page.get_by_label("Inspect", exact=True)).to_have_value("verify")
        # Make the fragment arrive before its target is visible.
        held = []
        packet_url = "**/replay/packet.json"
        page.route(packet_url, lambda route: held.append(route))
        with page.expect_request(packet_url):
            page.get_by_role("link", name="Replay comparisons").click()
        page.wait_for_load_state("load")
        expect(page.locator("#report")).to_be_hidden()
        held[0].continue_()
        page.unroute(packet_url)
        expect(page.locator("#report")).to_be_visible()
        assert "node=" not in page.url and page.url.endswith("#observations")
        expect(page.locator("#results-title")).to_be_in_viewport(ratio=1)

    status = page.locator("#selection-status")
    cards = page.locator("#results .observation")
    page.goto(base + "/replay/?block=17034869")
    expect(cards).to_have_count(3)
    toggle = page.locator("#toggle-observations")
    expanded = page.locator("#results .observation[open]")
    original = json.loads(download())
    toggle.press("Enter")
    expect(expanded).to_have_count(3)
    expect(toggle).to_have_text("Collapse all comparisons")
    cards.first.locator("summary").first.click()
    expect(toggle).to_have_text("Expand all comparisons")
    toggle.click()
    expect(expanded).to_have_count(3)
    toggle.click()
    expect(expanded).to_have_count(0)
    assert json.loads(download()) == original
    choices = page.locator("#state-filter option")
    expect(choices).to_have_text(["All decisions (3)", "Matched (0)", "Verified zero (1)",
                                  "Disagreement (0)", "Incomplete (0)", "Unavailable (2)"])
    expect(page.locator("#block-filter option").first).to_have_text("All blocks (9)")
    page.check("#show-diagnostics")
    expect(choices.nth(4)).to_have_text("Incomplete (1)")
    expect(page.locator("#source-filter option").first).to_have_text("All sources (4)")
    page.uncheck("#show-diagnostics")
    rows = spreadsheet()
    assert [(r["source"], r["decision"], r["observed_count"]) for r in rows] == [
        ("fixture", "verified_zero", "0"), ("publicnode", "unavailable", ""), ("1rpc", "unavailable", "")]
    assert {r["packet_sha256"] for r in rows} == {json.loads(download())["packet_sha256"]}
    # An empty shared view must stay empty until its recipient chooses a change.
    link = base + "/replay/?source=fixture&block=17034869&state=matched"
    page.goto(link)
    recovery = page.locator("#empty button")
    expect(recovery).to_have_text(["Clear block to see 2 comparisons", "Clear decision to see 1 comparison"])
    assert json.loads(download())["comparisons"] == []
    assert spreadsheet() == []
    expect(toggle).to_be_hidden()
    expect(choices.nth(2)).to_have_text("Verified zero (1)")
    expect(page.locator("#block-filter option").first).to_have_text("All blocks (2)")
    expect(page.locator("#source-filter option").first).to_have_text("All sources (0)")
    recovery.last.press("Enter")
    expect(page.locator("#state-filter")).to_be_focused()
    expect(recovery).to_have_count(0)
    restored = json.loads(download())
    assert restored["filters"] == {"source": "fixture", "block": "17034869", "state": "", "diagnostics": False}
    assert [row["decision"] for row in restored["comparisons"]] == ["verified_zero"]
    page.reload()
    expect(cards).to_have_count(1)
    assert json.loads(download()) == restored
    page.goto(link)
    recovery.first.click()
    assert [row["block"] for row in json.loads(download())["comparisons"]] == [22431084, 17034870]
    page.goto(base + "/replay/?source=fixture&state=disagreement")
    expect(recovery).to_have_text(["Clear decision to see 3 comparisons"])
    expect(page.locator("#show-diagnostics")).not_to_be_checked()

    empty = []
    for source, decision in (("publicnode", "matched"), ("fixture", "unavailable")):
        page.goto(base + "/replay/?source=" + source + "&state=" + decision)
        expect(page.locator("#empty")).to_be_visible()
        summary = json.loads(download())
        assert summary["comparisons"] == []
        assert summary["filters"] == {"block": "", "source": source, "state": decision, "diagnostics": False}
        empty.append(summary)

    # On this block a fixture zero and an unavailable public observation have
    # different meanings. Reordering the same link must never choose between them.
    digest = empty[0]["packet_sha256"]
    original = download("#download-packet")
    visit_atlas()
    assert digest in page.url and json.loads(download()) == empty[-1]
    page.select_option("#state-filter", "verified_zero")
    page.select_option("#block-filter", "17034869")
    selected = download()
    assert len(json.loads(selected)["comparisons"]) == 1
    visit_atlas()
    assert download() == selected
    # The atlas is usable even when the shared report cannot load its packet.
    page.route("**/replay/packet.json", lambda route: route.fulfill(status=503), times=1)
    page.reload()
    expect(page.locator("#retry-packet")).to_be_visible()
    visit_atlas()
    assert digest in page.url and download() == selected

    # Back can restore a different selection while the packet is still loading.
    # Both selections have one comparison, but only the fixture is a verified zero.
    fixture_url = page.url
    page.locator('nav a[href="#packet"]').click()
    page.select_option("#state-filter", "")
    page.select_option("#source-filter", "publicnode")
    expect(cards).to_have_count(1)
    assert download() != selected
    page.get_by_role("link", name="Evidence atlas").click()
    pending = []
    page.route("**/replay/packet.json", lambda route: pending.append(route), times=1)
    with page.expect_request("**/replay/packet.json"):
        page.go_back()
    page.go_back()
    expect(page).to_have_url(fixture_url)
    pending[0].fulfill(status=503)
    expect(page.locator("#retry-packet")).to_be_visible()
    visit_atlas()
    assert download() == selected

    conflict = page.locator("#filter-conflict")
    for query in (
        "block=17034869&source=publicnode&source=fixture",
        "block=17034869&source=fixture&source=publicnode&packet_sha256=" + digest,
        "state=matched&state=unavailable",
        "block=17034869&block=17034870",
        "diagnostics=1&diagnostics=0&packet_sha256=" + "0" * 64,
    ):
        page.goto(base + "/replay/?" + query + "#observations")
        expect(conflict).to_be_visible()
        expect(page.locator("#apply-shared-filters")).to_be_hidden()
        expect(cards).to_have_count(9)
        summary = json.loads(download())
        assert summary["filters"] == {"block": "", "source": "", "state": "", "diagnostics": False}
        assert len(summary["comparisons"]) == 9 and download("#download-packet") == original
    expect(page.locator("#packet-mismatch")).to_be_visible()
    page.select_option("#block-filter", "17034869")
    expect(conflict).to_be_hidden()
    expect(page.locator("#packet-mismatch")).to_be_hidden()
    for source, decision, count in (("fixture", "verified_zero", 0), ("publicnode", "unavailable", None)):
        page.select_option("#source-filter", source)
        assert digest in page.url and page.url.endswith("#observations")
        page.reload()
        expect(cards).to_have_count(1)
        row, = json.loads(download())["comparisons"]
        assert (row["source"], row["decision"], row["observed_count"]) == (source, decision, count)
    page.goto(base + "/replay/?source=fixture&source=fixture&block=17034869")
    expect(cards).to_have_count(1)
    expect(conflict).to_be_hidden()

    # Dropping a missing source alone would label a fixture zero as the result.
    unavailable = page.locator("#filters-unavailable")
    for query in (
        "block=17034869&source=missing&state=verified_zero",
        "block=17034869&source=diagnostic&packet_sha256=" + digest,
        "block=123&source=fixture",
        "state=retired&source=publicnode",
        "source=fixture&diagnostics=unknown",
    ):
        page.goto(base + "/replay/?" + query)
        expect(unavailable).to_be_visible()
        expect(page.locator("#packet-mismatch")).to_be_hidden()
        expect(page.locator("#apply-shared-filters")).to_be_hidden()
        expect(cards).to_have_count(9)
        summary = json.loads(download())
        assert summary["filters"] == {"block": "", "source": "", "state": "", "diagnostics": False}
        assert len(summary["comparisons"]) == 9 and download("#download-packet") == original
    page.select_option("#source-filter", "fixture")
    expect(unavailable).to_be_hidden()
    assert "diagnostics=" not in page.url and digest in page.url
    page.reload()
    expect(cards).to_have_count(3)
    expect(unavailable).to_be_hidden()

    page.goto(base + "/replay/?source=diagnostic&diagnostics=1")
    expect(cards).to_have_count(3)
    diagnostic = json.loads(download())
    assert [row["kind"] for row in spreadsheet()] == ["diagnostic"] * 3
    packet = download("#download-packet")
    page.goto(base + "/replay/")
    expect(cards).to_have_count(9)
    choose(empty[0])
    expect(status).to_contain_text("Selection restored")
    expect(page.locator("#source-filter")).to_have_value("publicnode")
    expect(page.locator("#state-filter")).to_have_value("matched")
    expect(cards).to_have_count(0)
    assert json.loads(download()) == empty[0]
    shared = page.url
    assert "packet_sha256=" + empty[0]["packet_sha256"] in shared
    page.goto(shared)
    expect(page.locator("#empty")).to_be_visible()
    assert json.loads(download()) == empty[0]

    # A later capture can turn the same zero-row query into a match.
    sys.path.insert(0, str(ROOT))
    try:
        from test_replay_compare import FIRST, observed
        from transfer_review import build_packet
    finally:
        sys.path.pop(0)
    capture = json.loads((ROOT / "fixtures/balancer-vault/provider-capture.json").read_bytes())
    first = next(b for b in build_packet()["blocks"] if b["block_number"] == FIRST)
    next(p for p in capture["providers"] if p["id"] == "publicnode")["blocks"][0] = observed(first)
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "next.json"
        source.write_text(json.dumps(capture), encoding="utf-8")
        newer = subprocess.check_output([sys.executable, str(ROOT / "replay_compare.py"), "--capture", str(source)])
    url = "**/replay/packet.json"
    page.route(url, lambda route: route.fulfill(body=newer, content_type="application/json"))
    # If the packet changes during an atlas visit, warn at the download itself.
    download_warning = page.locator("#packet-download-warning")
    expect(download_warning).to_be_hidden()
    page.get_by_role("link", name="Evidence atlas").click()
    page.get_by_role("link", name="Open the reviewer packet").click()
    expect(page.locator("#download-packet")).to_be_in_viewport(ratio=1)
    expect(download_warning).to_be_in_viewport(ratio=1)
    assert download("#download-packet") == newer
    download_warning.get_by_role("link").click()
    warning = page.locator("#packet-mismatch")
    expect(warning).to_be_in_viewport(ratio=1)
    # Also check opening the original link in a new document.
    page.goto("about:blank")
    page.goto(shared + "#observations")
    expect(warning).to_be_visible()
    expect(cards).to_have_count(9)
    expect(page.locator("#source-filter")).to_have_value("")
    reuse = page.locator("#reuse-selection-filters")
    unfiltered = json.loads(download())
    choose(empty[0])
    expect(status).to_contain_text("original packet")
    expect(status).to_contain_text("publicnode")
    expect(reuse).to_be_visible()
    assert json.loads(download()) == unfiltered
    choose({**empty[0], "filters": {**empty[0]["filters"], "source": "missing"}})
    expect(status).to_contain_text("original packet")
    expect(reuse).to_be_hidden()
    assert json.loads(download()) == unfiltered
    choose(empty[0])
    expect(reuse).to_be_visible()
    reuse.press("Enter")
    expect(reuse).to_be_hidden()
    expect(status).to_contain_text("Saved rows ignored")
    expect(page.locator("#block-filter")).to_be_focused()
    fresh = json.loads(download())
    assert fresh["packet_sha256"] == json.loads(newer)["sha256"]
    assert fresh["filters"] == empty[0]["filters"] and len(fresh["comparisons"]) == 1
    assert fresh["comparisons"][0]["block"] == FIRST
    page.goto(shared + "#observations")
    expect(cards).to_have_count(9)
    choose(empty[0])
    expect(reuse).to_be_visible()
    expect(warning).to_be_visible()
    page.locator("#apply-shared-filters").click()
    expect(warning).to_be_hidden()
    expect(download_warning).to_be_hidden()
    expect(cards).to_have_count(1)
    expect(cards.first).to_have_attribute("data-source", "publicnode")
    assert download("#download-packet") == newer
    current = json.loads(download())
    expect(reuse).to_be_hidden()
    assert current == fresh
    assert current["filters"] == empty[0]["filters"] and len(current["comparisons"]) == 1
    assert current["packet_sha256"] == json.loads(newer)["sha256"] and current["packet_sha256"] in page.url
    assert page.url.endswith("#observations")

    # If this browser cannot save the new address, following a section link
    # must not silently reapply the old packet query and replace the download.
    page.goto(shared)
    expect(warning).to_be_visible()
    page.evaluate("""() => {
      const original = history.replaceState;
      history.replaceState = () => { throw new DOMException("Unavailable", "SecurityError"); };
      window.restoreHistory = () => { history.replaceState = original; };
    }""")
    page.locator("#apply-shared-filters").click()
    notice = page.locator("#view-link-unavailable")
    expect(notice).to_be_visible()
    expect(cards).to_have_count(1)
    for anchor in ("packet", "observations"):
        page.locator(f'nav a[href="#{anchor}"]').click()
        assert page.url.endswith("#" + anchor)
        expect(cards).to_have_count(1)
        expect(warning).to_be_hidden()
        expect(notice).to_be_visible()
        assert json.loads(download()) == current
    page.go_back()
    expect(cards).to_have_count(1)
    expect(notice).to_be_visible()
    page.go_forward()
    page.evaluate("window.restoreHistory()")
    page.locator("#state-filter").select_option("")
    expect(notice).to_be_hidden()
    assert current["packet_sha256"] in page.url
    # Back now crosses packet queries. The mismatch warning must return.
    page.go_back()
    expect(warning).to_be_visible()
    expect(download_warning).to_be_visible()
    expect(cards).to_have_count(9)
    page.go_forward()
    expect(warning).to_be_hidden()
    expect(download_warning).to_be_hidden()
    expect(cards).to_have_count(3)
    assert download("#download-packet") == newer

    page.goto(shared.replace("source=publicnode", "source=missing"))
    expect(warning).to_be_visible()
    expect(page.locator("#filters-unavailable")).to_be_visible()
    expect(page.locator("#apply-shared-filters")).to_be_hidden()
    expect(cards).to_have_count(9)
    page.unroute(url)
    page.goto(shared)
    expect(warning).to_be_hidden()
    expect(page.locator("#empty")).to_be_visible()
    choose(diagnostic)
    expect(page.locator("#show-diagnostics")).to_be_checked()
    expect(page.locator("#source-filter")).to_have_value("diagnostic")
    expect(cards).to_have_count(3)
    assert "diagnostics=1" in page.url
    before = page.url
    rows = diagnostic["comparisons"]
    for bad, message in [
        ({k: v for k, v in diagnostic.items() if k != "filters"}, "no saved filters"),
        ({**diagnostic, "packet_sha256": "0" * 64}, "original packet"),
        ({**diagnostic, "filters": {**diagnostic["filters"], "diagnostics": False}}, "unavailable"),
        ({**diagnostic, "comparisons": rows[:-1]}, "do not match"),
        ({**diagnostic, "comparisons": [rows[1], *rows[1:]]}, "do not match"),
        ({**empty[1], "comparisons": rows}, "do not match"),
    ]:
        choose(bad)
        expect(status).to_contain_text(message)
        assert page.url == before and json.loads(download()) == diagnostic

    # A slow read cannot overwrite a more recent explicit filter choice.
    page.evaluate("""() => {
      const read = File.prototype.text;
      File.prototype.text = function () {
        File.prototype.text = read;
        return new Promise(resolve => { window.finishRead = () => resolve(read.call(this)); });
      };
    }""")
    choose(empty[1])
    expect(status).to_contain_text("Checking selection")
    page.locator("#reset-filters").click()
    page.evaluate("window.finishRead()")
    expect(cards).to_have_count(9)
    assert download("#download-packet") == packet


def exercise_atlas_and_matrix(page, expect, base):
    # The slashless link used by the local workbench must keep its selected source.
    page.goto(base + "/replay?source=publicnode&block=17034869")
    cards = page.locator("#results .observation")
    expect(cards).to_have_count(1)
    expect(cards.first).to_have_attribute("data-source", "publicnode")
    digest = page.locator("#packet-digest").text_content()
    with page.expect_download() as event:
        page.locator("#download-selection").click()
    export = json.loads(Path(event.value.path()).read_text())
    assert export["packet_sha256"] == digest
    assert export["comparisons"] == [{"block": 17034869, "source": "publicnode", "kind": "public_capture",
                                      "decision": "unavailable", "archive_count": 0, "observed_count": None}]
    page.get_by_text("Compare sources side by side", exact=True).click()
    expect(page.locator("#matrix tbody tr")).to_have_count(3)
    page.get_by_role("button", name="Constructed fixture replay, block 17034869, Verified zero").click()
    expect(cards).to_have_count(1)
    expect(cards.first.locator("summary").first).to_be_focused()
    assert cards.first.evaluate("(card) => card.open")
    restore = page.get_by_role("button", name="Return to previous filters")
    second = page.locator("#matrix tbody tr").first.locator("button").first
    second.press("Enter")
    page.get_by_text("Compare sources side by side", exact=True).click()
    restore.press("Enter")
    expect(second).to_be_focused()
    expect(restore).to_be_hidden()
    with page.expect_download() as returned:
        page.locator("#download-selection").click()
    assert json.loads(Path(returned.value.path()).read_text()) == export
    second.click()
    expect(restore).to_be_visible()
    page.locator("#show-diagnostics").check()
    expect(restore).to_be_hidden()
    expect(page.locator("#matrix tbody tr")).to_have_count(4)
    page.get_by_role("button", name="Clear filters").click()
    expect(page.locator("#matrix tbody tr")).to_have_count(3)

    page.get_by_role("link", name="Evidence atlas").click()
    page.get_by_role("link", name="Open the reviewer packet").click()
    expect(page.locator("#packet-title")).to_be_in_viewport(ratio=1)
    page.get_by_role("link", name="Evidence atlas").click()
    selector = page.get_by_label("Inspect", exact=True)
    expect(selector).to_have_value("compare")
    page.emulate_media(reduced_motion="reduce")
    selector.select_option("verify")
    expect(page.locator("#inspector-title")).to_have_text("Offline verifier")
    assert "node=verify" in page.url
    page.reload()
    expect(selector).to_have_value("verify")
    page.locator("#query-panel summary").click()
    result = json.loads(page.locator("#answer").text_content())["data"]["component"]
    assert result["id"] == "verify"
    assert [item["id"] for item in result["inputs"]] == ["packet", "compare"]
    scene = page.locator("#scene")
    initial = scene.evaluate("(c) => c.toDataURL()")
    scene.focus()
    page.keyboard.press("ArrowRight")
    assert initial != scene.evaluate("(c) => c.toDataURL()")
    page.get_by_role("button", name="Reset view").click()
    assert initial == scene.evaluate("(c) => c.toDataURL()")
    for width in (1440, 768, 390, 320):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"Atlas overflow at {width}px"
    context = page.context.browser.new_context(java_script_enabled=False)
    try:
        fallback = context.new_page()
        fallback.goto(base + "/replay/atlas.html")
        expect(fallback.locator(".cards article")).to_have_count(6)
        fallback.locator("#verify .inputs a").first.click()
        assert fallback.url.endswith("#packet")
    finally:
        context.close()


def exercise_atlas_touch(browser, base):
    """Use a real gesture stream so Chromium can recognize (or suppress) the next tap."""
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    try:
        page = context.new_page()
        page.goto(base + "/replay/atlas.html")
        page.locator("#viewer").wait_for()
        page.locator("#viewer").evaluate("el => scrollBy(0, el.getBoundingClientRect().top - 10)")
        canvas = page.locator("#scene")
        initial = canvas.evaluate("c => c.toDataURL()")
        box = canvas.bounding_box()
        x, y = box["x"] + 80, box["y"] + 100
        cdp = context.new_cdp_session(page)

        def touch(kind, px=None, py=None):
            points = [] if px is None else [{"x": px, "y": py}]
            cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

        touch("touchStart", x, y)
        for offset in (40, 80):
            page.wait_for_timeout(40)
            touch("touchMove", x + offset, y)
        touch("touchEnd")
        assert canvas.evaluate("c => c.toDataURL()") != initial
        reset = page.locator("#reset").bounding_box()
        page.wait_for_timeout(50)
        # Send one physical tap to the visible button without Playwright retries.
        page.touchscreen.tap(reset["x"] + reset["width"]/2, reset["y"] + reset["height"]/2)
        page.wait_for_function("expected => document.querySelector('#scene').toDataURL() === expected", arg=initial)

        scroll = page.evaluate("scrollY")
        touch("touchStart", x, y)
        for offset in (40, 80):
            page.wait_for_timeout(40)
            touch("touchMove", x, y - offset)
        touch("touchEnd")
        page.wait_for_function("start => scrollY > start + 20", arg=scroll)
        assert canvas.evaluate("c => c.toDataURL()") == initial
    finally:
        context.close()


def capture_screens(page, out, prefix=""):
    out.mkdir(parents=True, exist_ok=True)
    for name, width, height in (("desktop", 1440, 900), ("mobile", 390, 844)):
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate("window.scrollTo(0, 0)")
        page.screenshot(path=str(out / (prefix + name + "-viewport.png")))
        page.screenshot(path=str(out / (prefix + name + ".png")), full_page=True)
    page.set_viewport_size({"width": 1440, "height": 1050})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-root", type=Path, default=ROOT, help="Checkout to serve on loopback.")
    parser.add_argument("--capture-only", action="store_true", help="Capture the initial dashboard at both widths.")
    args = parser.parse_args()
    destination = os.getenv("VISION_UI_SCREENSHOTS")
    if args.capture_only and not destination:
        parser.error("--capture-only needs VISION_UI_SCREENSHOTS")
    try:
        from playwright.sync_api import sync_playwright, expect
    except ImportError:
        raise SystemExit("Optional dependency missing. Install Playwright as described in docs/UI-TESTS.md.")
    with tempfile.TemporaryDirectory(prefix="vision-ui-") as temp:
        env = dict(os.environ)
        env.pop("VISION_RPC_URL", None)
        env.pop("VISION_DB", None)
        proc = subprocess.Popen(
            [sys.executable, "-u", str(args.app_root / "app.py"), "--port", "0", "--db", str(Path(temp) / "test.sqlite3")],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
        )
        try:
            lines = queue.Queue()
            threading.Thread(target=lambda: lines.put(proc.stdout.readline()), daemon=True).start()
            try:
                banner = lines.get(timeout=15)
            except queue.Empty:
                raise RuntimeError("Local test server did not start within 15 seconds.")
            match = re.search(r"http://127\.0\.0\.1:\d+", banner)
            if not match:
                raise RuntimeError("Local test server failed to start: " + banner)
            base = match.group(0)
            with sync_playwright() as playwright:
                launch = {"headless": True}
                if os.getenv("VISION_TEST_CHROMIUM"):
                    launch["executable_path"] = os.environ["VISION_TEST_CHROMIUM"]
                browser = playwright.chromium.launch(**launch)
                try:
                    page = browser.new_page(viewport={"width": 1440, "height": 1050})
                    page.set_default_timeout(10000)
                    js_errors = []
                    page.on("pageerror", lambda error: js_errors.append(str(error)))
                    page.goto(base)
                    expect(page.locator("#event-rows tr")).to_have_count(6)
                    expect(page.locator("#connection")).to_contain_text("RPC not configured")
                    expect(page.locator("#event-rows")).to_contain_text("Synthetic")
                    if destination:
                        capture_screens(page, Path(destination))
                    if args.capture_only:
                        return
                    page.locator('[data-view="case"]').click()
                    page.get_by_role("link",name="Read the fictional case").click()
                    expect(page.get_by_role("heading",level=1)).to_contain_text("actually a gain")
                    page.get_by_text("Inspect the four fixture records and their price sources").click()
                    expect(page.locator(".sources")).to_contain_text("synthetic://ledger/opening-1")
                    for width in (1440, 768, 390, 320):
                        page.set_viewport_size({"width":width,"height":900})
                        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"Report overflow: {width}px"
                    page.set_viewport_size({"width":1440,"height":1050})
                    page.go_back()
                    page.locator('[data-view="explore"]').click()
                    page.locator("#load-demo").click()
                    expect(page.locator("#query")).to_have_value(re.compile(r"^0x[0-9a-f]{40}$"))
                    page.locator(".record-button").first.focus()
                    page.keyboard.press("Enter")
                    expect(page.locator("#source-summary")).to_be_focused()
                    expect(page.locator("#record-detail")).to_be_visible()
                    expect(page.locator("#record-json")).to_contain_text('"dataset": "synthetic"')
                    page.keyboard.press("Tab")
                    if page.locator("#record-json").evaluate("(el) => el === document.activeElement"):
                        page.keyboard.press("Tab")
                    expect(page.locator("#return-record")).to_be_focused()
                    page.keyboard.press("Enter")
                    expect(page.locator(".record-button").first).to_be_focused()
                    expect(page.locator("#crawl-button")).to_be_disabled()
                    expect(page.locator("#rpc-help")).to_contain_text("Import unavailable")
                    exercise_index_states(page, expect, base)
                    page.locator("#query").fill("no-such-record-vision-ui-test")
                    page.locator('#search-form button').click()
                    expect(page.locator("#no-events")).to_be_visible()
                    page.locator("#load-demo").click()
                    expect(page.locator("#event-rows tr")).to_have_count(6)
                    page.locator('[data-view="labels"]').click()
                    expect(page.locator(".label-card")).to_have_count(14)
                    expect(page.locator("#label-title")).to_be_focused()
                    expect(page.locator("#label-list")).to_contain_text("Reference")
                    page.locator("#label-query").fill("no-fixture-label")
                    page.locator("#label-query").press("Enter")
                    expect(page.locator("#label-status")).to_contain_text("No matching labels")
                    # A directory request failure must be different from an empty result.
                    page.route("**/api/search?q=paused-label", lambda route: route.fulfill(status=503, json={"error": "Fixture paused."}))
                    page.locator("#label-query").fill("paused-label")
                    page.locator("#label-query").press("Enter")
                    expect(page.locator("#label-status")).to_contain_text("Directory unavailable")
                    page.unroute("**/api/search?q=paused-label")
                    page.locator("#label-query").fill("Atlas")
                    page.locator("#label-form button").click()
                    expect(page.locator(".label-card")).to_have_count(1)
                    expect(page.locator(".label-card")).to_contain_text("Synthetic")
                    page.locator(".label-card button").click()
                    expect(page.locator("#view-explore")).to_be_visible()
                    expect(page.locator("#explore-title")).to_be_focused()
                    page.go_back()
                    expect(page.locator("#label-query")).to_have_value("Atlas")
                    expect(page.locator(".label-card")).to_have_count(1)
                    page.go_forward()
                    expect(page.locator("#view-explore")).to_be_visible()
                    exercise_transfer_review(page, expect, args.app_root, destination)
                    page.locator('[data-view="case"]').click()
                    expect(page.locator("#case-state")).to_have_text("illustrative")
                    original = page.request.get(base + "/api/case").json()
                    page.locator("#simulate-gains").fill("1000")
                    page.locator("#simulate-income").fill("50")
                    page.locator("#simulate-form button").click()
                    preview = page.locator("#simulate-result")
                    expect(preview).to_contain_text("Preview only")
                    expect(preview).to_contain_text("Gains difference: 1250 USD")
                    page.locator("#simulate-gains").fill("2000")
                    expect(preview).to_be_hidden()
                    pending = []
                    page.route("**/api/simulate", lambda route: pending.append(route), times=1)
                    calculate = page.locator("#simulate-form button")
                    with page.expect_request("**/api/simulate"):
                        calculate.click()
                    page.locator("#simulate-income").fill("80")
                    pending[0].continue_()
                    expect(calculate).not_to_have_attribute("aria-busy", "true")
                    expect(preview).to_be_empty()
                    calculate.click()
                    expect(preview).to_contain_text("Gains difference: 250 USD")
                    expect(preview).to_contain_text("Income difference: 100 USD")
                    page.locator("#simulate-income").fill("")
                    expect(preview).to_be_hidden()
                    assert page.request.get(base + "/api/case").json() == original, "Preview persisted baseline changes"
                    note = "Synthetic UI smoke test: more price-source evidence needed."
                    page.locator("#review-note").fill(note)
                    page.locator("#review-form button").click()
                    expect(page.locator("#review-result")).to_contain_text(note)
                    with page.expect_download() as event:
                        page.locator("#export").click()
                    payload = json.loads(Path(event.value.path()).read_text())
                    assert payload["dataset"] == "synthetic"
                    assert payload["result"]["evidence_hash"] == original["result"]["evidence_hash"]
                    page.locator('[data-view="scope"]').click()
                    expect(page.locator("#view-scope")).to_be_visible()
                    page.locator(".skip").focus()
                    page.keyboard.press("Enter")
                    expect(page.locator("#scope-title")).to_be_focused()
                    assert page.url.endswith("#scope")
                    page.go_back()
                    expect(page.locator("#view-case")).to_be_visible()
                    for width in (1440, 768, 390, 320):
                        page.set_viewport_size({"width": width, "height": 900})
                        for view in ("explore", "transfer-review", "labels", "case", "scope"):
                            page.locator('[data-view="' + view + '"]').click()
                            expect(page.locator("#view-" + view)).to_be_visible()
                            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"Overflow: {view}, {width}px"
                    page.set_viewport_size({"width": 390, "height": 844})
                    page.locator('[data-view="explore"]').click()
                    page.locator("#load-demo").click()
                    expect(page.locator("#event-rows tr")).to_have_count(6)
                    with page.expect_download() as event:
                        page.locator(".export-search").click()
                    index = json.loads(Path(event.value.path()).read_text())
                    assert index, "Empty indexed-evidence export"
                    exercise_replay_dashboard(page, expect, base, args.app_root, destination)
                    exercise_capture_time(page, expect, base, args.app_root)
                    exercise_attempt_summary(page, expect, base, args.app_root)
                    exercise_transfer_directions(page, expect, base, args.app_root)
                    exercise_incomplete_selections(page, expect, base, args.app_root)
                    exercise_saved_selections(page, expect, base)
                    exercise_atlas_and_matrix(page, expect, base)
                    exercise_atlas_touch(browser, base)
                    from watch_ui import exercise_watch
                    exercise_watch(page, expect, base, args.app_root)
                    assert not js_errors, js_errors
                    print("PASS: loopback workbench, Vault review, replay dashboard filters, row diffs, watch-to-case workflow, offline incident intake, checked individual and paired reviewer responses, responsive layouts and verified packet downloads.")
                finally:
                    browser.close()
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


if __name__ == "__main__":
    main()
