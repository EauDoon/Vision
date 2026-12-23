"""Record the sender's action on each reissued question after independent reconciliation."""
from handoff_packet import MAX_QUESTIONS, _bounded_read, _checksum, _fields, _parse, _text
from store import digest

SCHEMA = "vision/followup-resolution@1"
MAX_RESOLUTION_BYTES = 256 * 1024
SOURCE_KEYS = {"handoff_sha256", "raw_sha256", "packet_sha256", "left_response_sha256",
               "right_response_sha256", "decision_sha256", "issued_handoff_sha256", "returned_response_sha256"}
BINDINGS = {"followup_number", "question_sha256", "followup_question_sha256", "alert_id",
            "evidence_sha256", "returned_answer_sha256", "disposition"}
ACTIONS = ("accept", "decline", "keep-open")
INTEGRITY = ("The author is self-declared. The sender chooses whether to accept a verified field comparison "
             "and whether the question is procedurally complete. The field check remains the reviewer's "
             "literal claim compared with the recorded observation. These digests are unsigned.")


def _source(source):
    _fields(source, SOURCE_KEYS, "resolution source")
    for value in source.values():
        _checksum(value)
    if source["left_response_sha256"] == source["right_response_sha256"]:
        raise ValueError("The original ordered responses must be distinct.")


def _ordinal(value):
    if type(value) is not int or not 1 <= value <= MAX_QUESTIONS:
        raise ValueError("Expected an original or follow-up question number from 1 to 12.")


def _action(entry, *, bound):
    if type(entry) is not dict or entry.get("action") not in ACTIONS:
        raise ValueError("Choose accept, decline or keep-open.")
    action = entry["action"]
    fields = {"number", "action", "reason"}
    if action == "accept" or bound:
        fields.add("state")
    if bound:
        fields.update(BINDINGS)
    _fields(entry, fields, "resolution action")
    _ordinal(entry["number"])
    _text(entry["reason"], "Reason", 1000)
    if action == "accept" and entry["state"] not in ("open", "complete"):
        raise ValueError("Accepting a field comparison requires an explicit open or complete state.")
    if bound:
        _ordinal(entry["followup_number"])
        if type(entry["alert_id"]) is not int or not 1 <= entry["alert_id"] <= 2**63-1:
            raise ValueError("Invalid alert identifier.")
        for key in ("question_sha256", "followup_question_sha256", "evidence_sha256", "returned_answer_sha256"):
            _checksum(entry[key])
        if action != "accept" and entry["state"] != "open":
            raise ValueError("Declined or unresolved returns stay open.")
        _allowed(action, entry["disposition"])


def _allowed(action, disposition):
    if disposition == "unresolved":
        if action != "keep-open":
            raise ValueError("An unresolved return requires keep-open.")
    elif disposition in ("supported", "contradicted"):
        if action not in ("accept", "decline"):
            raise ValueError("Select accept or decline for a returned field comparison.")
    else:
        raise ValueError("Unknown returned disposition.")


def _bind(entry, row):
    answer = row["returned"]
    _allowed(entry["action"], answer["disposition"])
    return {
        **entry, "state": entry.get("state", "open"),
        "followup_number": row["followup_number"], "question_sha256": row["question_sha256"],
        "followup_question_sha256": answer["question_sha256"], "alert_id": row["alert_id"],
        "evidence_sha256": row["anchor"]["evidence_sha256"], "returned_answer_sha256": digest(answer),
        "disposition": answer["disposition"],
    }


def _pending(reconciliation):
    # This API takes the live result of reconcile(). The CLI always runs that chain of checks.
    if not isinstance(reconciliation, dict) or reconciliation.get("schema") != "vision/followup-reconciliation@1":
        raise ValueError("Expected a verified follow-up reconciliation.")
    _source(reconciliation.get("source"))
    return {row["number"]: row for row in reconciliation["questions"] if row["followup_number"] is not None}


def build_resolution(reconciliation, author, actions):
    """Bind one action per reissued original number to the recomputed reconciliation."""
    _text(author, "Author", 120)
    pending = _pending(reconciliation)
    if type(actions) is not list or not 1 <= len(actions) == len(pending) <= MAX_QUESTIONS:
        raise ValueError("Supply one action for every reissued original question.")
    entries = {}
    for action in actions:
        _action(action, bound=False)
        number = action["number"]
        if number not in pending or number in entries:
            raise ValueError("Unknown, previously untouched, or repeated original question number.")
        entries[number] = _bind(action, pending[number])
    ordered = [entries[n] for n in sorted(entries)]
    body = dict(schema=SCHEMA, author=author, source=dict(reconciliation["source"]), actions=ordered,
                integrity=INTEGRITY)
    return {**body, "sha256": digest(body)}


def _validate(record):
    _fields(record, {"schema", "author", "source", "actions", "integrity", "sha256"}, "resolution")
    if record["schema"] != SCHEMA or record["integrity"] != INTEGRITY:
        raise ValueError("Unsupported resolution schema or integrity statement.")
    _source(record["source"])
    _text(record["author"], "Author", 120)
    actions = record["actions"]
    if type(actions) is not list or not 1 <= len(actions) <= MAX_QUESTIONS:
        raise ValueError("A resolution must cover 1 to 12 follow-up returns.")
    last_number = 0
    for ordinal, entry in enumerate(actions, 1):
        _action(entry, bound=True)
        if entry["number"] <= last_number or entry["followup_number"] != ordinal:
            raise ValueError("Resolution actions must retain the original and follow-up question order.")
        last_number = entry["number"]
    if _checksum(record["sha256"]) != digest({k:v for k,v in record.items() if k != "sha256"}):
        raise ValueError("Resolution checksum mismatch.")


def read_resolution(path):
    """Check a bounded detached file's schema and digest. verify_resolution checks its source bindings."""
    record = _parse(_bounded_read(path, MAX_RESOLUTION_BYTES, "Resolution"), max_items=320)
    _validate(record)
    return record


def verify_resolution(reconciliation, record):
    """Reconstruct the actions against a trusted result of followup_reconciliation.reconcile()."""
    _validate(record)
    pending = _pending(reconciliation)
    if reconciliation["source"] != record["source"]:
        raise ValueError("Resolution is bound to a different source, ordered return pair, decision or follow-up.")
    by_number = {a["number"]: a for a in record["actions"]}
    if by_number.keys() != pending.keys():
        raise ValueError("Resolution must cover exactly the reissued original questions.")
    for number, entry in by_number.items():
        inputs = {k: entry[k] for k in ("number", "action", "reason")}
        if entry["action"] == "accept":
            inputs["state"] = entry["state"]
        if entry != _bind(inputs, pending[number]):
            raise ValueError(f"Original question {number}: resolution differs from the verified question or return.")

    queues = {key: [] for key in ("open", "complete", "prior_retained", "accepted", "declined", "kept_open")}
    questions = []
    for row in reconciliation["questions"]:
        number = row["number"]
        entry = by_number.get(number)
        if entry is None and row["category"] == "retained-finding":
            state = finding = "prior-retained"
            queues["prior_retained"].append(number)
        elif entry is None:
            state, finding = "open", "none"
        else:
            state = entry["state"]
            action = entry["action"]
            outcome_queue = {"accept":"accepted", "decline":"declined", "keep-open":"kept_open"}[action]
            queues[outcome_queue].append(number)
            finding = outcome_queue if action != "keep-open" else "none"
        if state in ("open", "complete"):
            queues[state].append(number)
        questions.append({**row, "resolution": entry, "sender_state": state, "finding_status": finding})

    counts = {key: len(numbers) for key, numbers in queues.items()}
    counts.update(questions=len(questions), reissued=len(pending))
    return {
        "schema": "vision/followup-resolution-report@1", "author": record["author"],
        "decision_author": reconciliation["author"], "reviewer": reconciliation["reviewer"],
        **{k:reconciliation[k] for k in ("brief", "case", "watch", "coverage", "left", "right", "issued_copy_checked")},
        "source": {**record["source"], "resolution_sha256": record["sha256"]},
        "counts": counts, "queues": queues, "questions": questions,
        "limits": [INTEGRITY, "Prior retained findings have no new completion instruction. Earlier unresolved questions "
                  "remain open. The exported case status is unchanged by this detached record.",
                  "A different internally consistent resolution can be authored against the same inputs. A previously "
                  "trusted digest or signature is needed to distinguish it from an earlier resolution."],
    }
