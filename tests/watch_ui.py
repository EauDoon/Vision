"""Real-browser acceptance for a persistent synthetic watch and its investigation."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import parse_qs, urlsplit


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
    expect(page.locator("#workspace")).not_to_have_attribute("aria-busy", "true")
    page.locator("#group-events").check()
    expect(page.locator("#alerts")).to_contain_text("1 matching alert")
    page.get_by_role("button", name="Review matching alerts").click()
    expect(page.locator("#alerts")).to_contain_text("Incoming ETH · new")
    page.locator("#clear-alert-event").click()
    expect(page.locator("#workspace")).not_to_have_attribute("aria-busy", "true")
    page.locator("#alerts summary").first.click()
    page.get_by_label("New case title").fill("Treasury review")
    page.get_by_role("button", name="Open case", exact=True).click()
    expect(page.locator("#case-heading")).to_contain_text("Treasury review")
    with page.expect_download() as early_download:
        page.get_by_role("link", name="Download case packet").click()
    earlier = Path(early_download.value.path())
    page.get_by_role("button", name="Collect next window").click()
    expect(page.locator("#progress")).to_have_text("8 / 8")
    expect(page.locator("#alerts > li")).to_have_count(2)
    page.locator("#alerts summary").first.click()
    page.get_by_role("button", name="Attach to selected case", exact=False).click()
    expect(page.locator("#case-meta")).to_contain_text("2 linked alert")
    # The case count updates before the remaining lists finish refreshing.
    expect(page.locator("#workspace")).not_to_have_attribute("aria-busy", "true")
    page.locator("#seek-start").fill("1100007")
    page.locator("#seek-end").fill("1100007")
    expect(page.locator("#seek-start")).to_have_value("1100007")
    expect(page.locator("#seek-end")).to_have_value("1100007")
    page.get_by_role("button", name="Replay saved blocks").click()
    expect(page.locator("#replay-output")).to_contain_text("1 of 1 blocks observed · 0 saved events")
    replay = page.get_by_role("button", name="Replay saved blocks")
    output = page.locator("#replay-output")
    page.locator("#seek-start").fill("1100006")
    expect(output).to_be_empty()
    replay.click()
    expect(output).to_contain_text("2 of 2 blocks observed")
    page.route("**/api/watch/replay/**", lambda route: route.fulfill(
        status=503, json={"error": "Fixture replay interrupted."}), times=1)
    replay.click()
    expect(page.locator("#message")).to_contain_text("Fixture replay interrupted.")
    expect(output).to_be_empty()
    replay.click()
    expect(output).to_contain_text("2 of 2 blocks observed")
    page.locator("#refresh").click()
    expect(output).to_be_empty()
    # Refresh clears the replay before it finishes reloading the case form.
    expect(page.locator("#workspace")).not_to_have_attribute("aria-busy", "true")
    page.locator("#case-note").fill("Verified both incoming fixture records.")
    page.get_by_role("button", name="Add note").click()
    expect(page.locator("#history")).to_contain_text("Verified both incoming fixture records.")
    page.get_by_role("button", name="Close case").click()
    expect(page.get_by_role("button", name="Reopen case")).to_be_visible()
    page.reload()
    expect(page.locator("#case-heading")).to_contain_text("Treasury review")
    expect(page.locator("#watch-state")).to_have_text("complete")
    expect(page.locator("#workspace")).not_to_have_attribute("aria-busy", "true")
    page.locator("#inbox-rule").select_option(label="Incoming ETH")
    expect(page.locator("#workspace")).not_to_have_attribute("aria-busy", "true")
    page.locator("#inbox-filter").select_option("dismissed")
    expect(page.locator("#alerts")).to_contain_text("No alerts match")
    page.locator("#inbox-filter").select_option("new")
    expect(page.locator("#alerts > li")).to_have_count(2)
    page.locator("#inbox-linked").select_option("no")
    expect(page.locator("#alerts")).to_contain_text("No alerts match")
    page.locator("#inbox-linked").select_option("yes")
    expect(page.locator("#alerts > li")).to_have_count(2)
    page.get_by_role("button", name="Find cases for this event").first.click()
    expect(page.locator("#case-event")).to_have_value("fixture:eth:5")
    expect(page.locator("#cases")).to_contain_text("Treasury review")
    page.locator("#clear-search").click()
    expect(page.locator("#case-event")).to_have_value("")
    page.locator("#inbox-linked").select_option("")
    page.get_by_role("button", name="All alerts for this event").first.click()
    expect(page.locator("#alert-event")).to_have_value("fixture:eth:5")
    expect(page.locator("#alerts > li")).to_have_count(1)
    expect(page.locator("#inbox-rule")).to_have_value("")
    page.locator("#alert-event").fill("fixture:eth:50")
    page.locator("#alert-event").press("Enter")
    expect(page.locator("#alerts")).to_contain_text("No alerts match")
    page.locator("#clear-alert-event").click()
    expect(page.locator("#alerts > li")).to_have_count(2)
    page.locator("#case-search").fill("missing note")
    page.locator("#case-search").press("Enter")
    expect(page.locator("#cases")).to_contain_text("No investigations match")
    page.locator("#case-search").fill("BOTH INCOMING")
    page.locator("#case-search").press("Enter")
    expect(page.locator("#cases")).to_contain_text("Latest matching note · Verified both incoming fixture records.")
    expect(page.locator("#cases")).to_contain_text("Treasury review")
    page.locator("#case-status").select_option("open")
    expect(page.locator("#cases")).to_contain_text("No investigations match")
    page.locator("#refresh").click()
    expect(page.locator("#workspace")).not_to_have_attribute("aria-busy", "true")
    expect(page.locator("#cases")).to_contain_text("No investigations match")
    page.locator("#clear-search").click()
    expect(page.locator("#cases")).to_contain_text("Treasury review")
    with page.expect_download() as downloaded:
        page.get_by_role("link", name="Download case packet").click()
    path = Path(downloaded.value.path())
    case = json.loads(path.read_text())["case"]
    assert case["status"] == "closed" and len(case["alerts"]) == 2
    subprocess.run([sys.executable, str(root / "watch_cases.py"), "--verify", str(path)], check=True)
    page.get_by_text("Hand off this case for review", exact=True).click()
    expect(page.locator("#handoff-example")).to_contain_text("vision-investigation-" + str(case["id"]) + ".json")
    with tempfile.TemporaryDirectory() as temp:
        output = Path(temp) / "comparison.html"
        subprocess.run([sys.executable, str(root / "compare_cases.py"), str(earlier), str(path),
                        "--format", "html", "--output", str(output)], check=True)
        incident = Path(temp) / "incident.json"
        intake = Path(temp) / "intake.html"
        tool = str(root / "incident_handoff.py")
        question = "Which finalized window witnessed the second incoming receipt?"
        attention = case["alerts"][-1]
        subprocess.run([sys.executable, tool, "prepare", str(path), "--title", "Treasury receipt handoff",
                        "--by", "Research desk", "--purpose", "Review saved coverage", "--question",
                        str(attention["id"]), question, "--question", str(attention["id"]),
                        "Why was this transfer made?", "--output", str(incident)], check=True)
        subprocess.run([sys.executable, tool, "inspect", str(incident), "--format", "html",
                        "--output", str(intake)], check=True)
        response = Path(temp) / "returned.json"
        checked_response = Path(temp) / "returned.html"
        subprocess.run([sys.executable, tool, "respond", str(incident), "--by", "Review desk",
                        "--supported", "1", "window", "1100004..1100007", "Checked the indexed window.",
                        "--unresolved", "2", "The case gives no reason for the transfer.",
                        "-o", str(response)], check=True)
        subprocess.run([sys.executable, tool, "check-response", str(incident), str(response),
                        "--format", "html", "-o", str(checked_response)], check=True)
        second_return = Path(temp) / "second-return.json"
        paired_report = Path(temp) / "paired.html"
        subprocess.run([sys.executable, tool, "respond", str(incident), "--by", "Second review desk",
                        "--contradicted", "1", "window", "1100000..1100003", "The earlier window differs.",
                        "--supported", "2", "amount", "native:125000000000000000", "Only the amount was compared.",
                        "-o", str(second_return)], check=True)
        subprocess.run([sys.executable, tool, "compare-responses", str(incident), str(response), str(second_return),
                        "--format", "html", "-o", str(paired_report)], check=True)
        offline = page.context.browser.new_context(offline=True, java_script_enabled=False)
        try:
            result = offline.new_page()
            requests = []
            result.on("request", lambda req: requests.append(req.url))
            result.goto(output.as_uri())
            expect(result.get_by_role("heading", name="Case comparison")).to_be_visible()
            expect(result.get_by_role("table", name="Case attachments")).to_contain_text("fixture:eth:5")
            expect(result.get_by_role("table", name="Coverage changes")).to_contain_text("1100004–1100007")
            expect(result.get_by_text("Verified both incoming fixture records.", exact=True)).to_be_visible()
            for width in (1280, 390, 320):
                result.set_viewport_size({"width": width, "height": 860})
                assert result.evaluate("document.documentElement.scrollWidth <= innerWidth")
            result.goto(intake.as_uri())
            expect(result.locator("#questions li").filter(has_text=question)).to_be_visible()
            expect(result.locator("body")).to_contain_text(attention["event_id"])
            expect(result.locator("body")).to_contain_text("Research desk")
            for width in (1280, 390, 320):
                result.set_viewport_size({"width": width, "height": 860})
                assert result.evaluate("document.documentElement.scrollWidth <= innerWidth")
            result.goto(checked_response.as_uri())
            expect(result.locator("body")).to_contain_text(question)
            expect(result.locator("body")).to_contain_text("1100004..1100007")
            expect(result.locator("body")).to_contain_text("The case gives no reason for the transfer.")
            expect(result.locator("body")).to_contain_text(attention["event_id"])
            for width in (1280, 390, 320):
                result.set_viewport_size({"width": width, "height": 860})
                assert result.evaluate("document.documentElement.scrollWidth <= innerWidth")
            result.goto(paired_report.as_uri())
            for fact in (question, attention["event_id"], "1100000..1100003", "1100004..1100007",
                         "Only the amount was compared.", "The case gives no reason for the transfer."):
                expect(result.locator("body")).to_contain_text(fact)
            for width in (1280, 390, 320):
                result.set_viewport_size({"width": width, "height": 860})
                assert result.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert all(url.startswith("file:") for url in requests), requests
        finally:
            offline.close()
    page.get_by_role("button", name="Reopen case").click()
    expect(page.locator("#history")).to_contain_text("reopened")
    page.locator("#selected summary").first.click()
    page.get_by_role("button", name="Archive watch").click()
    expect(page.locator("#watch-state")).to_have_text("Archived")
    page.get_by_role("button", name="Restore watch").click()
    expect(page.locator("#watch-state")).to_have_text("complete")
    expect(page.locator("#workspace")).not_to_have_attribute("aria-busy", "true")
    page.locator("#direction").select_option("out")
    page.locator("#preview-rule").click()
    expect(page.locator("#draft-result")).to_contain_text("1 matching transfer")
    page.locator("#draft-result summary").click()
    expect(page.locator("#draft-result")).to_contain_text("fixture:eth:2")
    expect(page.locator("#alerts > li")).to_have_count(2)
    page.locator("#rule-name").fill("Vault outflow")
    expect(page.locator("#draft-result")).to_be_empty()
    page.get_by_role("button", name="Save rule").click()
    expect(page.locator("#watch-pending summary")).to_contain_text("Watches awaiting evaluation · 1")
    page.locator("#watch-pending summary").click()
    expect(page.locator("#watch-pending")).to_contain_text("Pending rules 1 · Distinct saved blocks 8")
    page.get_by_role("button", name="Find gaps and overlaps").click()
    expect(page.locator("#rule-map summary")).to_have_text(["No match · 3", "Multiple rules · 0", "One rule · 3"])
    row = page.locator("#rules > li").filter(has_text="Vault outflow")
    row.get_by_role("button", name="Evaluate this rule").click()
    expect(page.locator("#watch-pending")).to_be_empty()
    expect(page.locator("#rule-map")).to_be_empty()
    expect(page.locator("#alerts > li")).to_have_count(1)
    expect(page.locator("#alerts")).to_contain_text("Vault outflow")
    page.locator("#direction").select_option("in")
    page.locator("#rule-name").fill("Second review")
    page.get_by_role("button", name="Save rule").click()
    page.locator("#rules > li").filter(has_text="Second review").get_by_role("button", name="Evaluate this rule").click()
    boxes = page.locator("#alerts input[type=checkbox]")
    expect(boxes).to_have_count(2)
    for i in range(2):
        boxes.nth(i).check()
    page.locator("#group-triage").click()
    expect(page.locator("#alerts strong").filter(has_text="reviewed")).to_have_count(2)
    for i in range(2):
        boxes.nth(i).check()
    page.locator("#group-title").fill("Joint case")
    page.locator("#group-open").click()
    expect(page.locator("#case-heading")).to_contain_text("Joint case")
    expect(page.locator("#case-meta")).to_contain_text("2 linked alert")
    expect(page.locator("#workspace")).not_to_have_attribute("aria-busy", "true")
    boxes.first.check()
    expect(page.locator("#group-open")).to_be_disabled()
    expect(page.locator("#watches option:checked")).to_contain_text("2 open cases")
    page.locator("#new-watch summary").click()
    page.locator("#watch-name").fill("Second watch")
    page.get_by_role("button", name="Save watch").click()
    expect(page.locator("#watch-heading")).to_have_text("Second watch")
    expect(page.locator("#workspace")).not_to_have_attribute("aria-busy", "true")
    expect(page.locator("#watches option:checked")).to_contain_text("0 new alerts")
    page.locator("#copy-source").select_option(index=1)
    page.get_by_role("button", name="Copy rules here").click()
    expect(page.locator("#rules > li")).to_have_count(3)
    expect(page.locator("#alerts")).to_contain_text("No alerts match")
    expect(page.locator("#progress")).to_have_text("0 / 8")
    expect(page.locator("#workspace")).not_to_have_attribute("aria-busy", "true")
    incoming = page.locator("#rules > li").filter(has_text="Incoming ETH")
    compare = incoming.get_by_role("button", name="Compare with draft")
    compare.click()
    result = page.locator("#draft-result")
    expect(result).to_contain_text("0 of 8 observed blocks")
    for total in (4, 8):
        page.get_by_role("button", name="Collect next window").click()
        expect(page.locator("#progress")).to_have_text(f"{total} / 8")
        expect(page.locator("#workspace")).not_to_have_attribute("aria-busy", "true")
    page.locator("#rule-name").fill("Large transfers")
    page.locator("#direction").select_option("any")
    page.locator("#min-raw").fill("500000000000000000")
    compare.click()
    expect(result.locator("summary")).to_have_text(["1 retained", "1 added", "1 removed"])
    for i, n in enumerate((1, 2, 5)):
        item = result.locator("details").nth(i)
        item.locator("summary").click()
        expect(item).to_contain_text(f"fixture:eth:{n}")
    page.locator("#min-raw").fill("0")
    expect(result).to_be_empty()
    page.locator("#min-raw").fill("500000000000000000")
    compare.click()
    page.get_by_role("button", name="Replace with Large transfers").click()
    expect(incoming.get_by_role("button", name="Enable rule")).to_be_visible()
    expect(page.locator("#inbox-rule option:checked")).to_have_text("Large transfers")
    expect(page.locator("#workspace")).not_to_have_attribute("aria-busy", "true")
    expect(page.locator("#alerts > li")).to_have_count(2)
    expect(page.locator("#alerts")).to_contain_text("Large transfers")
    page.locator("#inbox-rule").select_option(label="Incoming ETH (paused)")
    expect(page.locator("#alerts")).to_contain_text("Incoming ETH")
    expect(page.locator("#alerts > li")).to_have_count(2)
    expect(page.locator("#workspace")).not_to_have_attribute("aria-busy", "true")
    expect(incoming).to_contain_text("8 of 8 saved blocks evaluated")
    page.get_by_role("button", name="Replay saved blocks").click()
    detail = page.locator("#replay-output details").filter(has_text="Inspect event fixture:eth:1")
    detail.locator("summary").click()
    detail.get_by_role("button", name="Explain alerts").click()
    expect(detail.locator("ul")).to_contain_text("Incoming ETH (paused) · Matches · evaluated · Alert #")
    expect(detail.locator("ul")).to_contain_text("Vault outflow · Mismatch · direction")
    # Keep two unsaved drafts separate while extending one existing case.
    page.locator("#inbox-rule").select_option(value="")
    expect(boxes).to_have_count(7)
    draft = page.locator("#case-note")
    idle = page.locator("#workspace")
    for index, title in enumerate(("Draft A", "Draft B")):
        expect(idle).not_to_have_attribute("aria-busy", "true")
        boxes.nth(index).check()
        page.locator("#group-title").fill(title)
        page.locator("#group-open").click()
        expect(page.locator("#case-heading")).to_contain_text(title)
        expect(idle).not_to_have_attribute("aria-busy", "true")
        expect(draft).to_have_value("")
        draft.fill(title + " text")
    boxes.nth(2).check()
    boxes.nth(3).check()
    page.locator("#group-attach").click()
    expect(page.locator("#case-meta")).to_contain_text("3 linked alert")
    expect(draft).to_have_value("Draft B text")
    expect(idle).not_to_have_attribute("aria-busy", "true")
    boxes.nth(3).check()
    expect(page.locator("#group-attach")).to_be_disabled()
    page.locator("#cases button").filter(has_text="Draft A").click()
    expect(draft).to_have_value("Draft A text")
    page.get_by_role("button", name="Add note").click()
    expect(page.locator("#history")).to_contain_text("Draft A text")
    expect(draft).to_have_value("")
    page.locator("#cases button").filter(has_text="Draft B").click()
    expect(draft).to_have_value("Draft B text")
    expect(page.locator("#history")).not_to_contain_text("Draft A text")
    expect(idle).not_to_have_attribute("aria-busy", "true")
    for width in (1440, 768, 390, 320):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"Watch page overflow at {width}px"
    exercise_filter_recovery(page, expect)


def exercise_filter_recovery(page, expect):
    # A full first page supplies a cursor that must not survive a new filter.
    idle = page.locator("#workspace")
    for endpoint, control, target, listing, retry in (
        ("inbox", "inbox-filter", "dismissed", "alerts", "Retry alerts"),
        ("cases", "case-status", "closed", "cases", "Retry investigations"),
    ):
        requests = []

        def respond(route):
            query = parse_qs(urlsplit(route.request.url).query)
            requests.append(query)
            if len(requests) in (2, 4):
                route.fulfill(status=503, json={"error": "Page interrupted."})
                return
            ids = [1] if "before" in query else range(101, 1, -1)
            status = query.get("status", ["new" if listing == "alerts" else "open"])[0]
            rows = [dict(id=i, status=status, title=f"Case {i}", case_id=None,
                         event_id=f"event-{i}", rule_name="Sample", block_number=i,
                         direction="incoming", raw_amount="1", asset="ETH") for i in ids]
            route.fulfill(json=rows)

        pattern = f"**/api/watch/{endpoint}/**"
        page.route(pattern, respond)
        try:
            rows = page.locator(f"#{listing} > li")
            more = page.locator(f"#more-{listing}")
            page.locator("#refresh").click()
            expect(rows).to_have_count(100)
            expect(idle).not_to_have_attribute("aria-busy", "true")
            if listing == "alerts":
                page.locator("#alerts input[type=checkbox]").first.check()
                expect(page.locator("#group-triage")).to_be_enabled()
            page.locator("#" + control).select_option(target)
            expect(page.locator("#message")).to_have_text("Page interrupted.")
            expect(rows).to_have_count(1)
            expect(more).to_be_hidden()
            if listing == "alerts":
                expect(page.locator("#group-triage")).to_be_disabled()
                expect(page.locator("#selection-count")).to_contain_text("0 selected")
            page.get_by_role("button", name=retry).click()
            expect(rows).to_have_count(100)
            assert requests[1] == requests[2] and "before" not in requests[2]
            assert requests[2]["status"] == [target]
            more.click()
            expect(page.locator("#message")).to_have_text("Page interrupted.")
            expect(rows).to_have_count(100)
            more.click()
            expect(rows).to_have_count(101)
            expect(more).to_be_hidden()
            assert requests[3] == requests[4] and requests[4]["before"] == ["2"]
            expect(rows.last).to_contain_text(target)
        finally:
            page.unroute(pattern, respond)
