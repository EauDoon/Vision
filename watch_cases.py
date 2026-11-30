"""Local rule evaluation, alert triage, and evidence-linked investigations."""
from __future__ import annotations

import argparse
import json
import re

from chain import normalize_address
from store import DEMO_ADDRESS, FIELDS, HASH, digest, encode, now, sample_events

DIRECTIONS = ("any", "in", "out", "self")
INBOX_STATES = ("new", "reviewed", "dismissed")
PACKET_SCHEMA = "vision/watch-case@1"
MAX_PACKET_BYTES = 16 * 1024 * 1024
MAX_LINKS = 32
MAX_HISTORY = 1024
MAX_TRIAGE = 1024
MAX_RULES = 32
INTEGRITY = "Canonical JSON SHA-256 detects changes. An independent signature or provider attestation is not included."

SCHEMA = """
CREATE TABLE IF NOT EXISTS case_rules (
 id INTEGER PRIMARY KEY, watch_id INTEGER NOT NULL, name TEXT NOT NULL, direction TEXT NOT NULL,
 asset TEXT NOT NULL, min_raw TEXT NOT NULL, enabled INTEGER NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(watch_id,name)
);
CREATE TABLE IF NOT EXISTS case_rule_blocks (
 rule_id INTEGER NOT NULL, block_number INTEGER NOT NULL, PRIMARY KEY(rule_id,block_number)
);
CREATE TABLE IF NOT EXISTS case_alerts (
 id INTEGER PRIMARY KEY, watch_id INTEGER NOT NULL, rule_id INTEGER NOT NULL,
 event_id TEXT NOT NULL, event_digest TEXT NOT NULL, status TEXT NOT NULL,
 direction TEXT NOT NULL, asset TEXT NOT NULL, raw_amount TEXT NOT NULL,
 block_number INTEGER NOT NULL, created_at TEXT NOT NULL,
 UNIQUE(rule_id,event_id)
);
CREATE INDEX IF NOT EXISTS case_alerts_watch ON case_alerts(watch_id,id);
CREATE TABLE IF NOT EXISTS case_triage (
 id INTEGER PRIMARY KEY, alert_id INTEGER NOT NULL, status TEXT NOT NULL, at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS case_triage_alert ON case_triage(alert_id,id);
CREATE TABLE IF NOT EXISTS watch_cases (
 id INTEGER PRIMARY KEY, watch_id INTEGER NOT NULL, title TEXT NOT NULL, status TEXT NOT NULL,
 created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS watch_cases_scope ON watch_cases(watch_id,id);
CREATE TABLE IF NOT EXISTS case_links (
 alert_id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS case_links_case ON case_links(case_id);
CREATE TABLE IF NOT EXISTS case_history (
 id INTEGER PRIMARY KEY, case_id INTEGER NOT NULL, action TEXT NOT NULL,
 text TEXT NOT NULL, alert_id INTEGER, at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS case_history_case ON case_history(case_id,id);
"""
ALERT_SELECT = """SELECT a.id,a.watch_id,a.rule_id,r.name AS rule_name,a.event_id,a.status,
 a.direction,a.asset,a.raw_amount,a.block_number,a.created_at,l.case_id
 FROM case_alerts a JOIN case_rules r ON r.id=a.rule_id
 LEFT JOIN case_links l ON l.alert_id=a.id"""


def _id(value):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValueError("Expected a positive integer identifier.")
    return value


def _text(value, label, maximum):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum:
        raise ValueError(f"{label} must contain 1–{maximum} characters.")
    value = value.strip()
    if any((ord(c) < 32 and c not in "\n\t") or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise ValueError(f"{label} contains invalid characters.")
    return value


def _amount(value):
    if (not isinstance(value, str) or not re.fullmatch(r"0|[1-9][0-9]{0,77}", value)
            or int(value) > 2**256 - 1):
        raise ValueError("Use an unsigned 256-bit raw quantity as a canonical decimal string.")
    return value


def _asset(value):
    return "native" if value == "native" else normalize_address(value)


def _choice(value, choices, label):
    if value not in choices:
        raise ValueError(f"Choose {label} from {', '.join(choices)}.")
    return value


def _one(db, sql, identifier, label):
    row = db.execute(sql, (_id(identifier),)).fetchone()
    if row is None:
        raise ValueError(f"Unknown {label}.")
    return dict(row)


def _scope(db, watch_id):
    return _one(db, "SELECT id,name,source,address,start,end FROM watch_scopes WHERE id=?", watch_id, "watch")


def _rule(db, rule_id):
    row = _one(db, "SELECT * FROM case_rules WHERE id=?", rule_id, "rule")
    row["enabled"] = bool(row["enabled"])
    return row


def _alert(db, alert_id):
    return _one(db, ALERT_SELECT + " WHERE a.id=?", alert_id, "alert")


def _case(db, case_id):
    return _one(db, "SELECT * FROM watch_cases WHERE id=?", case_id, "case")


def _page(before_id, limit):
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("Page size must be 1–200.")
    return _id(before_id) if before_id is not None else None


def _direction(event, address):
    sender, receiver = event["from_address"] == address, event["to_address"] == address
    if sender and receiver:
        return "self"
    if sender or receiver:
        return "out" if sender else "in"
    raise ValueError("Event lies outside this watch.")


def _matches(rule, direction, event):
    return (rule["direction"] in ("any", direction)
            and rule["asset"] == (event["contract"] or "native")
            and int(_amount(event["raw_amount"])) >= int(rule["min_raw"]))


def _history(db, case_id, action, text="", alert_id=None):
    # Every caller holds the same immediate transaction as its state change.
    used = db.execute("SELECT count(*) FROM case_history WHERE case_id=?", (case_id,)).fetchone()[0]
    reserve = 0 if action == "closed" else 1
    if action == "note":
        linked = db.execute("SELECT count(*) FROM case_links WHERE case_id=?", (case_id,)).fetchone()[0]
        reserve += MAX_LINKS - linked
    if used + 1 + reserve > MAX_HISTORY:
        raise ValueError(f"Case history limit for this action. Existing evidence remains exportable "
                         f"within {MAX_HISTORY:,} entries.")
    db.execute("INSERT INTO case_history(case_id,action,text,alert_id,at) VALUES(?,?,?,?,?)",
               (case_id, action, text, alert_id, now()))


class Casework:
    def __init__(self, store, collection):
        self.store = store
        self.collection = collection
        with store.db() as db:
            db.executescript(SCHEMA)

    def create_rule(self, watch_id, name, direction, asset, min_raw):
        name = _text(name, "Rule name", 100)
        _choice(direction, DIRECTIONS, "direction")
        asset, min_raw = _asset(asset), _amount(min_raw)
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            _scope(db, watch_id)
            if db.execute("SELECT count(*) FROM case_rules WHERE watch_id=?", (watch_id,)).fetchone()[0] >= MAX_RULES:
                raise ValueError(f"A watch can hold at most {MAX_RULES} rules.")
            if db.execute("SELECT 1 FROM case_rules WHERE watch_id=? AND name=?", (watch_id, name)).fetchone():
                raise ValueError("Choose a distinct rule name for this watch.")
            rule_id = db.execute("INSERT INTO case_rules(watch_id,name,direction,asset,min_raw,enabled,created_at) "
                                 "VALUES(?,?,?,?,?,1,?)",
                                 (watch_id, name, direction, asset, min_raw, now())).lastrowid
            return _rule(db, rule_id)

    def rules(self, watch_id):
        with self.store.db() as db:
            db.execute("BEGIN")
            _scope(db, watch_id)
            return [dict(r, enabled=bool(r["enabled"])) for r in db.execute(
                "SELECT * FROM case_rules WHERE watch_id=? ORDER BY id", (watch_id,))]

    def set_rule(self, rule_id, enabled):
        if type(enabled) is not bool:
            raise ValueError("Enabled must be a JSON boolean.")
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE case_rules SET enabled=? WHERE id=?", (enabled, _id(rule_id)))
            return _rule(db, rule_id)

    def evaluate(self, watch_id):
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            return self.evaluate_in(db, watch_id)

    def evaluate_in(self, db, watch_id):
        """Evaluate each observed block once per immutable predicate in the caller's transaction."""
        scope = _scope(db, watch_id)
        rules = [dict(r) for r in db.execute("SELECT * FROM case_rules WHERE watch_id=? AND enabled=1", (watch_id,))]
        seen = {(r[0], r[1]) for r in db.execute(
            "SELECT b.rule_id,b.block_number FROM case_rule_blocks b JOIN case_rules r ON b.rule_id=r.id "
            "WHERE r.watch_id=? AND r.enabled=1", (watch_id,))}
        created = matched = 0
        at = now()
        if not rules:
            return {"watch_id": watch_id, "matched": 0, "created": 0}
        coverage = self.collection.overview_in(db, watch_id)["coverage"]
        observed = (height for start, end in coverage["observed_ranges"] for height in range(start, end + 1))
        for height in observed:
            pending = [r for r in rules if (r["id"], height) not in seen]
            if not pending:
                continue
            replay = self.collection.replay_in(db, watch_id, height, height)
            for event in replay["events"]:
                direction = _direction(event, scope["address"])
                for rule in pending:
                    if not _matches(rule, direction, event):
                        continue
                    matched += 1
                    inserted = db.execute(
                        "INSERT INTO case_alerts(watch_id,rule_id,event_id,event_digest,status,direction,asset,"
                        "raw_amount,block_number,created_at) VALUES(?,?,?,?,?,?,?,?,?,?) "
                        "ON CONFLICT(rule_id,event_id) DO NOTHING",
                        (watch_id, rule["id"], event["id"], digest(event), "new", direction,
                         rule["asset"], event["raw_amount"], height, at))
                    if inserted.rowcount:
                        db.execute("INSERT INTO case_triage(alert_id,status,at) VALUES(?,?,?)",
                                   (inserted.lastrowid, "new", at))
                        created += 1
            db.executemany("INSERT INTO case_rule_blocks VALUES(?,?)", ((r["id"], height) for r in pending))
        return {"watch_id": watch_id, "matched": matched, "created": created}

    def inbox(self, watch_id, status=None, before_id=None, limit=100):
        before_id = _page(before_id, limit)
        where, args = ["a.watch_id=?"], [watch_id]
        if status is not None:
            where.append("a.status=?")
            args.append(_choice(status, INBOX_STATES, "alert state"))
        if before_id is not None:
            where.append("a.id<?")
            args.append(before_id)
        with self.store.db() as db:
            db.execute("BEGIN")
            _scope(db, watch_id)
            return [dict(r) for r in db.execute(ALERT_SELECT + " WHERE " + " AND ".join(where)
                                                + " ORDER BY a.id DESC LIMIT ?", (*args, limit))]

    def triage(self, alert_id, status):
        _choice(status, INBOX_STATES, "alert state")
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            alert = _alert(db, alert_id)
            if alert["status"] != status:
                used = db.execute("SELECT count(*) FROM case_triage WHERE alert_id=?", (alert_id,)).fetchone()[0]
                if used >= MAX_TRIAGE:
                    raise ValueError(f"This alert has reached its {MAX_TRIAGE:,}-entry triage history limit.")
                db.execute("UPDATE case_alerts SET status=? WHERE id=?", (status, alert_id))
                db.execute("INSERT INTO case_triage(alert_id,status,at) VALUES(?,?,?)", (alert_id, status, now()))
            return _alert(db, alert_id)

    def open_case(self, alert_id, title):
        title = _text(title, "Case title", 120)
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            alert = _alert(db, alert_id)
            if alert["case_id"] is not None:
                existing = _case(db, alert["case_id"])
                if existing["title"] == title:
                    return existing
                raise ValueError("This alert is already attached to a case.")
            case_id = db.execute("INSERT INTO watch_cases(watch_id,title,status,created_at) VALUES(?,?,'open',?)",
                                 (alert["watch_id"], title, now())).lastrowid
            _history(db, case_id, "opened")
            self._link(db, case_id, alert_id)
            return _case(db, case_id)

    @staticmethod
    def _link(db, case_id, alert_id):
        db.execute("INSERT INTO case_links(alert_id,case_id) VALUES(?,?)", (alert_id, case_id))
        _history(db, case_id, "attached", alert_id=alert_id)

    def attach(self, case_id, alert_id):
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            case, alert = _case(db, case_id), _alert(db, alert_id)
            if alert["case_id"] == case_id:
                return case
            if case["status"] != "open":
                raise ValueError("Reopen the case before attaching evidence.")
            if case["watch_id"] != alert["watch_id"] or alert["case_id"] is not None:
                raise ValueError("Choose an unattached alert from this watch.")
            if db.execute("SELECT count(*) FROM case_links WHERE case_id=?", (case_id,)).fetchone()[0] >= MAX_LINKS:
                raise ValueError(f"A case can contain at most {MAX_LINKS} alerts.")
            self._link(db, case_id, alert_id)
            return case

    def note(self, case_id, text):
        text = _text(text, "Note", 1000)
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            case = _case(db, case_id)
            if case["status"] != "open":
                raise ValueError("Reopen the case before adding a note.")
            _history(db, case_id, "note", text=text)
            return case

    def set_case(self, case_id, status):
        _choice(status, ("open", "closed"), "case state")
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            case = _case(db, case_id)
            if case["status"] != status:
                db.execute("UPDATE watch_cases SET status=? WHERE id=?", (status, case_id))
                _history(db, case_id, "reopened" if status == "open" else "closed")
            return _case(db, case_id)

    def cases(self, watch_id, before_id=None, limit=100):
        before_id = _page(before_id, limit)
        with self.store.db() as db:
            db.execute("BEGIN")
            _scope(db, watch_id)
            condition = "" if before_id is None else " AND id<?"
            args = (watch_id, limit) if before_id is None else (watch_id, before_id, limit)
            return [dict(r) for r in db.execute("SELECT * FROM watch_cases WHERE watch_id=?" + condition
                                                + " ORDER BY id DESC LIMIT ?", args)]

    def detail(self, case_id):
        with self.store.db() as db:
            db.execute("BEGIN")
            case = _case(db, case_id)
            watch_id = case["watch_id"]
            scope = _scope(db, watch_id)
            coverage = self.collection.overview_in(db, watch_id)["coverage"]
            case.update(watch=scope, coverage=coverage)
            alerts = [dict(r) for r in db.execute(ALERT_SELECT + " WHERE l.case_id=? ORDER BY a.id", (case_id,))]
            by_height = {}
            for alert in alerts:
                height = alert["block_number"]
                if height not in by_height:
                    replay = self.collection.replay_in(db, watch_id, height, height)
                    by_height[height] = {e["id"]: e for e in replay["events"]}
                event = by_height[height].get(alert["event_id"])
                expected = db.execute("SELECT event_digest FROM case_alerts WHERE id=?", (alert["id"],)).fetchone()[0]
                if event is None or digest(event) != expected:
                    raise ValueError("A linked observation or witness changed. Case evidence is unavailable.")
                alert["evidence"], alert["evidence_sha256"] = event, expected
                alert["rule"] = _rule(db, alert["rule_id"])
                alert["triage_total"] = db.execute("SELECT count(*) FROM case_triage WHERE alert_id=?",
                                                   (alert["id"],)).fetchone()[0]
                alert["triage"] = [dict(r) for r in reversed(db.execute(
                    "SELECT id,status,at FROM case_triage WHERE alert_id=? ORDER BY id DESC LIMIT ?",
                    (alert["id"], MAX_TRIAGE)).fetchall())]
            case["alerts"] = alerts
            case["history_total"] = db.execute("SELECT count(*) FROM case_history WHERE case_id=?",
                                               (case_id,)).fetchone()[0]
            case["history"] = [dict(r) for r in reversed(db.execute(
                "SELECT id,action,text,alert_id,at FROM case_history WHERE case_id=? ORDER BY id DESC LIMIT ?",
                (case_id, MAX_HISTORY)).fetchall())]
            return case

    def export(self, case_id):
        case = self.detail(case_id)
        if case["history_total"] != len(case["history"]) or any(
                a["triage_total"] != len(a["triage"]) for a in case["alerts"]):
            raise ValueError("Export exceeds 1,024 case history entries or triage changes per alert.")
        body = {"schema": PACKET_SCHEMA, "case": case, "integrity": INTEGRITY}
        packet = {**body, "sha256": digest(body)}
        if len(encode(packet).encode()) > MAX_PACKET_BYTES:
            raise ValueError("Case packet exceeds the 16 MiB export limit.")
        verify(packet)
        return packet


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _heights(ranges, first, last):
    heights = set()
    previous = first - 1
    for pair in ranges:
        _require(isinstance(pair, list) and len(pair) == 2, "Malformed block coverage range.")
        a, b = pair
        _require(type(a) is int and type(b) is int and first <= a <= b <= last and a > previous,
                 "Coverage ranges overlap or fall outside the watch.")
        heights.update(range(a, b + 1))
        previous = b
    return heights


def _verify_history(case, alerts):
    entries = case["history"]
    _require(1 <= len(entries) == case["history_total"] <= MAX_HISTORY, "Incomplete case history.")
    state, attachments, last_id = None, set(), 0
    for entry in entries:
        entry_id = _id(entry["id"])
        _require(entry_id > last_id, "Case history is out of order.")
        last_id = entry_id
        action = entry["action"]
        if (action == "opened" and state is None) or (action == "reopened" and state == "closed"):
            state = "open"
        elif action == "closed" and state == "open":
            state = "closed"
        elif action == "attached" and state == "open":
            alert_id = _id(entry["alert_id"])
            _require(alert_id in alerts and alert_id not in attachments, "Unexpected alert in case history.")
            attachments.add(alert_id)
        elif action == "note" and state == "open":
            _text(entry["text"], "Note", 1000)
        else:
            raise ValueError("Invalid case history transition.")
    _require(attachments == alerts and state == case["status"], "Case history disagrees with linked evidence or state.")


def _verify(packet):
    _require(set(packet) == {"schema", "case", "integrity", "sha256"} and packet["schema"] == PACKET_SCHEMA,
             "Unsupported case packet schema.")
    _require(digest({k: v for k, v in packet.items() if k != "sha256"}) == packet["sha256"],
             "Case packet checksum mismatch.")
    _require(packet["integrity"] == INTEGRITY, "Unexpected integrity statement.")
    case = packet["case"]
    watch, coverage = case["watch"], case["coverage"]
    address = normalize_address(watch["address"])
    _require(watch["id"] == _id(case["watch_id"]), "Watch identifier mismatch.")
    _id(case["id"])
    source = _choice(watch["source"], ("rpc", "synthetic"), "source")
    first, last = watch["start"], watch["end"]
    _require(type(first) is int and type(last) is int and 0 <= first <= last < 2**53 and last-first < 128,
             "Invalid watch range.")
    observed = _heights(coverage["observed_ranges"], first, last)
    missing = _heights(coverage["unobserved_ranges"], first, last)
    empty = _heights(coverage["empty_ranges"], first, last)
    _require(empty <= observed and not observed.intersection(missing) and len(observed | missing) == last-first+1,
             "Inconsistent reported coverage.")
    _require(coverage["requested_blocks"] == last-first+1 and coverage["observed_blocks"] == len(observed)
             and type(coverage["event_count"]) is int and coverage["event_count"] >= len(observed - empty)
             and bool(coverage["limits"]), "Coverage counts or limits are inconsistent.")
    fixture = {e["id"]: e for e in sample_events()} if source == "synthetic" else {}
    if source == "synthetic":
        _require(address == DEMO_ADDRESS and 1_100_000 <= first <= last <= 1_100_007, "Unknown synthetic scope.")
        fixture_heights = [e["block_number"] for e in fixture.values() if e["block_number"] in observed]
        _require(empty == observed.difference(fixture_heights) and len(fixture_heights) == coverage["event_count"],
                 "Coverage disagrees with the bundled synthetic source.")
    _require(1 <= len(case["alerts"]) <= MAX_LINKS, "Invalid case alert count.")
    alert_ids, event_ids = set(), set()
    for alert in case["alerts"]:
        alert_id = _id(alert["id"])
        _require(alert_id not in alert_ids and alert["watch_id"] == watch["id"] and alert["case_id"] == case["id"],
                 "Alert is duplicated or belongs to another watch or case.")
        alert_ids.add(alert_id)
        event, rule = alert["evidence"], alert["rule"]
        direction, witness, height = _direction(event, address), event["witness"], event["block_number"]
        _require(digest(event) == alert["evidence_sha256"] and event["id"] == alert["event_id"]
                 and height == alert["block_number"] and height in observed-empty
                 and witness["block_number"] == height and witness["block_hash"] == event["block_hash"]
                 and witness["source"] == source and first <= witness["window_start"] <= height <= witness["window_end"] <= last,
                 "Event or block witness disagrees with the watch.")
        _require(all(HASH.fullmatch(value) for value in (event["tx_hash"], event["block_hash"], witness["parent_hash"])),
                 "Invalid transaction or block hash.")
        if source == "rpc":
            _id(witness["scan_id"])
            _require(type(witness["finalized_tip"]) is int and witness["finalized_tip"] >= witness["window_end"],
                     "Missing RPC finality witness.")
        else:
            _require(witness["scan_id"] is None and witness["finalized_tip"] is None, "Unexpected synthetic RPC witness.")
            _require(fixture.get(event["id"]) == {field: event[field] for field in FIELDS},
                     "Event disagrees with the bundled synthetic source.")
        event_ids.add(event["id"])
        _choice(rule["direction"], DIRECTIONS, "direction")
        _asset(rule["asset"])
        _amount(rule["min_raw"])
        _require(rule["id"] == _id(alert["rule_id"]) and rule["watch_id"] == watch["id"]
                 and alert["direction"] == direction and alert["rule_name"] == rule["name"]
                 and alert["asset"] == rule["asset"] and alert["raw_amount"] == event["raw_amount"]
                 and _matches(rule, direction, event), "Alert predicate or provenance mismatch.")
        triage = alert["triage"]
        _require(1 <= len(triage) == alert["triage_total"] <= MAX_TRIAGE and triage[0]["status"] == "new"
                 and triage[-1]["status"] == alert["status"], "Invalid alert triage history.")
        previous = 0
        for entry in triage:
            _choice(entry["status"], INBOX_STATES, "alert state")
            _require(_id(entry["id"]) > previous, "Alert triage history is out of order.")
            previous = entry["id"]
    _require(coverage["event_count"] >= len(event_ids), "Alert count exceeds observed evidence.")
    _verify_history(case, alert_ids)
    return packet["sha256"]


def verify(packet):
    """Check an offline packet's checksum, provenance links, coverage and recorded workflow."""
    try:
        return _verify(packet)
    except (KeyError, IndexError, TypeError, AttributeError, RecursionError, OverflowError) as exc:
        raise ValueError("Malformed case packet.") from exc


def _unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate JSON key.")
        obj[key] = value
    return obj


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check the checksum, evidence links, and scope of a saved Vision case.")
    parser.add_argument("--verify", required=True, metavar="FILE")
    args = parser.parse_args(argv)
    try:
        with open(args.verify, "rb") as stream:
            raw = stream.read(MAX_PACKET_BYTES + 1)
        if len(raw) > MAX_PACKET_BYTES:
            raise ValueError("Case packet exceeds 16 MiB.")
        packet = json.loads(raw, object_pairs_hook=_unique_keys)
        checksum = verify(packet)
    except (OSError, ValueError, RecursionError):
        parser.exit(1, "Case verification failed. Check the file, packet checksum and internal evidence.\n")
    print(f"Verified case packet {checksum}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
