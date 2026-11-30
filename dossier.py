"""Read-only, address-scoped flow analysis. Counts refer to indexed transfers, not trades."""
from collections import Counter, defaultdict
import csv
from html import escape
from io import StringIO
from urllib.parse import urlencode

from chain import normalize_address
from store import DEMO_ADDRESS, digest

LIMIT = 2000
BOUNDARY = ("Indexed transfer flows only. Net observed flow is not a balance, spend, profit or ownership claim. "
            "Amounts are raw integers; different assets are never added. Absence of a row is not proof of inactivity.")


def parse_scope(params):
    if set(params) - {"address", "dataset", "start", "end"} or any(len(v) != 1 for v in params.values()):
        raise ValueError("Use one value for each address, dataset, start and end.")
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
    return address, ds, *bounds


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


def build(store, address, dataset, start, end):
    lo,hi = 0 if start is None else start, 2**53-1 if end is None else end
    with store.db() as db:
        db.execute("BEGIN")
        rows = db.execute("""SELECT * FROM events WHERE dataset=? AND (from_address=? OR to_address=?)
            AND block_number BETWEEN ? AND ? ORDER BY block_number,id LIMIT ?""",
            (dataset,address,address,lo,hi,LIMIT+1)).fetchall()
        windows = db.execute("""SELECT from_block,to_block FROM scans WHERE address=?
            AND from_block<=? AND to_block>=? ORDER BY from_block,to_block LIMIT ?""",
            (address,hi,lo,LIMIT+1)).fetchall() if dataset=="live" else []
    if max(len(rows),len(windows))>LIMIT:
        raise ValueError("More than 2,000 events or scan windows. Narrow the block range; no partial totals are shown.")
    flows, peers, days, txs, events = {},Counter(),defaultdict(Counter),defaultdict(list),[]
    for row in rows:
        sender,receiver = row["from_address"],row["to_address"]
        direction = "self" if sender==receiver else "out" if sender==address else "in"
        asset = row["contract"] or "native:ETH"
        amounts = flows.setdefault(asset, {"in":0,"out":0,"self":0,"events":0})
        amounts[direction] += int(row["raw_amount"])
        amounts["events"] += 1
        peer = (receiver if direction=="out" else sender) if direction!="self" else None
        if direction!="self":
            peers[peer or "no recipient"]+=1
        days[row["timestamp"][:10]][direction]+=1
        txs[row["tx_hash"]].append(row["id"])
        events.append({**dict(row),"direction":direction,"peer":peer,"asset_id":asset})
    assets = [{"asset":k,"events":v["events"],"raw_in":str(v["in"]),"raw_out":str(v["out"]),
               "raw_self":str(v["self"]),"raw_net":str(v["in"]-v["out"])} for k,v in sorted(flows.items())]
    packet = dict(schema="vision/address-dossier@1",address=address,dataset=dataset,start=start,end=end,
                  boundary=BOUNDARY,events=events,assets=assets,transactions=dict(txs),
                  peers=dict(sorted(peers.items(), key=lambda item:(-item[1],item[0]))),
                  days=dict(sorted(days.items())),scan_windows=len(windows),
                  unscanned_blocks=coverage(windows,start,end) if dataset=="live" else None)
    return {**packet,"sha256":digest(packet)}


def event_csv(packet):
    out = StringIO(newline="")
    cols = ("dataset","id","block_number","block_hash","tx_hash","log_index","direction","peer","asset_id","raw_amount")
    writer = csv.DictWriter(out,fieldnames=cols,extrasaction="ignore")
    writer.writeheader()
    writer.writerows(packet["events"])
    return out.getvalue()


def render(p):
    def e(v): return escape(str(v), quote=True)
    def table(title,headers,rows):
        return ('<section><h2>'+title+'</h2><div><table><thead><tr>'+
                ''.join('<th scope="col">'+e(k)+'</th>' for k in headers)+'</tr></thead><tbody>'+
                ''.join('<tr>'+''.join('<td>'+e(x)+'</td>' for x in row)+'</tr>' for row in rows)+
                '</tbody></table></div></section>')
    url=urlencode({k:p[k] for k in ("address","dataset","start","end") if p[k] is not None})
    selected=lambda ds: " selected" if p["dataset"]==ds else ""
    html = ('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            '<title>Address dossier · Vision</title><link rel="stylesheet" href="/static/dossier.css"><main>'
            '<nav><a href="/">← Chain explorer</a></nav><p>VISION / LOCAL INDEX</p><h1>Address flow dossier</h1>'
            '<p>'+e(BOUNDARY)+'</p><form method="get" action="/dossier"><label>Exact Ethereum address<input required name="address" value="'+e(p["address"])+'"></label>'
            '<label>Evidence source<select name="dataset"><option value="synthetic"'+selected("synthetic")+'>Synthetic sample</option>'
            '<option value="live"'+selected("live")+'>Locally indexed chain</option></select></label>'
            +''.join('<label>'+k.capitalize()+' block<input type="number" min="0" step="1" name="'+k+'" value="'+
                     (str(p[k]) if p[k] is not None else '')+'"></label>' for k in ('start','end'))+
            '<button>Build dossier</button></form><h2>'+e(p["dataset"].upper())+' · '+str(len(p["events"]))+
            ' transfers / '+str(len(p["transactions"]))+' transactions</h2><p><a href="/dossier.json?'+e(url)+
            '">Download evidence JSON</a> · <a href="/dossier.csv?'+e(url)+'">Download transfer CSV</a></p>')
    html += table('Token flows (raw units)',('Asset','In','Out','Self','Net observed'),
                  ([a[k] for k in ('asset','raw_in','raw_out','raw_self','raw_net')] for a in p['assets']))
    html += table('Counterparties (addresses, not identities)',('Peer','Events'),p['peers'].items())
    html += table('Daily activity (UTC)',('Day','In','Out','Self'),([d,*[v.get(k,0) for k in ('in','out','self')]] for d,v in p['days'].items()))
    html += table('Transaction drilldown',('Transaction hash','Indexed event IDs'),([k,', '.join(v)] for k,v in p['transactions'].items()))
    gaps=p['unscanned_blocks']
    html += '<h2>Coverage</h2><p>'+str(p['scan_windows'])+' overlapping address scan windows. '+(
        'Coverage gaps require the live dataset and both range endpoints.' if gaps is None else
        'No unscanned heights in this range for the importer’s bounded transfer predicate.' if not gaps else
        'Unscanned block intervals (inclusive): '+', '.join(str(a)+'–'+str(b) for a,b in gaps))+'.</p>'
    return html+'<p>Packet SHA-256 (integrity only): <code>'+p['sha256']+'</code></p></main></html>'
