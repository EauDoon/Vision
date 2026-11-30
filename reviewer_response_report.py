"""Read a detached reviewer response alongside its checked Vision incident handoff."""
from handoff_review import ASSETS, DIRECTIONS, STYLE, _display, _field_list, _h, _ranges


FIELDS = {
    "event": "Event ID",
    "block": "Block height",
    "window": "Collection window, inclusive",
    "amount": "Exact asset and raw amount",
    "direction": "Direction relative to the watched address",
}
FIELD_LIMIT = ("The field check compares a literal value with one source observation. "
               "It leaves the meaning of the question and reviewer note for human assessment.")
LIMITS = [
    "The sender supplied the questions. The reviewer supplied each disposition, note and expected value.",
    "A complete response records a disposition for every question. The case status comes from the original export.",
    "All SHA-256 checksums are unsigned. Sender and reviewer names are self-declared. These records establish no person's identity, ownership of an address, or cause of a transfer.",
]


def make_report(checked, response, rows):
    """Project read_checked() inputs and check_response() rows, after the pair has been verified."""
    envelope, packet, brief, _ = checked
    case = packet["case"]
    alerts = {a["id"]:a for a in case["alerts"]}
    answers = []
    counts = dict(questions=len(brief["questions"]), submitted_answers=len(rows), field_checks=0,
                  supported=0, contradicted=0, unresolved=0)
    for row in rows:
        alert = alerts[row["alert_id"]]
        event, rule = alert["evidence"], alert["rule"]
        witness = event["witness"]
        comparison = None
        disposition = row["disposition"]
        counts[disposition] += 1
        if disposition != "unresolved":
            comparison = dict(field=row["field"], expected=row["claim"], observed=row["observed"],
                              result="equal" if row["claim"] == row["observed"] else "different")
            counts["field_checks"] += 1
        evidence = dict(event_id=event["id"], tx_hash=event["tx_hash"], block_number=event["block_number"],
                        asset=alert["asset"], raw_amount=event["raw_amount"], direction=alert["direction"],
                        rule_id=rule["id"], rule_name=rule["name"], rule_direction=rule["direction"],
                        rule_min_raw=rule["min_raw"], evidence_sha256=alert["evidence_sha256"],
                        witness={k:witness[k] for k in ("source","provider","block_hash","parent_hash","window_start",
                                                       "window_end","observed_at","scan_id","finalized_tip")})
        answers.append({**{k:row[k] for k in ("number","question","alert_id","anchor","question_sha256",
                                              "disposition","note")}, "comparison":comparison, "evidence":evidence})
    source = dict(handoff_sha256=envelope["sha256"], raw_sha256=envelope["source"]["raw_sha256"],
                  packet_sha256=packet["sha256"], response_sha256=response["sha256"])
    return dict(schema="vision/reviewer-response-report@1", brief={k:brief[k] for k in ("title","prepared_by","purpose")},
                reviewer=response["reviewer"], case={k:case[k] for k in ("id","title","status")},
                watch=dict(case["watch"]), coverage=dict(case["coverage"]), counts=counts, answers=answers,
                source=source, verification_scope=FIELD_LIMIT, limits=list(LIMITS))


def _summary(m):
    c, w, cv = m["counts"], m["watch"], m["coverage"]
    return [
        ("Questions with a submitted disposition", f'{c["submitted_answers"]} of {c["questions"]}'),
        ("Field comparisons", c["field_checks"]), ("Supported claims", c["supported"]),
        ("Contradicted claims", c["contradicted"]), ("Unresolved questions", c["unresolved"]),
        ("Case at export", f'{m["case"]["title"]} (#{m["case"]["id"]})'),
        ("Recorded case status", m["case"]["status"]),
        ("Watch", f'{w["name"]} (#{w["id"]})'), ("Watched address", w["address"]),
        ("Source", "Bundled synthetic fixture" if w["source"] == "synthetic" else "Ethereum mainnet RPC"),
        ("Requested inclusive block range", f'{w["start"]}–{w["end"]}'),
        ("Observed blocks", f'{cv["observed_blocks"]} of {cv["requested_blocks"]}'),
        ("Observed ranges", _ranges(cv["observed_ranges"])), ("Observed empty ranges", _ranges(cv["empty_ranges"])),
        ("Unobserved ranges", _ranges(cv["unobserved_ranges"])), ("Observed events across watch", cv["event_count"]),
    ]


def _check_fields(comparison):
    return [("Selected field", FIELDS[comparison["field"]]), ("Expected by reviewer", comparison["expected"]),
            ("Observed in source", comparison["observed"]),
            ("Exact comparison", "Equal" if comparison["result"] == "equal" else "Different")]


def _observation(a):
    e, w = a["evidence"], a["evidence"]["witness"]
    return [
        ("Alert", f'#{a["alert_id"]}'), ("Rule", f'{e["rule_name"]} (#{e["rule_id"]})'),
        ("Rule direction", DIRECTIONS[e["rule_direction"]]), ("Rule minimum, raw units", e["rule_min_raw"]),
        ("Event ID", e["event_id"]), ("Transaction hash", e["tx_hash"]),
        ("Direction relative to watch", DIRECTIONS[e["direction"]]), ("Asset", ASSETS.get(e["asset"],e["asset"])),
        ("Raw amount", e["raw_amount"]), ("Block", e["block_number"]),
        ("Observed window, inclusive", f'{w["window_start"]}–{w["window_end"]}'),
        ("Block hash", w["block_hash"]), ("Parent hash", w["parent_hash"]), ("Witness source", w["provider"]),
        ("Witness recorded", w["observed_at"]), ("RPC scan ID", w["scan_id"] if w["scan_id"] is not None else "Fixture"),
        ("Provider-finalized tip", w["finalized_tip"] if w["finalized_tip"] is not None else "Fixture"),
        ("Event and witness SHA-256", e["evidence_sha256"]), ("Question SHA-256", a["question_sha256"]),
    ]


def _digests(model):
    s = model["source"]
    return [("Original case file SHA-256",s["raw_sha256"]), ("Canonical case packet SHA-256",s["packet_sha256"]),
            ("Handoff SHA-256",s["handoff_sha256"]), ("Detached response SHA-256",s["response_sha256"])]


def _text_fields(fields):
    return (f"{name} · {_display(value)}" for name,value in fields)


def render_text(model):
    b = model["brief"]
    out = ["Vision reviewer response", _display(b["title"]),
           "Sender (self-declared) · "+_display(b["prepared_by"]), "Purpose · "+_display(b["purpose"]),
           "Reviewer (self-declared) · "+_display(model["reviewer"]), "", "Response and case scope"]
    out.extend(_text_fields(_summary(model)))
    out.extend((_display(model["coverage"]["limits"]), "", model["verification_scope"]))
    for a in model["answers"]:
        out.extend(("", f'Question {a["number"]} from sender', _display(a["question"]),
                    "Reviewer disposition · "+_display(a["disposition"]), "Reviewer note · "+_display(a["note"]),
                    "Evidence field check"))
        if a["comparison"] is None:
            out.append("No predicate submitted. No field comparison was made.")
        else:
            out.extend(_text_fields(_check_fields(a["comparison"])))
        out.append("Linked source observation")
        out.extend(_text_fields(_observation(a)))
    out.extend(("", "Interpretation and source checksums", *model["limits"]))
    out.extend(_text_fields(_digests(model)))
    return "\n".join(out)+"\n"


def render_html(model):
    b = model["brief"]
    out = ['<!doctype html><html lang="en"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width, initial-scale=1">',
           """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">""",
           f'<title>{_h(b["title"])} · Vision reviewer response</title><style>{STYLE}</style></head><body>',
           '<a class="skip" href="#responses">Skip to responses</a><main><header><p>Vision reviewer response</p>',
           f'<h1>{_h(b["title"])}</h1><p><strong>Sender (self-declared)</strong> · {_h(b["prepared_by"])}</p>',
           f'<p><strong>Purpose</strong> · {_h(b["purpose"])}</p>',
           f'<p><strong>Reviewer (self-declared)</strong> · {_h(model["reviewer"])}</p></header>',
           '<section><h2>Response and case scope</h2>', _field_list(_summary(model)),
           f'<p>{_h(model["coverage"]["limits"])}</p></section>',
           f'<section id="responses"><h2>Responses to sender questions</h2><p>{_h(model["verification_scope"])}</p>']
    for a in model["answers"]:
        n = _h(a["number"])
        out.extend((f'<article id="question-{n}"><h3>Question {n} from sender</h3><p>{_h(a["question"])}</p>',
                    _field_list([("Reviewer disposition",a["disposition"]),("Reviewer note",a["note"])]),
                    '<h4>Evidence field check</h4>'))
        if a["comparison"] is None:
            out.append('<p>No predicate submitted. No field comparison was made.</p>')
        else:
            out.append(_field_list(_check_fields(a["comparison"])))
        out.extend(('<h4>Linked source observation</h4>', _field_list(_observation(a)), "</article>"))
    out.append("</section><section><h2>Interpretation and source checksums</h2><ul>")
    out.extend(f"<li>{_h(limit)}</li>" for limit in model["limits"])
    out.extend(("</ul>", _field_list(_digests(model)), "</section></main></body></html>"))
    return "".join(out)+"\n"
