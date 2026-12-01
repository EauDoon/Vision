"""Terminal readback of a sender's checked review decisions."""
from handoff_review import _display


def render_text(model):
    counts = model["counts"]
    lines = [
        "Vision sender decisions",
        _display(model["brief"]["title"]),
        "Decision author (self-declared) · " + _display(model["author"]),
        f'Questions · {counts["questions"]}   Adopted field checks · {counts["adopt"]}   '
        f'Left unresolved · {counts["unresolved"]}   Follow-up requested · {counts["follow-up"]}',
        f'Case #{model["case"]["id"]} at export · {_display(model["case"]["title"])} ({_display(model["case"]["status"])})',
        "Decision record SHA-256 · " + model["decision_sha256"],
        "Original handoff SHA-256 · " + model["source"]["handoff_sha256"],
        "Original case file SHA-256 · " + model["source"]["raw_sha256"],
        "Left response SHA-256 · " + model["source"]["left_response_sha256"],
        "Right response SHA-256 · " + model["source"]["right_response_sha256"],
    ]
    for row in model["questions"]:
        decision = row["decision"]
        lines.extend(("", f'Original Q{row["number"]} · {_display(row["question"])}',
                      f'Alert {row["alert_id"]} · {_display(row["anchor"]["event_id"])}',
                      "Sender's reason · " + _display(decision["reason"])))
        if decision["action"] == "adopt":
            finding = decision["finding"]
            side = decision["side"]
            lines.extend((
                f'Adopted {side} field comparison · {_display(row[side]["reviewer"])} (self-declared)',
                f'{finding["field"]} · {finding["disposition"]}',
                "Reviewer's literal · " + _display(finding["claim"]),
                "Observed in case · " + _display(finding["observed"]),
                "Reviewer's note · " + _display(row[side]["note"]),
            ))
        elif decision["action"] == "follow-up":
            lines.append(f'Follow-up Q{row["followup_number"]} · {_display(decision["question"])}')
        else:
            lines.append("Left unresolved")
    return "\n".join([*lines, "", *model["limits"]]) + "\n"
