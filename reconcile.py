"""Synthetic FIFO reconciliation. Not a country rule pack or a tax assessment.

JSON numeric inputs MUST be decimal strings. Every unit price, including acquisition
basis, must have a source. Event order for a shared timestamp is the input order.
Opening history must be supplied as acquisition events; transfers are deliberately
unsupported because ownership/valuation cannot be inferred from chain movements.
"""
from __future__ import annotations

from collections import defaultdict, deque
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext
import hashlib
import json
import re
from calendar import monthrange

PACK = {"id": "VISION-DEMO-FIFO", "version": "1.0", "jurisdiction": None}
LIMITATIONS = [
    "Illustrative FIFO reconciliation only; no tax liability, evasion finding, or country-law approval.",
    "Completeness, beneficial ownership, classifications and supplied prices require human review.",
    "Fees, transfers, swaps, corporate actions, FX, reliefs and off-chain activity are not inferred.",
    "FIFO applies per supplied asset identifier in this single synthetic case; same-time input order is authoritative.",
    "Hash proves content consistency, not source authenticity or an immutable chain of custody.",
]


def _text(value, field, maximum=512):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"{field} must be a nonempty string of at most {maximum} characters")
    return value


def _number(value, field, positive=False):
    if not isinstance(value, str) or not re.fullmatch(r"-?(?:0|[1-9][0-9]{0,29})(?:\.[0-9]{1,18})?", value):
        raise ValueError(f"{field} must be a finite plain decimal string (30 integer, 18 fractional digits maximum)")
    number = Decimal(value)
    if positive and number <= 0:
        raise ValueError(f"{field} must be positive")
    return number


def _instant(value, field):
    _text(value, field, 40)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", value):
        raise ValueError(f"{field} must be an ISO UTC timestamp ending Z")
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _day(value, field):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError(f"{field} must be YYYY-MM-DD")
    return date.fromisoformat(value)


def _string(number):
    value = format(number, "f")
    return value.rstrip("0").rstrip(".") if "." in value else value


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def reconcile(case):
    """Return all-or-nothing synthetic reconstruction with a canonical evidence hash.

    Validation failures return status=blocked and totals/differences=None. Successful
    outputs retain price and source provenance for every realized lot match.
    """
    result = {"case_id": None, "status": "blocked", "pack": dict(PACK), "currency": None,
              "period": None, "as_of": None, "totals": None, "declared": None,
              "differences": None, "lots": [], "disposals": [], "income_events": [],
              "issues": [], "evidence_hash": None, "human_review_required": True,
              "limitations": list(LIMITATIONS)}
    try:
        # Prevent mutable input references escaping and non-JSON values entering evidence.
        canonical_input = json.loads(json.dumps(case, allow_nan=False))
        if not isinstance(canonical_input, dict):
            raise ValueError("case must be an object")
        case = canonical_input
        result["case_id"] = _text(case.get("case_id"), "case_id", 128)
        currency = case.get("currency")
        if currency != "USD":
            raise ValueError("Demo pack accepts USD only; no implicit FX conversion")
        result["currency"] = currency
        period = case.get("period")
        if not isinstance(period, dict):
            raise ValueError("period must be an object")
        start, end = _day(period.get("start"), "period.start"), _day(period.get("end"), "period.end")
        if start > end:
            raise ValueError("period.start must not follow period.end")
        as_of = _instant(case.get("as_of"), "as_of")
        if as_of.date() < end:
            raise ValueError("as_of must cover the full fiscal period")
        if as_of.date() == end and as_of.time().isoformat() != "23:59:59.999999":
            raise ValueError("as_of must follow period.end or include its final microsecond")
        result.update(period=dict(period), as_of=case["as_of"])
        declared = case.get("declared")
        if not isinstance(declared, dict) or set(declared) != {"realized_gains", "income"}:
            raise ValueError("declared must contain exactly realized_gains and income")
        declared_numbers = {key: _number(value, f"declared.{key}") for key, value in declared.items()}
        if declared_numbers["income"] < 0:
            raise ValueError("declared.income must not be negative")
        result["declared"] = {key: _string(value) for key, value in declared_numbers.items()}
        events = case.get("events")
        if not isinstance(events, list) or len(events) > 10000:
            raise ValueError("events must be a list of at most 10000 events")
        parsed, ids, refs = [], set(), set()
        for index, event in enumerate(events):
            if not isinstance(event, dict):
                raise ValueError("each event must be an object")
            eid = _text(event.get("id"), "event.id", 128)
            if eid in ids:
                raise ValueError(f"Duplicate event identifier: {eid}")
            ids.add(eid)
            source_ref = _text(event.get("source_ref"), f"{eid}.source_ref")
            if source_ref in refs:
                raise ValueError("Duplicate source_ref; use a unique source line or event locator")
            refs.add(source_ref)
            timestamp = _instant(event.get("timestamp"), f"{eid}.timestamp")
            if timestamp > as_of or timestamp.date() > end:
                raise ValueError(f"{eid}: event occurs after period or snapshot")
            kind = event.get("kind")
            if kind not in {"acquisition", "disposal", "income"}:
                raise ValueError(f"{eid}: unsupported classification")
            asset = _text(event.get("asset"), f"{eid}.asset", 128)
            quantity = _number(event.get("quantity"), f"{eid}.quantity", positive=True)
            price = _number(event.get("unit_price"), f"{eid}.unit_price")
            if price < 0:
                raise ValueError(f"{eid}: price must not be negative")
            _text(event.get("price_source"), f"{eid}.price_source")
            parsed.append((timestamp, index, event, asset, quantity, price))
        parsed.sort(key=lambda row: (row[0], row[1]))
        lots, disposals, incomes = defaultdict(deque), [], []
        gains, income = Decimal(0), Decimal(0)
        with localcontext() as context:
            context.prec = 110  # Exact products/sums under the bounded input schema.
            for timestamp, index, event, asset, quantity, price in parsed:
                within = start <= timestamp.date() <= end
                kind = event["kind"]
                if kind in {"acquisition", "income"}:
                    lots[asset].append({"remaining": quantity, "price": price, "event": event})
                    if kind == "income" and within:
                        amount = quantity * price
                        income += amount
                        incomes.append({"event_id": event["id"], "amount": _string(amount), "source_ref": event["source_ref"], "price_source": event["price_source"]})
                    continue
                remaining, basis, matches = quantity, Decimal(0), []
                while remaining > 0:
                    if not lots[asset]:
                        raise ValueError(f"{event['id']}: missing opening/acquisition basis for {asset}")
                    lot = lots[asset][0]
                    used = min(remaining, lot["remaining"])
                    cost = used * lot["price"]
                    basis += cost
                    matches.append({"acquisition_id": lot["event"]["id"], "quantity": _string(used), "basis": _string(cost), "source_ref": lot["event"]["source_ref"], "price_source": lot["event"]["price_source"]})
                    lot["remaining"] -= used
                    remaining -= used
                    if lot["remaining"] == 0:
                        lots[asset].popleft()
                if within:
                    proceeds = quantity * price
                    gain = proceeds - basis
                    gains += gain
                    disposals.append({"event_id": event["id"], "asset": asset, "quantity": _string(quantity), "proceeds": _string(proceeds), "basis": _string(basis), "gain": _string(gain), "source_ref": event["source_ref"], "price_source": event["price_source"], "matches": matches})
            total = {"realized_gains": gains, "income": income}
            result.update(status="illustrative", totals={key: _string(value) for key, value in total.items()}, differences={key: _string(value - declared_numbers[key]) for key, value in total.items()}, disposals=disposals, income_events=incomes, lots=[{"asset": asset, "acquisition_id": lot["event"]["id"], "remaining_quantity": _string(lot["remaining"]), "unit_basis": _string(lot["price"]), "source_ref": lot["event"]["source_ref"], "price_source": lot["event"]["price_source"]} for asset in sorted(lots) for lot in lots[asset]])
        result["evidence_hash"] = _hash({"input": canonical_input, "result": {key: value for key, value in result.items() if key != "evidence_hash"}})
    except (ValueError, TypeError, KeyError, OverflowError) as error:
        result.update(status="blocked", totals=None, differences=None, lots=[], disposals=[], income_events=[], evidence_hash=None, issues=[str(error)])
    return result


def demo_case():
    """Return independent fictional source records, not observations of real wallets."""
    events = [
        ("opening-1", "2025-12-01T12:00:00Z", "acquisition", "2", "1000"),
        ("buy-2", "2026-02-01T12:00:00Z", "acquisition", "1", "1500"),
        ("sell-3", "2026-03-01T12:00:00Z", "disposal", "2.5", "2000"),
        ("reward-4", "2026-04-01T12:00:00Z", "income", "0.1", "1800"),
    ]
    return {"case_id": "SYNTHETIC-001", "currency": "USD", "period": {"start": "2026-01-01", "end": "2026-12-31"}, "as_of": "2027-01-01T00:00:00Z", "declared": {"realized_gains": "2000", "income": "100"}, "events": [{"id": eid, "timestamp": timestamp, "kind": kind, "asset": "DEMO-ETH", "quantity": quantity, "unit_price": price, "price_source": f"synthetic://prices/{eid}", "source_ref": f"synthetic://ledger/{eid}"} for eid, timestamp, kind, quantity, price in events]}


def demo_lots():
    """Rejoin every fictional acquisition to its in-period matches and open basis."""
    case = demo_case()
    result = reconcile(case)
    if result["status"] != "illustrative":
        raise ValueError("The sample lacks complete lot evidence.")
    matches = defaultdict(list)
    for sale in result["disposals"]:
        for match in sale["matches"]:
            matches[match["acquisition_id"]].append(match)
    open_lots = {lot["acquisition_id"]: lot for lot in result["lots"]}
    rows = []
    with localcontext() as context:
        context.prec = 110
        for event in case["events"]:
            if event["kind"] not in ("acquisition", "income"):
                continue
            ident = event["id"]
            used = sum((Decimal(item["quantity"]) for item in matches[ident]), Decimal(0))
            cost = sum((Decimal(item["basis"]) for item in matches[ident]), Decimal(0))
            remaining = Decimal(open_lots.get(ident, {}).get("remaining_quantity", "0"))
            if used + remaining != Decimal(event["quantity"]):
                raise ValueError("The sample has uses outside the reported period.")
            rows.append(dict(case_id=case["case_id"], currency=case["currency"], asset=event["asset"],
                             acquisition_id=ident, acquired=event["quantity"], unit_basis=event["unit_price"],
                             used_quantity=_string(used), used_basis=_string(cost),
                             remaining_quantity=_string(remaining),
                             remaining_basis=_string(remaining * Decimal(event["unit_price"])),
                             source_ref=event["source_ref"], price_source=event["price_source"]))
    return rows


def demo_scenarios(options):
    """Evaluate named alternatives independently against the same fictional events."""
    if not 1 <= len(options) <= 32:
        raise ValueError("Supply between one and 32 scenarios.")
    seen, rows = set(), []
    for label, gains, income in options:
        name = _text(label, "scenario name", 80).strip()
        if name.casefold() in seen:
            raise ValueError("Choose a different name for each scenario.")
        seen.add(name.casefold())
        case = demo_case()
        case["declared"] = {"realized_gains": gains, "income": income}
        result = reconcile(case)
        if result["status"] != "illustrative":
            raise ValueError(name + " - " + ", ".join(result["issues"]))
        differences = result["differences"]
        rows.append(dict(name=name, declared=result["declared"], differences=differences,
                         matches={key: Decimal(value) == 0 for key, value in differences.items()}))
    return dict(dataset="synthetic", currency=case["currency"], case_id=case["case_id"],
                reconstructed=result["totals"], scenarios=rows, limitations=result["limitations"])


def _inventory(lots):
    """Totals in the single asset used by the fictional ledger."""
    with localcontext() as context:
        context.prec = 110
        quantity = basis = Decimal(0)
        for lot in lots:
            amount = Decimal(lot["remaining_quantity"])
            quantity += amount
            basis += amount * Decimal(lot["unit_basis"])
    return dict(quantity=_string(quantity), basis=_string(basis), lots=lots)


def _illustration(case):
    result = reconcile(case)
    if result["status"] != "illustrative":
        raise ValueError(", ".join(result["issues"]))
    return result


def demo_prices(overrides, *, attribute=False):
    """Keep the observed and hypothetical price sources distinct."""
    case = demo_case()
    original = _illustration(case)
    events = {event["id"]: event for event in case["events"]}
    if not overrides:
        raise ValueError("Supply at least one price.")
    changes = {}
    for ident, price in overrides:
        if ident not in events or ident in changes:
            raise ValueError("Choose each sample event ID only once.")
        if _number(price, "unit price") < 0:
            raise ValueError("A unit price cannot be negative.")
        event = events[ident]
        changes[ident] = dict(event_id=ident, original_price=event["unit_price"],
                              original_price_source=event["price_source"], hypothetical_price=price)
        event.update(unit_price=price, price_source="hypothetical://price/" + ident)
    revised = _illustration(case)

    def summary(report):
        return dict(totals=report["totals"], inventory=_inventory(report["lots"]),
                    disposals=report["disposals"], income_events=report["income_events"])

    report = dict(dataset="synthetic", case_id=case["case_id"], currency=case["currency"],
                  hypothetical=True, changes=list(changes.values()), original=summary(original),
                  revised=summary(revised), limitations=revised["limitations"])
    if attribute:
        def values(snapshot):
            return {**snapshot["totals"], "closing_basis": snapshot["inventory"]["basis"]}

        baseline = values(report["original"])

        def difference(snapshot):
            return {key: _string(Decimal(amount) - Decimal(baseline[key]))
                    for key, amount in values(snapshot).items()}

        # Price changes do not affect FIFO quantities. Replay each assumption
        # in isolation to expose offsetting effects in the combined result.
        with localcontext() as context:
            context.prec = 110
            rows = []
            for change in changes.values():
                ident = change["event_id"]
                single = demo_prices([(ident, change["hypothetical_price"])])
                rows.append(dict(event_id=ident, delta=difference(single["revised"])))
            report["attribution"] = dict(individual=rows, combined=difference(report["revised"]))
    return report


def demo_period(start, end):
    """Replay earlier disposals to carry the correct FIFO lots into an inclusive window."""
    case = demo_case()
    first, last = _day(start, "start"), _day(end, "end")
    if not case["period"]["start"] <= start <= end <= case["period"]["end"]:
        raise ValueError("Choose ordered dates within the sample year.")
    events = [(event, _instant(event["timestamp"], "event date").date())
              for event in case["events"]]
    period = dict(start=start, end=end)
    scoped = dict(case, period=period)
    opening = _illustration(dict(scoped, events=[e for e, day in events if day < first]))
    closing = _illustration(dict(scoped, events=[e for e, day in events if day <= last]))
    return dict(dataset="synthetic", case_id=case["case_id"], currency=case["currency"],
                period=period, opening=_inventory(opening["lots"]), closing=_inventory(closing["lots"]),
                totals=closing["totals"], disposals=closing["disposals"],
                income_events=closing["income_events"], limitations=closing["limitations"])


def demo_monthly():
    """Reconcile the fictional year's quantity and basis including inactive months."""
    case = demo_case()
    year = _day(case["period"]["start"], "start").year
    rows = []
    with localcontext() as context:
        context.prec = 110
        for month in range(1, 13):
            first = date(year, month, 1)
            last = date(year, month, monthrange(year, month)[1])
            result = demo_period(first.isoformat(), last.isoformat())
            acquired = acquired_basis = disposed = Decimal(0)
            for event in case["events"]:
                if not first <= _instant(event["timestamp"], "event date").date() <= last:
                    continue
                quantity = Decimal(event["quantity"])
                if event["kind"] == "disposal":
                    disposed += quantity
                else:
                    acquired += quantity
                    acquired_basis += quantity * Decimal(event["unit_price"])
            released = sum((Decimal(d["basis"]) for d in result["disposals"]), Decimal(0))
            opening, closing = (dict(quantity=result[key]["quantity"], basis=result[key]["basis"])
                                for key in ("opening", "closing"))
            if (Decimal(opening["quantity"]) + acquired - disposed != Decimal(closing["quantity"])
                    or Decimal(opening["basis"]) + acquired_basis - released != Decimal(closing["basis"])
                    or (rows and rows[-1]["closing"] != opening)):
                raise ValueError("Monthly inventory does not reconcile.")
            rows.append(dict(period=result["period"], opening=opening, closing=closing,
                             added=dict(quantity=_string(acquired), basis=_string(acquired_basis)),
                             removed=dict(quantity=_string(disposed), basis=_string(released)),
                             totals=result["totals"]))
    return dict(dataset="synthetic", case_id=case["case_id"], currency=case["currency"],
                months=rows, limitations=result["limitations"])


def demo_sale(timestamp, quantity, unit_price):
    """Replay one additional fictional sale, ordered after any same-time source row."""
    case = demo_case()
    when = _instant(timestamp, "sale timestamp")
    if not case["period"]["start"] <= when.date().isoformat() <= case["period"]["end"]:
        raise ValueError("Choose a sale within the fictional year.")
    event = dict(id="extra-sale", kind="disposal", timestamp=timestamp,
                 asset=case["events"][0]["asset"], quantity=quantity, unit_price=unit_price,
                 source_ref="hypothetical://ledger/extra-sale", price_source="hypothetical://prices/extra-sale")
    case["events"].append(event)
    report = _illustration(case)
    sale = next(row for row in report["disposals"] if row["event_id"] == event["id"])
    return dict(dataset="synthetic", hypothetical=True, case_id=case["case_id"], currency=case["currency"],
                event=event, sale=sale, totals=report["totals"], closing=_inventory(report["lots"]),
                limitations=report["limitations"])


def demo_omissions(identifiers):
    """Separate the earliest missing quantity from any financial reconstruction."""
    case = demo_case()
    known = {event["id"] for event in case["events"]}
    if not identifiers or len(set(identifiers)) != len(identifiers) or not set(identifiers) <= known:
        raise ValueError("Choose one or more distinct sample event IDs.")
    case["events"] = [e for e in case["events"] if e["id"] not in identifiers]
    result = dict(dataset="synthetic", hypothetical=True, case_id=case["case_id"], currency=case["currency"],
                  omitted=list(identifiers), status="blocked", shortfall=None,
                  totals=None, closing=None, limitations=list(LIMITATIONS))
    balances = defaultdict(Decimal)
    with localcontext() as context:
        context.prec = 110
        for event in sorted(case["events"], key=lambda e: _instant(e["timestamp"], "timestamp")):
            asset, amount = event["asset"], Decimal(event["quantity"])
            available = balances[asset]
            if event["kind"] == "disposal" and amount > available:
                result["shortfall"] = dict(event_id=event["id"], asset=asset, required=_string(amount),
                                           available=_string(available), missing=_string(amount - available))
                return result
            balances[asset] += -amount if event["kind"] == "disposal" else amount
    report = _illustration(case)
    result.update(status=report["status"], totals=report["totals"], closing=_inventory(report["lots"]))
    return result


def main(argv=None):
    import argparse
    import csv
    import sys

    parser = argparse.ArgumentParser(description="Review the bundled fictional FIFO example offline.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--lots", action="store_true", help="Write a CSV of used and remaining basis by lot.")
    mode.add_argument("--scenario", action="append", nargs=3, metavar=("NAME", "GAINS", "INCOME"),
                      help="Compare declared decimal amounts in USD. Repeat for up to 32 alternatives.")
    mode.add_argument("--price", action="append", nargs=2, metavar=("EVENT", "USD"),
                      help="Model a hypothetical unit price for a sample event. Repeat for different IDs.")
    mode.add_argument("--period", nargs=2, metavar=("START", "END"),
                      help="Show opening and closing lots and activity for inclusive UTC dates in 2026.")
    mode.add_argument("--monthly", action="store_true", help="Reconcile inventory and basis for every sample month.")
    parser.add_argument("--attribute", action="store_true",
                        help="With --price, isolate each assumption's effect on gains, income and closing basis.")
    mode.add_argument("--sale", nargs=3, metavar=("UTC", "QUANTITY", "USD"),
                      help="Model an additional fictional disposal and inspect the matched lots.")
    mode.add_argument("--omit", action="append", metavar="EVENT",
                      help="Remove a sample source and locate missing inventory. Repeat for distinct IDs.")
    args = parser.parse_args(argv)
    if args.attribute and not args.price:
        parser.error("--attribute requires --price")
    try:
        if args.lots:
            rows = demo_lots()
            writer = csv.DictWriter(sys.stdout, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        elif args.sale:
            print(json.dumps(demo_sale(*args.sale), indent=2))
        elif args.omit:
            print(json.dumps(demo_omissions(args.omit), indent=2))
        elif args.price:
            print(json.dumps(demo_prices(args.price, attribute=args.attribute), indent=2))
        elif args.monthly:
            print(json.dumps(demo_monthly(), indent=2))
        elif args.period:
            print(json.dumps(demo_period(*args.period), indent=2))
        else:
            print(json.dumps(demo_scenarios(args.scenario), indent=2))
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
