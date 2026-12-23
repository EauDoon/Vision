"""Durable, bounded local watch queue. All source reads precede the SQLite commit."""
import hashlib
from itertools import groupby
import time
import threading

from chain import DEFAULT_HOSTS, _endpoint, crawl, normalize_address
from store import DEMO_ADDRESS, FIELDS, Store, event_digest, now, sample_events

FIXTURE_START = 1_100_000
FIXTURE_END = FIXTURE_START + 7
WINDOW = 4
EVENT_BUDGET = 2_000
MAX_WATCHES = 128
LIMITS = {
    "synthetic": "Fictional fixture only. Empty blocks contain no fixture event for this address.",
    "rpc": ("Configured provider's finalized Ethereum mainnet blocks. Successful nonzero top-level ETH "
            "and ERC-20-shaped transfers touching the address. Excludes internal transfers, fees, "
            "NFTs and off-chain activity. A zero count applies only to the observed scope."),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS watch_scopes (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, source TEXT NOT NULL, address TEXT NOT NULL,
    start INTEGER NOT NULL, end INTEGER NOT NULL, next_block INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'queued', last_error TEXT, interval_seconds INTEGER NOT NULL DEFAULT 0,
    next_due INTEGER, archived INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS watch_schedule ON watch_scopes(next_due);
CREATE TABLE IF NOT EXISTS watch_blocks (
    watch_id INTEGER NOT NULL, height INTEGER NOT NULL, block_hash TEXT NOT NULL,
    parent_hash TEXT NOT NULL, window_start INTEGER NOT NULL, window_end INTEGER NOT NULL,
    observed_at TEXT NOT NULL, scan_id INTEGER, provider TEXT NOT NULL, finalized_tip INTEGER,
    event_count INTEGER NOT NULL, events_sha256 TEXT NOT NULL, PRIMARY KEY(watch_id,height));
CREATE TABLE IF NOT EXISTS watch_events (
    watch_id INTEGER NOT NULL, height INTEGER NOT NULL, dataset TEXT NOT NULL, event_id TEXT NOT NULL,
    PRIMARY KEY(watch_id,event_id));
CREATE INDEX IF NOT EXISTS watch_event_heights ON watch_events(watch_id,height);
"""


def _ranges(heights):
    ranges = []
    for height in heights:
        if ranges and height == ranges[-1][1] + 1:
            ranges[-1][1] = height
        else:
            ranges.append([height, height])
    return ranges


def _bounds(start, end):
    if (type(start) is not int or type(end) is not int or not 0 <= start <= end < 2**53-1
            or end - start >= 128):
        raise ValueError("Choose an inclusive range of 1 to 128 non-negative blocks.")


def _fixture_hash(height):
    key = f"vision:fixture:block:{height - FIXTURE_START}"
    return "0x" + hashlib.sha256(key.encode()).hexdigest()


def _fixture(first, last):
    blocks = [dict(number=h, hash=_fixture_hash(h), parent_hash=_fixture_hash(h-1))
              for h in range(first, last + 1)]
    events = [e for e in sample_events() if first <= e["block_number"] <= last]
    return dict(blocks=blocks, events=events)


class Collection:
    def __init__(self, store, rpc_url=None, crawler=crawl, *, clock=time.time):
        self.store = store
        self.rpc_url = rpc_url
        self.crawler = crawler
        self.clock = clock
        self.after_window = None
        self.crawl_lock = threading.Lock()
        with store.db() as db:
            db.executescript(SCHEMA)
            db.execute("BEGIN IMMEDIATE")
            if "archived" not in {r["name"] for r in db.execute("PRAGMA table_info(watch_scopes)")}:
                db.execute("ALTER TABLE watch_scopes ADD COLUMN archived INTEGER NOT NULL DEFAULT 0")

    @staticmethod
    def _watch(db, watch_id):
        if type(watch_id) is not int or not 1 <= watch_id < 2**53:
            raise ValueError("A positive watch ID is required.")
        row = db.execute("SELECT * FROM watch_scopes WHERE id=?", (watch_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown watch.")
        return dict(row)

    @staticmethod
    def _name(name):
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or not name.strip().isprintable():
            raise ValueError("Use a watch name of 1 to 80 printable characters.")
        return name.strip()

    @staticmethod
    def _check_capacity(db):
        if db.execute("SELECT COUNT(*) FROM watch_scopes WHERE archived=0").fetchone()[0] >= MAX_WATCHES:
            raise ValueError("This workspace has 128 active watches. Archive a watch to free a slot.")

    def create_watch(self, name, source, address, start, end):
        name = self._name(name)
        if source not in ("synthetic", "rpc"):
            raise ValueError("Choose synthetic or rpc.")
        address = normalize_address(address)
        _bounds(start, end)
        if source == "synthetic" and (address != DEMO_ADDRESS or start < FIXTURE_START or end > FIXTURE_END):
            raise ValueError("Synthetic watches use the sample address and blocks 1100000 to 1100007.")
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._check_capacity(db)
            watch_id = db.execute(
                "INSERT INTO watch_scopes(name,source,address,start,end,next_block) VALUES(?,?,?,?,?,?)",
                (name, source, address, start, end, start)).lastrowid
            return self._overview(db, self._watch(db, watch_id))

    def rename(self, watch_id, name):
        name = self._name(name)
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self._watch(db, watch_id)
            db.execute("UPDATE watch_scopes SET name=? WHERE id=?", (name, watch_id))
            return self.overview_in(db, watch_id)

    def set_archived(self, watch_id, archived):
        if type(archived) is not bool:
            raise ValueError("Archived must be true or false.")
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            watch = self._watch(db, watch_id)
            if bool(watch["archived"]) != archived:
                if not archived:
                    self._check_capacity(db)
                db.execute("UPDATE watch_scopes SET archived=?,interval_seconds=0,next_due=NULL WHERE id=?",
                           (archived, watch_id))
            return self.overview_in(db, watch_id)

    @staticmethod
    def _coverage(db, watch, first, last):
        rows = db.execute("SELECT height,event_count FROM watch_blocks WHERE watch_id=? "
                          "AND height BETWEEN ? AND ? ORDER BY height", (watch["id"], first, last))
        return Collection._summarize(watch, first, last, rows)

    @staticmethod
    def _summarize(watch, first, last, rows):
        counts = {r["height"]: r["event_count"] for r in rows}
        return dict(requested_blocks=last-first+1, observed_blocks=len(counts), event_count=sum(counts.values()),
                    observed_ranges=_ranges(counts), empty_ranges=_ranges(h for h, n in counts.items() if n == 0),
                    unobserved_ranges=_ranges(h for h in range(first, last+1) if h not in counts),
                    limits=LIMITS[watch["source"]])

    def _overview(self, db, watch):
        return {**watch, "archived": bool(watch["archived"]), "coverage": self._coverage(db, watch, watch["start"], watch["end"])}

    def overview_in(self, db, watch_id):
        return self._overview(db, self._watch(db, watch_id))

    def overview(self, watch_id):
        with self.store.db() as db:
            db.execute("BEGIN")
            return self._overview(db, self._watch(db, watch_id))

    def watches(self):
        with self.store.db() as db:
            db.execute("BEGIN")
            # Stream the ordered observations once, including archived scopes.
            # Never read a separate block list per watch during a dashboard refresh.
            rows = db.execute("""
                SELECT b.watch_id,b.height,b.event_count FROM watch_blocks b
                JOIN watch_scopes w ON w.id=b.watch_id AND b.height BETWEEN w.start AND w.end
                ORDER BY b.watch_id,b.height
            """)
            groups = groupby(rows, key=lambda row: row["watch_id"])
            group = next(groups, None)
            watches = []
            for watch in db.execute("SELECT * FROM watch_scopes ORDER BY id"):
                observed = group and group[0] == watch["id"]
                blocks = group[1] if observed else ()
                coverage = self._summarize(watch, watch["start"], watch["end"], blocks)
                watches.append(dict(watch, archived=bool(watch["archived"]), coverage=coverage))
                if observed:
                    group = next(groups, None)
            return watches

    def schedule(self, watch_id, interval_seconds):
        if type(interval_seconds) is not int or (interval_seconds != 0 and not 60 <= interval_seconds <= 86400):
            raise ValueError("Disable with zero or choose a 60 to 86400 second interval.")
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            watch = self._watch(db, watch_id)
            if watch["archived"] and interval_seconds:
                raise ValueError("Restore the watch before scheduling.")
            if watch["state"] == "complete" and interval_seconds:
                raise ValueError("The stop block has already been reached.")
            # A newly enabled schedule is eligible on the next scheduler tick.
            due = int(self.clock()) if interval_seconds else None
            db.execute("UPDATE watch_scopes SET interval_seconds=?,next_due=? WHERE id=?",
                       (interval_seconds, due, watch_id))
            return self._overview(db, self._watch(db, watch_id))

    def tick(self):
        with self.store.db() as db:
            due = db.execute("SELECT id,next_due FROM watch_scopes WHERE next_due<=? ORDER BY next_due,id LIMIT 1",
                             (int(self.clock()),)).fetchone()
        if due is None:
            return []
        updated = self._advance(due["id"], due["next_due"])
        return [updated] if updated is not None else []

    def run(self, watch_id):
        return self._advance(watch_id, None)

    def _read(self, watch, first, last):
        if watch["source"] == "synthetic":
            return _fixture(first, last)
        if not self.rpc_url:
            raise ValueError("Missing provider")
        host = _endpoint(self.rpc_url)
        result = self.crawler(watch["address"], rpc_url=self.rpc_url, start=first, end=last, max_blocks=WINDOW)
        if (result.get("address") != watch["address"] or result.get("from_block") != first
                or result.get("to_block") != last or type(result.get("provider_finalized_block")) is not int
                or result["provider_finalized_block"] < last):
            raise ValueError("Provider scope or finalized head mismatch")
        return {**result, "provider": host if host in DEFAULT_HOSTS else "operator-approved RPC",
                "coverage": LIMITS["rpc"]}

    @staticmethod
    def _current(watch, first, due):
        return (not watch["archived"] and watch["next_block"] == first and watch["state"] != "complete"
                and (due is None or watch["next_due"] == due))

    def _advance(self, watch_id, due):
        with self.store.db() as db:
            watch = self._watch(db, watch_id)
        if watch["archived"] and due is None:
            raise ValueError("Restore the watch before collecting another window.")
        first = watch["next_block"]
        if not self._current(watch, first, due):
            return self.overview(watch_id)
        if watch["source"] == "rpc":
            if not self.crawl_lock.acquire(blocking=False):
                if due is not None:
                    return None  # The next tick can retry without consuming a schedule interval.
                raise ValueError("A provider read is already running.")
            try:
                return self._advance_window(watch_id, first, due)
            finally:
                self.crawl_lock.release()
        return self._advance_window(watch_id, first, due)

    def _advance_window(self, watch_id, first, due):
        with self.store.db() as db:
            watch = self._watch(db, watch_id)
            if not self._current(watch, first, due):
                return self._overview(db, watch)
        last = min(first + WINDOW - 1, watch["end"])
        error = "Window withheld. Check the read-only provider, finality and local evidence, then retry."
        if watch["source"] == "rpc" and not self.rpc_url:
            error = "Set VISION_RPC_URL in the server environment and restart to collect this window."
        try:
            result = self._read(watch, first, last)
            with self.store.db() as db:
                db.execute("BEGIN IMMEDIATE")
                current = self._watch(db, watch_id)
                if not self._current(current, first, due):
                    return self._overview(db, current)
                event_count = db.execute("SELECT COUNT(*) FROM watch_events WHERE watch_id=?", (watch_id,)).fetchone()[0]
                if event_count + len(result["events"]) > EVENT_BUDGET:
                    error = "Window withheld. This watch exceeds its 2,000-event budget. Create a smaller range."
                    raise ValueError("Event budget")
                self._persist_window(db, current, result, first, last)
                completed = last == current["end"]
                interval = 0 if completed else current["interval_seconds"]
                next_due = int(self.clock()) + interval if interval else None
                db.execute("UPDATE watch_scopes SET next_block=?,state=?,last_error=NULL,interval_seconds=?,next_due=? "
                           "WHERE id=?", (last+1, "complete" if completed else "active", interval, next_due, watch_id))
                if self.after_window:
                    self.after_window(db, watch_id)
                return self._overview(db, self._watch(db, watch_id))
        except Exception:
            # A failed source or evidence transaction never advances the cursor.
            # Adapter exceptions may contain endpoint credentials.
            with self.store.db() as db:
                db.execute("BEGIN IMMEDIATE")
                current = self._watch(db, watch_id)
                if self._current(current, first, due):
                    interval = current["interval_seconds"]
                    next_due = int(self.clock()) + interval if interval else None
                    db.execute("UPDATE watch_scopes SET state='failed',last_error=?,next_due=? WHERE id=?",
                               (error, next_due, watch_id))
                return self._overview(db, self._watch(db, watch_id))

    def _persist_window(self, db, watch, result, first, last):
        watch_id = watch["id"]
        provider, scan_id, finalized_tip = "bundled synthetic fixture", None, None
        dataset = "synthetic"
        if watch["source"] == "rpc":
            scan_id, record = self.store.record_scan_in(db, result)
            dataset = "live"
            provider = record["provider"]
            finalized_tip = record["provider_finalized_block"]
        at = now()
        by_height = {b["number"]: [] for b in result["blocks"]}
        for event in result["events"]:
            by_height[event["block_number"]].append(event)
        for block in result["blocks"]:
            height = block["number"]
            block_events = by_height[height]
            db.execute("INSERT INTO watch_blocks VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       (watch_id, height, block["hash"], block["parent_hash"], first, last, at, scan_id,
                        provider, finalized_tip, len(block_events), event_digest(block_events)))
        for event in result["events"]:
            if dataset == "synthetic":
                Store.insert_event(db, dataset, event)
            db.execute("INSERT INTO watch_events VALUES(?,?,?,?)",
                       (watch_id, event["block_number"], dataset, event["id"]))

    def replay_in(self, db, watch_id, start=None, end=None):
        watch = self._watch(db, watch_id)
        first = watch["start"] if start is None else start
        last = watch["end"] if end is None else end
        _bounds(first, last)
        if first < watch["start"] or last > watch["end"]:
            raise ValueError("Replay bounds must be inside the watch.")
        events = []
        event_blocks = {}
        rows = db.execute("""
            SELECT e.*, b.block_hash AS witness_hash, b.parent_hash,b.window_start,b.window_end,b.observed_at,b.scan_id,b.provider,b.finalized_tip
            FROM watch_events w JOIN events e ON e.dataset=w.dataset AND e.id=w.event_id
            JOIN watch_blocks b ON b.watch_id=w.watch_id AND b.height=w.height
            WHERE w.watch_id=? AND w.height BETWEEN ? AND ?
            ORDER BY w.height,e.tx_hash,e.log_index,e.id
            """, (watch_id, first, last))
        for row in rows:
            if row["block_hash"] != row["witness_hash"]:
                raise ValueError("Stored event disagrees with its watch block witness.")
            event = {k: row[k] for k in FIELDS}
            witness = {k: row[k] for k in ("block_number", "block_hash", "parent_hash", "window_start", "window_end",
                                            "observed_at", "scan_id", "provider", "finalized_tip")}
            event["witness"] = {**witness, "source": watch["source"]}
            events.append(event)
            event_blocks.setdefault(row["block_number"], []).append(event)
        for header in db.execute("SELECT height,event_count,events_sha256 FROM watch_blocks "
                                 "WHERE watch_id=? AND height BETWEEN ? AND ?", (watch_id, first, last)):
            block_events = event_blocks.get(header["height"], [])
            if len(block_events) != header["event_count"] or event_digest(block_events) != header["events_sha256"]:
                raise ValueError("Watch observation or witness changed: committed block event digest mismatch.")
        coverage = self._coverage(db, watch, first, last)
        if len(events) != coverage["event_count"]:
            raise ValueError("Watch event evidence is missing from the local index.")
        return dict(watch_id=watch_id, source=watch["source"], address=watch["address"], start=first, end=last,
                    coverage=coverage, events=events)

    def replay(self, watch_id, start=None, end=None):
        with self.store.db() as db:
            db.execute("BEGIN")
            return self.replay_in(db, watch_id, start, end)
