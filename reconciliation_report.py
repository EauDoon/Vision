"""Terminal view of a follow-up return in the original decision's question order."""
from handoff_review import _display


QUEUE_LABELS = {
    "returned-field": "Returned field checks awaiting sender judgment",
    "returned-unresolved": "Follow-up reviewer left unresolved",
    "earlier-unresolved": "Sender previously left unresolved",
    "retained-finding": "Earlier field findings retained",
}


def _field_comparison(finding):
    return [
        f'Field · {finding["field"]} ({finding["disposition"]})',
        "Claimed literal · " + _display(finding["claim"]),
        "Observed value · " + _display(finding["observed"]),
    ]


def render_text(model):
    source = model["source"]
    lines = [
        "Vision follow-up reconciliation",
        _display(model["brief"]["title"]),
        "Decision author (self-declared) · " + _display(model["author"]),
        "Returning reviewer (self-declared) · " + _display(model["reviewer"]),
        f'Case #{model["case"]["id"]} at export · {_display(model["case"]["status"])}',
        "Saved outgoing copy · verified" if model["issued_copy_checked"] else "Outgoing handoff · reconstructed from the original decision",
        "", "Work by original question number",
    ]
    for category, label in QUEUE_LABELS.items():
        numbers = model["queues"][category]
        lines.append(label + " · " + (", ".join(f"Q{n}" for n in numbers) or "none"))
    for row in model["questions"]:
        lines.extend(("", f'Original Q{row["number"]} · {_display(row["question"])}',
                      f'Alert {row["alert_id"]} · {_display(row["anchor"]["event_id"])}',
                      "Original sender decision · " + row["decision"]["action"],
                      "Sender's reason · " + _display(row["decision"]["reason"])))
        returned = row["returned"]
        if returned is not None:
            lines.extend((f'Follow-up Q{returned["number"]} · {_display(returned["question"])}',
                          "Returned disposition · " + returned["disposition"],
                          "Reviewer's note · " + _display(returned["note"])))
            if returned["field"] is not None:
                lines.extend(_field_comparison(returned))
        elif row["decision"]["action"] == "adopt":
            lines.append("Earlier selected return · " + row["decision"]["side"])
            lines.extend(_field_comparison(row["decision"]["finding"]))
    lines.extend(("", "Verified source checksums (SHA-256)"))
    for key, label in (("raw_sha256", "Original case file"), ("packet_sha256", "Canonical case"),
                       ("handoff_sha256", "Original handoff"), ("left_response_sha256", "Original left return"),
                       ("right_response_sha256", "Original right return"), ("decision_sha256", "Sender decision"),
                       ("issued_handoff_sha256", "Issued follow-up"), ("returned_response_sha256", "Follow-up return")):
        lines.append(label + " · " + source[key])
    return "\n".join([*lines, "", *model["limits"]]) + "\n"
