"""Compare two distinct detached responses to one previously verified handoff."""
from reviewer_response import check_response
from reviewer_response_report import make_report


CATEGORIES = ("same-literal", "different-literals-same-field", "different-fields",
              "one-field-check", "both-unresolved")
LIMITS = (
    "The reviewer labels are self-declared. Different unsigned responses do not establish independent authorship.",
    "Categories compare selected fields and literal claims. Matching notes mean exact text equality. "
    "A person must assess relevance, reasoning and the meaning of any note.",
    "A question is flagged if the comparisons differ, both answers are unresolved, either claim is "
    "contradicted by the source, or the notes differ. A question without a flag can still need human review.",
    "The case status and bounded observations come from the original export. Neither response changes them.",
)


def _category(left, right):
    left_field, right_field = left["field"], right["field"]
    if left_field is None and right_field is None:
        return "both-unresolved"
    if left_field is None or right_field is None:
        return "one-field-check"
    if left_field != right_field:
        return "different-fields"
    if left["claim"] != right["claim"]:
        return "different-literals-same-field"
    return "same-literal"


def _side(header, row):
    return {**header, **{k: row[k] for k in ("disposition", "field", "claim", "observed", "note")}}


def _verified_rows(side, checked, response):
    try:
        return check_response(checked, response)
    except ValueError as exc:
        raise ValueError(f"{side} response failed verification against the original handoff. {exc}") from exc


def compare_returns(checked, left, right):
    """Project an ordered question comparison. checked is the result of handoff_packet.read_checked."""
    left_rows = _verified_rows("Left", checked, left)
    right_rows = _verified_rows("Right", checked, right)
    if left["sha256"] == right["sha256"]:
        raise ValueError("Both inputs contain the same canonical response. Choose two distinct responses.")

    # Reuse the single-response report's checked question, witness, coverage and case projections.
    original = make_report(checked, left, left_rows)
    headers = [dict(reviewer=r["reviewer"], response_sha256=r["sha256"]) for r in (left, right)]
    by_category = dict.fromkeys(CATEGORIES, 0)
    questions, attention = [], []
    for question, a, b in zip(original["answers"], left_rows, right_rows):
        category = _category(a, b)
        by_category[category] += 1
        notes_equal = a["note"] == b["note"]
        reasons = []
        if category != "same-literal":
            reasons.append(category)
        if "contradicted" in (a["disposition"], b["disposition"]):
            reasons.append("contradicted-claim")
        if not notes_equal:
            reasons.append("different-notes")
        if reasons:
            attention.append(question["number"])
        questions.append({
            **{k: question[k] for k in ("number", "question", "alert_id", "question_sha256", "anchor", "evidence")},
            "category": category, "notes_equal": notes_equal, "dispositions_equal": a["disposition"] == b["disposition"],
            "needs_attention": bool(reasons), "attention_reasons": reasons,
            "left": _side(headers[0], a), "right": _side(headers[1], b),
        })
    source = {k: original["source"][k] for k in ("handoff_sha256", "raw_sha256", "packet_sha256")}
    return {
        "schema": "vision/paired-review@1",
        **{k: original[k] for k in ("brief", "case", "watch", "coverage")},
        "source": source, "left": headers[0], "right": headers[1],
        "same_reviewer_label": left["reviewer"] == right["reviewer"],
        "counts": {"questions": len(questions), "attention": len(attention), "by_category": by_category},
        "attention_questions": attention, "questions": questions, "limits": list(LIMITS),
    }
