"""Local rule evaluation, alert triage, and evidence-linked investigations."""
from __future__ import annotations

import argparse
from collections import deque
from datetime import datetime
from itertools import combinations
import json
import re

from chain import DEFAULT_HOSTS, normalize_address
from store import DEMO_ADDRESS, FIELDS, HASH, digest, encode, now, sample_events
from watch_collection import EVENT_BUDGET, FIXTURE_END, FIXTURE_START, LIMITS, WINDOW, _fixture_hash, _ranges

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
ALERT_COLUMNS = """SELECT a.id,a.watch_id,a.rule_id,r.name AS rule_name,a.event_id,a.status,
 a.direction,a.asset,a.raw_amount,a.block_number,a.created_at,l.case_id"""
ALERT_TABLES = """ FROM case_alerts a JOIN case_rules r ON r.id=a.rule_id
 LEFT JOIN case_links l ON l.alert_id=a.id"""
ALERT_SELECT = ALERT_COLUMNS + ALERT_TABLES


def _id(value):
    if type(value) is not int or not 1 <= value <= 2**63 - 1:
        raise ValueError("Expected a positive integer identifier.")
    return value


def _text(value, label, maximum):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= maximum:
        raise ValueError(f"{label} must contain 1 to {maximum} characters.")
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
        raise ValueError("Page size must be 1 to 200.")
    return _id(before_id) if before_id is not None else None


def _direction(event, address):
    sender, receiver = event["from_address"] == address, event["to_address"] == address
    if sender and receiver:
        return "self"
    if sender or receiver:
        return "out" if sender else "in"
    raise ValueError("Event lies outside this watch.")


def _mismatches(rule, direction, event):
    reasons = []
    if rule["direction"] not in ("any", direction):
        reasons.append("direction")
    if rule["asset"] != (event["contract"] or "native"):
        reasons.append("asset")
    elif int(_amount(event["raw_amount"])) < int(rule["min_raw"]):
        reasons.append("below minimum")
    return reasons


def _matches(rule, direction, event):
    return not _mismatches(rule, direction, event)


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

    def workload(self):
        """One snapshot across all watches, including archived work still requiring review."""
        with self.store.db() as db:
            return [dict(row) for row in db.execute("""
                SELECT w.id AS watch_id,
                       (SELECT count(*) FROM case_alerts a WHERE a.watch_id=w.id AND a.status='new') AS new_alerts,
                       (SELECT count(*) FROM watch_cases c WHERE c.watch_id=w.id AND c.status='open') AS open_cases
                FROM watch_scopes w ORDER BY w.id
            """)]

    def pending_evaluations(self):
        """Count distinct observed blocks, even when several rules need the same block."""
        with self.store.db() as db:
            return [dict(row) for row in db.execute("""
                SELECT r.watch_id, count(DISTINCT r.id) AS pending_rules,
                       count(DISTINCT b.height) AS pending_blocks
                FROM case_rules r JOIN watch_blocks b ON b.watch_id=r.watch_id
                WHERE r.enabled=1 AND NOT EXISTS (
                    SELECT 1 FROM case_rule_blocks s
                    WHERE s.rule_id=r.id AND s.block_number=b.height
                )
                GROUP BY r.watch_id ORDER BY r.watch_id
            """)]

    def rule_map(self, watch_id):
        """Classify the current predicates over saved events without touching evaluation cursors."""
        with self.store.db() as db:
            db.execute("BEGIN")
            saved = self.collection.replay_in(db, _id(watch_id))
            rules = list(db.execute("SELECT * FROM case_rules WHERE watch_id=? AND enabled=1 ORDER BY id",
                                    (watch_id,)))
            groups = {"unmatched": [], "single": [], "multiple": []}
            for event in saved["events"]:
                side = _direction(event, saved["address"])
                ids = [rule["id"] for rule in rules if _matches(rule, side, event)]
                key = "unmatched" if not ids else "single" if len(ids) == 1 else "multiple"
                groups[key].append(dict(event_id=event["id"], block_number=event["block_number"],
                                        direction=side, asset=event["contract"] or "native",
                                        raw_amount=event["raw_amount"], rule_ids=ids))
            return dict(watch_id=watch_id, coverage=saved["coverage"],
                        rules=[dict(id=row["id"], name=row["name"]) for row in rules], **groups)

    def copy_rules(self, watch_id, source_id):
        """Copy only the predicates and their current enabled state, never review history."""
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            target, source = _scope(db, watch_id), _scope(db, source_id)
            if watch_id == source_id or target["source"] != source["source"]:
                raise ValueError("Choose another watch of the same source type.")
            query = "SELECT name,direction,asset,min_raw,enabled FROM case_rules WHERE watch_id=? ORDER BY id"
            existing = {row["name"]: tuple(row) for row in db.execute(query, (watch_id,))}
            additions = []
            for row in db.execute(query, (source_id,)):
                if row["name"] not in existing:
                    additions.append((watch_id, *row, now()))
                elif existing[row["name"]] != tuple(row):
                    raise ValueError(f"Rule {row['name']} has different settings. No rules copied.")
            if len(existing) + len(additions) > MAX_RULES:
                raise ValueError(f"Copy would exceed {MAX_RULES} rules. No rules copied.")
            db.executemany("INSERT INTO case_rules(watch_id,name,direction,asset,min_raw,enabled,created_at) "
                           "VALUES(?,?,?,?,?,?,?)", additions)
            return {"copied": len(additions)}

    def create_rule(self, watch_id, name, direction, asset, min_raw):
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            return self._insert_rule(db, watch_id, name, direction, asset, min_raw)

    @staticmethod
    def _insert_rule(db, watch_id, name, direction, asset, min_raw):
        name = _text(name, "Rule name", 100)
        _choice(direction, DIRECTIONS, "direction")
        asset, min_raw = _asset(asset), _amount(min_raw)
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

    def rule_coverage(self, watch_id):
        """Show which saved blocks each predicate still needs to process."""
        with self.store.db() as db:
            db.execute("BEGIN")
            coverage = self.collection.overview_in(db, _id(watch_id))["coverage"]
            heights = [n for first, last in coverage["observed_ranges"] for n in range(first, last + 1)]
            seen = {}
            for record in db.execute("""
                SELECT b.rule_id,b.block_number FROM case_rule_blocks b
                JOIN case_rules r ON r.id=b.rule_id WHERE r.watch_id=?
            """, (watch_id,)):
                seen.setdefault(record["rule_id"], set()).add(record["block_number"])
            rules = []
            for row in db.execute("SELECT * FROM case_rules WHERE watch_id=? ORDER BY id", (watch_id,)):
                checked = seen.get(row["id"], ())
                pending = [n for n in heights if n not in checked]
                rules.append(dict(row, enabled=bool(row["enabled"]), pending_blocks=len(pending),
                                  pending_ranges=_ranges(pending)))
            return dict(watch_id=watch_id, coverage=coverage, rules=rules)

    def explain_event(self, watch_id, event_id):
        """Keep predicate matches separate from actual evaluation and alert status."""
        with self.store.db() as db:
            db.execute("BEGIN")
            saved = self.collection.replay_in(db, _id(watch_id))
            event = next((e for e in saved["events"] if e["id"] == event_id), None)
            if event is None:
                raise ValueError("Choose an observed event in this watch.")
            side = _direction(event, saved["address"])
            rules = []
            # Keep unevaluated and paused rules even when no alert exists.
            for rule in db.execute("""
                SELECT r.*, b.rule_id AS checked, a.id AS alert_id, a.status AS alert_status
                FROM case_rules r
                LEFT JOIN case_rule_blocks b ON b.rule_id=r.id AND b.block_number=?
                LEFT JOIN case_alerts a ON a.watch_id=r.watch_id AND a.rule_id=r.id AND a.event_id=?
                WHERE r.watch_id=? ORDER BY r.id
            """, (event["block_number"], event_id, watch_id)):
                alert = None
                if rule["alert_id"] is not None:
                    alert = dict(id=rule["alert_id"], status=rule["alert_status"])
                rules.append(dict(rule_id=rule["id"], name=rule["name"], enabled=bool(rule["enabled"]),
                                  evaluated=rule["checked"] is not None, reasons=_mismatches(rule, side, event),
                                  alert=alert))
            return dict(watch_id=watch_id, event_id=event_id, rules=rules)

    def set_rule(self, rule_id, enabled):
        if type(enabled) is not bool:
            raise ValueError("Enabled must be a JSON boolean.")
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("UPDATE case_rules SET enabled=? WHERE id=?", (enabled, _id(rule_id)))
            return _rule(db, rule_id)

    def preview(self, watch_id, direction, asset, min_raw):
        """Evaluate a draft over witnessed observations without advancing any cursor."""
        draft = dict(direction=_choice(direction, DIRECTIONS, "direction"),
                     asset=_asset(asset), min_raw=_amount(min_raw))
        replay = self.collection.replay(_id(watch_id))
        matches = []
        for event in replay["events"]:
            side = _direction(event, replay["address"])
            if _matches(draft, side, event):
                matches.append(dict(event_id=event["id"], block_number=event["block_number"],
                                    direction=side, raw_amount=event["raw_amount"]))
        return dict(watch_id=watch_id, predicate=draft, coverage=replay["coverage"], matches=matches)

    def _impact(self, db, watch_id, rule_id, direction, asset, min_raw):
        previous = _rule(db, rule_id)
        if previous["watch_id"] != _id(watch_id) or not previous["enabled"]:
            raise ValueError("Choose an enabled rule for this watch.")
        draft = dict(direction=_choice(direction, DIRECTIONS, "direction"),
                     asset=_asset(asset), min_raw=_amount(min_raw))
        replay = self.collection.replay_in(db, watch_id)
        changes = {"retained": [], "added": [], "removed": []}
        for event in replay["events"]:
            side = _direction(event, replay["address"])
            old, new = _matches(previous, side, event), _matches(draft, side, event)
            if not (old or new):
                continue
            key = "retained" if old and new else "added" if new else "removed"
            changes[key].append(dict(event_id=event["id"], block_number=event["block_number"],
                                     direction=side, asset=event["contract"] or "native",
                                     raw_amount=event["raw_amount"]))
        return dict(changes, coverage=replay["coverage"], revision=digest([previous, draft, replay]))

    def compare_rule(self, watch_id, rule_id, direction, asset, min_raw):
        """Compare predicates, independent of the inbox and its review states."""
        with self.store.db() as db:
            db.execute("BEGIN")
            return self._impact(db, watch_id, rule_id, direction, asset, min_raw)

    def replace_rule(self, watch_id, rule_id, direction, asset, min_raw, name, revision):
        """Keep the original predicate and its review history on the paused rule."""
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            impact = self._impact(db, watch_id, rule_id, direction, asset, min_raw)
            if impact["revision"] != revision:
                raise ValueError("The proposal or observations changed. Compare the draft again.")
            rule = self._insert_rule(db, watch_id, name, direction, asset, min_raw)
            db.execute("UPDATE case_rules SET enabled=0 WHERE id=?", (rule_id,))
            result = self.evaluate_in(db, watch_id, rule_id=rule["id"])
            return dict(result, rule_id=rule["id"], paused_id=rule_id)

    def evaluate_rule(self, watch_id, rule_id):
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            rule = _rule(db, rule_id)
            if rule["watch_id"] != _id(watch_id) or not rule["enabled"]:
                raise ValueError("Choose an enabled rule for this watch.")
            return self.evaluate_in(db, watch_id, rule_id=rule_id)

    def evaluate(self, watch_id):
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            return self.evaluate_in(db, watch_id)

    def evaluate_in(self, db, watch_id, *, rule_id=None):
        """Evaluate each observed block once per immutable predicate in the caller's transaction."""
        scope = _scope(db, watch_id)
        rules = [dict(r) for r in db.execute("SELECT * FROM case_rules WHERE watch_id=? AND enabled=1", (watch_id,))]
        if rule_id is not None:
            rules = [rule for rule in rules if rule["id"] == rule_id]
        seen = {(r[0], r[1]) for r in db.execute(
            "SELECT b.rule_id,b.block_number FROM case_rule_blocks b JOIN case_rules r ON b.rule_id=r.id "
            "WHERE r.watch_id=? AND r.enabled=1", (watch_id,))}
        created = matched = 0
        at = now()
        if not rules:
            return {"watch_id": watch_id, "matched": 0, "created": 0}
        coverage = self.collection.overview_in(db, watch_id)["coverage"]
        observed = (height for start, end in coverage["observed_ranges"] for height in range(start, end + 1))
        remaining = {height: [r for r in rules if (r["id"], height) not in seen] for height in observed}
        for height, events in self._pending_events(db, watch_id, remaining):
            pending = remaining[height]
            for event in events:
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

    def _pending_events(self, db, watch_id, remaining):
        """Replay only contiguous pending blocks, bounded by the collection window."""
        for start, end in _ranges(h for h in remaining if remaining[h]):
            for first in range(start, end + 1, WINDOW):
                last = min(first + WINDOW - 1, end)
                blocks = {height: [] for height in range(first, last + 1)}
                for event in self.collection.replay_in(db, watch_id, first, last)["events"]:
                    blocks[event["block_number"]].append(event)
                # Empty observed blocks advance their own rule cursors too.
                yield from blocks.items()

    def inbox(self, watch_id, status=None, before_id=None, limit=100, *, rule_id=None, linked=None, event=None, grouped=False):
        before_id = _page(before_id, limit)
        where, args = ["a.watch_id=?"], [watch_id]
        if event is not None:
            where.append("a.event_id=?")
            args.append(_text(event, "Event ID", 180))
        if linked is not None:
            _choice(linked, ("yes", "no"), "case attachment")
            where.append("l.case_id IS NOT NULL" if linked == "yes" else "l.case_id IS NULL")
        if rule_id is not None:
            where.append("a.rule_id=?")
            args.append(_id(rule_id))
        if status is not None:
            where.append("a.status=?")
            args.append(_choice(status, INBOX_STATES, "alert state"))
        select = ALERT_SELECT
        tail = " ORDER BY a.id DESC"
        if grouped:
            # A single transfer may have matching rules on both sides of a
            # page boundary. Apply the cursor to complete groups, never rows.
            select = ("SELECT a.event_id, max(a.id) AS id, max(a.block_number) AS block_number, "
                      "count(*) AS alerts, sum(a.status='new') AS new_alerts, "
                      "count(DISTINCT l.case_id) AS cases" + ALERT_TABLES)
            tail = " GROUP BY a.event_id"
            if before_id is not None:
                tail += " HAVING max(a.id) < ?"
                args.append(before_id)
            tail += " ORDER BY max(a.id) DESC"
        elif before_id is not None:
            where.append("a.id<?")
            args.append(before_id)
        with self.store.db() as db:
            db.execute("BEGIN")
            _scope(db, watch_id)
            return [dict(r) for r in db.execute(select + " WHERE " + " AND ".join(where)
                                                + tail + " LIMIT ?", (*args, limit))]

    def triage(self, alert_id, status):
        _choice(status, INBOX_STATES, "alert state")
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            alert = _alert(db, alert_id)
            self._triage_in(db, alert, status)
            return _alert(db, alert_id)

    @staticmethod
    def _triage_in(db, alert, status):
        alert_id = alert["id"]
        if alert["status"] != status:
            used = db.execute("SELECT count(*) FROM case_triage WHERE alert_id=?", (alert_id,)).fetchone()[0]
            if used >= MAX_TRIAGE:
                raise ValueError(f"This alert has reached its {MAX_TRIAGE:,}-entry triage history limit.")
            db.execute("UPDATE case_alerts SET status=? WHERE id=?", (status, alert_id))
            db.execute("INSERT INTO case_triage(alert_id,status,at) VALUES(?,?,?)", (alert_id, status, now()))

    @staticmethod
    def _selection(db, watch_id, alert_ids):
        _scope(db, watch_id)
        if not isinstance(alert_ids, list) or not 1 <= len(alert_ids) <= MAX_LINKS:
            raise ValueError(f"Select 1 to {MAX_LINKS} alerts.")
        if len({_id(value) for value in alert_ids}) != len(alert_ids):
            raise ValueError("Select each alert once.")
        rows = [_alert(db, ident) for ident in alert_ids]
        if any(row["watch_id"] != watch_id for row in rows):
            raise ValueError("Choose alerts from this watch.")
        return rows

    def triage_many(self, watch_id, alert_ids, status):
        _choice(status, INBOX_STATES, "alert state")
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            alerts = self._selection(db, watch_id, alert_ids)
            for alert in alerts:
                self._triage_in(db, alert, status)
            return {"changed": sum(a["status"] != status for a in alerts)}

    def open_many(self, watch_id, alert_ids, title):
        title = _text(title, "Case title", 120)
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            alerts = self._selection(db, watch_id, alert_ids)
            if any(a["case_id"] is not None for a in alerts):
                raise ValueError("A selected alert already belongs to a case. Choose only unattached alerts.")
            return self._open_in(db, watch_id, alert_ids, title)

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
            return self._open_in(db, alert["watch_id"], [alert_id], title)

    def _open_in(self, db, watch_id, alert_ids, title):
        case_id = db.execute("INSERT INTO watch_cases(watch_id,title,status,created_at) VALUES(?,?,'open',?)",
                             (watch_id, title, now())).lastrowid
        _history(db, case_id, "opened")
        for alert_id in alert_ids:
            self._link(db, case_id, alert_id)
        return _case(db, case_id)

    @staticmethod
    def _link(db, case_id, alert_id):
        db.execute("INSERT INTO case_links(alert_id,case_id) VALUES(?,?)", (alert_id, case_id))
        _history(db, case_id, "attached", alert_id=alert_id)

    def attach(self, case_id, alert_id):
        return self.attach_many(case_id, [alert_id])

    def attach_many(self, case_id, alert_ids):
        """Validate the whole selection before linking, with safe retries to the same case."""
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            case = _case(db, case_id)
            selected = self._selection(db, case["watch_id"], alert_ids)
            pending = [row for row in selected if row["case_id"] != case_id]
            if not pending:
                return case
            if case["status"] != "open":
                raise ValueError("Reopen the case before attaching evidence.")
            if any(row["case_id"] is not None for row in pending):
                raise ValueError("Choose an unattached alert from this watch.")
            used = db.execute("SELECT count(*) FROM case_links WHERE case_id=?", (case_id,)).fetchone()[0]
            if used + len(pending) > MAX_LINKS:
                raise ValueError(f"A case can contain at most {MAX_LINKS} alerts.")
            for row in pending:
                self._link(db, case_id, row["id"])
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

    def cases(self, watch_id, before_id=None, limit=100, *, status=None, q=None, event=None, context=False, rule_id=None):
        before_id = _page(before_id, limit)
        where, args = ["c.watch_id=?"], [watch_id]
        if event is not None or rule_id is not None:
            # Both filters must name the same attached alert.
            linked = ["l.case_id=c.id"]
            if event is not None:
                linked.append("a.event_id=?")
                args.append(_text(event, "Event ID", 180))
            if rule_id is not None:
                linked.append("a.rule_id=?")
                args.append(_id(rule_id))
            where.append("EXISTS (SELECT 1 FROM case_links l JOIN case_alerts a ON a.id=l.alert_id WHERE "
                         + " AND ".join(linked) + ")")
        if status is not None:
            where.append("c.status=?")
            args.append(_choice(status, ("open", "closed"), "case state"))
        if before_id is not None:
            where.append("c.id<?")
            args.append(before_id)
        if q is not None:
            phrase = _text(q, "Search phrase", 120).casefold()
            where.append("(instr(casefold(c.title), ?) > 0 OR EXISTS "
                         "(SELECT 1 FROM case_history h WHERE h.case_id=c.id AND h.action='note' "
                         "AND instr(casefold(h.text), ?) > 0))")
            args.extend((phrase, phrase))
        with self.store.db() as db:
            db.execute("BEGIN")
            _scope(db, watch_id)
            if q is not None:
                db.create_function("casefold", 1, str.casefold)
            fields = "c.*"
            if context:
                if q is None:
                    raise ValueError("Search for a title or note to see match context.")
                fields += """, instr(casefold(c.title), ?) > 0 AS matched_title,
                    (SELECT h.text FROM case_history h WHERE h.case_id=c.id AND h.action='note'
                     AND instr(casefold(h.text), ?) > 0 ORDER BY h.id DESC LIMIT 1) AS matched_note"""
                args = [phrase, phrase, *args]
            sql = "SELECT " + fields + " FROM watch_cases c WHERE " + " AND ".join(where)
            rows = [dict(r) for r in db.execute(sql + " ORDER BY c.id DESC LIMIT ?", (*args, limit))]
            if context:
                for row in rows:
                    row["matched_title"] = bool(row["matched_title"])
            return rows

    def detail(self, case_id):
        with self.store.db() as db:
            db.execute("BEGIN")
            case = _case(db, case_id)
            watch_id = case["watch_id"]
            scope = _scope(db, watch_id)
            coverage = self.collection.overview_in(db, watch_id)["coverage"]
            case.update(watch=scope, coverage=coverage)
            sql = ALERT_COLUMNS + ",a.event_digest" + ALERT_TABLES + " WHERE l.case_id=? ORDER BY a.id"
            alerts = [dict(r) for r in db.execute(sql, (case_id,))]
            rules = {}
            for row in db.execute("""
                SELECT * FROM case_rules WHERE id IN (
                    SELECT a.rule_id FROM case_links l JOIN case_alerts a ON a.id=l.alert_id WHERE l.case_id=?
                )
            """, (case_id,)):
                rules[row["id"]] = dict(row, enabled=bool(row["enabled"]))
            # Stream in history order, retaining the same bounded tail per alert.
            histories = {a["id"]: deque(maxlen=MAX_TRIAGE) for a in alerts}
            totals = dict.fromkeys(histories, 0)
            for row in db.execute("""
                SELECT t.alert_id,t.id,t.status,t.at FROM case_links l
                JOIN case_triage t ON t.alert_id=l.alert_id WHERE l.case_id=?
                ORDER BY l.alert_id,t.id
            """, (case_id,)):
                aid = row["alert_id"]
                if aid in histories:
                    histories[aid].append({k: row[k] for k in ("id", "status", "at")})
                    totals[aid] += 1
            by_height = {}
            for alert in alerts:
                height = alert["block_number"]
                if height not in by_height:
                    replay = self.collection.replay_in(db, watch_id, height, height)
                    by_height[height] = {e["id"]: e for e in replay["events"]}
                event = by_height[height].get(alert["event_id"])
                expected = alert.pop("event_digest")
                if event is None or digest(event) != expected:
                    raise ValueError("A linked observation or witness changed. Case evidence is unavailable.")
                alert["evidence"], alert["evidence_sha256"] = event, expected
                alert["rule"] = rules[alert["rule_id"]].copy()
                alert["triage_total"] = totals[alert["id"]]
                alert["triage"] = list(histories[alert["id"]])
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


def _fields(row, names):
    _require(type(row) is dict and set(row) == set(names.split()), "Unexpected or missing packet fields.")


def _integer(value, low, high):
    _require(type(value) is int and low <= value <= high, "Invalid integer measurement.")
    return value


def _timestamp(value):
    _require(isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|\+00:00)", value),
             "Invalid UTC timestamp.")
    datetime.fromisoformat(value.replace("Z", "+00:00"))


def _heights(ranges, first, last):
    _require(isinstance(ranges, list) and len(ranges) <= last-first+1, "Malformed block coverage ranges.")
    heights = set()
    previous = first - 2
    for pair in ranges:
        _require(isinstance(pair, list) and len(pair) == 2, "Malformed block coverage range.")
        a, b = pair
        _integer(a, first, last)
        _integer(b, a, last)
        _require(a > previous + 1, "Coverage ranges overlap, touch, or are out of order.")
        heights.update(range(a, b + 1))
        previous = b
    return heights


def _verify_coverage(watch, coverage, fixture):
    _fields(coverage, "observed_ranges unobserved_ranges empty_ranges observed_blocks requested_blocks event_count limits")
    first, last = watch["start"], watch["end"]
    _integer(first, 0, 2**53-2)
    _integer(last, first, min(first+127, 2**53-2))
    observed = _heights(coverage["observed_ranges"], first, last)
    missing = _heights(coverage["unobserved_ranges"], first, last)
    empty = _heights(coverage["empty_ranges"], first, last)
    _require(coverage["limits"] == LIMITS[watch["source"]], "Coverage limits disagree with the source.")
    _integer(coverage["requested_blocks"], last-first+1, last-first+1)
    count = _integer(coverage["observed_blocks"], len(observed), len(observed))
    _integer(coverage["event_count"], len(observed - empty), EVENT_BUDGET)
    _require(observed == set(range(first, first+count)) and missing == set(range(first+count,last+1))
             and empty <= observed and (not missing or count % WINDOW == 0),
             "Coverage disagrees with committed watch windows.")
    if fixture:
        _require(watch["address"] == DEMO_ADDRESS and FIXTURE_START <= first <= last <= FIXTURE_END,
                 "Unknown synthetic scope.")
        fixture_heights = [e["block_number"] for e in fixture.values() if e["block_number"] in observed]
        _require(empty == observed.difference(fixture_heights) and len(fixture_heights) == coverage["event_count"],
                 "Coverage disagrees with the bundled synthetic source.")
    return observed - empty


def _verify_history(case, alerts):
    entries = case["history"]
    _require(isinstance(entries, list), "Invalid case history.")
    _integer(case["history_total"], 1, MAX_HISTORY)
    _require(len(entries) == case["history_total"], "Incomplete case history.")
    state, attachments, last_id = None, set(), 0
    for entry in entries:
        _fields(entry, "id at action text alert_id")
        _timestamp(entry["at"])
        entry_id = _id(entry["id"])
        _require(entry_id > last_id, "Case history is out of order.")
        last_id = entry_id
        action = entry["action"]
        _require(action == "attached" or entry["alert_id"] is None, "Unexpected history alert.")
        _require(action == "note" or entry["text"] == "", "Unexpected history text.")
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
    _require(entries[1]["action"] == "attached" and attachments == alerts and state == case["status"],
             "Case history disagrees with linked evidence or state.")


def _verify_triage(alert, triage_ids):
    entries = alert["triage"]
    _integer(alert["triage_total"], 1, MAX_TRIAGE)
    _require(isinstance(entries, list) and len(entries) == alert["triage_total"]
             and entries[0]["status"] == "new" and entries[0]["at"] == alert["created_at"]
             and entries[-1]["status"] == alert["status"], "Invalid alert triage history.")
    previous_id, previous_status = 0, None
    for entry in entries:
        _fields(entry, "id status at")
        _timestamp(entry["at"])
        status = _choice(entry["status"], INBOX_STATES, "alert state")
        ident = _id(entry["id"])
        _require(ident > previous_id and ident not in triage_ids and status != previous_status,
                 "Repeated or out-of-order triage history.")
        triage_ids.add(ident)
        previous_id, previous_status = ident, status


def _verify_event(event, watch, fixture, observed):
    _fields(event, " ".join([*FIELDS, "witness"]))
    _text(event["id"], "Event identifier", 256)
    _timestamp(event["timestamp"])
    for key in ("from_address", "to_address"):
        _require(normalize_address(event[key]) == event[key], "Invalid event address.")
    _amount(event["raw_amount"])
    witness = event["witness"]
    _fields(witness, "block_number block_hash parent_hash window_start window_end observed_at scan_id provider finalized_tip source")
    _timestamp(witness["observed_at"])
    height = _integer(event["block_number"], watch["start"], watch["end"])
    first = height - (height-watch["start"]) % WINDOW
    last = min(first+WINDOW-1, watch["end"])
    _integer(witness["window_start"], first, first)
    _integer(witness["window_end"], last, last)
    _integer(witness["block_number"], height, height)
    _require(height in observed and witness["block_hash"] == event["block_hash"]
             and witness["source"] == watch["source"], "Event or block witness falls outside this watch.")
    _require(all(HASH.fullmatch(value) for value in (event["tx_hash"], event["block_hash"], witness["parent_hash"])),
             "Invalid transaction or block hash.")
    if event["contract"] is None:
        _require(event["kind"] == "native_transfer" and event["asset"] == "ETH" and event["log_index"] is None
                 and int(event["raw_amount"]) > 0, "Invalid native transfer.")
        _integer(event["decimals"], 18, 18)
    else:
        _require(normalize_address(event["contract"]) == event["contract"] and event["kind"] == "erc20_transfer",
                 "Invalid transfer contract.")
        _integer(event["log_index"], 0, 2**63-1)
        if event["decimals"] is not None:
            _integer(event["decimals"], 0, 255)
    if fixture:
        _require(witness["scan_id"] is None and witness["finalized_tip"] is None
                 and witness["provider"] == "bundled synthetic fixture" and witness["parent_hash"] == _fixture_hash(height-1),
                 "Invalid bundled synthetic block witness.")
        _require(fixture.get(event["id"]) == {field: event[field] for field in FIELDS},
                 "Event disagrees with the bundled synthetic source.")
    else:
        _id(witness["scan_id"])
        _integer(witness["finalized_tip"], last, 2**63-1)
        _require(witness["provider"] == "operator-approved RPC" or witness["provider"] in DEFAULT_HOSTS,
                 "Unknown RPC provider label.")
        _require(event["status"] == "confirmed", "Missing confirmed transfer status.")
        if event["contract"] is not None:
            _require(event["asset"] == "eip155:1/erc20:" + event["contract"] and event["decimals"] is None,
                     "Incorrect RPC transfer asset or decimals.")
        if event["id"].startswith("eip155:1:"):
            suffix = "native" if event["log_index"] is None else str(event["log_index"])
            _require(event["id"] == f"eip155:1:{event['tx_hash']}:{suffix}", "Inconsistent transfer identifier.")
    return _direction(event, watch["address"])


def _verify_rule(alert, watch, direction):
    event, rule = alert["evidence"], alert["rule"]
    _fields(rule, "id watch_id name created_at direction enabled asset min_raw")
    _text(rule["name"], "Rule name", 100)
    _timestamp(rule["created_at"])
    _choice(rule["direction"], DIRECTIONS, "direction")
    _require(_asset(rule["asset"]) == rule["asset"] and type(rule["enabled"]) is bool, "Invalid rule metadata.")
    _amount(rule["min_raw"])
    _require(_id(rule["id"]) == _id(alert["rule_id"]) and _id(rule["watch_id"]) == watch["id"]
             and alert["direction"] == direction and alert["rule_name"] == rule["name"]
             and alert["asset"] == rule["asset"] and alert["raw_amount"] == event["raw_amount"]
             and _matches(rule, direction, event), "Alert predicate or provenance mismatch.")


def _consistent(records, key, value, message):
    if key in records:
        _require(records[key] == value, message)
    else:
        records[key] = value


def _verify(packet):
    _fields(packet, "schema case integrity sha256")
    _require(packet["schema"] == PACKET_SCHEMA and packet["integrity"] == INTEGRITY, "Unsupported case packet schema.")
    _require(digest({k: v for k, v in packet.items() if k != "sha256"}) == packet["sha256"],
             "Case packet checksum mismatch.")
    case = packet["case"]
    _fields(case, "id watch_id status title created_at watch coverage alerts history history_total")
    _id(case["id"])
    _text(case["title"], "Case title", 120)
    _timestamp(case["created_at"])
    watch = case["watch"]
    _fields(watch, "id name source address start end")
    _require(_id(watch["id"]) == _id(case["watch_id"]), "Watch identifier mismatch.")
    _require(_text(watch["name"], "Watch name", 80).isprintable(), "Invalid watch name.")
    _require(normalize_address(watch["address"]) == watch["address"], "Invalid watch address.")
    source = _choice(watch["source"], ("rpc", "synthetic"), "source")
    fixture = {e["id"]: e for e in sample_events()} if source == "synthetic" else {}
    nonempty = _verify_coverage(watch, case["coverage"], fixture)
    alerts = case["alerts"]
    _require(isinstance(alerts, list) and 1 <= len(alerts) <= MAX_LINKS, "Invalid case alert count.")
    alert_ids = _verify_links([case], fixture, nonempty)
    _verify_history(case, alert_ids)
    return packet["sha256"]


def _verify_links(cases, fixture, nonempty):
    """Enforce the same observation and rule consistency across the selected cases."""
    watch = cases[0]["watch"]
    source = watch["source"]
    alert_ids, triage_ids, hits = set(), set(), set()
    events, inclusions, transactions = {}, {}, {}
    blocks, block_heights, windows, scan_windows = {}, {}, {}, {}
    rules, rule_names = {}, {}
    links = ((case["id"], item) for case in cases for item in case["alerts"])
    for case_id, alert in links:
        _fields(alert, "id watch_id rule_id rule_name event_id status direction asset raw_amount block_number "
                       "created_at case_id evidence evidence_sha256 rule triage_total triage")
        ident = _id(alert["id"])
        _require(ident not in alert_ids and _id(alert["watch_id"]) == watch["id"] and _id(alert["case_id"]) == case_id,
                 "Alert is duplicated or belongs to another watch or case.")
        alert_ids.add(ident)
        _timestamp(alert["created_at"])
        event, rule = alert["evidence"], alert["rule"]
        direction = _verify_event(event, watch, fixture, nonempty)
        height = event["block_number"]
        _integer(alert["block_number"], height, height)
        _require(digest(event) == alert["evidence_sha256"] and alert["event_id"] == event["id"],
                 "Alert evidence checksum or identifier mismatch.")
        _verify_rule(alert, watch, direction)
        _verify_triage(alert, triage_ids)
        pair = (rule["id"], event["id"])
        _require(pair not in hits, "Duplicate rule and event alert.")
        hits.add(pair)
        _consistent(events, event["id"], event, "Conflicting evidence for one transfer identifier.")
        _consistent(inclusions, (event["tx_hash"], event["log_index"]), event["id"], "Duplicate transfer inclusion.")
        _consistent(transactions, event["tx_hash"], height, "One transaction appears at different heights.")
        _consistent(rules, rule["id"], rule, "Conflicting metadata for one rule.")
        _consistent(rule_names, rule["name"], rule["id"], "Duplicate rule name.")
        witness = event["witness"]
        _consistent(blocks, height, witness, "Conflicting witnesses for one block.")
        _consistent(block_heights, witness["block_hash"], height, "One block hash identifies two heights.")
        start = witness["window_start"]
        provenance = tuple(witness[k] for k in ("observed_at", "scan_id", "provider", "finalized_tip"))
        _consistent(windows, start, provenance, "Conflicting witnesses for one window.")
        if source == "rpc":
            _consistent(scan_windows, witness["scan_id"], start, "One scan identifies two windows.")
    for height, witness in blocks.items():
        if height-1 in blocks:
            _require(blocks[height-1]["block_hash"] == witness["parent_hash"], "Adjacent block witnesses disagree.")
    # Nonempty heights without linked alerts still contribute at least one observed event.
    _require(cases[0]["coverage"]["event_count"] >= len(events) + len(nonempty - blocks.keys()),
             "Linked and unlinked observations exceed the reported count.")
    return alert_ids


def verify(packet):
    """Check recorded claims against the schema and linked evidence, without contacting a provider."""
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


def read_packet(path):
    """Read and verify one bounded UTF-8 JSON packet. Return its decoded object."""
    def invalid_constant(_value):
        raise ValueError("Non-finite JSON number.")
    with open(path, "rb") as stream:
        raw = stream.read(MAX_PACKET_BYTES + 1)
    if len(raw) > MAX_PACKET_BYTES:
        raise ValueError("Case packet exceeds 16 MiB.")
    try:
        packet = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys, parse_constant=invalid_constant)
        verify(packet)
    except RecursionError as exc:
        raise ValueError("Case packet is nested too deeply.") from exc
    return packet


def _flows(case):
    """Reconcile linked events once even when several predicates matched a transfer."""
    events, totals = {}, {}
    for alert in sorted(case["alerts"], key=lambda a: a["id"]):
        event_id = alert["event_id"]
        if event_id in events:
            events[event_id]["alert_ids"].append(alert["id"])
            continue
        row = {key: alert[key] for key in ("event_id", "block_number", "asset", "direction", "raw_amount")}
        events[event_id] = {**row, "alert_ids": [alert["id"]]}
        amounts = totals.setdefault(row["asset"], {"in": 0, "out": 0, "self": 0})
        amounts[row["direction"]] += int(row["raw_amount"])
    assets = [{"asset": key, "in_raw": str(value["in"]), "out_raw": str(value["out"]),
               "self_raw": str(value["self"]), "net_raw": str(value["in"] - value["out"])}
              for key, value in sorted(totals.items())]
    return {"scope": "Linked transfers only. Dismissed alerts remain linked. Coverage describes the entire watch.",
            "alert_count": len(case["alerts"]), "event_count": len(events), "assets": assets,
            "events": sorted(events.values(), key=lambda e: (e["block_number"], e["event_id"]))}


def _timeline(first, *others):
    """Interleave the recorded UTC times while preserving each stream's identifiers."""
    rows = []
    for case in (first, *others):
        origin = {"case_id": case["id"]} if others else {}
        rows.extend({**origin, "stream": "case", **entry} for entry in case["history"])
        for alert in case["alerts"]:
            rows.extend({**origin, "stream": "triage", "alert_id": alert["id"], "event_id": alert["event_id"],
                         **entry} for entry in alert["triage"])
    for row in rows:
        row["at"] = row["at"].replace("+00:00", "Z")
    rows.sort(key=lambda r: (r["at"], r["stream"], r["id"]))
    return {"order": "Recorded UTC seconds. Ties sorted by stream and ID do not imply causality.",
            "entries": rows}


def _response_times(alerts):
    """Measure first decisions in recorded sequence, even for alerts later reopened."""
    rows = []
    for alert in sorted(alerts, key=lambda a: (a["case_id"], a["id"])):
        start, *changes = alert["triage"]
        # Verification requires new first and a different state on each transition.
        first = changes[0] if changes else None
        seconds = None
        if first:
            elapsed = datetime.fromisoformat(first["at"].replace("Z", "+00:00")) - datetime.fromisoformat(
                start["at"].replace("Z", "+00:00"))
            _require(elapsed.days >= 0, "First decision precedes alert creation. Check the recorded clock.")
            seconds = int(elapsed.total_seconds())
        rows.append(dict(case_id=alert["case_id"], alert_id=alert["id"], rule_name=alert["rule_name"],
                         created_at=start["at"], first_decision=first, seconds=seconds, current=alert["status"]))
    observed = [row["seconds"] for row in rows if row["seconds"] is not None]
    return dict(scope="Time from alert creation to first review or dismissal. Reopening does not reset this time.",
                pending_first_decision=len(rows) - len(observed), longest_seconds=max(observed, default=None),
                alerts=rows)


def _triage_queue(alerts):
    grouped = {}
    for alert in sorted(alerts, key=lambda row: (row["case_id"], row["id"])):
        decision = {"case_id": alert["case_id"], "alert_id": alert["id"],
                    "rule_name": alert["rule_name"], "status": alert["status"]}
        grouped.setdefault(alert["event_id"], []).append(decision)
    tasks = []
    for event_id, decisions in sorted(grouped.items()):
        states = {row["status"] for row in decisions}
        reasons = []
        if {"reviewed", "dismissed"} <= states:
            reasons.append("mixed decisions")
        if "new" in states:
            reasons.append("unreviewed")
        if reasons:
            tasks.append({"event_id": event_id, "reasons": reasons, "decisions": decisions})
    return {"scope": "Current linked alerts only. Rules can warrant different decisions.",
            "follow_up": tasks}


def _counterparties(alerts):
    """Count a transfer once but retain links to every case that raised it."""
    groups, events = {}, {}
    for alert in sorted(alerts, key=lambda a: (a["block_number"], a["event_id"], a["id"])):
        key = alert["event_id"]
        if key not in events:
            side, evidence = alert["direction"], alert["evidence"]
            peer = None if side == "self" else evidence["from_address" if side == "in" else "to_address"]
            kind = "self" if side == "self" else "address" if peer else "missing recipient"
            group = groups.setdefault((alert["asset"], kind, peer), {
                "asset": alert["asset"], "peer": peer, "kind": kind, "events": [],
                "in_raw": 0, "out_raw": 0, "self_raw": 0,
            })
            group[side + "_raw"] += int(alert["raw_amount"])
            events[key] = dict(event_id=key, block_number=alert["block_number"], direction=side,
                               raw_amount=alert["raw_amount"], links=[])
            group["events"].append(events[key])
        events[key]["links"].append(dict(alert_id=alert["id"], case_id=alert["case_id"]))
    for group in groups.values():
        group["net_raw"] = str(group["in_raw"] - group["out_raw"])
        for field in ("in_raw", "out_raw", "self_raw"):
            group[field] = str(group[field])
    return dict(scope="Linked transfers only, including dismissed alerts. Addresses do not establish identity.",
                event_count=len(events), alert_count=len(alerts), counterparties=list(groups.values()))


def _rework(alerts):
    """Use recorded sequence order, including transitions within the same second."""
    changes = []
    for alert in alerts:
        rows = alert["triage"]
        for prior, step in zip(rows, rows[1:]):
            if prior["status"] == "new" or prior["status"] == step["status"]:
                continue
            changes.append(dict(case_id=alert["case_id"], alert_id=alert["id"], event_id=alert["event_id"],
                                transition_id=step["id"], at=step["at"], current=alert["status"],
                                from_status=prior["status"], to_status=step["status"],
                                kind="reopened" if step["status"] == "new" else "reversed"))
    reopened = sum(row["kind"] == "reopened" for row in changes)
    return dict(reopened=reopened, reversed=len(changes) - reopened,
                changes=sorted(changes, key=lambda row: row["transition_id"]))


def _fixture_report(mode, watch, coverage, alerts, fixture):
    """Rejoin only observed sample transfers. Unobserved heights cannot fund an earlier debit."""
    _require(watch["source"] == "synthetic", "Choose a watch on the bundled fictional sample.")
    observed = _heights(coverage["observed_ranges"], watch["start"], watch["end"])
    links = {}
    for alert in alerts:
        links.setdefault(alert["event_id"], []).append(
            dict(case_id=alert["case_id"], alert_id=alert["id"], status=alert["status"]))
    rows = []
    for event in sorted(fixture.values(), key=lambda e: (e["block_number"], e["id"])):
        if event["block_number"] in observed:
            rows.append(dict(event_id=event["id"], block_number=event["block_number"],
                             asset=event["contract"] or "native", direction=_direction(event, watch["address"]),
                             raw_amount=event["raw_amount"], links=links.get(event["id"], [])))
    if mode == "fixture-context":
        return dict(scope="Observed fictional transfers. Unlinked means absent from these exports only.",
                    linked=[row for row in rows if row["links"]], unlinked=[row for row in rows if not row["links"]])

    assets = []
    for asset in sorted({row["asset"] for row in rows}):
        current = minimum = 0
        steps = []
        deficit = None
        for row in rows:
            if row["asset"] != asset:
                continue
            current += {"in": 1, "out": -1, "self": 0}[row["direction"]] * int(row["raw_amount"])
            if current < 0 and deficit is None:
                deficit = row["event_id"]
            minimum = min(minimum, current)
            steps.append(dict(event_id=row["event_id"], block_number=row["block_number"], running_raw=str(current)))
        assets.append(dict(asset=asset, first_deficit=deficit, minimum_opening=str(-minimum),
                           net_raw=str(current), funded_end=str(current - minimum), steps=steps))
    return dict(scope="Hypothetical minimum opening per asset for the observed fictional sequence only.",
                assets=assets)


def _backlog(alerts, as_of):
    """Replay triage in recorded order through the inclusive cutoff."""
    _timestamp(as_of)
    cutoff = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
    pending = []
    counts = {state: 0 for state in INBOX_STATES}
    for alert in alerts:
        previous = latest = None
        for entry in alert["triage"]:
            when = datetime.fromisoformat(entry["at"].replace("Z", "+00:00"))
            _require(previous is None or previous <= when, "Alert clock moves backwards in triage history.")
            previous = when
            if when <= cutoff:
                latest = entry
                since = when
        if latest is None:
            continue
        counts[latest["status"]] += 1
        if latest["status"] == "new":
            pending.append(dict(case_id=alert["case_id"], alert_id=alert["id"], rule_name=alert["rule_name"],
                                event_id=alert["event_id"], pending_since=latest["at"],
                                reopened=latest != alert["triage"][0], seconds=int((cutoff - since).total_seconds())))
    pending.sort(key=lambda r: (-r["seconds"], r["case_id"], r["alert_id"]))
    return dict(scope="Triage of currently linked alerts at the cutoff. Case membership is not reconstructed.",
                as_of=as_of, counts=counts, not_yet_created=len(alerts) - sum(counts.values()), pending=pending)


def _workload(alerts, mode, as_of, since):
    """Replay only pending intervals, keeping same-second reviews in sequence."""
    _timestamp(as_of)
    until = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
    if mode == "shift":
        _timestamp(since)
        start = datetime.fromisoformat(since.replace("Z", "+00:00"))
        _require(start < until, "Choose a shift start before the cutoff.")
    changes, waits = [], []
    closing = 0
    for alert in alerts:
        previous = prior_time = pending = None
        waited = episodes = 0
        for entry in alert["triage"]:
            when = datetime.fromisoformat(entry["at"].replace("Z", "+00:00"))
            _require(prior_time is None or prior_time <= when, "Alert clock moves backwards in triage history.")
            prior_time = when
            if when > until:
                continue
            state = entry["status"]
            if state == "new":
                kind = "created" if previous is None else "reopened"
                pending = when
                episodes += 1
            elif pending is not None:
                kind = "decided"
                waited += int((when - pending).total_seconds())
                pending = None
            else:
                kind = "reversed"
            if mode == "shift" and when > start:
                changes.append(dict(case_id=alert["case_id"], alert_id=alert["id"], event_id=alert["event_id"],
                                    transition_id=entry["id"], at=entry["at"], kind=kind, status=state))
            previous = state
        if previous is None:
            continue
        if mode == "shift":
            closing += int(pending is not None)
        else:
            active = int((until - pending).total_seconds()) if pending is not None else None
            waits.append(dict(case_id=alert["case_id"], alert_id=alert["id"], event_id=alert["event_id"],
                              episodes=episodes, waiting_seconds=waited + (active or 0), pending_seconds=active,
                              status=previous))
    if mode == "waits":
        waits.sort(key=lambda row: (-row["waiting_seconds"], row["case_id"], row["alert_id"]))
        return dict(scope="Time in new status across all spells for currently linked alerts.",
                    as_of=as_of, not_yet_created=len(alerts) - len(waits), alerts=waits)
    opening = _backlog(alerts, since)["counts"]["new"]
    totals = {kind: sum(row["kind"] == kind for row in changes)
              for kind in ("created", "reopened", "decided", "reversed")}
    changes.sort(key=lambda row: (row["at"][:19], row["transition_id"]))
    return dict(scope="Currently linked alerts. Opening excludes changes after the start. Closing includes the cutoff.",
                since=since, as_of=as_of, opening=opening, closing=closing, changes=changes, **totals)


def _rule_overlap(alerts):
    """Measure overlap of the observed event sets without inferring rule equivalence."""
    by_rule, names, owners = {}, {}, {}
    for alert in alerts:
        rule, event = alert["rule_id"], alert["event_id"]
        names[rule] = alert["rule_name"]
        by_rule.setdefault(rule, set()).add(event)
        owners.setdefault(event, set()).add(rule)
    rules = [dict(rule_id=key, rule_name=names[key], event_count=len(by_rule[key]),
                  exclusive=sorted(e for e in by_rule[key] if len(owners[e]) == 1)) for key in sorted(by_rule)]
    pairs = []
    for left, right in combinations(sorted(by_rule), 2):
        shared = by_rule[left] & by_rule[right]
        if shared:
            pairs.append(dict(rule_ids=[left, right], shared=sorted(shared)))
    return dict(scope="Linked events including dismissed alerts. Overlap cannot establish rule equivalence.",
                event_count=len(owners), alert_count=len(alerts), rules=rules, pairs=pairs)


def _transactions(alerts):
    """Reconcile the linked part of each transaction, not the entire receipt."""
    groups = {}
    for alert in alerts:
        evidence = alert["evidence"]
        key = (alert["block_number"], evidence["block_hash"], evidence["tx_hash"])
        groups.setdefault(key, []).append(alert)
    transactions = []
    for (height, block_hash, tx_hash), rows in sorted(groups.items()):
        flows = _flows({"alerts": rows})
        transactions.append(dict(block_number=height, block_hash=block_hash, tx_hash=tx_hash,
                                 case_ids=sorted({r["case_id"] for r in rows}),
                                 event_count=flows["event_count"], alert_count=len(rows),
                                 events=flows["events"], assets=flows["assets"]))
    return dict(scope="Linked evidence only. A transaction may contain other transfers.",
                transactions=transactions, transaction_count=len(transactions),
                event_count=sum(r["event_count"] for r in transactions), alert_count=len(alerts))


def _case_impact(cases):
    """Describe the linked evidence lost when each case is omitted in turn."""
    owners = {}
    for case in cases:
        for alert in case["alerts"]:
            owners.setdefault(alert["event_id"], set()).add(case["id"])
    impacts = []
    for case in cases:
        ident = case["id"]
        events = {a["event_id"] for a in case["alerts"]}
        exclusive = {e for e in events if owners[e] == {ident}}
        shared = [dict(event_id=e, retained_by=sorted(owners[e] - {ident})) for e in sorted(events - exclusive)]
        lost = _flows({"alerts": [a for a in case["alerts"] if a["event_id"] in exclusive]})
        impacts.append(dict(case_id=ident, lost_events=lost["events"], lost_assets=lost["assets"],
                            retained_shared_events=shared, remaining_event_count=len(owners) - len(exclusive)))
    return dict(scope="Omit one case at a time. Lost totals describe only events absent from all remaining cases.",
                event_count=len(owners), impacts=impacts)


def _case_report(packets, mode, as_of=None, since=None):
    """Combine verified exports only when the watch and observation scope agree."""
    ordered = sorted(packets, key=lambda p: p["case"]["id"])
    cases = [packet["case"] for packet in ordered]
    first = cases[0]
    watch, coverage = first["watch"], first["coverage"]
    _require(len({c["id"] for c in cases}) == len(cases), "Select each investigation once.")
    _require(all(c["watch"] == watch and c["coverage"] == coverage for c in cases),
             "Export from the same watch with matching coverage.")
    history = [entry["id"] for case in cases for entry in case["history"]]
    _require(len(history) == len(set(history)), "Case history identifiers overlap.")
    fixture = {e["id"]: e for e in sample_events()} if watch["source"] == "synthetic" else {}
    _verify_links(cases, fixture, _verify_coverage(watch, coverage, fixture))
    alerts = [alert for case in cases for alert in case["alerts"]]
    if mode in ("fixture-context", "fixture-funding"):
        report = _fixture_report(mode, watch, coverage, alerts, fixture)
    elif mode == "flows":
        report = _flows({"alerts": alerts})
    elif mode == "timeline":
        report = _timeline(*cases)
    elif mode == "response":
        report = _response_times(alerts)
    elif mode == "backlog":
        report = _backlog(alerts, as_of)
    elif mode in ("shift", "waits"):
        report = _workload(alerts, mode, as_of, since)
    elif mode == "rule-overlap":
        report = _rule_overlap(alerts)
    elif mode == "transactions":
        report = _transactions(alerts)
    elif mode == "case-impact":
        report = _case_impact(cases)
    else:
        report = {"triage": _triage_queue, "counterparties": _counterparties, "rework": _rework}[mode](alerts)
    sources = [{"case_id": p["case"]["id"], "packet_sha256": p["sha256"],
                "alert_ids": [a["id"] for a in p["case"]["alerts"]]} for p in ordered]
    return {"schema": f"vision/watch-set-{mode}@1", "watch": watch, "coverage": coverage,
            "sources": sources, "origin": "Matching local records cannot prove common origin.", **report}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check the checksum, evidence links, and scope of a saved Vision case.")
    parser.add_argument("--verify", required=True, metavar="FILE")
    parser.add_argument("--with-case", action="append", default=[], metavar="FILE",
                        help="Include another case from the same watch and coverage (up to three).")
    parser.add_argument("--report", choices=("flows", "timeline", "response", "triage", "counterparties", "rework",
                                            "fixture-context", "fixture-funding", "backlog", "rule-overlap", "shift", "waits",
                                            "transactions", "case-impact"),
                        help="Review flows, peers, transactions, case impact, triage, rule overlap or fictional coverage and funding.")
    parser.add_argument("--as-of", metavar="UTC", help="Inclusive cutoff for backlog, shift or waits.")
    parser.add_argument("--since", metavar="UTC", help="Exclusive shift start, e.g. 2026-12-16T00:00:00Z.")
    args = parser.parse_args(argv)
    if (args.report in ("backlog", "shift", "waits")) != (args.as_of is not None):
        parser.error("Use --as-of with backlog, shift or waits.")
    if (args.report == "shift") != (args.since is not None):
        parser.error("Use --since with shift only. Both are required together.")
    if args.with_case and (len(args.with_case) > 3 or args.report is None):
        parser.error("Choose a report and up to three additional cases.")
    try:
        packet = read_packet(args.verify)
        others = [read_packet(path) for path in args.with_case]
    except (OSError, ValueError, RecursionError):
        parser.exit(1, "Case verification failed. Check the file, packet checksum and internal evidence.\n")
    if others or args.report not in (None, "flows", "timeline"):
        try:
            result = _case_report([packet, *others], args.report, args.as_of, args.since)
        except ValueError as exc:
            parser.exit(1, f"Cannot combine case evidence. {exc}\n")
        print(json.dumps(result, indent=2))
    elif args.report:
        case = packet["case"]
        result = _flows(case) if args.report == "flows" else _timeline(case)
        print(json.dumps({"schema": f"vision/watch-case-{args.report}@1", "packet_sha256": packet["sha256"],
                          "watch": case["watch"], "case_id": case["id"], "coverage": case["coverage"], **result},
                         indent=2))
    else:
        print(f"Verified case packet {packet['sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
