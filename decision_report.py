"""Terminal readback of a sender's checked review decisions."""
from handoff_review import _display


def unselected(model):
    """Keep the alternative literal checks, including those on deferred questions."""
    checks = []
    for row in model["questions"]:
        decision = row["decision"]
        for side in ("left", "right"):
            answer = row[side]
            if side == decision.get("side") or answer["field"] is None:
                continue
            checks.append(dict(number=row["number"], question=row["question"], event=row["anchor"]["event_id"],
                               action=decision["action"], reason=decision["reason"], side=side, **answer))
    return dict(schema="vision/unselected-checks@1", decision_sha256=model["decision_sha256"],
                source=model["source"], author=model["author"], checks=checks,
                limits=["Selection refers to a response side. The selected side may contain the same claim.",
                        "An unselected field comparison does not establish the sender rejected it.", *model["limits"]])


def compare_decisions(first, second):
    """Compare two verified sender records against the identical ordered pair."""
    if first["source"] != second["source"]:
        raise ValueError("Choose decisions for the same handoff and ordered returns.")
    fields = (("action", "action"), ("side", "side"), ("finding", "finding"), ("question", "follow-up question"),
              ("followup_number", "follow-up number"), ("reason", "reason"))
    differences = []
    for left, right in zip(first["questions"], second["questions"], strict=True):
        a = dict(left["decision"], followup_number=left["followup_number"])
        b = dict(right["decision"], followup_number=right["followup_number"])
        changes = [label for key, label in fields if a.get(key) != b.get(key)]
        if changes:
            differences.append(dict(number=left["number"], question=left["question"], changes=changes,
                                    event=left["anchor"]["event_id"], first=a, second=b))
    return dict(schema="vision/sender-decision-comparison@1", source=first["source"],
                first_sha256=first["decision_sha256"], second_sha256=second["decision_sha256"],
                first_author=first["author"], second_author=second["author"], questions=len(first["questions"]),
                differences=differences, limits=["File order does not establish chronology.", *first["limits"]])


def _render_checks(model):
    lines = ["Unselected field checks", "Sender · " + _display(model["author"]),
             "Decision · " + model["decision_sha256"], f'Checks · {len(model["checks"])}']
    for row in model["checks"]:
        lines.extend(("", f'Q{row["number"]} · {_display(row["question"])} · {_display(row["event"])}',
                      f'{row["action"]} · {_display(row["reason"])}',
                      f'{row["side"]} · {_display(row["reviewer"])} · {row["response_sha256"]}',
                      f'{row["field"]} · {row["disposition"]} · Claim {_display(row["claim"])} · '
                      f'Observed {_display(row["observed"])}', _display(row["note"])))
    return lines


def _render_changes(model):
    lines = ["Sender decision comparison",
             f'First · {_display(model["first_author"])} · {model["first_sha256"]}',
             f'Second · {_display(model["second_author"])} · {model["second_sha256"]}',
             f'Changed questions · {len(model["differences"])} of {model["questions"]}']
    for row in model["differences"]:
        lines.extend(("", f'Q{row["number"]} · {_display(row["question"])} · {_display(row["event"])}',
                      "Changed · " + ", ".join(row["changes"])))
        for key in ("first", "second"):
            decision = row[key]
            lines.append(f'{key.capitalize()} · {decision["action"]} · {_display(decision["reason"])}')
            if "finding" in decision:
                f = decision["finding"]
                lines.append(f'{decision["side"]} · {f["field"]} · {f["disposition"]} · '
                             f'Claim {_display(f["claim"])} · Observed {_display(f["observed"])}')
            if decision["followup_number"] is not None:
                lines.append(f'Follow-up Q{decision["followup_number"]} · {_display(decision["question"])}')
    return lines


def render_text(model):
    if "checks" in model or "differences" in model:
        lines = _render_checks(model) if "checks" in model else _render_changes(model)
        lines.extend(("", "Original handoff · " + model["source"]["handoff_sha256"], *model["limits"]))
        return "\n".join(lines) + "\n"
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
