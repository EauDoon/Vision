"""Read-only, address-scoped flow analysis. Counts refer to indexed transfers, not trades."""
from collections import Counter, defaultdict
import csv
from datetime import date
from html import escape
from fractions import Fraction
from io import StringIO
from urllib.parse import urlencode

from chain import HASH, normalize_address
from store import DEMO_ADDRESS, digest, transfer_ranges

LIMIT = 2000
BOUNDARY = ("Indexed transfer flows only. Net observed flow is not a balance, spend, profit or ownership claim. "
            "Amounts are raw integers; different assets are never added. Absence of a row is not proof of inactivity.")


RANGES = ("since", "until", "min_raw", "max_raw")
SCOPE = ("address", "dataset", "start", "end", "peer", "asset", "tx", "day", "direction", *RANGES)


def parse_scope(params):
    if set(params) - set(SCOPE) or any(len(v) != 1 for v in params.values()):
        raise ValueError("Use each supported dossier filter once.")
    def get(k, default):
        return params.get(k, [default])[0]
    address = normalize_address(get("address", DEMO_ADDRESS).strip())
    ds = get("dataset", "synthetic")
    if ds not in ("synthetic", "live"):
        raise ValueError("Choose synthetic or live.")
    bounds = []
    for k in ("start", "end"):
        raw = get(k, "")
        if raw and (not raw.isascii() or not raw.isdecimal() or len(raw)>16 or int(raw)>2**53-1):
            raise ValueError("Use nonnegative block heights no larger than 2^53-1.")
        bounds.append(int(raw) if raw else None)
    if None not in bounds and bounds[0]>bounds[1]:
        raise ValueError("Start must not exceed end.")
    peer = get("peer", "").strip()
    if peer:
        peer = normalize_address(peer)
        if peer == address:
            raise ValueError("Choose a different counterparty or clear the field to include self-transfers.")
    asset = get("asset", "").strip()
    if asset and asset != "native:ETH":
        asset = normalize_address(asset)
    tx = get("tx", "").strip()
    if tx and not HASH.fullmatch(tx):
        raise ValueError("Enter a transaction hash with 0x and 64 hexadecimal digits.")
    day = get("day", "")
    if day:
        try:
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError
        except ValueError:
            raise ValueError("Use a UTC calendar day in YYYY-MM-DD form.") from None
    direction = get("direction", "")
    if direction not in ("", "in", "out", "self"):
        raise ValueError("Choose incoming, outgoing or self transfers.")
    return (address, ds, *bounds, peer or None, asset or None, tx.lower() or None,
            day or None, direction or None, *(get(key, "") or None for key in RANGES))


def coverage(intervals, first, last):
    if first is None or last is None:
        return None
    gaps = []
    cursor = first
    for a,b in intervals:
        if cursor < a:
            gaps.append([cursor, min(last,a-1)])
        cursor = max(cursor, b+1)
        if cursor>last:
            break
    if cursor <= last:
        gaps.append([cursor,last])
    return gaps


def build(store, address, dataset, start, end, peer=None, asset=None, tx=None, day=None, direction=None,
          since=None, until=None, min_raw=None, max_raw=None):
    with store.db() as db:
        db.execute("BEGIN")
        return _snapshot(db, address, dataset, start, end, peer, asset, tx, day, direction,
                         since, until, min_raw, max_raw)


def _snapshot(db, address, dataset, start, end, peer=None, asset=None, tx=None, day=None, movement=None,
              since=None, until=None, min_raw=None, max_raw=None):
    lo,hi = 0 if start is None else start, 2**53-1 if end is None else end
    # Apply all filters before the limit, even on a busy address.
    if peer is None:
        match = "from_address=? OR to_address=?"
        parties = (address, address)
    else:
        match = "(from_address=? AND to_address=?) OR (from_address=? AND to_address=?)"
        parties = (address, peer, peer, address)
    if movement:
        conditions = {"in": "to_address=? AND from_address IS NOT ?",
                      "out": "from_address=? AND to_address IS NOT ?",
                      "self": "from_address=? AND to_address=?"}
        match = f"({match}) AND ({conditions[movement]})"
        parties = (*parties, address, address)
    asset_clause = ""
    if asset == "native:ETH":
        asset_clause = "AND contract IS NULL"
    elif asset is not None:
        asset_clause = "AND contract=?"
        parties = (*parties, asset)
    tx_clause = ""
    if tx is not None:
        tx_clause = "AND tx_hash=?"
        parties = (*parties, tx)
    day_clause = ""
    if day is not None:
        # Stored timestamps are UTC, as in the daily activity table.
        day_clause = "AND substr(timestamp,1,10)=?"
        parties = (*parties, day)
    clause, values, ranges = transfer_ranges(asset, since, until, min_raw, max_raw)
    rows = db.execute(f"""SELECT * FROM events WHERE dataset=? AND ({match}) {asset_clause} {tx_clause} {day_clause} {clause}
        AND block_number BETWEEN ? AND ? ORDER BY block_number,id LIMIT ?""",
        (dataset, *parties, *values, lo, hi, LIMIT+1)).fetchall()
    windows = db.execute("""SELECT from_block,to_block FROM scans WHERE address=?
        AND from_block<=? AND to_block>=? ORDER BY from_block,to_block LIMIT ?""",
        (address,hi,lo,LIMIT+1)).fetchall() if dataset=="live" else []
    if max(len(rows),len(windows))>LIMIT:
        raise ValueError("More than 2,000 events or scan windows. Narrow the block range; no partial totals are shown.")
    flows, peers, days, txs, events = {},Counter(),defaultdict(Counter),defaultdict(list),[]
    for row in rows:
        sender,receiver = row["from_address"],row["to_address"]
        direction = "self" if sender==receiver else "out" if sender==address else "in"
        asset_id = row["contract"] or "native:ETH"
        amounts = flows.setdefault(asset_id, {"in":0,"out":0,"self":0,"events":0})
        amounts[direction] += int(row["raw_amount"])
        amounts["events"] += 1
        counterparty = (receiver if direction=="out" else sender) if direction!="self" else None
        if direction!="self":
            peers[counterparty or "no recipient"]+=1
        days[row["timestamp"][:10]][direction]+=1
        txs[row["tx_hash"]].append(row["id"])
        events.append({**dict(row),"direction":direction,"peer":counterparty,"asset_id":asset_id})
    assets = [{"asset":k,"events":v["events"],"raw_in":str(v["in"]),"raw_out":str(v["out"]),
               "raw_self":str(v["self"]),"raw_net":str(v["in"]-v["out"])} for k,v in sorted(flows.items())]
    packet = dict(schema="vision/address-dossier@1",address=address,dataset=dataset,start=start,end=end,
                  boundary=BOUNDARY,events=events,assets=assets,transactions=dict(txs),
                  peers=dict(sorted(peers.items(), key=lambda item:(-item[1],item[0]))),
                  days=dict(sorted(days.items())),scan_windows=len(windows),
                  unscanned_blocks=coverage(windows,start,end) if dataset=="live" else None)
    if peer is not None:
        packet["peer"] = peer
    if asset is not None:
        packet["asset"] = asset
    if tx is not None:
        packet["tx"] = tx
    if day is not None:
        packet["day"] = day
    packet.update(ranges)
    if movement:
        packet["direction"] = movement
    return {**packet,"sha256":digest(packet)}


def event_csv(packet):
    out = StringIO(newline="")
    cols = ("dataset","id","block_number","block_hash","tx_hash","log_index","direction","peer","asset_id","raw_amount")
    writer = csv.DictWriter(out,fieldnames=cols,extrasaction="ignore")
    writer.writeheader()
    writer.writerows(packet["events"])
    return out.getvalue()


def timeline_csv(packet):
    """Accumulate scoped raw flows from zero for each asset, never mixing units."""
    out = StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(("dataset", "address", "timestamp_utc", "block_number", "tx_hash", "log_index", "id",
                     "direction", "peer", "asset_id", "raw_amount", "signed_raw_flow", "running_raw_net"))
    running = Counter()
    signs = {"in": 1, "out": -1, "self": 0}
    for row in sorted(packet["events"], key=lambda r: (r["timestamp"], r["block_number"], r["id"])):
        asset = row["asset_id"]
        flow = signs[row["direction"]] * int(row["raw_amount"])
        running[asset] += flow
        writer.writerow((packet["dataset"], packet["address"], row["timestamp"], row["block_number"],
                         row["tx_hash"], row["log_index"], row["id"], row["direction"], row["peer"],
                         asset, row["raw_amount"], flow, running[asset]))
    return out.getvalue()


def peer_csv(packet):
    """Summarize each distinct counterparty and asset without mixing units."""
    totals = defaultdict(Counter)
    for event in packet["events"]:
        if event["direction"] == "self":
            continue
        group = totals[event["peer"] or "no recipient", event["asset_id"]]
        group["events"] += 1
        group[event["direction"]] += int(event["raw_amount"])
    out = StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(("dataset", "address", "peer", "asset_id", "events", "raw_in", "raw_out", "raw_net"))
    for (peer, asset), row in sorted(totals.items()):
        writer.writerow((packet["dataset"], packet["address"], peer, asset, row["events"],
                         row["in"], row["out"], row["in"] - row["out"]))
    return out.getvalue()


def daily_csv(packet):
    """One row per observed UTC day and asset. Self transfers do not affect net."""
    return _flow_csv(packet, "day_utc", lambda row: row["timestamp"][:10])


def transaction_csv(packet):
    """Reconcile all matching legs per transaction without combining assets."""
    return _flow_csv(packet, "tx_hash", lambda row: row["tx_hash"])


def _flow_csv(packet, column, key):
    totals = defaultdict(Counter)
    for event in packet["events"]:
        group = totals[key(event), event["asset_id"]]
        group["events"] += 1
        group[event["direction"]] += int(event["raw_amount"])
    out = StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(("dataset", "address", column, "asset_id", "events",
                     "raw_in", "raw_out", "raw_self", "raw_net"))
    for (value, asset), row in sorted(totals.items()):
        writer.writerow((packet["dataset"], packet["address"], value, asset, row["events"],
                         row["in"], row["out"], row["self"], row["in"] - row["out"]))
    return out.getvalue()


def render(p):
    def e(v): return escape(str(v), quote=True)
    def cell(value, link):
        if link is None or value == "no recipient":
            return '<td>'+e(value)+'</td>'
        return '<td><a href="'+e(link(value))+'">'+e(value)+'</a></td>'

    def table(title,headers,rows,first_link=None):
        return ('<section><h2>'+title+'</h2><div><table><thead><tr>'+
                ''.join('<th scope="col">'+e(k)+'</th>' for k in headers)+'</tr></thead><tbody>'+
                ''.join('<tr>'+''.join(cell(x, first_link if i == 0 else None) for i,x in enumerate(row))+'</tr>' for row in rows)+
                '</tbody></table></div></section>')
    scope = {k:p[k] for k in SCOPE if p.get(k) is not None}
    peer, asset = p.get("peer"), p.get("asset")
    url = urlencode(scope)
    def peer_link(value):
        return "/dossier?" + urlencode({**scope, "peer": value})
    def asset_link(value):
        return "/dossier?" + urlencode({**scope, "asset": value})
    def tx_link(value):
        return "/dossier?" + urlencode({**scope, "tx": value})
    def day_link(value):
        return "/dossier?" + urlencode({**scope, "day": value})
    links = []
    for key, label in (("peer", "All counterparties"), ("asset", "All assets"), ("tx", "All transactions"), ("day", "All days"),
                       ("direction", "All directions")):
        if key in scope:
            remove = {key, "min_raw", "max_raw"} if key == "asset" else {key}
            query = urlencode({k:v for k,v in scope.items() if k not in remove})
            links.append('<a href="/dossier?'+e(query)+'">'+label+'</a>')
    for keys, label in [(("since", "until"), "All times"), (("min_raw", "max_raw"), "All amounts")]:
        if any(k in scope for k in keys):
            query = urlencode({k:v for k,v in scope.items() if k not in keys})
            links.append('<a href="/dossier?'+e(query)+'">'+label+'</a>')
    clear = '<p>'+' · '.join(links)+' · Scan coverage applies to the original address.</p>' if links else ""
    options = ''.join('<option value="' + value + '"' + (' selected' if p.get("direction", "") == value else '')
                      + '>' + label + '</option>' for value, label in
                      [("", "All directions"), ("in", "Incoming"), ("out", "Outgoing"), ("self", "Self only")])
    selected=lambda ds: " selected" if p["dataset"]==ds else ""
    html = ('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>Address dossier · Vision</title><link rel="stylesheet" href="/static/dossier.css"><main>'
            '<nav><a href="/">← Chain explorer</a></nav><p>VISION / LOCAL INDEX</p><h1>Address flow dossier</h1>'
            '<p>'+e(BOUNDARY)+'</p><form method="get" action="/dossier"><label>Exact Ethereum address<input required name="address" value="'+e(p["address"])+'"></label>'
            '<label>Counterparty address (optional)<input name="peer" value="'+e(peer or "")+'"></label>'
            '<label>Asset (optional)<input name="asset" placeholder="Contract or native:ETH" value="'+e(asset or "")+'"></label>'
            '<label>Transaction hash (optional)<input name="tx" value="'+e(p.get("tx", ""))+'"></label>'
            '<label>UTC day (optional)<input type="date" name="day" value="'+e(p.get("day", ""))+'"></label>'
            '<label>From UTC (inclusive)<input name="since" placeholder="2025-03-12T09:30:00Z" value="'+e(p.get("since", ""))+'"></label>'
            '<label>Until UTC (exclusive)<input name="until" placeholder="2025-03-15T09:30:00Z" value="'+e(p.get("until", ""))+'"></label>'
            '<label>Minimum raw amount (requires asset)<input name="min_raw" inputmode="numeric" value="'+e(p.get("min_raw", ""))+'"></label>'
            '<label>Maximum raw amount (requires asset)<input name="max_raw" inputmode="numeric" value="'+e(p.get("max_raw", ""))+'"></label>'
            '<label>Direction<select name="direction">'+options+'</select></label>'
            '<label>Evidence source<select name="dataset"><option value="synthetic"'+selected("synthetic")+'>Synthetic sample</option>'
            '<option value="live"'+selected("live")+'>Locally indexed chain</option></select></label>'
            +''.join('<label>'+k.capitalize()+' block<input type="number" min="0" step="1" name="'+k+'" value="'+
                     (str(p[k]) if p[k] is not None else '')+'"></label>' for k in ('start','end'))+
            '<button>Build dossier</button></form>'+clear+'<h2>'+e(p["dataset"].upper())+' · '+str(len(p["events"]))+
            ' transfers / '+str(len(p["transactions"]))+' transactions</h2><p><a href="/dossier.json?'+e(url)+
            '">Download evidence JSON</a> · <a href="/dossier.csv?'+e(url)+'">Download transfer CSV</a> · '
            '<a href="/dossier-timeline.csv?'+e(url)+'">Download UTC timeline with running net flows by asset (CSV)</a> · '
            '<a href="/dossier-transactions.csv?'+e(url)+'">Download transaction totals by asset (CSV)</a> · '
            '<a href="/dossier-days.csv?'+e(url)+'">Download daily flows by asset (CSV)</a> · '
            '<a href="/dossier-peers.csv?'+e(url)+'">Download peer totals by asset (CSV, excludes self-transfers)</a></p>')
    html += table('Token flows (raw units)',('Asset','In','Out','Self','Net observed'),
                  ([a[k] for k in ('asset','raw_in','raw_out','raw_self','raw_net')] for a in p['assets']), None if asset else asset_link)
    html += table('Counterparties (addresses, not identities)',('Peer','Events'),p['peers'].items(), None if peer else peer_link)
    html += table('Daily activity (UTC)',('Day','In','Out','Self'),([d,*[v.get(k,0) for k in ('in','out','self')]] for d,v in p['days'].items()),
                  None if p.get('day') else day_link)
    html += table('Transaction drilldown',('Transaction hash','Indexed event IDs'),([k,', '.join(v)] for k,v in p['transactions'].items()),
                  None if p.get("tx") else tx_link)
    if p.get("tx"):
        html += table('Selected transfers', ('Event', 'Block', 'Direction', 'Peer', 'Asset', 'Raw amount'),
                      ([r['id'], r['block_number'], r['direction'], r['peer'] or '—', r['asset_id'], r['raw_amount']]
                       for r in p['events']))
    gaps=p['unscanned_blocks']
    html += '<h2>Coverage</h2><p>'+str(p['scan_windows'])+' overlapping address scan windows. '+(
        'Coverage gaps require the live dataset and both range endpoints.' if gaps is None else
        'No unscanned heights in this range for the importer’s bounded transfer predicate.' if not gaps else
        'Unscanned block intervals (inclusive): '+', '.join(str(a)+'–'+str(b) for a,b in gaps))+'.</p>'
    return html+'<p>Packet SHA-256 (integrity only): <code>'+p['sha256']+'</code></p></main></html>'


def _peer_nets(packet):
    amounts = Counter()
    for event in packet["events"]:
        if event["peer"] is not None:
            key = event["asset_id"], event["peer"]
            amounts[key] += int(event["raw_amount"]) * (1 if event["direction"] == "in" else -1)
    return amounts


def _drivers(left, right):
    """Include every non-self flow, even if a peer was present in both windows."""
    totals = {}
    for side, packet in enumerate((left, right)):
        for event in packet["events"]:
            if event["direction"] == "self":
                continue
            key = event["asset_id"], event["peer"]
            pair = totals.setdefault(key, [0, 0])
            pair[side] += int(event["raw_amount"]) * (1 if event["direction"] == "in" else -1)
    rows = [dict(asset=asset, peer=peer, before_net=str(a), after_net=str(b), delta=str(b-a))
            for (asset, peer), (a, b) in totals.items()]
    return sorted(rows, key=lambda r: (r["asset"], -abs(int(r["delta"])), r["peer"] or ""))


def _gross_flows(left, right):
    """Compare raw activity even where equally large opposing flows cancel."""
    before, after = ({a["asset"]: a for a in p["assets"]} for p in (left, right))
    rows = []
    for asset in sorted(before.keys() | after.keys()):
        row = {"asset": asset}
        for direction in ("in", "out", "self"):
            key = "raw_" + direction
            a = before.get(asset, {}).get(key, "0")
            b = after.get(asset, {}).get(key, "0")
            row[key] = dict(before=a, after=b, delta=str(int(b) - int(a)))
        rows.append(row)
    return rows


def _concentration(packet):
    """Rank peers by their share of a single asset in one direction."""
    amounts = defaultdict(Counter)
    for event in packet["events"]:
        if event["direction"] != "self":
            amounts[event["asset_id"], event["direction"]][event["peer"]] += int(event["raw_amount"])
    rows = []
    for (asset, direction), totals in sorted(amounts.items()):
        total = sum(totals.values())
        ranked = sorted(totals.items(), key=lambda item: (-item[1], item[0] or ""))
        peers = [dict(peer=peer, raw=str(value), share=str(Fraction(value, total)) if total else None)
                 for peer, value in ranked]
        rows.append(dict(asset=asset, direction=direction, total=str(total), peers=peers))
    return rows


def _omit_transactions(left, right, changes):
    """Remove all selected legs of one transaction together from the net comparison."""
    deltas = {row["asset"]: int(row["delta"]) for row in changes}
    contributions = defaultdict(Counter)
    ids = defaultdict(list)
    for packet, sign in ((left, -1), (right, 1)):
        for event in packet["events"]:
            tx, asset = event["tx_hash"], event["asset_id"]
            direction = {"in": 1, "out": -1, "self": 0}[event["direction"]]
            contributions[tx][asset] += sign * direction * int(event["raw_amount"])
            ids[tx].append(event["id"])
    rows = []
    for tx, totals in contributions.items():
        effects = []
        for asset, contribution in sorted(totals.items()):
            original = deltas[asset]
            revised = original - contribution
            effects.append(dict(asset=asset, delta=str(original), without=str(revised),
                                reverses=original * revised < 0))
        rows.append(dict(tx_hash=tx, event_ids=ids[tx], effects=effects))
    return rows


def _quiet_blocks(packet):
    """Find runs without a matching event, without expanding sparse windows."""
    blocks = (event["block_number"] for event in packet["events"])
    intervals = coverage(((n, n) for n in blocks), packet["start"], packet["end"])
    longest = None
    total = 0
    for first, last in intervals:
        length = last - first + 1
        total += length
        if longest is None or length > longest["blocks"]:
            longest = dict(start=first, end=last, blocks=length)
    return dict(total=total, intervals=len(intervals), longest=longest)


def _peak(packet, width):
    """Find the earliest densest interval without materializing empty heights."""
    events = packet["events"]
    if not events:
        return None
    left = best = 0
    for right, event in enumerate(events):
        start = max(packet["start"], event["block_number"] - width + 1)
        while events[left]["block_number"] < start:
            left += 1
        if right - left + 1 > best:
            best = right - left + 1
            first, offset = start, left
    return dict(start=first, end=first + width - 1, events=best,
                event_ids=[e["id"] for e in events[offset:offset+best]])


def _volume_spans(packet, percent):
    """Shortest complete block interval reaching the requested share, earliest on ties."""
    groups = defaultdict(Counter)
    for event in packet["events"]:
        key = event["asset_id"], event["direction"]
        groups[key][event["block_number"]] += int(event["raw_amount"])
    rows = []
    for (asset, direction), amounts in sorted(groups.items()):
        total = sum(amounts.values())
        blocks = sorted(amounts)
        start = running = 0
        best = None
        # Only occupied heights can improve either end of a positive-volume interval.
        for end in blocks:
            running += amounts[end]
            while total and 100 * running >= percent * total:
                first = blocks[start]
                width = end - first + 1
                if best is None or width < best["blocks"]:
                    best = dict(start=first, end=end, blocks=width, raw=str(running),
                                share=str(Fraction(running, total)))
                running -= amounts[first]
                start += 1
        rows.append(dict(asset=asset, direction=direction, total=str(total), span=best))
    return rows


def _split_sweep(left, right):
    """Move the final block of the first window without enumerating empty heights."""
    groups = defaultdict(Counter)
    for packet in (left, right):
        for event in packet["events"]:
            sign = {"in": 1, "out": -1, "self": 0}[event["direction"]]
            groups[event["asset_id"]][event["block_number"]] += sign * int(event["raw_amount"])
    rows = []
    for asset, amounts in sorted(groups.items()):
        start, end = left["start"], right["end"]
        total, prefix = sum(amounts.values()), 0
        boundaries = sorted({start, end} | {h for h, value in amounts.items() if value})
        ranges = []
        counts = {"positive": 0, "negative": 0, "zero": 0}
        for first, stop in zip(boundaries, boundaries[1:]):
            prefix += amounts[first]
            delta = total - 2 * prefix
            counts["positive" if delta > 0 else "negative" if delta < 0 else "zero"] += stop - first
            ranges.append(dict(first=first, last=stop - 1, delta=str(delta)))
        rows.append(dict(asset=asset, counts=counts, ranges=ranges))
    return rows


def compare_windows(db, address, dataset, before, after, asset=None, *, peer=None, per_block=False,
                    drivers=False, peak_blocks=None, gross_flows=False, quiet_blocks=False,
                    concentration=False, omit_transactions=False, volume_span=None, split_sweep=False):
    """Read both windows in one transaction. Only compare covered observations."""
    def scope(bounds):
        return parse_scope({"address": [address], "dataset": [dataset], "start": [str(bounds[0])],
                            "end": [str(bounds[1])], "asset": [asset or ""], "peer": [peer or ""]})

    first, second = scope(before), scope(after)
    if first[3] >= second[2]:
        raise ValueError("Choose ordered, nonoverlapping block windows.")
    if (drivers or peak_blocks is not None or gross_flows or quiet_blocks or concentration
            or omit_transactions or volume_span is not None or split_sweep) and dataset != "synthetic":
        raise ValueError("Choose the synthetic dataset for these extended window reports.")
    if split_sweep and first[3] + 1 != second[2]:
        raise ValueError("Split analysis requires adjacent windows without a gap.")
    if volume_span is not None and (type(volume_span) is not int or not 1 <= volume_span <= 100):
        raise ValueError("Choose an integer volume percentage from 1 to 100.")
    if peak_blocks is not None and (type(peak_blocks) is not int or peak_blocks < 1 or
                                    any(peak_blocks > s[3] - s[2] + 1 for s in (first, second))):
        raise ValueError("Choose a positive peak width that fits inside both windows.")
    db.execute("BEGIN")
    try:
        left, right = _snapshot(db, *first), _snapshot(db, *second)
    finally:
        db.rollback()

    def summary(p):
        return dict(start=p["start"], end=p["end"], events=len(p["events"]),
                    gaps=p["unscanned_blocks"], packet_sha256=p["sha256"])

    report = dict(address=first[0], dataset=dataset, asset=first[5], before=summary(left),
                  after=summary(right), asset_changes=None, peer_changes=None, boundary=BOUNDARY)
    if first[4] is not None:
        report["peer"] = first[4]
    if per_block:
        for window in (report["before"], report["after"]):
            window["blocks"] = window["end"] - window["start"] + 1
    if left["unscanned_blocks"] or right["unscanned_blocks"]:
        report["status"] = "incomplete coverage"
        return report

    old, new = ({a["asset"]: int(a["raw_net"]) for a in p["assets"]} for p in (left, right))
    report["asset_changes"] = [
        dict(asset=k, before_net=str(old.get(k, 0)), after_net=str(new.get(k, 0)),
             delta=str(new.get(k, 0) - old.get(k, 0))) for k in sorted(old.keys() | new.keys())]
    if per_block:
        for row in report["asset_changes"]:
            a = Fraction(int(row["before_net"]), report["before"]["blocks"])
            b = Fraction(int(row["after_net"]), report["after"]["blocks"])
            row.update(before_per_block=str(a), after_per_block=str(b), delta_per_block=str(b - a))
    earlier, later = _peer_nets(left), _peer_nets(right)
    changes = []
    for key in sorted(earlier.keys() | later.keys()):
        if key not in earlier:
            change = "after only"
        elif key not in later:
            change = "before only"
        elif earlier[key] * later[key] < 0:
            change = "reversed"
        else:
            continue
        changes.append(dict(asset=key[0], peer=key[1], change=change,
                            before_net=str(earlier[key]) if key in earlier else None,
                            after_net=str(later[key]) if key in later else None))
    if gross_flows:
        report["gross_flows"] = _gross_flows(left, right)
    if volume_span is not None:
        report["volume_spans"] = dict(percent=volume_span, before=_volume_spans(left, volume_span),
                                      after=_volume_spans(right, volume_span))
    if split_sweep:
        report["split_sweep"] = _split_sweep(left, right)
    if concentration:
        report["concentration"] = dict(before=_concentration(left), after=_concentration(right))
    if omit_transactions:
        report["omissions"] = _omit_transactions(left, right, report["asset_changes"])
    if quiet_blocks:
        report["quiet_blocks"] = dict(before=_quiet_blocks(left), after=_quiet_blocks(right))
    if drivers:
        report["drivers"] = _drivers(left, right)
    if peak_blocks is not None:
        report["peak_blocks"] = peak_blocks
        report["peaks"] = [_peak(p, peak_blocks) for p in (left, right)]
    report.update(status="compared", peer_changes=changes)
    return report


def main(argv=None):
    import argparse
    from contextlib import closing
    import json
    from pathlib import Path
    import sqlite3

    parser = argparse.ArgumentParser(description="Compare two local address dossiers without fetching blocks.")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--address", required=True)
    parser.add_argument("--dataset", choices=("synthetic", "live"), required=True)
    parser.add_argument("--before", nargs=2, required=True, type=int, metavar=("START", "END"))
    parser.add_argument("--after", nargs=2, required=True, type=int, metavar=("START", "END"))
    parser.add_argument("--asset", help="Optional contract address or native:ETH")
    parser.add_argument("--peer", help="Limit both windows to the same counterparty address")
    parser.add_argument("--per-block", action="store_true", help="Add exact net raw units per inclusive block")
    parser.add_argument("--drivers", action="store_true", help="Attribute each synthetic net change by peer")
    parser.add_argument("--peak-blocks", type=int, metavar="N", help="Find the busiest N blocks in each synthetic window")
    parser.add_argument("--gross-flows", action="store_true", help="Compare synthetic inflows, outflows and self transfers by asset")
    parser.add_argument("--quiet-blocks", action="store_true", help="Locate synthetic intervals without matching transfers")
    parser.add_argument("--concentration", action="store_true", help="Rank synthetic peer shares by asset and direction")
    parser.add_argument("--omit-transactions", action="store_true",
                        help="Recompute synthetic raw deltas with each transaction omitted in turn")
    parser.add_argument("--volume-span", type=int, metavar="PERCENT",
                        help="Find the shortest block span containing this share of each synthetic flow")
    parser.add_argument("--split-sweep", action="store_true",
                        help="Compare raw deltas at every possible split of adjacent synthetic windows")
    args = parser.parse_args(argv)
    try:
        with closing(sqlite3.connect(args.db.absolute().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            report = compare_windows(db, args.address, args.dataset, args.before, args.after, args.asset,
                                     peer=args.peer, per_block=args.per_block,
                                     drivers=args.drivers, peak_blocks=args.peak_blocks,
                                     gross_flows=args.gross_flows, quiet_blocks=args.quiet_blocks,
                                     concentration=args.concentration, omit_transactions=args.omit_transactions,
                                     volume_span=args.volume_span, split_sweep=args.split_sweep)
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2))
    return int(report["status"] != "compared")


if __name__ == "__main__":
    raise SystemExit(main())
