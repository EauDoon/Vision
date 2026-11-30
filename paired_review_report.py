"""Present two checked reviewer returns against one incident handoff, entirely offline."""
from handoff_review import STYLE, _display, _field_list, _h, _ranges
from reviewer_response_report import FIELDS, _observation, _text_fields


CATEGORIES = {
    "same-literal": "Same field and same literal",
    "different-literals-same-field": "Same field, different literals",
    "different-fields": "Different fields selected",
    "one-field-check": "One return checked a field",
    "both-unresolved": "Both returns recorded unresolved",
}
REASONS = {
    **CATEGORIES,
    "contradicted-claim": "A literal differs from the observed value",
    "different-notes": "Reviewer note text differs",
}
READING = ("A supported literal matches its selected source field. A contradicted literal differs. "
           "Two different claims about one observation can therefore receive opposite dispositions.")
ORIGIN = ("Names on both files are self-declared. The checksums identify file contents. "
          "Reviewer identity, independent authorship, agreement on meaning and the cause of a transfer "
          "require other evidence.")


def _scope(m):
    w, cv, case = m["watch"], m["coverage"], m["case"]
    return [
        ("Case at export", f'{case["title"]} (#{case["id"]})'), ("Recorded case status",case["status"]),
        ("Watch", f'{w["name"]} (#{w["id"]})'), ("Watched address",w["address"]),
        ("Evidence source", "Bundled synthetic fixture" if w["source"] == "synthetic" else "Ethereum mainnet RPC"),
        ("Requested blocks, inclusive", f'{w["start"]}–{w["end"]}'),
        ("Observed blocks", f'{cv["observed_blocks"]} of {cv["requested_blocks"]}'),
        ("Observed ranges",_ranges(cv["observed_ranges"])), ("Observed empty ranges",_ranges(cv["empty_ranges"])),
        ("Unobserved ranges",_ranges(cv["unobserved_ranges"])), ("Observed events across watch",cv["event_count"]),
    ]


def _counts(m):
    counts = m["counts"]
    return [("Original questions",counts["questions"]), ("Questions marked for attention",counts["attention"]),
            *((label,counts["by_category"][key]) for key,label in CATEGORIES.items())]


def _relationship(q):
    reasons = [REASONS[reason] for reason in q["attention_reasons"]]
    return [
        ("Predicate relationship",CATEGORIES[q["category"]]),
        ("Recorded dispositions","Identical" if q["dispositions_equal"] else "Different"),
        ("Reviewer note text","Identical" if q["notes_equal"] else "Different"),
        ("Attention reasons", " · ".join(reasons) if reasons else "None"),
        ("Question SHA-256",q["question_sha256"]),
    ]


def _return_fields(response):
    fields = [("Reviewer disposition",response["disposition"]), ("Reviewer note",response["note"])]
    if response["field"] is None:
        fields.append(("Field check","No predicate submitted"))
    else:
        fields.extend((("Selected field",FIELDS[response["field"]]), ("Expected by reviewer",response["claim"]),
                       ("Observed in source",response["observed"]),
                       ("Exact comparison","Equal" if response["claim"] == response["observed"] else "Different")))
    return fields


def _evidence_groups(model):
    # Several original questions can cite one alert. Present the complete source record once.
    groups = {}
    for q in model["questions"]:
        if q["alert_id"] not in groups:
            groups[q["alert_id"]] = (q, [])
        groups[q["alert_id"]][1].append(q["number"])
    return groups.values()


def _source_observation(q):
    # The question checksum belongs to each question. One alert can have several referrers.
    return [(k,v) for k,v in _observation(q) if k != "Question SHA-256"]


def _digests(m):
    src = m["source"]
    return [("Handoff SHA-256",src["handoff_sha256"]), ("Original case file SHA-256",src["raw_sha256"]),
            ("Canonical case packet SHA-256",src["packet_sha256"]), ("Left return SHA-256",m["left"]["response_sha256"]),
            ("Right return SHA-256",m["right"]["response_sha256"])]


def _names(m):
    return [("Left file · reviewer label",m["left"]["reviewer"]), ("Right file · reviewer label",m["right"]["reviewer"]),
            ("Self-declared labels","Identical" if m["same_reviewer_label"] else "Different")]


def render_text(model):
    b = model["brief"]
    out = ["Vision paired reviewer returns", _display(b["title"]), "Sender (self-declared) · "+_display(b["prepared_by"]),
           "Purpose · "+_display(b["purpose"])]
    out.extend(_text_fields(_names(model)))
    out.extend(("",READING,ORIGIN,"","Comparison summary"))
    out.extend(_text_fields(_counts(model)))
    attention = ", ".join(f"Q{n}" for n in model["attention_questions"]) or "None"
    out.extend(("Attention index · "+attention,"","Case and watch scope"))
    out.extend(_text_fields(_scope(model)))
    out.append(_display(model["coverage"]["limits"]))
    for q in model["questions"]:
        out.extend(("",f'Question {q["number"]} from sender',_display(q["question"]),
                    f'Linked observation · Alert #{q["alert_id"]} · {_display(q["evidence"]["event_id"])}'))
        out.extend(_text_fields(_relationship(q)))
        for side in ("left","right"):
            response = q[side]
            out.append(side.title()+" file · "+_display(response["reviewer"]))
            out.extend(_text_fields(_return_fields(response)))
    out.extend(("","Linked source observations"))
    for q, numbers in _evidence_groups(model):
        labels = ", ".join(f"Q{n}" for n in numbers)
        out.append(f'Alert #{q["alert_id"]} · {labels}')
        out.extend(_text_fields(_source_observation(q)))
    out.extend(("","Source checksums"))
    out.extend(_text_fields(_digests(model)))
    out.extend(("",*(_display(limit) for limit in model["limits"])))
    return "\n".join(out)+"\n"


PAIR_STYLE = """
.returns{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:1rem}
.returns section{min-width:0;padding:.6rem .8rem;background:#f1f4ed;border-top:2px solid #718675}
.returns dl>div{display:block}.returns dt{font-size:.89em}.returns dd{margin:.1rem 0}
.related a{display:inline-block;padding:.1rem .2rem}.prompt{font-size:1.1rem}
@media(max-width:45rem){.returns{grid-template-columns:minmax(0,1fr)}}
@media print{.returns section{background:white}h4{break-after:avoid}.related a{padding:0}}
"""


def render_html(model):
    b = model["brief"]
    out = ['<!doctype html><html lang="en"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width, initial-scale=1">',
           """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">""",
           f'<title>{_h(b["title"])} · Paired reviewer returns</title><style>{STYLE}{PAIR_STYLE}</style></head><body>',
           '<a class="skip" href="#questions">Skip to questions</a><main><header><p>Vision paired reviewer returns</p>',
           f'<h1>{_h(b["title"])}</h1><p><strong>Sender (self-declared)</strong> · {_h(b["prepared_by"])}</p>',
           f'<p><strong>Purpose</strong> · {_h(b["purpose"])}</p>', _field_list(_names(model)),
           f'<p>{_h(READING)}</p><p>{_h(ORIGIN)}</p></header>',
           '<section><h2>Comparison summary</h2>', _field_list(_counts(model))]
    attention_links = ", ".join(f'<a href="#q-{_h(n)}">Q{_h(n)}</a>' for n in model["attention_questions"])
    out.extend((f'<p class="related">Attention index · {attention_links or "None"}</p></section>',
                '<section><h2>Case and watch scope</h2>', _field_list(_scope(model)),
                f'<p>{_h(model["coverage"]["limits"])}</p></section>',
                '<section id="questions"><h2>Returns by original question</h2>'))
    for q in model["questions"]:
        n, aid = _h(q["number"]), _h(q["alert_id"])
        out.extend((f'<article id="q-{n}"><h3>Question {n} from sender</h3><p class="prompt">{_h(q["question"])}</p>',
                    f'<p><a href="#alert-{aid}">Source observation for alert #{aid}</a> · {_h(q["evidence"]["event_id"])}</p>',
                    _field_list(_relationship(q)), '<div class="returns">'))
        for side in ("left","right"):
            response = q[side]
            out.extend((f'<section><h4>{side.title()} file · {_h(response["reviewer"])}</h4>',
                        _field_list(_return_fields(response)), '</section>'))
        out.append("</div></article>")
    out.append('</section><section><h2>Linked source observations</h2>')
    for q, numbers in _evidence_groups(model):
        aid = _h(q["alert_id"])
        referrers = ", ".join(f'<a href="#q-{_h(n)}">Q{_h(n)}</a>' for n in numbers)
        out.extend((f'<article id="alert-{aid}"><h3>Alert #{aid}</h3><p class="related">Cited by {referrers}</p>',
                    _field_list(_source_observation(q)), '</article>'))
    out.extend(('</section><section><h2>Source checksums</h2>', _field_list(_digests(model)), '<ul>'))
    out.extend(f"<li>{_h(limit)}</li>" for limit in model["limits"])
    out.append("</ul></section></main></body></html>")
    return "".join(out)+"\n"
