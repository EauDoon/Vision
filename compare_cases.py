"""Compare two exported Vision cases offline and render a reviewable report."""
import argparse
from html import escape
import json
import unicodedata

from file_output import print_report, write_new
from watch_cases import read_packet
from watch_compare import compare, compare_branches, compare_impact, compare_series


LABELS = {
    "identical": "Identical packet content",
    "forward-consistent": "Right packet is consistent with an extension of the left",
    "reverse-consistent": "Left packet is consistent with an extension of the right",
    "order-indeterminate": "The differences do not establish an order",
    "divergent": "The snapshots contain conflicting evidence or history",
    "different-scope": "Different case or watch scope",
}
COUNTS = {
    "observed_blocks": "Observed blocks",
    "unobserved_blocks": "Unobserved blocks",
    "observed_events": "Observed events in the watch",
    "attached_alerts": "Alerts attached to the case",
    "attached_unique_events": "Distinct events behind those alerts",
    "history_entries": "Case history entries",
}
COVERAGE = {
    "observed_gained": "Observed on right only",
    "observed_lost": "Observed on left only",
    "empty_gained": "Observed empty on right only",
    "empty_lost": "Observed empty on left only",
}


def display(value):
    if value is None:
        return "—"
    if isinstance(value, (list, dict)):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return "".join(f"\\u{ord(c):04x}" if unicodedata.category(c) in ("Cc", "Cf", "Cs") else c
                   for c in str(value))


def intervals(ranges):
    return ", ".join(str(lo) if lo == hi else f"{lo}–{hi}" for lo, hi in ranges) or "None"


def headline(report):
    if "steps" in report:
        return f'File order only. Endpoints {report["endpoints"]}. Steps to review {len(report["review_steps"])}.'
    if "decisions" in report:
        return f'Copy comparison. Disagreements on {len(report["disagreements"])} baseline alerts.'
    return LABELS[report["relationship"]]


def series_sections(report):
    yield "File order", ("Position", "SHA-256"), list(enumerate(report["packets"], 1))
    if "timeline" in report:
        timeline = report["timeline"]
        if timeline is None:
            yield "Timeline withheld", ("From file", "To file", "Relationship"), [
                (p["start"], p["end"], p["relationship"]) for p in report["incompatible_pairs"]]
        else:
            yield "Linked net extremes by asset", ("Asset", "Low raw", "File", "High raw", "File",
                                                   "Largest interim change from first", "File", "Last minus first"), [
                (r["asset"], r["minimum"], r["minimum_file"], r["maximum"], r["maximum_file"],
                 r["interim_delta"], r["interim_file"], r["endpoint_delta"]) for r in timeline["assets"]]
            yield "Queue history by event", ("Event", "Pending files", "Every file", "Reasons by file"), [
                (r["event_id"], intervals(r["spans"]), "yes" if r["every_file"] else "no",
                 " / ".join(str(h["file"]) + ": " + ", ".join(h["reasons"]) for h in r["reason_history"]))
                for r in timeline["pending"]] or [("None", "No pending events", "", "")]
    transitions = {}
    for step in report["steps"]:
        number = step["start"]
        attention = number in report["review_steps"]
        yield f'Step {number}', ("From", "To", "Relationship", "Review"), [
            (number, step["end"], step["relationship"], "yes" if attention else "no")]
        impact = step["impact"]
        if impact is None:
            yield f"Step {number} · Impact withheld", ("Scope differences", "Conflicts"), [
                (", ".join(step["scope_differences"]) or "none", step["conflicts"])]
            transitions.clear()
            continue
        if impact["flows"]:
            yield f"Step {number} · Linked net", ("Asset", "Earlier file raw", "Next file raw", "Change"), [
                (r["asset"], r["before_net"], r["after_net"], r["delta"]) for r in impact["flows"]]
        rows = []
        for task in impact["follow_up"]:
            event, change = task["event_id"], task["change"]
            reversal = None
            if change in ("entered queue", "left queue"):
                reversal = transitions.get(event)
                transitions[event] = number
            rows.append((event, change, ", ".join(task["before"]) or "none",
                         ", ".join(task["after"]) or "none", reversal))
        yield f"Step {number} · Queue", ("Event", "Change", "From reasons", "To reasons", "Reverses step"), (
            rows or [("None", "No pending events", "", "", "")])


def branch_sections(report):
    yield "Inputs", ("Copy", "SHA-256", "Relative to baseline"), [
        ("Baseline", report["base"], "original"), ("Left", report["left"], report["left_relationship"]),
        ("Right", report["right"], report["right_relationship"])]
    yield "Comparison scope", ("Scope", "Between copies"), [(report["scope"], report["peer_relationship"])]

    def trail(entries):
        return " → ".join(f'#{e["id"]} {e["status"]} ({e["at"]})' for e in entries) or "No new decision"

    for label, outcomes in (("Disagreements", ("disagreement",)), ("One-sided decisions", ("left only", "right only")),
                            ("Same ending state", ("same status",))):
        rows = [(r["alert_id"], r["event_id"], r["rule_name"], r["initial"], trail(r["left"]), trail(r["right"]))
                for r in report["decisions"] if r["outcome"] in outcomes]
        yield label, ("Alert", "Event", "Rule", "Baseline", "Left decisions", "Right decisions"), (
            rows or [("None", "", "", "", "", "")])


def sections(report):
    if "steps" in report:
        yield from series_sections(report)
        return
    if "decisions" in report:
        yield from branch_sections(report)
        return
    left, right = report["before"], report["after"]
    yield "Input packets", ("Field", "Left", "Right"), [
        ("SHA-256", left["sha256"], right["sha256"]),
        ("Source", left["scope"]["source"], right["scope"]["source"]),
        ("Address", left["scope"]["address"], right["scope"]["address"]),
        ("Block range", f'{left["scope"]["start"]}–{left["scope"]["end"]}',
         f'{right["scope"]["start"]}–{right["scope"]["end"]}'),
        ("Watch", left["watch_name"], right["watch_name"]),
        ("Watch ID", left["scope"]["watch_id"], right["scope"]["watch_id"]),
        ("Case title", left["case_title"], right["case_title"]),
        ("Case ID", left["scope"]["case_id"], right["scope"]["case_id"]),
        ("Case state", left["status"], right["status"]),
    ]
    if "impact" in report:
        impact = report["impact"]
        if impact is None:
            yield "Impact withheld", ("Reason",), [("Scope or history is incompatible.",)]
        else:
            yield "Linked net changes", ("Asset", "Left raw", "Right raw", "Change"), [
                (r["asset"], r["before_net"], r["after_net"], r["delta"]) for r in impact["flows"]]
            yield "Review queue changes", ("Event", "Change", "Left reasons", "Right reasons"), [
                (r["event_id"], r["change"], ", ".join(r["before"]) or "none", ", ".join(r["after"]) or "none")
                for r in impact["follow_up"]] or [("None", "Neither snapshot has pending events", "", "")]
    if report["scope_differences"]:
        yield "Incompatible fields", ("Field",), [(key,) for key in report["scope_differences"]]
    if report["relationship"] == "different-scope":
        return
    yield "Snapshot counts", ("Measure", "Left", "Right"), [
        (label, left["counts"][key], right["counts"][key]) for key, label in COUNTS.items()]
    yield "Coverage changes", ("Observation", "Inclusive block range"), [
        (label, intervals(report["coverage"][key])) for key, label in COVERAGE.items()]
    alerts = report["alerts"]
    attachments = []
    for side, key in (("Right", "added"), ("Left", "removed")):
        for item in alerts[key]:
            attachments.append((side, item["id"], item["rule_id"], item["rule_name"], item["block_number"],
                                item["event_id"], item["direction"], item["raw_amount"], item["asset"], item["status"]))
    if attachments:
        yield "Case attachments", ("Snapshot", "Alert ID", "Rule ID", "Rule", "Block", "Event",
                                   "Direction", "Raw amount", "Asset", "State"), attachments
    moves = alerts["status_changes"]
    if moves:
        yield "Alert state changes", ("Alert ID", "Left", "Right"), [(m["id"], m["before"], m["after"]) for m in moves]
    triage = []
    for change in alerts["triage_changes"]:
        for side, tail in [("Left", "before_only"), ("Right", "after_only")]:
            for entry in change[tail]:
                triage.append((side, change["id"], entry["id"], entry["status"]))
    if triage:
        yield "Alert triage history", ("Snapshot", "Alert ID", "Entry", "State"), triage
    history = report["history"]
    entries = []
    for side, tail in [("Left", "before_only"), ("Right", "after_only")]:
        for item in history[tail]:
            entries.append((side, item["id"], item["action"], item.get("alert_id"), item.get("text", "")))
    if entries:
        yield f'Case history after {history["common_prefix"]} shared entries', ("Snapshot", "Entry", "Action", "Alert ID", "Note"), entries
    rule_changes = report["rules"]["enabled_changes"]
    if rule_changes:
        yield "Rule settings", ("Rule ID", "Left", "Right"), [
            (r["id"], r["before"], r["after"]) for r in rule_changes]
    metadata = report.get("metadata_changes", [])
    if metadata:
        yield "Case and watch metadata", ("Field", "Left", "Right"), [
            (m["field"], m["before"], m["after"]) for m in metadata]
    if report["conflicts"]:
        facts = []
        for conflict in report["conflicts"]:
            details = []
            for key, value in conflict.items():
                if key == "kind":
                    continue
                if key == "ranges":
                    value = intervals(value)
                elif key == "directions":
                    value = " and ".join(value)
                label = {"id": "Record", "before": "Left", "after": "Right"}.get(key, key.replace("_", " ").capitalize())
                details.append(f"{label} = {value}")
            facts.append((conflict["kind"], " · ".join(details)))
        yield "Conflicts", ("Disagreement", "Evidence"), facts


def render_text(report):
    lines = ["Vision case comparison", headline(report),
             "Origin unproven. Local identifiers and consistent histories cannot identify a shared database."]
    for title, header, rows in sections(report):
        lines.extend(("", title, " | ".join(header)))
        lines.extend(" | ".join(display(v) for v in row) for row in rows)
    lines.extend(("", "Evidence limits", *report["limits"]))
    return "\n".join(lines) + "\n"


STYLE = """
:root{color-scheme:light;font:16px/1.5 system-ui,sans-serif;color:#193a30;background:#f4f3eb}
*{box-sizing:border-box}body{max-width:76rem;margin:0 auto;padding:clamp(1rem,4vw,3.4rem)}
header{padding-bottom:1rem;border-bottom:2px solid #194c3c}h1{margin:0;font:500 clamp(2rem,6vw,3.6rem) Georgia,serif}
h2{font-size:1.25rem;margin:1.7rem 0 .5rem}.outcome{font-weight:700}p{max-width:80ch}
.scroll{overflow:auto;background:#fffef8;border:1px solid #bbcbbf}table{width:100%;border-collapse:collapse}
th,td{text-align:left;vertical-align:top;padding:.55rem .8rem;border-bottom:1px solid #dce2d9;overflow-wrap:anywhere}
th{background:#e4eee3}tbody tr:last-child td{border:0}li{margin:.3rem 0}
@media print{body{background:white;padding:0;font-size:10pt}.scroll{overflow:visible}h2{break-after:avoid}tr{break-inside:avoid}}
"""


def render_html(report):
    def cell(tag, value):
        return f"<{tag}>{escape(display(value))}</{tag}>"
    output = ['<!doctype html><html lang="en"><head><meta charset="utf-8">',
              '<meta name="viewport" content="width=device-width, initial-scale=1">',
              "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">",
              "<title>Vision case comparison</title><style>", STYLE, "</style></head><body><main>",
              "<header><h1>Case comparison</h1><p class=\"outcome\">", escape(headline(report)),
              "</p><p>Origin unproven. Local identifiers and consistent histories cannot identify a shared database.</p></header>"]
    for title, header, rows in sections(report):
        output += ["<section><h2>", escape(title), '</h2><div class="scroll"><table aria-label="',
                   escape(title, quote=True), '"><thead><tr>']
        output.extend(cell("th", h) for h in header)
        output.append("</tr></thead><tbody>")
        for row in rows:
            output.append("<tr>" + "".join(cell("td", value) for value in row) + "</tr>")
        output.append("</tbody></table></div></section>")
    output.append("<section><h2>Evidence limits</h2><ul>")
    output.extend(cell("li", limit) for limit in report["limits"])
    output.append("</ul></section></main></body></html>")
    return "".join(output) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("left", metavar="LEFT.json", help="First case export")
    parser.add_argument("right", metavar="RIGHT.json", help="Second case export")
    parser.add_argument("--format", choices=("text", "json", "html"), default="text",
                        help="Text summary, machine-readable differences, or self-contained HTML")
    parser.add_argument("-o", "--output", metavar="NEW_FILE", help="Save the report to a new file")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--impact", action="store_true", help="Include net changes by asset and event review queue changes")
    mode.add_argument("--then", action="append", metavar="FILE", help="Compare another export in order (up to six)")
    mode.add_argument("--base", action="append", metavar="FILE", help="Compare triage on both copies against a baseline")
    parser.add_argument("--timeline", action="store_true",
                        help="With --then, summarize raw asset extremes and queue spans by file")
    args = parser.parse_args(argv)
    if args.timeline and not args.then:
        parser.error("--timeline requires at least one --then export.")
    inputs = [("Left input", args.left), ("Right input", args.right)]
    if args.then:
        if len(args.then) > 6:
            parser.error("Choose up to six additional exports.")
        inputs.extend((f"Input {i}", path) for i, path in enumerate(args.then, 3))
    if args.base is not None:
        if len(args.base) != 1:
            parser.error("Choose one baseline.")
        inputs.insert(0, ("Baseline input", args.base[0]))
    packets = []
    for side, path in inputs:
        try:
            packets.append(read_packet(path))
        except (OSError, ValueError, RecursionError):
            parser.exit(1, f"{side} failed verification. Check the local file, scope and evidence.\n")
    try:
        if args.then:
            result = compare_series(packets, timeline=args.timeline)
        elif args.base is not None:
            result = compare_branches(*packets)
        else:
            result = compare_impact(*packets) if args.impact else compare(*packets)
        if args.format == "json":
            rendered = json.dumps(result, ensure_ascii=True, indent=2, allow_nan=False) + "\n"
        elif args.format == "html":
            rendered = render_html(result)
        else:
            rendered = render_text(result)
    except ValueError as exc:
        if args.base is not None:
            parser.exit(1, f"Unable to compare branches. {exc}\n")
        parser.exit(1, "Unable to compare the verified packets.\n")
    except RecursionError:
        parser.exit(1, "Unable to compare the verified packets.\n")
    if args.output is None:
        print_report(rendered)
    else:
        try:
            write_new(args.output, rendered.encode("utf-8"))
        except FileExistsError:
            parser.exit(1, "Output already exists. Choose a new filename.\n")
        except OSError as error:
            parser.exit(1, f"Unable to write the comparison report: {error.strerror}.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
