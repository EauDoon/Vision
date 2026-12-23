"""Portable case handoffs. All verification uses the embedded file and local code."""
import base64
import binascii
import hashlib
import json
import os
import re
import stat
import unicodedata

from store import digest
from watch_cases import MAX_PACKET_BYTES, verify

SCHEMA = "vision/incident-handoff@1"
INTEGRITY = ("SHA-256 binds the brief, its alert references and the embedded file. The preparer's "
             "name is self-declared. These checks do not authenticate a sender or independently attest RPC data.")
MAX_HANDOFF_BYTES = 24 * 1024 * 1024
MAX_QUESTIONS = 12
HEX_DIGEST = re.compile(r"[0-9a-f]{64}")
# Scan JSON delimiters before allocating containers. Escaped quotes remain inside a string.
JSON_DELIMITERS = re.compile(rb'\\.|"|[{}\[\],]')


def _fields(obj, keys, label):
    if type(obj) is not dict or obj.keys() != keys:
        raise ValueError(f"Unexpected or missing {label} fields.")


def _unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate JSON field.")
        obj[key] = value
    return obj


def _invalid_constant(_value):
    raise ValueError("Non-finite JSON number.")


def _parse(raw, *, max_items):
    # A 16 MiB array of tiny objects can occupy hundreds of MiB after decoding.
    # The largest v1 case contains 32 * 1,024 triage records plus its history.
    inside_string = False
    depth = items = 0
    for match in JSON_DELIMITERS.finditer(raw):
        token = match[0]
        if token == b'"':
            inside_string = not inside_string
        elif not inside_string:
            if token in (b"[", b"{"):
                depth += 1
                items += 1
            elif token in (b"]", b"}"):
                depth -= 1
            elif token == b",":
                items += 1
            if depth > 20 or depth < 0 or items > max_items:
                raise ValueError("JSON structure exceeds the packet limits.")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys, parse_constant=_invalid_constant)
    except RecursionError as exc:
        raise ValueError("JSON nested too deeply.") from exc


def _bounded_read(path, limit, label):
    # Opening a named pipe in blocking mode would wait indefinitely for a writer.
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError(f"{label} requires a regular file of at most {limit:,} bytes.")
        raw = stream.read(limit + 1)
    if not 1 <= len(raw) <= limit:
        raise ValueError(f"{label} must be 1 to {limit:,} bytes.")
    return raw


def read_source(path):
    """Read the exact source bytes once. build() verifies their case evidence."""
    return _bounded_read(path, MAX_PACKET_BYTES, "Source file")


def _case(raw):
    if type(raw) is not bytes or not 1 <= len(raw) <= MAX_PACKET_BYTES:
        raise ValueError("Case file must contain 1 byte to 16 MiB of UTF-8 JSON.")
    packet = _parse(raw, max_items=250_000)
    verify(packet)
    return packet


def _text(value, field, limit):
    if type(value) is not str or not 1 <= len(value) <= limit or not value.strip():
        raise ValueError(f"{field} requires 1 to {limit:,} characters.")
    if any(unicodedata.category(c) in ("Cc", "Cs") and c not in "\n\t" for c in value):
        raise ValueError(f"{field} includes a control character or surrogate.")
    return value


def _brief(brief, packet, *, received):
    _fields(brief, {"title", "prepared_by", "purpose", "questions"}, "brief")
    title = _text(brief["title"], "Title", 120)
    prepared_by = _text(brief["prepared_by"], "Preparer", 120)
    purpose = _text(brief["purpose"], "Purpose", 1000)
    entries = brief["questions"]
    if type(entries) is not list or not 1 <= len(entries) <= MAX_QUESTIONS:
        raise ValueError("Supply 1 to 12 alert-linked questions.")
    alerts = {a["id"]: a for a in packet["case"]["alerts"]}
    questions = []
    seen = set()
    fields = {"alert_id", "question", "anchor"} if received else {"alert_id", "question"}
    for entry in entries:
        _fields(entry, fields, "question")
        alert_id = entry["alert_id"]
        question = _text(entry["question"], "Question", 1000)
        if type(alert_id) is not int or alert_id not in alerts:
            raise ValueError("Question refers to an alert outside this case.")
        key = (alert_id, question.strip())
        if key in seen:
            raise ValueError("Repeated question for one alert.")
        seen.add(key)
        alert = alerts[alert_id]
        anchor = {key: alert[key] for key in ("rule_id", "event_id", "evidence_sha256", "block_number")}
        if received:
            saved = entry["anchor"]
            _fields(saved, anchor.keys(), "alert anchor")
            # JSON booleans and floats must not alias integer IDs or heights.
            if any(type(saved[k]) is not type(v) or saved[k] != v for k, v in anchor.items()):
                raise ValueError("Question anchor disagrees with its source alert.")
        questions.append(dict(alert_id=alert_id, question=question, anchor=anchor))
    return dict(title=title, prepared_by=prepared_by, purpose=purpose, questions=questions)


def verify_brief(brief, case_packet):
    """Resolve a received brief against an already verified case packet."""
    return _brief(brief, case_packet, received=True)


def build(source_bytes, brief):
    """Verify the case, resolve each question and include the sender's exact file bytes."""
    packet = _case(source_bytes)
    checked = _brief(brief, packet, received=False)
    source = dict(encoding="base64", byte_length=len(source_bytes), raw_sha256=hashlib.sha256(source_bytes).hexdigest(),
                  packet_sha256=packet["sha256"], data=base64.b64encode(source_bytes).decode("ascii"))
    body = dict(schema=SCHEMA, integrity=INTEGRITY, source=source, brief=checked)
    return {**body, "sha256": digest(body)}


def _checksum(value):
    if type(value) is not str or not HEX_DIGEST.fullmatch(value):
        raise ValueError("Invalid SHA-256 encoding.")
    return value


def _decode_source(source):
    _fields(source, {"encoding", "byte_length", "raw_sha256", "packet_sha256", "data"}, "source")
    size = source["byte_length"]
    if source["encoding"] != "base64" or type(size) is not int or not 1 <= size <= MAX_PACKET_BYTES:
        raise ValueError("Invalid embedded source length or encoding.")
    data = source["data"]
    if type(data) is not str or len(data) != 4 * ((size + 2) // 3):
        raise ValueError("Encoded length disagrees with the declared source size.")
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Invalid source base64.") from exc
    if len(raw) != size or base64.b64encode(raw).decode("ascii") != data:
        raise ValueError("Noncanonical or truncated source encoding.")
    if hashlib.sha256(raw).hexdigest() != _checksum(source["raw_sha256"]):
        raise ValueError("Source byte checksum mismatch.")
    return raw


def inspect_packet(envelope):
    """Verify all three checksums, validate source evidence and rederive the question anchors."""
    _fields(envelope, {"schema", "integrity", "source", "brief", "sha256"}, "handoff")
    if envelope["schema"] != SCHEMA or envelope["integrity"] != INTEGRITY:
        raise ValueError("Unsupported handoff schema or integrity statement.")
    expected = _checksum(envelope["sha256"])
    source = envelope["source"]
    raw = _decode_source(source)
    packet = _case(raw)
    if packet["sha256"] != _checksum(source["packet_sha256"]):
        raise ValueError("Source packet checksum mismatch.")
    brief = verify_brief(envelope["brief"], packet)
    body = {k: v for k, v in envelope.items() if k != "sha256"}
    if digest(body) != expected:
        raise ValueError("Handoff checksum mismatch.")
    return packet, brief, raw


def read_checked(path):
    """Load once for inspection or extraction. Return envelope, packet, brief and exact bytes."""
    envelope = _parse(_bounded_read(path, MAX_HANDOFF_BYTES, "Handoff"), max_items=320)
    return (envelope, *inspect_packet(envelope))


def read_handoff(path):
    """Return the verified envelope."""
    return read_checked(path)[0]
