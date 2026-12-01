"""Reconcile one detached follow-up return to the sender's original questions, offline."""
from decision_record import _issued_from_verified, verify_decision
from reviewer_response import check_response


CATEGORIES = ("retained-finding", "earlier-unresolved", "returned-field", "returned-unresolved")
LIMITS = (
    "Retained field findings and earlier unresolved entries come from the verified sender decision.",
    "Returned field comparisons await sender judgment, including when the literal matches the source. "
    "An unresolved return records the reviewer's note. Neither outcome changes a sender action or closes a case.",
    "Question relevance and note meaning require human assessment. Names are self-declared and the "
    "content digests are unsigned. A reproducible issuance does not prove delivery or identify an author.",
)


def reconcile(checked, left, right, decision, returned, issued=None):
    """Use read_checked() tuples for the original handoff and any separately supplied issued copy."""
    previous = verify_decision(checked, left, right, decision)
    expected = _issued_from_verified(checked, decision, previous)
    if issued is not None:
        if issued[0]["sha256"] != expected[0]["sha256"] or issued[3] != expected[3]:
            raise ValueError("Issued handoff copy differs from the handoff reconstructed from this sender decision.")
    try:
        answers = check_response(expected, returned)
    except ValueError as exc:
        raise ValueError(f"Follow-up response failed verification against the reconstructed handoff. {exc}") from exc

    questions = []
    queues = {key: [] for key in CATEGORIES}
    for original in previous["questions"]:
        choice = original["decision"]
        ordinal = original["followup_number"]
        result = None
        if ordinal is None:
            category = "retained-finding" if choice["action"] == "adopt" else "earlier-unresolved"
        else:
            answer = answers[ordinal-1]
            if (answer["number"] != ordinal or answer["alert_id"] != original["alert_id"]
                    or answer["question"] != choice["question"] or answer["anchor"] != original["anchor"]):
                raise ValueError("Follow-up ordinal, wording, alert or evidence witness differs from the sender decision.")
            category = "returned-unresolved" if answer["disposition"] == "unresolved" else "returned-field"
            result = {**answer, "reviewer": returned["reviewer"]}
        queues[category].append(original["number"])
        row = {key: original[key] for key in ("number", "question", "question_sha256", "alert_id", "anchor",
                                               "evidence", "decision", "followup_number")}
        questions.append({**row, "category": category, "returned": result})

    source = {**previous["source"], "decision_sha256": decision["sha256"],
              "issued_handoff_sha256": expected[0]["sha256"], "returned_response_sha256": returned["sha256"]}
    counts = {key: len(numbers) for key, numbers in queues.items()}
    counts.update(questions=len(questions), followup_questions=len(answers))
    return {"schema": "vision/followup-reconciliation@1", "author": decision["author"], "reviewer": returned["reviewer"],
            **{key: previous[key] for key in ("brief", "case", "watch", "coverage", "left", "right")},
            "issued_copy_checked": issued is not None, "source": source, "counts": counts, "queues": queues,
            "questions": questions, "limits": list(LIMITS)}
