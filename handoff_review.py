"""Build the local recipient's review of a verified Vision incident handoff."""
from html import escape
import re
import unicodedata

from handoff_packet import verify_brief
from watch_cases import MAX_PACKET_BYTES


INTEGRITY = ("The preparer name, purpose and questions are supplied by the sender. "
             "The SHA-256 checksums are unsigned. They check content consistency and provide no proof of sender identity.")
ASSETS = {"native": "native ETH"}
DIRECTIONS = {"in": "incoming", "out": "outgoing", "self": "self-transfer", "any": "any direction"}
SOURCE_FIELDS = ("byte_length", "raw_sha256", "packet_sha256", "handoff_sha256")


def make_review(case_packet, brief, source_info):
    """Project a case verified by inspect_packet/read_checked. Source data stays in its envelope."""
    checksum = case_packet["sha256"]
    brief = verify_brief(brief, case_packet)
    source = {k: source_info[k] for k in SOURCE_FIELDS}
    if (type(source["byte_length"]) is not int or not 1 <= source["byte_length"] <= MAX_PACKET_BYTES
            or any(not isinstance(source[k], str) or not re.fullmatch(r"[0-9a-f]{64}", source[k])
                   for k in SOURCE_FIELDS[1:]) or checksum != source["packet_sha256"]):
        raise ValueError("Source digests or byte count disagree with the inspected case.")
    case = case_packet["case"]
    by_id = {a["id"]: a for a in case["alerts"]}
    questions, references = [], {}
    for number, item in enumerate(brief["questions"], 1):
        aid = item["alert_id"]
        questions.append(dict(number=number, **item))
        references.setdefault(aid, []).append(number)
    alerts = []
    for aid in [*references, *(i for i in sorted(by_id) if i not in references)]:
        alert = by_id[aid]
        event = alert["evidence"]
        summary = {k:alert[k] for k in ("id","direction","asset","raw_amount","block_number","event_id",
                                        "evidence_sha256","status","created_at")}
        summary.update(focused=aid in references, question_numbers=references.get(aid, []),
                       rule=dict(alert["rule"]), witness=dict(event["witness"]), triage=alert["triage"],
                       event={k:event[k] for k in ("from_address","to_address","kind","asset","contract",
                                                   "decimals","tx_hash","log_index","timestamp","status")})
        alerts.append(summary)
    counts = dict(attached_alerts=len(alerts), attached_unique_events=len({a["event_id"] for a in alerts}),
                  focused_alerts=len(references), questions=len(questions))
    return dict(schema="vision/incident-review@1", brief={k:brief[k] for k in ("title","prepared_by","purpose")},
                questions=questions, case={k:case[k] for k in ("id","title","status","created_at")},
                watch=case["watch"], coverage=case["coverage"], counts=counts, focused_alert_ids=list(references),
                alerts=alerts, history=case["history"], source=source, integrity=INTEGRITY)


def _display(value):
    # Keep terminal escapes, directional overrides and Unicode line separators visible as data.
    # Every user-provided line stays within its field in both renderers.
    if value is None:
        return "—"
    return "".join(f"\\u{ord(c):04x}" if unicodedata.category(c) in ("Cc","Cf","Cs","Zl","Zp") else c
                   for c in str(value))


def _h(value):
    return escape(_display(value), quote=True)


def _ranges(ranges):
    return ", ".join(str(lo) if lo == hi else f"{lo}–{hi}" for lo, hi in ranges) or "None"


def _scope_fields(model):
    case, watch, cov, counts = (model[k] for k in ("case", "watch", "coverage", "counts"))
    return [
        ("Case", f'{case["title"]} (#{case["id"]})'), ("Case status", case["status"]),
        ("Case opened", case["created_at"]), ("Watch", f'{watch["name"]} (#{watch["id"]})'),
        ("Evidence source", "Bundled synthetic fixture" if watch["source"] == "synthetic" else "Ethereum mainnet RPC"),
        ("Watched address", watch["address"]), ("Requested blocks, inclusive", f'{watch["start"]}–{watch["end"]}'),
        ("Observed blocks", f'{cov["observed_blocks"]} of {cov["requested_blocks"]}'),
        ("Observed ranges", _ranges(cov["observed_ranges"])), ("Observed empty ranges", _ranges(cov["empty_ranges"])),
        ("Unobserved ranges", _ranges(cov["unobserved_ranges"])), ("Observed events across watch", cov["event_count"]),
        ("Case attachments", f'{counts["attached_alerts"]} alerts covering {counts["attached_unique_events"]} distinct events'),
        ("Alerts cited in questions", f'{counts["focused_alerts"]} of {counts["attached_alerts"]}'),
    ]


def _alert_fields(a):
    r, e, w = a["rule"], a["event"], a["witness"]
    return [
        ("Rule", f'{r["name"]} (#{r["id"]})'), ("Rule direction", DIRECTIONS[r["direction"]]),
        ("Rule minimum, raw units (inclusive)", r["min_raw"]),
        ("Rule asset", ASSETS.get(r["asset"], r["asset"])), ("Rule created", r["created_at"]),
        ("Rule enabled at export", "Yes" if r["enabled"] else "No"),
        ("Event direction relative to watch", DIRECTIONS[a["direction"]]),
        ("Observed amount, raw units", a["raw_amount"]), ("Observed asset identifier", e["asset"]),
        ("Transfer contract", e["contract"] if e["contract"] else "Native ETH"),
        ("Asset decimals", "Unknown" if e["decimals"] is None else e["decimals"]),
        ("Transfer kind", e["kind"]), ("Sender address", e["from_address"]), ("Recipient address", e["to_address"]),
        ("Event ID", a["event_id"]), ("Transaction hash", e["tx_hash"]),
        ("Log index", e["log_index"] if e["log_index"] is not None else "Native transfer"),
        ("Event time", e["timestamp"]), ("Recorded event status", e["status"]),
        ("Block", a["block_number"]), ("Block hash", w["block_hash"]), ("Parent hash", w["parent_hash"]),
        ("Witness window, inclusive", f'{w["window_start"]}–{w["window_end"]}'),
        ("Witness source", w["provider"]), ("Witness observed", w["observed_at"]),
        ("RPC scan ID", w["scan_id"] if w["scan_id"] is not None else "Fixture"),
        ("Provider-finalized tip", w["finalized_tip"] if w["finalized_tip"] is not None else "Fixture"),
        ("Event and witness SHA-256", a["evidence_sha256"]), ("Alert created", a["created_at"]),
        ("Alert status", a["status"]),
    ]


def _source_fields(model):
    s = model["source"]
    return [("Source file bytes",s["byte_length"]), ("Source file SHA-256",s["raw_sha256"]),
            ("Canonical case packet SHA-256",s["packet_sha256"]), ("Handoff SHA-256",s["handoff_sha256"])]


def _history_text(row):
    if row["action"] == "attached":
        return f'Attached alert #{row["alert_id"]}'
    if row["action"] == "note":
        return "Note · " + row["text"]
    return row["action"].capitalize()


def _alert_groups(model):
    for focused, label in ((True,"Evidence cited by questions"), (False,"Other attached alerts")):
        yield label, [a for a in model["alerts"] if a["focused"] == focused]


def render_text(model):
    brief = model["brief"]
    out = ["Vision incident handoff", _display(brief["title"]),
           "Prepared by (self-asserted) · " + _display(brief["prepared_by"]),
           "Purpose · " + _display(brief["purpose"]), "", "Questions from the preparer"]
    for q in model["questions"]:
        out.append(f'Q{q["number"]} · Alert #{q["alert_id"]} · {_display(q["question"])}')
    out.extend(("", "Return a response",
                "Run python3 incident_handoff.py respond --help and use the question numbers above. "
                "The recipient needs this original handoff to check a returned response."))
    out.extend(("", "Case and watch coverage"))
    out.extend(f"{key} · {_display(value)}" for key,value in _scope_fields(model))
    out.append(_display(model["coverage"]["limits"]))
    for title, alerts in _alert_groups(model):
        out.extend(("", f"{title} ({len(alerts)})"))
        if not alerts:
            out.append("None")
        for a in alerts:
            refs = ", ".join(f"Q{n}" for n in a["question_numbers"])
            out.extend(("", f'Alert #{a["id"]}' + (f" · {refs}" if refs else "")))
            out.extend(f"{key} · {_display(value)}" for key,value in _alert_fields(a))
            out.append("Triage history")
            out.extend(f'  #{row["id"]} · {_display(row["at"])} · {_display(row["status"])}' for row in a["triage"])
    out.extend(("", "Case history"))
    out.extend(f'  #{row["id"]} · {_display(row["at"])} · {_display(_history_text(row))}' for row in model["history"])
    out.extend(("", "Source and integrity", model["integrity"]))
    out.extend(f"{key} · {_display(value)}" for key,value in _source_fields(model))
    return "\n".join(out) + "\n"


STYLE = """
:root{color-scheme:light;font:16px/1.55 system-ui,sans-serif;color:#17392f;background:#f3f4ed}
*{box-sizing:border-box}body{margin:0}main{max-width:64rem;margin:0 auto;padding:clamp(1rem,4.5vw,3rem)}
header{padding-bottom:1.4rem;border-bottom:3px solid #305b49}
h1{font:500 clamp(2.1rem,5.5vw,3.6rem)/1.1 Georgia,serif;margin:.4rem 0 1rem}
h2{font:600 1.45rem/1.25 Georgia,serif;margin:2rem 0 .6rem}h3{margin:.15rem 0 .8rem;font-size:1.1rem}
h4{font-size:1rem;margin:1.1rem 0 .2rem}h1,h2,h3,p,li,dd{overflow-wrap:anywhere}
p{max-width:80ch;margin:.55rem 0}.byline{font-size:.94rem}.purpose{font-size:1.12rem}
a{color:#075245;text-decoration:underline;text-underline-offset:2px}a:focus-visible{outline:3px solid #9c591e}
ol{padding-left:1.7rem}li{padding:.2rem 0}.questions li{padding:.4rem 0}.questions a{margin-left:.5rem}
article{background:#fffef8;border:1px solid #b4c7b9;border-left:4px solid #4b7561;padding:1rem;margin:.8rem 0}
dl{margin:0}dl>div{display:grid;grid-template-columns:minmax(10rem,34%) minmax(0,1fr);gap:.3rem 1rem;
border-bottom:1px solid #d2dfd4;padding:.32rem 0}dt{font-weight:600}dd{margin:0;font-variant-numeric:tabular-nums}
.skip{position:absolute;left:1rem;top:-10rem;background:white;padding:.45rem}.skip:focus{top:.5rem}
@media(max-width:38rem){dl>div{grid-template-columns:1fr;gap:.1rem}article{padding:.7rem}}
@media print{body,main,article{background:white}main{max-width:none;padding:0;font-size:10pt}
h1,h2,h3,h4,dt{break-after:avoid}dl>div,li{break-inside:avoid}article{border-left-width:1px}a{color:inherit}.skip{display:none}}
"""


def _field_list(fields):
    return "<dl>" + "".join(f"<div><dt>{_h(k)}</dt><dd>{_h(v)}</dd></div>" for k,v in fields) + "</dl>"


def render_html(model):
    brief = model["brief"]
    out = ["<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">",
           '<meta name="viewport" content="width=device-width, initial-scale=1">',
           """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">""",
           f'<title>{_h(brief["title"])} · Vision incident handoff</title><style>{STYLE}</style></head><body>',
           '<a class="skip" href="#questions">Skip to questions</a><main><header><p>Vision incident handoff</p>',
           f'<h1>{_h(brief["title"])}</h1><p class="byline">Prepared by (self-asserted) · {_h(brief["prepared_by"])}</p>',
           f'<p class="purpose"><strong>Purpose</strong> · {_h(brief["purpose"])}</p></header>',
           '<section id="questions"><h2>Questions from the preparer</h2><ol class="questions">']
    for q in model["questions"]:
        n, aid = _h(q["number"]), _h(q["alert_id"])
        out.append(f'<li id="q-{n}">{_h(q["question"])} <a href="#alert-{aid}">Evidence for alert #{aid}</a></li>')
    out.extend(("</ol><p>To return a response, run <code>python3 incident_handoff.py respond --help</code> "
                "and use the question numbers above. The recipient needs this original handoff to check it.</p></section>",
                "<section><h2>Case and watch coverage</h2>", _field_list(_scope_fields(model)),
                f'<p>{_h(model["coverage"]["limits"])}</p></section>'))
    for title, alerts in _alert_groups(model):
        out.append(f"<section><h2>{title} ({len(alerts)})</h2>")
        if not alerts:
            out.append("<p>None</p>")
        for a in alerts:
            aid = _h(a["id"])
            out.append(f'<article id="alert-{aid}"><h3>Alert #{aid} · {_h(a["rule"]["name"])}</h3>')
            if a["question_numbers"]:
                links = ", ".join(f'<a href="#q-{_h(n)}">Q{_h(n)}</a>' for n in a["question_numbers"])
                out.append(f"<p>Cited by {links}</p>")
            out.extend((_field_list(_alert_fields(a)), "<h4>Triage history</h4><ol>"))
            out.extend(f'<li>#{_h(row["id"])} · {_h(row["at"])} · {_h(row["status"])}</li>' for row in a["triage"])
            out.append("</ol></article>")
        out.append("</section>")
    out.append("<section><h2>Case history</h2><ol>")
    for row in model["history"]:
        out.append(f'<li>#{_h(row["id"])} · {_h(row["at"])} · {_h(_history_text(row))}</li>')
    out.extend(("</ol></section>", "<section><h2>Source and integrity</h2>",
                f'<p>{_h(model["integrity"])}</p>', _field_list(_source_fields(model)), "</section></main></body></html>"))
    return "".join(out) + "\n"
