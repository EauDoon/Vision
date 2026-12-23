"""A local, bounded index. A source label describes a contract, never its users."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from chain import MAX_EVENTS

ADDRESS = re.compile(r"0x[0-9a-f]{40}", re.I)
HASH = re.compile(r"0x[0-9a-f]{64}", re.I)
DEMO_ADDRESS = "0x" + "11" * 20
TREASURY = "0x" + "22" * 20
VAULT = "0x" + "33" * 20
TOKEN = "0x" + "44" * 20
COVERAGE = ("Matches only locally indexed records, never complete wallet history. "
            "Reference labels describe contracts, not owners or counterparties.")
FIELDS = ["id","tx_hash","block_number","block_hash","timestamp","kind","from_address","to_address",
          "asset","raw_amount","decimals","contract","log_index","status"]
# Display decimals for well-known contracts, read on 23 Dec 2026 from the token
# registry at this commit. Indexed events and exports keep the raw amount and a
# null decimals field. A listed symbol never makes a lookalike contract match.
TOKEN_REGISTRY = "https://github.com/trustwallet/assets/tree/bb183f793875162bf24b464831a8a80a3ca90381/blockchains/ethereum/assets"
TOKENS = {
    "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48": ("USDC", 6, "USD Coin"),
    "0xdac17f958d2ee523a2206206994597c13d831ec7": ("USDT", 6, "Tether"),
    "0x6b175474e89094c44da98b954eedeac495271d0f": ("DAI", 18, "Dai"),
    "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2": ("WETH", 18, "Wrapped Ether"),
    "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599": ("WBTC", 8, "Wrapped Bitcoin"),
    "0x7f39c581f595b53c5cb19bd0b3f8da6c935e2ca0": ("wstETH", 18, "Wrapped staked Ether"),
    "0xae7ab96520de3a18e5e111b5eaab095312d7fe84": ("stETH", 18, "Lido staked Ether"),
    "0x514910771af9ca656af840dff83e8264ecf986ca": ("LINK", 18, "Chainlink"),
    "0x1f9840a85d5af5bf1d1762f925bdaddc4201f984": ("UNI", 18, "Uniswap"),
}
LABELS = [
    (DEMO_ADDRESS,"Atlas sample wallet","fixture:vision/explorer-v1","Example wallet","synthetic"),
    (TREASURY,"Sample treasury","fixture:vision/explorer-v1","Example counterparty","synthetic"),
    (VAULT,"Sample vault","fixture:vision/explorer-v1","Example counterparty","synthetic"),
    (TOKEN,"Unit token (UNIT)","fixture:vision/explorer-v1","Example asset","synthetic"),
    ("0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48","USD Coin (USDC)",
     "https://developers.circle.com/stablecoins/usdc-contract-addresses","Token contract","reference"),
    ("0x1f98431c8ad98523631ae4a59f267346ea31f984","Uniswap V3 Factory",
     "https://developers.uniswap.org/docs/protocols/v3/deployments/v3-ethereum-deployments","Factory contract","reference"),
]
LABELS += [(address, f"{name} ({symbol})", TOKEN_REGISTRY, "Token contract", "reference")
           for address, (symbol, _, name) in TOKENS.items() if symbol != "USDC"]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(obj):
    return hashlib.sha256(encode(obj).encode()).hexdigest()


def event_digest(events):
    ordered = sorted(events, key=lambda event: event["id"])
    return digest([[event[field] for field in FIELDS] for event in ordered])


def _saved_parent(db, block):
    if block["parent_hash"] is not None:
        return block["parent_hash"]
    # v1.1 kept the parent in each scan's JSON, before the column existed.
    parents = set()
    rows = db.execute("SELECT record FROM scans WHERE from_block<=? AND to_block>=?",
                      (block["height"], block["height"]))
    for row in rows:
        try:
            for item in json.loads(row["record"])["blocks"]:
                if (item["number"], item["hash"]) == (block["height"], block["hash"]):
                    parent = item["parent_hash"]
                    if isinstance(parent, str) and HASH.fullmatch(parent):
                        parents.add(parent)
        except (KeyError, TypeError, ValueError):
            continue
    if len(parents) > 1:
        raise ValueError("Conflicting parent hashes in previous scan evidence.")
    return next(iter(parents), None)


def validate_blocks(db, blocks, first, last, *, require_saved=False):
    if (type(first) is not int or type(last) is not int or not 0 <= first <= last <= 2**53-1
            or last-first >= 64 or len(blocks) != last-first+1):
        raise ValueError("Invalid scan window.")
    saved = {row["height"]: row for row in db.execute(
        "SELECT height,hash,parent_hash FROM blocks WHERE height BETWEEN ? AND ?", (first-1, last+1))}
    previous = saved[first-1]["hash"] if first-1 in saved else None
    for height, block in enumerate(blocks, first):
        if type(block["number"]) is not int or block["number"] != height:
            raise ValueError("Scan omitted or reordered a block.")
        current, parent = block["hash"], block["parent_hash"]
        if not all(isinstance(h, str) and HASH.fullmatch(h) for h in (current, parent)):
            raise ValueError("Invalid block header hashes.")
        if previous is not None and previous != parent:
            raise ValueError("Parent hash disagrees with preceding block; window withheld.")
        row = saved.get(height)
        if require_saved and row is None:
            raise ValueError("Missing stored block.")
        if row is not None:
            if row["hash"] != current:
                raise ValueError("Conflicting finalized block hash; index unchanged.")
            known_parent = _saved_parent(db, row)
            if known_parent is not None and known_parent != parent:
                raise ValueError("Conflicting parent for the same finalized block.")
        previous = current
    successor = saved.get(last+1)
    if successor is not None and _saved_parent(db, successor) != previous:
        raise ValueError("Following block has a missing or conflicting parent; verify its window.")


def sample_events():
    for i, (sender, receiver, asset, amount) in enumerate([
        (TREASURY,DEMO_ADDRESS,"ETH","2500000000000000000"),
        (DEMO_ADDRESS,VAULT,"ETH","750000000000000000"),
        (VAULT,DEMO_ADDRESS,"UNIT","48000000"),
        (DEMO_ADDRESS,TREASURY,"UNIT","12000000"),
        (TREASURY,DEMO_ADDRESS,"ETH","125000000000000000"),
        (DEMO_ADDRESS,VAULT,"UNIT","7250000"),
    ], 1):
        tx = "0x" + hashlib.sha256(f"vision:fixture:tx:{i}".encode()).hexdigest()
        bh = "0x" + hashlib.sha256(f"vision:fixture:block:{i}".encode()).hexdigest()
        is_eth = asset == "ETH"
        yield dict(id=f"fixture:eth:{i}", tx_hash=tx, block_number=1_100_000+i,
                   block_hash=bh, timestamp=f"2025-03-{i+10:02d}T09:30:00Z",
                   kind="native_transfer" if is_eth else "erc20_transfer", from_address=sender,
                   to_address=receiver,asset=asset,raw_amount=amount,decimals=18 if is_eth else 6,
                   contract=None if is_eth else TOKEN,log_index=None if is_eth else 0,status="success")


def transfer_ranges(asset, since, until, min_raw, max_raw):
    """Shared exact transfer constraints for the explorer and address dossier."""
    where, args, bounds = "", [], {}
    for key, stamp, operator in (("since", since, ">="), ("until", until, "<")):
        if stamp is None:
            continue
        if not isinstance(stamp, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", stamp):
            raise ValueError("Use a UTC timestamp such as 2025-03-12T09:30:00Z.")
        try:
            datetime.fromisoformat(stamp[:-1])
        except ValueError:
            raise ValueError("Choose a valid UTC date and time.") from None
        bounds[key] = stamp
        where += " AND timestamp " + operator + " ?"
        args.append(stamp)
    if since and until and since >= until:
        raise ValueError("The UTC start must be earlier than the exclusive end.")
    for field, raw, op in (("min_raw", min_raw, ">="), ("max_raw", max_raw, "<=")):
        if raw is None:
            continue
        if (asset is None or not isinstance(raw, str) or not re.fullmatch(r"0|[1-9][0-9]{0,77}", raw)
                or int(raw) >= 2**256):
            raise ValueError("Choose an asset and use unsigned decimal raw amounts without leading zeros.")
        # Canonical unsigned decimal strings sort by length and then digits.
        # SQLite numeric casts and JavaScript numbers would round large values.
        where += " AND (length(raw_amount),raw_amount) " + op + " (?,?)"
        args.extend([len(raw), raw])
        bounds[field] = raw
    if min_raw is not None and max_raw is not None and int(min_raw) > int(max_raw):
        raise ValueError("The minimum amount cannot exceed the maximum.")
    return where, args, bounds


def _match(q, labels):
    """Exact lookup clause for a normalized query, using one index per disjunct.

    Every stored hash, address and event ID is lowercase. Choosing the columns
    that can hold this kind of identifier keeps a busy index searchable.
    """
    if ADDRESS.fullmatch(q):
        return "(from_address=? OR to_address=? OR contract=?)", [q] * 3
    if HASH.fullmatch(q):
        return "(tx_hash=? OR block_hash=?)", [q] * 2
    terms, args = [], []
    if re.fullmatch(r"0|[1-9][0-9]{0,15}", q):
        terms.append("block_number=?")
        args.append(int(q))
    elif q.startswith("eip155:1/erc20:"):
        terms.append("contract=?")
        args.append(q[15:])
    elif ":" in q:
        terms.append("(dataset,id) IN (VALUES ('synthetic',?),('live',?))")
        args += [q, q]
    else:
        terms.append("lower(asset)=? OR lower(kind)=?")
        args += [q, q]
    for label in labels:
        # "eth" names the native asset, and it also sits inside Tether, WETH and stETH.
        if label["address"] in TOKENS and not (
                q in label["address"] or q in label["category"].lower()
                or q != "eth" and re.search(r"\b" + re.escape(q), label["name"].lower())):
            continue
        # Synthetic label matches never confer meaning on real-chain addresses.
        dataset = "synthetic" if label["dataset"] == "synthetic" else "live"
        for column in ("from_address", "to_address", "contract"):
            terms.append(f"({column}=? AND +dataset=?)")
            args += [label["address"], dataset]
    return "(" + " OR ".join(terms) + ")", args


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS events (
                    dataset TEXT NOT NULL, id TEXT NOT NULL, tx_hash TEXT NOT NULL, block_number INTEGER NOT NULL,
                    block_hash TEXT NOT NULL, timestamp TEXT NOT NULL, kind TEXT NOT NULL,
                    from_address TEXT NOT NULL, to_address TEXT, asset TEXT NOT NULL,
                    raw_amount TEXT NOT NULL, decimals INTEGER, contract TEXT, log_index INTEGER,
                    status TEXT NOT NULL, PRIMARY KEY (dataset,id));
                CREATE INDEX IF NOT EXISTS ev_tx ON events(tx_hash);
                CREATE INDEX IF NOT EXISTS ev_sender ON events(from_address);
                CREATE INDEX IF NOT EXISTS ev_receiver ON events(to_address);
                CREATE INDEX IF NOT EXISTS ev_contract ON events(contract);
                CREATE INDEX IF NOT EXISTS ev_block_hash ON events(block_hash);
                CREATE INDEX IF NOT EXISTS ev_height ON events(block_number);
                CREATE INDEX IF NOT EXISTS ev_newest ON events(timestamp DESC,dataset,id);
                CREATE TABLE IF NOT EXISTS labels (
                    address TEXT NOT NULL, name TEXT NOT NULL, source TEXT NOT NULL,
                    category TEXT NOT NULL, dataset TEXT NOT NULL,PRIMARY KEY (dataset,address));
                CREATE TABLE IF NOT EXISTS scans (
                    id INTEGER PRIMARY KEY, address TEXT NOT NULL, from_block INTEGER NOT NULL,
                    to_block INTEGER NOT NULL, scan_time TEXT NOT NULL, record TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS scan_events (
                    scan_id INTEGER NOT NULL, event_id TEXT NOT NULL, PRIMARY KEY (scan_id,event_id));
                CREATE INDEX IF NOT EXISTS event_witness ON scan_events(event_id,scan_id);
                CREATE TABLE IF NOT EXISTS blocks (height INTEGER PRIMARY KEY, hash TEXT NOT NULL, parent_hash TEXT);
                CREATE TABLE IF NOT EXISTS reviews (
                    id INTEGER PRIMARY KEY, case_hash TEXT NOT NULL, decision TEXT NOT NULL,note TEXT NOT NULL, at TEXT NOT NULL);
            """)
            db.execute("BEGIN IMMEDIATE")
            if "parent_hash" not in {row["name"] for row in db.execute("PRAGMA table_info(blocks)")}:
                db.execute("ALTER TABLE blocks ADD COLUMN parent_hash TEXT")
            db.executemany("INSERT OR IGNORE INTO labels VALUES(?,?,?,?,?)", LABELS)
            for event in sample_events():
                self.insert_event(db, "synthetic", event)

    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def insert_event(db, dataset, event):
        vals = [event[k] for k in FIELDS]
        db.execute(f"INSERT OR IGNORE INTO events (dataset,{','.join(FIELDS)}) "
                   f"VALUES ({','.join('?' for _ in range(1+len(FIELDS)))})", [dataset,*vals])
        saved = db.execute("SELECT * FROM events WHERE dataset=? AND id=?", (dataset,event["id"])).fetchone()
        if vals != [saved[k] for k in FIELDS]:
            raise ValueError("Existing event conflicts with provider response; index unchanged.")

    def status(self):
        with self.db() as db:
            return {key: db.execute("SELECT COUNT(*) FROM "+table).fetchone()[0]
                    for key,table in (("events","events"),("labels","labels"),("crawls","scans"))}

    def directory(self):
        """Every label, with display decimals only where a sourced value exists."""
        with self.db() as db:
            rows = [dict(r) for r in db.execute("SELECT * FROM labels ORDER BY dataset,name")]
        for row in rows:
            if row["dataset"] == "reference" and row["address"] in TOKENS:
                row["symbol"], row["decimals"], _ = TOKENS[row["address"]]
            elif row["dataset"] == "synthetic" and row["address"] == TOKEN:
                row["symbol"], row["decimals"] = "UNIT", 6
        return rows

    def search(self, q, *, dataset=None, after=None, start=None, end=None, direction=None,
               peer=None, asset=None, min_raw=None, max_raw=None,
               since=None, until=None, order=None):
        with self.db() as db:
            db.execute("BEGIN")
            return self._search(db, q, dataset, after, start, end, direction, peer, asset, min_raw, max_raw, since, until, order)

    def _search(self, db, q, dataset, after, start, end, direction, peer, asset, min_raw, max_raw, since, until, order):
        if dataset not in (None, "synthetic", "live"):
            raise ValueError("Choose a fictional or live dataset.")
        if not isinstance(q, str) or len(q)>180:
            raise ValueError("Search must be at most 180 characters.")
        q = q.strip().lower()
        if q.startswith("eip155:1:") and ADDRESS.fullmatch(q[9:]):
            q = q[9:]
        labq = " FROM labels WHERE (instr(lower(name),?) OR instr(address,?) OR instr(lower(category),?))"
        label_args = [q] * 3
        if dataset:
            labq += " AND dataset=?"
            label_args.append("synthetic" if dataset == "synthetic" else "reference")
        labels = [dict(r) for r in db.execute("SELECT *"+labq+" ORDER BY dataset,name LIMIT 50", label_args)]
        where, args = " WHERE 1", []
        if q:
            clause, args = _match(q, labels)
            where = " WHERE " + clause
        if dataset:
            where += " AND +dataset=?"
            args.append(dataset)
        bounds = {}
        for field, value, operator in (("start", start, ">="), ("end", end, "<=")):
            if value is None:
                continue
            if not re.fullmatch(r"[0-9]{1,16}", str(value)) or int(value) >= 2**53:
                raise ValueError("Choose nonnegative integer block heights.")
            bounds[field] = int(value)
            where += " AND block_number " + operator + " ?"
            args.append(int(value))
        if bounds.get("start", 0) > bounds.get("end", 2**53-1):
            raise ValueError("The first block cannot follow the last.")
        if order is not None:
            if order not in ("oldest", "largest"):
                raise ValueError("Choose oldest or largest, or omit the order for newest first.")
            if order == "largest" and asset is None:
                raise ValueError("Largest-first ordering requires a single asset.")
            bounds["order"] = order
        if direction is not None:
            if not ADDRESS.fullmatch(q) or direction not in ("in", "out", "self"):
                raise ValueError("Choose in, out or self with an exact account address.")
            # IS NOT includes a missing recipient on an outbound transfer.
            where += {
                "in": " AND to_address=? AND from_address IS NOT ?",
                "out": " AND from_address=? AND to_address IS NOT ?",
                "self": " AND from_address=? AND to_address=?",
            }[direction]
            args.extend([q, q])
        if peer is not None:
            if (not ADDRESS.fullmatch(q) or not isinstance(peer, str) or not ADDRESS.fullmatch(peer)
                    or peer.lower() == q or direction == "self"):
                raise ValueError("Use two different account addresses for a bilateral search.")
            peer = peer.lower()
            where += " AND ((from_address=? AND to_address=?) OR (from_address=? AND to_address=?))"
            args.extend([q, peer, peer, q])
            bounds["peer"] = peer
        if asset is not None:
            if asset == "native":
                where += " AND contract IS NULL"
            elif isinstance(asset, str) and ADDRESS.fullmatch(asset):
                asset = asset.lower()
                where += " AND contract=?"
                args.append(asset)
            else:
                raise ValueError("Choose native or an exact token contract address.")
            bounds["asset"] = asset
        clause, values, ranges = transfer_ranges(asset, since, until, min_raw, max_raw)
        bounds.update(ranges)
        where += clause
        args.extend(values)
        if after is not None:
            source, _, event_id = after.partition(":")
            anchor = db.execute("SELECT timestamp,raw_amount FROM events" + where + " AND dataset=? AND id=?",
                                (*args, source, event_id)).fetchone()
            if not event_id or anchor is None:
                raise ValueError("Choose a page boundary from this search.")
            # Continue in the chosen order, using the same timestamp and ID tie-breaks.
            later = ">" if order == "oldest" else "<"
            tail = f"(timestamp {later} ? OR (timestamp = ? AND (dataset, id) > (?, ?)))"
            if order == "largest":
                amount = anchor["raw_amount"]
                key = "(length(raw_amount),raw_amount)"
                tail = f"({key} < (?,?) OR ({key} = (?,?) AND {tail}))"
                args.extend([len(amount), amount, len(amount), amount])
            where += " AND " + tail
            args.extend([anchor["timestamp"], anchor["timestamp"], source, event_id])
        sort = "timestamp ASC, dataset, id" if order == "oldest" else "timestamp DESC, dataset, id"
        if order == "largest":
            sort = "length(raw_amount) DESC, raw_amount DESC, " + sort
        rows = [dict(r) for r in db.execute(
            "SELECT * FROM events"+where+" ORDER BY " + sort + " LIMIT 101", args)]
        identifiers = []
        if ADDRESS.fullmatch(q):
            identifiers.append(dict(type="EVM account (not an identity)",value="eip155:1:"+q))
        if HASH.fullmatch(q):
            identifiers.append(dict(type="32-byte hash (transaction or block)",value=q))
        page = dict(events=rows[:100], truncated=len(rows)>100, labels=labels, identifiers=identifiers, coverage=COVERAGE)
        if dataset:
            page["dataset"] = dataset
        page.update(bounds)
        if direction:
            page["direction"] = direction
        if after:
            page["after"] = after
        if page["truncated"]:
            last = page["events"][-1]
            page["next_after"] = last["dataset"] + ":" + last["id"]
        return page

    def record_scan(self, result):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            _, recorded = self.record_scan_in(db, result)
            return recorded

    def record_scan_in(self, db, result):
        """Save the scan and witnesses inside the caller's write transaction."""
        address,first,last = result["address"],result["from_block"],result["to_block"]
        if type(result["chain_id"]) is not int or result["chain_id"] != 1:
            raise ValueError("Only Ethereum mainnet observations can be indexed.")
        blocks = result["blocks"]
        events = result["events"]
        if not isinstance(events, list) or len(events) > MAX_EVENTS:
            raise ValueError("Invalid scan event count.")
        recorded = {"dataset":"live","chain_id":result["chain_id"],"address":address,"from_block":first,
                    "to_block":last,"coverage":result["coverage"],"blocks":blocks,
                    "events":len(events), "events_sha256":event_digest(events), "at":now(),"provider":result.get("provider","unspecified RPC"),
                    "provider_finalized_block":result.get("provider_finalized_block")}
        validate_blocks(db, blocks, first, last)
        headers = {b["number"]: b["hash"] for b in blocks}
        db.executemany("INSERT INTO blocks(height,hash,parent_hash) VALUES(?,?,?) "
                       "ON CONFLICT(height) DO UPDATE SET parent_hash=excluded.parent_hash",
                       ((b["number"], b["hash"], b["parent_hash"]) for b in blocks))
        for e in events:
            if (e["block_number"] not in headers or headers[e["block_number"]] != e["block_hash"]
                    or address not in (e["from_address"], e["to_address"])):
                raise ValueError("Event does not belong to the recorded account and block window.")
            self.insert_event(db,"live",e)
        scan_id=db.execute("INSERT INTO scans(address,from_block,to_block,scan_time,record) VALUES(?,?,?,?,?)",
                           (address,first,last,recorded["at"],encode(recorded))).lastrowid
        db.executemany("INSERT INTO scan_events(scan_id,event_id) VALUES(?,?)",
                       ((scan_id,e["id"]) for e in result["events"]))
        return scan_id, recorded

    def scans(self, limit=20):
        with self.db() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT record FROM scans ORDER BY id DESC LIMIT ?",(limit,))]

    def search_export(self, q, *, dataset=None, after=None, start=None, end=None, direction=None,
                      peer=None, asset=None, min_raw=None, max_raw=None,
                      since=None, until=None, order=None):
        with self.db() as db:
            db.execute("BEGIN")
            page = self._search(db, q, dataset, after, start, end, direction, peer, asset, min_raw, max_raw, since, until, order)
            relevant = {}
            witnesses = {}
            def add(row):
                relevant[row["id"]] = {**json.loads(row["record"]), "scan_id": row["id"]}
            norm=q.strip().lower().removeprefix("eip155:1:")
            if dataset != "synthetic" and ADDRESS.fullmatch(norm):
                for row in db.execute("SELECT id,record FROM scans WHERE address=? ORDER BY id DESC LIMIT 50",(norm,)):
                    add(row)
            for event in page["events"]:
                if event["dataset"]!="live": continue
                row = db.execute("SELECT id,record FROM scans JOIN scan_events ON scan_id=id "
                                 "WHERE event_id=? ORDER BY id DESC LIMIT 1",(event["id"],)).fetchone()
                witnesses[event["id"]] = row["id"] if row is not None else None
                if row is not None:
                    add(row)
        body={"schema":"vision/index-extract@1","query":q,"snapshot":page,"crawl_windows":list(relevant.values()),
              "event_witnesses":witnesses,
              "scope":"Current page of up to 100 matches. Live searches include recent account coverage. Live event IDs map to witnessing scan IDs, or null for missing lineage. Synthetic fixtures never came from an RPC provider."}
        return {**body,"sha256":digest(body)}

    def reviews(self, case_hash):
        with self.db() as db:
            return [dict(r) for r in db.execute(
                "SELECT id,decision,note,at FROM reviews WHERE case_hash=? ORDER BY id", (case_hash,))]

    def review(self, case_hash, decision, note):
        if decision not in ("needs_data","reviewed"):
            raise ValueError("Choose needs_data or reviewed.")
        if not isinstance(note,str) or not 1<=len(note.strip())<=500:
            raise ValueError("Add a review note between 1 and 500 characters.")
        at, note = now(), note.strip()
        with self.db() as db:
            db.execute("INSERT INTO reviews(case_hash,decision,note,at) VALUES(?,?,?,?)",(case_hash,decision,note,at))
        return dict(decision=decision,note=note,at=at)
