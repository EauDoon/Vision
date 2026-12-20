"""Terminal readback of a verified final sender disposition."""
from handoff_review import _display
from reconciliation_report import _field_comparison


def worklist(report):
    """Keep original question order within each event, even across multiple alerts."""
    groups = {}
    for row in report["questions"]:
        if row["sender_state"] != "open":
            continue
        anchor = row["anchor"]
        event = groups.setdefault(anchor["event_id"], {
            "event_id": anchor["event_id"], "block_number": anchor["block_number"], "items": [],
        })
        final = row["resolution"]
        code = "prior_unresolved" if final is None else {
            "accept": "accepted_open", "decline": "declined", "keep-open": "returned_unresolved",
        }[final["action"]]
        event["items"].append({
            "number": row["number"], "question": row["question"], "alert_id": row["alert_id"],
            "reason_code": code, "reason": (final or row["decision"])["reason"],
            "evidence_sha256": anchor["evidence_sha256"],
        })
    return {
        "schema": "vision/resolution-worklist@1", "source": report["source"],
        "event_count": len(groups), "open_count": len(report["queues"]["open"]),
        "events": list(groups.values()), "limits": report["limits"],
    }


def _worklist_text(model):
    reasons = {"accepted_open": "Comparison accepted, review still open",
               "declined": "Returned comparison declined",
               "prior_unresolved": "Unresolved before follow-up",
               "returned_unresolved": "Unresolved on return"}
    lines = [f'Open questions · {model["open_count"]} · Events · {model["event_count"]}']
    for event in model["events"]:
        lines.extend(("", f'Block {event["block_number"]} · {_display(event["event_id"])}'))
        for item in event["items"]:
            lines.extend((f'Q{item["number"]} · Alert {item["alert_id"]} · {_display(item["question"])}',
                          reasons[item["reason_code"]] + " · " + _display(item["reason"]),
                          "Evidence SHA-256 · " + item["evidence_sha256"]))
    lines.extend(("", "Final disposition SHA-256 · " + model["source"]["resolution_sha256"], *model["limits"]))
    return "\n".join(lines) + "\n"


def render_text(model):
    if model["schema"] == "vision/resolution-worklist@1":
        return _worklist_text(model)
    lines = [
        "Vision final follow-up disposition",
        _display(model["brief"]["title"]),
        "Final sender (self-declared) · " + _display(model["author"]),
        "Earlier decision author (self-declared) · " + _display(model["decision_author"]),
        "Returning reviewer (self-declared) · " + _display(model["reviewer"]),
        f'Case #{model["case"]["id"]} at export · {_display(model["case"]["status"])}',
        "", "Original question numbers",
    ]
    for key, label in (("open", "Still open"), ("complete", "Sender marked review complete"),
                       ("prior_retained", "Finding retained by earlier decision")):
        lines.append(label + " · " + (", ".join(f"Q{n}" for n in model["queues"][key]) or "none"))
    for row in model["questions"]:
        lines.extend(("", f'Original Q{row["number"]} · {_display(row["question"])}',
                      f'Alert {row["alert_id"]} · {_display(row["anchor"]["event_id"])} · block {row["anchor"]["block_number"]}',
                      "Evidence SHA-256 · " + row["anchor"]["evidence_sha256"],
                      "Earlier decision · " + row["decision"]["action"] + " · " + _display(row["decision"]["reason"])))
        answer, final = row["returned"], row["resolution"]
        if final is None:
            if row["decision"]["action"] == "adopt":
                lines.append("Earlier selected return · " + row["decision"]["side"])
                lines.extend(_field_comparison(row["decision"]["finding"]))
        else:
            lines.extend((f'Follow-up Q{answer["number"]} · {_display(answer["question"])}',
                          "Returned disposition · " + answer["disposition"],
                          "Reviewer note · " + _display(answer["note"])))
            if answer["field"] is not None:
                lines.extend(_field_comparison(answer))
            lines.extend(("Final sender action · " + final["action"],
                          "Sender's reason · " + _display(final["reason"])))
        lines.append("Original review state · " + row["sender_state"])
    source = model["source"]
    lines.extend(("", "Original case file SHA-256 · " + source["raw_sha256"],
                  "Original handoff SHA-256 · " + source["handoff_sha256"],
                  "Earlier decision SHA-256 · " + source["decision_sha256"],
                  "Issued follow-up SHA-256 · " + source["issued_handoff_sha256"],
                  "Returned response SHA-256 · " + source["returned_response_sha256"],
                  "Final disposition SHA-256 · " + source["resolution_sha256"], "", *model["limits"]))
    return "\n".join(lines) + "\n"
