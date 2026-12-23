"""Build and verify a detached review against an already verified Vision handoff."""
import re

from handoff_packet import MAX_QUESTIONS, _bounded_read, _checksum, _fields, _parse, _text
from store import digest

SCHEMA = "vision/reviewer-response@1"
INTEGRITY = ("The reviewer name and notes are self-declared. Unsigned checksums bind this response to a handoff "
             "and its exact case file. Verification compares selected evidence fields with literal claims. "
             "The meaning of questions and notes requires human review. Detecting a fully reauthored, "
             "internally consistent response requires a previously trusted response digest or signature.")
MAX_RESPONSE_BYTES = 256 * 1024
FIELDS = ("event", "block", "window", "amount", "direction")
DISPOSITIONS = ("supported", "contradicted", "unresolved")
SOURCE_FIELDS = {"handoff_sha256", "raw_sha256", "packet_sha256"}
UINT = re.compile(r"0|[1-9][0-9]*")
ASSET = re.compile(r"native|0x[0-9a-f]{40}")


def _uint(text, maximum):
    if len(text) > len(str(maximum)) or not UINT.fullmatch(text) or int(text) > maximum:
        raise ValueError("Expected a canonical unsigned decimal integer within the field's range.")
    return int(text)


def _claim(field, claim):
    if field not in FIELDS or type(claim) is not str or not 1 <= len(claim) <= 256:
        raise ValueError("Choose one supported field and a bounded literal claim.")
    if field == "event":
        if not claim.isprintable() or any(c.isspace() for c in claim):
            raise ValueError("Event must be one printable identifier without whitespace.")
    elif field == "direction":
        if claim not in ("in", "out", "self"):
            raise ValueError("Direction must be in, out, or self.")
    elif field == "block":
        _uint(claim, 2**53-1)
    elif field == "window":
        first, sep, last = claim.partition("..")
        if not sep or _uint(first, 2**53-1) > _uint(last, 2**53-1):
            raise ValueError("Window must be an inclusive ascending START..END.")
    else:
        asset, sep, raw = claim.partition(":")
        if not sep or not ASSET.fullmatch(asset):
            raise ValueError("Amount requires native or a lowercase contract address, followed by : and raw units.")
        _uint(raw, 2**256-1)


def _answer(entry, *, bound):
    if type(entry) is not dict or entry.get("disposition") not in DISPOSITIONS:
        raise ValueError("Choose supported, contradicted or unresolved.")
    fields = {"number", "disposition", "note"}
    if bound:
        fields.add("question_sha256")
    if entry["disposition"] != "unresolved":
        fields.update(("field", "claim"))
    _fields(entry, fields, "answer")
    if type(entry["number"]) is not int or not 1 <= entry["number"] <= MAX_QUESTIONS:
        raise ValueError("Invalid question number.")
    _text(entry["note"], "Review note", 1000)
    if bound:
        _checksum(entry["question_sha256"])
    if entry["disposition"] != "unresolved":
        _claim(entry["field"], entry["claim"])


def _question_digest(number, question):
    # The anchor includes the evidence SHA-256 of the full event and its block witness.
    return digest({"number": number, **question})


def _source(envelope):
    return dict(handoff_sha256=envelope["sha256"], raw_sha256=envelope["source"]["raw_sha256"],
                packet_sha256=envelope["source"]["packet_sha256"])


def _observed(field, alert):
    event = alert["evidence"]
    witness = event["witness"]
    if field == "event":
        return event["id"]
    if field == "block":
        return str(event["block_number"])
    if field == "window":
        return f'{witness["window_start"]}..{witness["window_end"]}'
    if field == "amount":
        return f'{event["contract"] or "native"}:{event["raw_amount"]}'
    return alert["direction"]


def _check_answers(checked, answers):
    _, case, brief, _ = checked
    questions = brief["questions"]
    if len(questions) != len(answers):
        raise ValueError("Answer each original question exactly once.")
    by_alert = {a["id"]: a for a in case["case"]["alerts"]}
    results = []
    for number, (question, answer) in enumerate(zip(questions, answers), 1):
        if answer["number"] != number or answer["question_sha256"] != _question_digest(number, question):
            raise ValueError("Answer refers to a different question, order or alert witness.")
        observed = None
        if answer["disposition"] != "unresolved":
            observed = _observed(answer["field"], by_alert[question["alert_id"]])
            if (answer["claim"] == observed) != (answer["disposition"] == "supported"):
                raise ValueError(f"Question {number}: disposition disagrees with the recorded {answer['field']}.")
        results.append({**answer, **question, "field": answer.get("field"), "claim": answer.get("claim"),
                        "observed": observed})
    return results


def build_response(checked, reviewer, answers):
    """Accept answers in any input order. Emit them in the verified brief's question order."""
    envelope, _, brief, _ = checked
    _text(reviewer, "Reviewer", 120)
    questions = brief["questions"]
    if type(answers) is not list or len(answers) != len(questions):
        raise ValueError("Answer each original question exactly once.")
    by_number = {}
    for answer in answers:
        _answer(answer, bound=False)
        n = answer["number"]
        if n > len(questions) or n in by_number:
            raise ValueError("Unknown or repeated question number.")
        by_number[n] = {**answer, "question_sha256": _question_digest(n, questions[n-1])}
    ordered = [by_number[n] for n in range(1, len(questions)+1)]
    _check_answers(checked, ordered)
    body = dict(schema=SCHEMA, integrity=INTEGRITY, source=_source(envelope), reviewer=reviewer, answers=ordered)
    return {**body, "sha256": digest(body)}


def _validate(response):
    _fields(response, {"schema", "integrity", "source", "reviewer", "answers", "sha256"}, "response")
    if response["schema"] != SCHEMA or response["integrity"] != INTEGRITY:
        raise ValueError("Unsupported review response schema or integrity statement.")
    _text(response["reviewer"], "Reviewer", 120)
    _fields(response["source"], SOURCE_FIELDS, "source identifier")
    for value in response["source"].values():
        _checksum(value)
    answers = response["answers"]
    if type(answers) is not list or not 1 <= len(answers) <= MAX_QUESTIONS:
        raise ValueError("A review response requires 1 to 12 numbered answers.")
    for number, answer in enumerate(answers, 1):
        _answer(answer, bound=True)
        if answer["number"] != number:
            raise ValueError("Response answers must cover consecutive question numbers in order.")
    expected = _checksum(response["sha256"])
    if digest({key: value for key, value in response.items() if key != "sha256"}) != expected:
        raise ValueError("Review response checksum mismatch.")


def check_response(checked, response):
    """Return the ordered results after checking against a read_checked() handoff tuple."""
    _validate(response)
    if response["source"] != _source(checked[0]):
        raise ValueError("Response does not correspond to this exact handoff and source file.")
    return _check_answers(checked, response["answers"])


def read_response(path):
    """Read a detached response and check its format and own checksum. Pair it with check_response for evidence."""
    response = _parse(_bounded_read(path, MAX_RESPONSE_BYTES, "Review response"), max_items=256)
    _validate(response)
    return response
