"""Server-rendered address dossier. Exact raw amounts stay visible beside scaled ones."""
from collections import Counter, defaultdict
from datetime import datetime
from html import escape
from urllib.parse import urlencode

# The same links and order as static/index.html and static/watch.html.
NAV = (
    ("Investigate", (("/#explore", "Chain explorer", "explore"), ("/dossier", "Address flow dossier", None),
                     ("/watch/", "Watch investigations", None))),
    ("Verify", (("/#transfer-review", "Vault transfer review", "transfer-review"),
                ("/replay/", "Replay dashboard", None), ("/replay/atlas.html", "Evidence atlas", None))),
    ("Reference", (("/#labels", "Label directory", "labels"), ("/#case", "Reconciliation", "case"),
                   ("/#scope", "Coverage & limits", "scope"))),
)
MARK = ('<svg width="28" height="28" viewBox="0 0 32 32" aria-hidden="true" fill="none">'
        '<path d="M2 16 9 6h14l7 10-7 10H9z" stroke="currentColor" stroke-width="2"/>'
        '<path d="m7 16 5-6h8l5 6-5 6h-8z" stroke="currentColor" stroke-width="1.6"/>'
        '<circle cx="16" cy="16" r="3.4" fill="currentColor"/></svg>')
FILTERS = (
    ("peer", "Counterparty address", "Second address"),
    ("asset", "Asset", "native or 0x contract"),
    ("tx", "Transaction hash", "0x and 64 digits"),
    ("day", "UTC day", ""),
    ("since", "From UTC (inclusive)", "2025-03-12T09:30:00Z"),
    ("until", "Until UTC (exclusive)", "2025-03-15T09:30:00Z"),
    ("min_raw", "Minimum raw amount", "Requires asset"),
    ("max_raw", "Maximum raw amount", "Requires asset"),
    ("start", "First block", ""),
    ("end", "Last block", ""),
)
DIRECTIONS = (("", "Any direction"), ("in", "Incoming"), ("out", "Outgoing"), ("self", "Self only"))
RANGES = ("since", "until", "min_raw", "max_raw")
SCOPE = ("address", "dataset", "start", "end", "peer", "asset", "tx", "day", "direction", *RANGES)
DOWNLOADS = (
    ("/dossier.json", "Download evidence JSON", "The full hashed packet"),
    ("/dossier.csv", "Transfers (CSV)", "One row per indexed transfer"),
    ("/dossier-timeline.csv", "Timeline (CSV)", "Running net flow by asset"),
    ("/dossier-transactions.csv", "Transactions (CSV)", "Totals by transaction and asset"),
    ("/dossier-days.csv", "Daily flows (CSV)", "Totals by UTC day and asset"),
    ("/dossier-peers.csv", "Counterparties (CSV)", "Totals by peer and asset, without self-transfers"),
)
CHARTED = 4
TOP_PEERS = 5


def e(value):
    return escape(str(value), quote=True)


def short(value):
    return value[:8] + "…" + value[-6:] if len(value) > 18 else value


def scale(raw, decimals):
    """Exact decimal text with separators. Negative values use parentheses."""
    digits = str(abs(raw)).rjust(decimals + 1, "0")
    whole, fraction = (digits[:-decimals], digits[-decimals:].rstrip("0")) if decimals else (digits, "")
    text = f"{int(whole):,}" + ("." + fraction if fraction else "")
    return f"({text})" if raw < 0 else text


def clip(text, limit=24):
    return text if len(text) <= limit else text[:limit - 1] + "…"


def when(stamp):
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).strftime("%d %b %Y, %H:%M:%S UTC")


def day_text(day):
    return datetime.fromisoformat(day).strftime("%d %b %Y")


class Names:
    """Labels and units that belong to one evidence set. Sample labels never name live addresses."""

    def __init__(self, directory, dataset, events=()):
        self.rows = {r["address"]: r for r in directory or ()
                     if (r["dataset"] == "synthetic") == (dataset == "synthetic")}
        self.units = {"native:ETH": ("ETH", 18, False)}
        for event in events:
            asset, decimals = event["asset_id"], event["decimals"]
            if asset not in self.units and type(decimals) is int and 0 <= decimals <= 36:
                self.units[asset] = (self.rows.get(asset, {}).get("symbol") or event["asset"], decimals, False)
        for address, row in self.rows.items():
            if address not in self.units and row.get("decimals") is not None:
                self.units[address] = (row["symbol"], row["decimals"], True)

    def name(self, address):
        return self.rows.get(address, {}).get("name")

    def title(self, asset):
        if asset == "native:ETH":
            return "Ether (ETH)"
        return self.name(asset) or "Token " + short(asset)

    def amount(self, raw, asset):
        symbol, decimals, _ = self.units.get(asset, ("raw units", 0, False))
        return scale(raw, decimals) + " " + symbol

    def unit_note(self, asset):
        if asset not in self.units:
            return "Decimals unverified. Amounts are raw integers."
        _, decimals, reference = self.units[asset]
        return f"{decimals} decimals" + (", from the label directory" if reference else "")


def shell(title, body, status=""):
    groups = []
    for group, items in NAV:
        groups.append(f'<p class="nav-group">{group}</p>')
        for href, label, view in items:
            active = href == "/dossier"
            groups.append(f'<a href="{href}" class="nav-item{" active" if active else ""}"'
                          + (f' data-view="{view}"' if view else "")
                          + (' aria-current="page"' if active else "") + f'>{e(label)}</a>')
    return ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<meta name="color-scheme" content="light dark"><title>{e(title)} · Vision</title>'
            '<link rel="icon" href="/favicon.svg" type="image/svg+xml">'
            '<link rel="stylesheet" href="/static/style.css"><link rel="stylesheet" href="/static/dossier.css"></head><body>'
            '<a class="skip" href="#main">Skip to content</a><aside class="sidebar">'
            f'<a class="brand" href="/" aria-label="Vision home">{MARK}Vision</a>'
            f'<nav aria-label="Workspace">{"".join(groups)}</nav>'
            '<div class="sidebar-bottom">Read-only Ethereum research<p>Runs on this computer. '
            'No wallet connection or signing.</p></div></aside>'
            f'<main id="main" tabindex="-1"><div class="content"><div class="page-head"><h1>Address flow dossier</h1>{status}</div>'
            f'{body}<footer>Vision. Local research workspace.</footer></div></main></body></html>')


def scope_form(values):
    def value(key):
        return e(values.get(key) or "")

    def options(rows, chosen):
        return "".join(f'<option value="{k}"{" selected" if k == chosen else ""}>{label}</option>' for k, label in rows)

    fields = "".join(
        f'<label>{label}<input name="{key}" value="{value(key)}"'
        + (' type="date"' if key == "day" else "")
        + (' inputmode="numeric"' if key in ("min_raw", "max_raw", "start", "end") else "")
        + (f' placeholder="{placeholder}"' if placeholder else "") + ' spellcheck="false" autocomplete="off"></label>'
        for key, label, placeholder in FILTERS)
    active = sum(bool(values.get(key)) for key in SCOPE[2:])
    badge = f'<span class="count-badge">{active}</span>' if active else ""
    sources = (("synthetic", "Fictional sample"), ("live", "Live local index"))
    return ('<form class="panel scope-form" method="get" action="/dossier"><div class="scope-main">'
            f'<label>Ethereum address<input required name="address" value="{value("address")}" placeholder="0x…" '
            'spellcheck="false" autocomplete="off"></label>'
            f'<label>Evidence source<select name="dataset">{options(sources, values.get("dataset") or "synthetic")}</select></label>'
            '<button class="primary">Build dossier</button></div>'
            f'<details{" open" if active else ""}><summary>More filters{badge}</summary><div class="filter-grid">'
            f'<label>Direction<select name="direction">{options(DIRECTIONS, values.get("direction") or "")}</select></label>'
            f'{fields}</div></details></form>')


def error_page(message, values):
    body = ('<p class="lede">Follow the indexed flows of one address, by asset, counterparty, day and transaction.</p>'
            f'<p id="notice" class="error" role="alert">{e(message)} Your entries are kept below.</p>' + scope_form(values))
    return shell("Check the dossier filters", body)


def _path(x1, y1, x2, y2):
    mid = (x1 + x2) / 2
    return f"M{x1:.1f} {y1:.1f}C{mid:.1f} {y1:.1f} {mid:.1f} {y2:.1f} {x2:.1f} {y2:.1f}"


def flow_figure(asset, totals, names):
    """Top senders on the left, top recipients on the right, widths in proportion to raw value."""
    sides = {}
    for side in ("in", "out"):
        ranked = sorted(((peer, row[side]) for peer, row in totals.items() if row[side]), key=lambda r: (-r[1], r[0]))
        rest = ranked[TOP_PEERS:]
        rows = [(names.name(peer) or short(peer), value) for peer, value in ranked[:TOP_PEERS]]
        if rest:
            rows.append((f"{len(rest)} more", sum(value for _, value in rest)))
        sides[side] = rows
    peak = max(sum(value for _, value in rows) for rows in sides.values())
    if not peak:
        return ""
    band = 56
    slots = max(1, *(len(rows) for rows in sides.values()))
    height = max(120, 24 + slots * 46)
    out = []
    for side, rows in sides.items():
        total = sum(value for _, value in rows)
        inner = height / 2 - band * total / peak / 2
        top = (height - len(rows) * 46) / 2
        for index, (name, value) in enumerate(rows):
            width = max(1.5, band * value / peak)
            y_peer = top + index * 46 + 23
            y_hub = inner + band * value / peak / 2
            inner += band * value / peak
            left = side == "in"
            line = _path(186, y_peer, 306, y_hub) if left else _path(334, y_hub, 454, y_peer)
            x, anchor = (176, "end") if left else (464, "start")
            out.append(f'<path class="ribbon {side}" d="{line}" stroke-width="{width:.1f}"/>'
                       f'<text x="{x}" y="{y_peer - 3:.1f}" text-anchor="{anchor}">{e(clip(name))}</text>'
                       f'<text class="sub" x="{x}" y="{y_peer + 13:.1f}" text-anchor="{anchor}">{e(brief(value, asset, names))}</text>')
    label = "; ".join(("From " if side == "in" else "To ") + name + " " + names.amount(value, asset)
                      for side, rows in sides.items() for name, value in rows)
    return ('<figure class="flow"><figcaption>Counterparty flows</figcaption>'
            f'<svg viewBox="0 0 640 {height}" role="img" aria-label="{e(label)}">'
            f'{"".join(out)}<rect class="hub" x="306" y="{(height - band) / 2 - 4:.1f}" width="28" height="{band + 8}" rx="4"/>'
            '</svg></figure>')


def brief(raw, asset, names):
    """A label that fits its chart. The tables keep the exact value."""
    text = names.amount(raw, asset)
    number, _, unit = text.partition(" ")
    decimals = names.units.get(asset, ("", 0, False))[1]
    if len(str(abs(raw))) - decimals > 12:
        digits = str(abs(raw))
        value = f"{digits[0]}.{digits[1:4]}e{len(digits) - 1 - decimals}"
        return "≈ " + (f"({value})" if raw < 0 else value) + " " + clip(unit)
    head, dot, tail = number.partition(".")
    if len(tail.rstrip(")")) <= 4:
        return text
    kept = tail[:4].rstrip("0")
    close = ")" if number.endswith(")") else ""
    return "≈ " + head + (dot + kept if kept else "") + close + " " + unit


def net_figure(asset, events, names):
    """Step line of the running net flow, from zero, on a linear UTC time axis."""
    rows = sorted((r for r in events if r["asset_id"] == asset), key=lambda r: (r["timestamp"], r["block_number"], r["id"]))
    times = [datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00")).timestamp() for r in rows]
    running, points = 0, []
    for row in rows:
        running += {"in": 1, "out": -1, "self": 0}[row["direction"]] * int(row["raw_amount"])
        points.append(running)
    high, low = max(0, *points), min(0, *points)
    if len(rows) < 2 or times[0] == times[-1] or high == low:
        return ""
    left, right, top, bottom = 8, 472, 26, 164

    def x(t):
        return left + (right - left) * (t - times[0]) / (times[-1] - times[0])

    def y(v):
        return bottom - (bottom - top) * ((v - low) / (high - low))

    zero = y(0)
    line = f"M{left} {zero:.1f}" + "".join(f"H{x(t):.1f}V{y(v):.1f}" for t, v in zip(times, points))
    dots = "".join(f'<circle class="{r["direction"]}" cx="{x(t):.1f}" cy="{y(v):.1f}" r="4">'
                   f'<title>{e(when(r["timestamp"]))}: {e(names.amount(v, asset))}</title></circle>'
                   for r, t, v in zip(rows, times, points)) if len(rows) <= 60 else ""
    ends = [day_text(rows[i]["timestamp"][:10]) for i in (0, -1)]
    dates = (f'<text class="sub" x="{left}" y="190">{ends[0]}</text>'
             f'<text class="sub" x="{right}" y="190" text-anchor="end">{ends[1]}</text>') if ends[0] != ends[1] else \
            f'<text class="sub" x="{left}" y="190">{ends[0]}</text>'
    peak = f'<text class="sub" x="{left}" y="{top - 11}">High {e(brief(high, asset, names))}</text>' if high else ""
    trough = f'<text class="sub" x="{right}" y="{top - 11}" text-anchor="end">Low {e(brief(low, asset, names))}</text>' if low else ""
    return ('<figure class="net"><figcaption>Running net flow in this scope</figcaption>'
            f'<svg viewBox="0 0 480 196" role="img" aria-label="Running net flow over {len(rows)} transfers. '
            f'High {e(names.amount(high, asset))}, low {e(names.amount(low, asset))}, end {e(names.amount(points[-1], asset))}.">'
            f'<path class="area" d="{line}V{zero:.1f}H{left}Z"/><path class="zero" d="M{left} {zero:.1f}H{right}"/>'
            f'<path class="line" d="{line}"/>{dots}{peak}{trough}{dates}</svg></figure>')


def render(p, directory=None):
    names = Names(directory, p["dataset"], p["events"])
    scope = {k: p[k] for k in SCOPE if p.get(k) is not None}
    live = p["dataset"] == "live"

    def link(**changes):
        return e("/dossier?" + urlencode({**scope, **changes}))

    def without(*keys):
        return e("/dossier?" + urlencode({k: v for k, v in scope.items() if k not in keys}))

    def party(address):
        if address is None or address == "no recipient":
            return "No recipient"
        name = names.name(address)
        text = (f'{e(name)} ' if name else "") + f'<code title="{e(address)}">{e(short(address))}</code>'
        return text if p.get("peer") else f'<a href="{link(peer=address)}">{text}</a>'

    def coin(asset):
        text = e(names.title(asset))
        return text if p.get("asset") else f'<a href="{link(asset=asset)}">{text}</a>'

    def money(raw, asset, style=""):
        if not raw:
            return '<td class="num quiet">0</td>'
        return f'<td class="num {style}" title="{raw} raw">{e(names.amount(raw, asset))}</td>'

    def table(title, headers, rows, note=""):
        rows = list(rows)
        if not rows:
            return ""
        head = "".join(f'<th scope="col"{" class=num" if k in ("In", "Out", "Self", "Net", "Amount", "Transfers") else ""}>{k}</th>' for k in headers)
        return (f'<section class="panel table-panel"><div class="panel-title"><h2>{title}</h2><span class="pill">{len(rows):,}</span></div>'
                + (f'<p>{note}</p>' if note else "")
                + f'<div class="table-wrap" tabindex="0" role="region" aria-label="{title}"><table><thead><tr>{head}</tr></thead>'
                f'<tbody>{"".join("<tr>" + row + "</tr>" for row in rows)}</tbody></table></div></section>')

    # Totals by asset and counterparty. Different assets are never added.
    peers = defaultdict(lambda: defaultdict(Counter))
    days, txs = defaultdict(Counter), defaultdict(Counter)
    for event in p["events"]:
        asset, direction, raw = event["asset_id"], event["direction"], int(event["raw_amount"])
        days[event["timestamp"][:10], asset][direction] += raw
        txs[event["tx_hash"], asset][direction] += raw
        if direction != "self":
            row = peers[asset][event["peer"] or "no recipient"]
            row[direction] += raw
            row["events"] += 1

    chips = []
    for keys, label in ((("peer",), "All counterparties"), (("asset",), "All assets"), (("tx",), "All transactions"),
                        (("day",), "All days"), (("direction",), "All directions"),
                        (("since", "until"), "All times"), (("min_raw", "max_raw"), "All amounts"),
                        (("start", "end"), "All blocks")):
        active = [str(scope[k]) for k in keys if k in scope]
        if active:
            drop = (*keys, "min_raw", "max_raw") if keys == ("asset",) else keys
            shown = " to ".join(short(v) if v.startswith("0x") else v for v in active)
            chips.append(f'<li><span>{e(shown)}</span><a href="{without(*drop)}">{label}</a></li>')
    filters = (f'<ul class="chips" aria-label="Active filters">{"".join(chips)}</ul>'
               '<p class="fine">Scan coverage applies to the original address.</p>') if chips else ""

    known = names.name(p["address"])
    explorer = e("/?" + urlencode({"q": p["address"]}))
    watch = e("/watch/?" + urlencode({"address": p["address"], "source": "rpc" if live else "synthetic"}))
    body = ['<p class="lede">Indexed transfers only. Net flow is not a balance, a profit or an ownership claim. A missing row does not prove inactivity.</p>',
            scope_form({k: str(v) for k, v in scope.items()}), filters,
            '<section class="panel address-panel"><div>'
            f'<h2>{e(known or "Unlabeled address")}</h2><code>{e(p["address"])}</code>'
            f'<p>{len(p["events"]):,} transfers in {len(p["transactions"]):,} transactions with {len([x for x in p["peers"] if x != "no recipient"]):,} counterparties.</p></div>'
            f'<div class="address-actions"><a class="secondary" href="{explorer}">Open in explorer</a>'
            f'<a class="secondary" href="{watch}">Watch this address</a></div></section>']

    if not p["events"]:
        body.append('<section class="panel empty-panel"><h2>No indexed transfers match this scope</h2><p>'
                    + ('This index holds only the block windows that you imported. Import a window for this address in the '
                       '<a href="/#explore">chain explorer</a>, or clear a filter.' if live else
                       'The fictional sample has a few addresses. Clear a filter, or change the source to the live local index.')
                    + '</p></section>')
    ranked = sorted(p["assets"], key=lambda a: (-a["events"], a["asset"]))
    for item in ranked[:CHARTED]:
        asset = item["asset"]
        raw = {k: int(item["raw_" + k]) for k in ("in", "out", "self", "net")}
        cells = "".join(f'<div class="{k}"><span>{label}</span><strong>{e(names.amount(raw[k], asset))}</strong>'
                        f'<small>{raw[k] if raw[k] >= 0 else f"({-raw[k]})"} raw</small></div>'
                        for k, label in (("in", "In"), ("out", "Out"), ("net", "Net observed"), ("self", "Self-transfers"))
                        if k != "self" or raw[k])
        figures = flow_figure(asset, peers[asset], names) + net_figure(asset, p["events"], names)
        body.append(f'<section class="panel asset-panel"><div class="panel-title"><h2>{coin(asset)}</h2>'
                    f'<span class="unit-note">{e(names.unit_note(asset))}</span></div><div class="metrics">{cells}</div>'
                    + (f'<div class="figures">{figures}</div>' if figures else "") + '</section>')
    if len(ranked) > CHARTED:
        body.append(table("Other assets", ("Asset", "Transfers", "In", "Out", "Self", "Net"), (
            f'<td>{coin(a["asset"])}</td><td class="num">{a["events"]:,}</td>'
            + "".join(money(int(a["raw_" + k]), a["asset"]) for k in ("in", "out", "self", "net")) for a in ranked[CHARTED:])))

    peer_rows = sorted(((peer, asset, row) for asset, group in peers.items() for peer, row in group.items()),
                       key=lambda r: (-r[2]["events"], r[0], r[1]))
    body.append(table("Counterparties", ("Counterparty", "Asset", "Transfers", "In", "Out", "Net"), (
        f'<td>{party(peer)}</td><td>{coin(asset)}</td><td class="num">{row["events"]:,}</td>'
        + money(row["in"], asset, "in") + money(row["out"], asset, "out") + money(row["in"] - row["out"], asset)
        for peer, asset, row in peer_rows), "Addresses, not identities. A label does not name an owner."))
    if p.get("tx"):
        body.append(table("Selected transfers", ("Time", "Block", "Event", "Direction", "Counterparty", "Asset", "Amount"), (
            f'<td>{e(when(r["timestamp"]))}</td><td>{r["block_number"]}</td><td class="event"><code>{e(r["id"])}</code></td><td>{r["direction"].capitalize()}</td>'
            f'<td>{"This address" if r["direction"] == "self" else party(r["peer"])}</td><td>{coin(r["asset_id"])}</td>'
            + money(int(r["raw_amount"]), r["asset_id"], r["direction"]) for r in p["events"])))

    def day_cell(day):
        return e(day_text(day)) if p.get("day") else f'<a href="{link(day=day)}">{e(day_text(day))}</a>'

    def tx_cell(tx):
        code = f'<code title="{e(tx)}">{e(short(tx))}</code>'
        return code if p.get("tx") else f'<a href="{link(tx=tx)}">{code}</a>'

    for title, column, groups, first in (("Daily flows (UTC)", "Day", sorted(days.items(), reverse=True), day_cell),
                                         ("Transactions", "Transaction", txs.items(), tx_cell)):
        body.append(table(title, (column, "Asset", "In", "Out", "Self", "Net"), (
            f'<td>{first(key)}</td><td>{coin(asset)}</td>' + money(row["in"], asset, "in") + money(row["out"], asset, "out")
            + money(row["self"], asset) + money(row["in"] - row["out"], asset) for (key, asset), row in groups)))

    query = e(urlencode(scope))
    files = "".join(f'<li><a href="{path}?{query}">{label}</a><span>{note}</span></li>' for path, label, note in DOWNLOADS)
    gaps = p["unscanned_blocks"]
    if not live:
        covered = "The fictional sample is complete by design. It says nothing about the real chain."
    elif gaps is None:
        covered = f'{p["scan_windows"]} imported windows overlap this scope. Set a first and last block to list the gaps.'
    elif not gaps:
        covered = f'{p["scan_windows"]} imported windows cover every block in this range for supported transfers.'
    else:
        covered = "Blocks not imported (inclusive): " + ", ".join(f"{a} to {b}" for a, b in gaps) + "."
    body.append('<div class="evidence-grid"><section class="panel"><h2>Take the evidence with you</h2>'
                f'<ul class="downloads">{files}</ul></section><section class="panel"><h2>Coverage and integrity</h2>'
                f'<p>{covered}</p><p>Packet SHA-256. This proves integrity, not authorship.</p><code>{p["sha256"]}</code></section></div>')
    status = f'<span class="pill {p["dataset"]}">{"Live index" if live else "Fictional sample"}</span>'
    return shell("Address flow dossier", "".join(body), status)
