"""Detached sender decisions and follow-up briefs for a verified pair of reviewer returns."""
from handoff_packet import MAX_HANDOFF_BYTES, MAX_QUESTIONS, _bounded_read, _brief, _checksum, _fields, _parse, _text
from paired_review import compare_returns
from reviewer_response import _claim
from store import digest, encode
from watch_cases import _text as _case_text

SCHEMA = "vision/sender-decision@1"
MAX_DECISION_BYTES = 512 * 1024
ACTIONS = ("adopt", "unresolved", "follow-up")
SOURCE_KEYS = {"handoff_sha256", "raw_sha256", "packet_sha256", "left_response_sha256", "right_response_sha256"}
FINDING_KEYS = {"response_sha256", "disposition", "field", "claim", "observed"}
INTEGRITY = ("The author is self-declared. Each adoption selects a verified literal field comparison. "
             "The sender supplies the action, reason and any follow-up text. The question's meaning and "
             "the sender's reasoning require human assessment. These unsigned checksums establish content bindings.")


def _action_fields(action):
    fields = {"number", "action", "reason"}
    if action == "adopt":
        fields.add("side")
    elif action == "follow-up":
        fields.add("question")
    elif action != "unresolved":
        raise ValueError("Choose adopt, unresolved, or follow-up.")
    return fields


def _check_entry(entry, *, bound):
    if type(entry) is not dict:
        raise ValueError("Expected a decision entry.")
    action = entry.get("action")
    fields = _action_fields(action)
    if bound:
        fields.update(("alert_id", "question_sha256"))
        if action == "adopt":
            fields.add("finding")
    _fields(entry, fields, "decision entry")
    if type(entry["number"]) is not int or not 1 <= entry["number"] <= MAX_QUESTIONS:
        raise ValueError("Invalid question number.")
    _text(entry["reason"], "Reason", 1000)
    if action == "adopt" and entry["side"] not in ("left", "right"):
        raise ValueError("Adoption requires a left or right side.")
    if action == "follow-up":
        _text(entry["question"], "Follow-up question", 1000)
    if bound:
        _checksum(entry["question_sha256"])
        if type(entry["alert_id"]) is not int or not 1 <= entry["alert_id"] <= 2**63-1:
            raise ValueError("Invalid decision alert identifier.")
        if action == "adopt":
            finding = entry["finding"]
            _fields(finding, FINDING_KEYS, "adopted finding")
            _checksum(finding["response_sha256"])
            if finding["disposition"] not in ("supported", "contradicted"):
                raise ValueError("Adopt a verified field finding.")
            _claim(finding["field"], finding["claim"])
            # Older RPC adapters can supply opaque event IDs as the observed value.
            if finding["field"] == "event":
                observed = finding["observed"]
                if type(observed) is not str or len(observed) > MAX_DECISION_BYTES:
                    raise ValueError("Observed event exceeds the decision record budget.")
                # Match the legacy case predicate but retain the exact string (including padding).
                _case_text(observed, "Observed event", 256)
            else:
                _claim(finding["field"], finding["observed"])
            equal = finding["claim"] == finding["observed"]
            if equal != (finding["disposition"] == "supported"):
                raise ValueError("The adopted disposition disagrees with its literal comparison.")


def _source(pair):
    return {**pair["source"], "left_response_sha256": pair["left"]["response_sha256"],
            "right_response_sha256": pair["right"]["response_sha256"]}


def _bind(entry, original):
    bound = {**entry, "question_sha256": original["question_sha256"], "alert_id": original["alert_id"]}
    if entry["action"] == "adopt":
        selected = original[entry["side"]]
        if selected["disposition"] == "unresolved":
            raise ValueError(f"Question {entry['number']}: the selected return has no verified field finding.")
        bound["finding"] = {k: selected[k] for k in sorted(FINDING_KEYS)}
    return bound


def _followup_links(entries):
    """Map origination to delivery order and reject briefs the handoff schema cannot represent."""
    mapping, seen = {}, set()
    for entry in entries:
        if entry["action"] == "follow-up":
            key = (entry["alert_id"], entry["question"].strip())
            if key in seen:
                raise ValueError("Repeated follow-up question for one alert.")
            seen.add(key)
            mapping[entry["number"]] = len(mapping) + 1
    return mapping


def _followup_brief(checked, record, links):
    mapping = ", ".join(f"Q{old}→Q{new}" for old, new in links.items())
    return dict(
        title=f"Follow-up for case #{checked[1]['case']['id']}", prepared_by=record["author"],
        purpose=(f"Follow-up to handoff {record['source']['handoff_sha256']} and sender decision "
                 f"{record['sha256']}. Original to follow-up question numbers: {mapping}."),
        questions=[dict(alert_id=e["alert_id"], question=e["question"])
                   for e in record["entries"] if e["action"] == "follow-up"],
    )


def _issuance_body(checked, record, links):
    envelope, packet, _, _ = checked
    brief = _brief(_followup_brief(checked, record, links), packet, received=False)
    # The checked source section contains the exact file bytes, encoding and both source digests.
    # The 2.5 issuing CLI writes compact JSON in insertion order, even after a recipient reformats the original.
    source = {key: envelope["source"][key] for key in ("encoding", "byte_length", "raw_sha256", "packet_sha256", "data")}
    return dict(schema=envelope["schema"], integrity=envelope["integrity"], source=source, brief=brief)


def _check_followup_budget(checked, record, links):
    if not links:
        return
    body = _issuance_body(checked, record, links)
    # Base64 length can be added without serializing the file bytes. A SHA-256 is 64 hex digits.
    source = {**body["source"], "data": ""}
    framed = {**body, "source": source, "sha256": "0"*64}
    size = len(encode(framed).encode("utf-8")) + len(body["source"]["data"]) + 1
    if size > MAX_HANDOFF_BYTES:
        raise ValueError("Requested follow-up exceeds the 24 MiB handoff file budget.")


def build_decision(checked, left, right, author, entries):
    """Bind each sender action to the verified question and the ordered return pair."""
    _text(author, "Author", 120)
    pair = compare_returns(checked, left, right)
    questions = pair["questions"]
    if type(entries) is not list or len(entries) != len(questions):
        raise ValueError("Decide each original question exactly once.")
    numbered = {}
    for entry in entries:
        _check_entry(entry, bound=False)
        n = entry["number"]
        if n > len(questions) or n in numbered:
            raise ValueError("Unknown or repeated decision number.")
        numbered[n] = _bind(entry, questions[n-1])
        # Catch a large source-supplied observation before hashing a repeated field across questions.
        if entry["action"] == "adopt" and len(numbered[n]["finding"]["observed"]) > MAX_DECISION_BYTES:
            raise ValueError("Observed value exceeds the decision record budget.")
    ordered = [numbered[n] for n in range(1,len(questions)+1)]
    links = _followup_links(ordered)
    body = dict(schema=SCHEMA, author=author, source=_source(pair), entries=ordered, integrity=INTEGRITY)
    record = {**body, "sha256": digest(body)}
    _validate(record)
    _check_followup_budget(checked, record, links)
    return record


def _validate(record):
    _fields(record, {"schema", "author", "source", "entries", "integrity", "sha256"}, "decision")
    if record["schema"] != SCHEMA or record["integrity"] != INTEGRITY:
        raise ValueError("Unsupported decision schema or integrity statement.")
    _text(record["author"], "Author", 120)
    source = record["source"]
    _fields(source, SOURCE_KEYS, "decision source")
    for value in source.values():
        _checksum(value)
    if source["left_response_sha256"] == source["right_response_sha256"]:
        raise ValueError("A decision requires two distinct verified returns.")
    entries = record["entries"]
    if type(entries) is not list or not 1 <= len(entries) <= MAX_QUESTIONS:
        raise ValueError("Decisions must include 1 to 12 entries.")
    for n, entry in enumerate(entries, 1):
        _check_entry(entry, bound=True)
        if entry["number"] != n:
            raise ValueError("Decisions must contain consecutive question numbers in order.")
        if entry["action"] == "adopt":
            if entry["finding"]["response_sha256"] != source[entry["side"]+"_response_sha256"]:
                raise ValueError("Adopted finding is bound to a different return.")
    _followup_links(entries)
    # The CLI emits compact UTF-8 JSON followed by one newline. Key order does not affect length.
    if len(encode(record).encode("utf-8")) + 1 > MAX_DECISION_BYTES:
        raise ValueError("Decision exceeds the 512 KiB file budget.")
    if _checksum(record["sha256"]) != digest({k:v for k,v in record.items() if k != "sha256"}):
        raise ValueError("Decision checksum mismatch.")


def verify_decision(checked, left, right, record):
    """Recompute the ordered pair, question bindings and adopted findings from verified inputs."""
    _validate(record)
    pair = compare_returns(checked, left, right)
    if _source(pair) != record["source"]:
        raise ValueError("Decision is bound to a different handoff, source or ordered pair of returns.")
    entries = record["entries"]
    if len(entries) != len(pair["questions"]):
        raise ValueError("Decision record must cover every original question.")
    links = _followup_links(entries)
    rows = []
    counts = {**dict.fromkeys(ACTIONS, 0), "questions": len(entries)}
    for entry, original in zip(entries, pair["questions"]):
        action = entry["action"]
        inputs = {k:entry[k] for k in _action_fields(action)}
        if _bind(inputs, original) != entry:
            raise ValueError(f"Question {entry['number']}: decision binding or selected field finding mismatch.")
        counts[action] += 1
        rows.append({**original, "decision": entry, "followup_number": links.get(entry["number"])})
    _check_followup_budget(checked, record, links)
    return dict(schema="vision/sender-decision-report@1", author=record["author"], decision_sha256=record["sha256"],
                source=record["source"], **{k:pair[k] for k in ("brief","case","watch","coverage","left","right")},
                counts=counts, questions=rows, limits=[INTEGRITY, *pair["limits"]])


def read_decision(path):
    """Read a bounded detached record and validate its schema and checksum before pairing it."""
    record = _parse(_bounded_read(path, MAX_DECISION_BYTES, "Decision"), max_items=512)
    _validate(record)
    return record


def _issued_from_verified(checked, record, result):
    """Build the issued tuple after verify_decision has checked the ordered pair and sender actions."""
    links = {r["number"]: r["followup_number"] for r in result["questions"] if r["followup_number"] is not None}
    if not links:
        raise ValueError("No follow-up questions were requested in this decision.")
    body = _issuance_body(checked, record, links)
    return ({**body, "sha256": digest(body)}, checked[1], body["brief"], checked[3])


def build_followup(checked, left, right, record):
    """Generate a standard handoff from the original case bytes and the explicit follow-up requests."""
    result = verify_decision(checked, left, right, record)
    return _issued_from_verified(checked, record, result)[0]
