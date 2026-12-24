"""Compare two verified local Vision case exports without opening an index or contacting a provider."""
from collections import defaultdict
from dataclasses import dataclass

from store import digest
from watch_cases import _flows, _triage_queue, verify

SCHEMA = "vision/watch-case-comparison@1"
LIMITS = [
    "Checksums and matching local identifiers do not establish a common database, author, or time of export.",
    "Forward and reverse describe compatibility with append-only records in the supplied order.",
    "Coverage counts all supported observations in this bounded watch. Attachments contain only events linked to this case.",
    "History and triage tails start after the longest shared prefix. Local output can contain case notes.",
]


def _ranges(heights):
    ranges = []
    for h in sorted(heights):
        if ranges and ranges[-1][1] + 1 == h:
            ranges[-1][1] = h
        else:
            ranges.append([h, h])
    return ranges


def _expand(ranges):
    # The packet verifier checks each pair against the 128-block watch limit first.
    return {h for start, end in ranges for h in range(start, end + 1)}


@dataclass
class Snapshot:
    case: dict
    header: dict
    alerts: dict
    rules: dict
    events: dict
    block_witnesses: dict
    triage_owners: dict
    observed: set
    empty: set

    @classmethod
    def from_packet(cls, packet):
        checksum = verify(packet)
        case = packet["case"]
        watch, coverage = case["watch"], case["coverage"]
        alerts = {a["id"]:a for a in case["alerts"]}
        rules = {a["rule_id"]:a["rule"] for a in case["alerts"]}
        events = {a["event_id"]:(a["evidence_sha256"], a["block_number"]) for a in case["alerts"]}
        block_witnesses = {a["block_number"]:digest(a["evidence"]["witness"]) for a in case["alerts"]}
        owners = {r["id"]:a["id"] for a in case["alerts"] for r in a["triage"]}
        scope = {k:watch[k] for k in ("source", "address", "start", "end")}
        scope.update(address=watch["address"].lower(), watch_id=watch["id"], case_id=case["id"],
                     case_created_at=case["created_at"], opening_sha256=digest(case["history"][0]))
        observed, empty = _expand(coverage["observed_ranges"]), _expand(coverage["empty_ranges"])
        counts = dict(observed_blocks=len(observed), unobserved_blocks=coverage["requested_blocks"]-len(observed),
                      observed_events=coverage["event_count"], attached_alerts=len(alerts), attached_unique_events=len(events),
                      history_entries=len(case["history"]))
        header = dict(sha256=checksum, scope=scope, counts=counts, status=case["status"],
                      case_title=case["title"], watch_name=watch["name"])
        return cls(case, header, alerts, rules, events, block_witnesses, owners, observed, empty)


def _read(packet, side):
    try:
        return Snapshot.from_packet(packet)
    except (ValueError, TypeError, KeyError, IndexError, RecursionError, OverflowError, AttributeError) as exc:
        raise ValueError(f"Invalid {side} case packet: {exc}") from None


def _history_row(row):
    summary = {"id":row["id"], "action":row["action"], "at":row["at"], "alert_id":row["alert_id"], "sha256":digest(row)}
    if row["action"] == "note":
        summary["text"] = row["text"]
    return summary


def _triage_row(row):
    return {**row, "sha256":digest(row)}


def _tail(left, right, summarize):
    prefix = 0
    for a, b in zip(left, right):
        if a != b:
            break
        prefix += 1
    return dict(common_prefix=prefix, before_only=[summarize(r) for r in left[prefix:]],
                after_only=[summarize(r) for r in right[prefix:]])


def _attachment(alert):
    item = {key:alert[key] for key in ("id","rule_id","rule_name","event_id","block_number","direction",
                                        "asset","raw_amount","status","evidence_sha256")}
    item["rule_direction"] = alert["rule"]["direction"]
    item["min_raw"] = alert["rule"]["min_raw"]
    item["rule_sha256"] = digest({k:v for k,v in alert["rule"].items() if k != "enabled"})
    item["triage"] = [_triage_row(row) for row in alert["triage"]]
    return item


def _event_minimum(nonempty_heights, events):
    by_height = defaultdict(int)
    for _, height in events.values():
        by_height[height] += 1
    return sum(max(1, by_height[h]) for h in nonempty_heights)


def _ordered_delta(delta, label, signs, conflicts, record_id=None):
    left, right = delta["before_only"], delta["after_only"]
    if left and right:
        fact = dict(kind=label + "-rewrite", common_prefix=delta["common_prefix"],
                    before=left[0]["sha256"], after=right[0]["sha256"])
        if record_id is not None:
            fact["id"] = record_id
        conflicts.append(fact)
    else:
        if right:
            signs.add("forward")
        if left:
            signs.add("reverse")


def _coverage(before, after, signs, conflicts):
    gained = after.observed - before.observed
    lost = before.observed - after.observed
    gained_empty = after.empty - before.empty
    lost_empty = before.empty - after.empty
    if gained:
        signs.add("forward")
    if lost:
        signs.add("reverse")
    changed = (gained_empty | lost_empty) & before.observed & after.observed
    if changed:
        conflicts.append(dict(kind="observed-block-occupancy-changed", ranges=_ranges(changed)))
    else:
        # Common observed blocks retain their event totals. Exports give aggregates, so use only
        # defensible lower bounds on each region and exact totals where its complement is empty.
        common_heights = (before.observed & after.observed) - before.empty
        common_min = _event_minimum(common_heights, {**before.events, **after.events})
        low, high = common_min, None
        for snapshot, exclusive in ((before, lost), (after, gained)):
            total = snapshot.header["counts"]["observed_events"]
            outside = exclusive - snapshot.empty
            bound = total - _event_minimum(outside, snapshot.events)
            high = bound if high is None else min(high, bound)
            if not outside:
                low = max(low, total)
        if not common_heights:
            high = min(high, 0)
        if low > high:
            conflicts.append(dict(kind="incompatible-observed-event-counts",
                                  before=before.header["counts"]["observed_events"],
                                  after=after.header["counts"]["observed_events"]))
    return dict(observed_gained=_ranges(gained), observed_lost=_ranges(lost),
                empty_gained=_ranges(gained_empty), empty_lost=_ranges(lost_empty))


def _compare_records(before, after, signs, conflicts):
    old, new = set(before.alerts), set(after.alerts)
    added, removed = sorted(new-old), sorted(old-new)
    if added:
        signs.add("forward")
    if removed:
        signs.add("reverse")
    alerts = dict(added_ids=added, removed_ids=removed, added=[_attachment(after.alerts[i]) for i in added],
                  removed=[_attachment(before.alerts[i]) for i in removed], status_changes=[], triage_changes=[])
    triage_high = max(before.triage_owners), max(after.triage_owners)
    for i in sorted(old & new):
        a, b = before.alerts[i], after.alerts[i]
        for k in ("rule_id","event_id","created_at","direction","asset","raw_amount","block_number"):
            if a[k] != b[k]:
                conflicts.append(dict(kind="alert-identity-changed", id=i, field=k, before=a[k], after=b[k]))
        if a["status"] != b["status"]:
            alerts["status_changes"].append(dict(id=i, before=a["status"], after=b["status"]))
        if a["triage"] != b["triage"]:
            change = dict(id=i, **_tail(a["triage"], b["triage"], _triage_row))
            alerts["triage_changes"].append(change)
            _ordered_delta(change, "triage", signs, conflicts, i)
            tail_a, tail_b = change["before_only"], change["after_only"]
            # New attachments may already have an older triage trail. A new transition on
            # an already-attached alert must come after all previously witnessed triage IDs.
            if not tail_a and tail_b and tail_b[0]["id"] <= triage_high[0]:
                conflicts.append(dict(kind="triage-append-before-known-id", id=i,
                                      before=triage_high[0], after=tail_b[0]["id"]))
            if not tail_b and tail_a and tail_a[0]["id"] <= triage_high[1]:
                conflicts.append(dict(kind="triage-append-before-known-id", id=i,
                                      before=tail_a[0]["id"], after=triage_high[1]))
    for i in sorted(before.triage_owners.keys() & after.triage_owners.keys()):
        a, b = before.triage_owners[i], after.triage_owners[i]
        if a != b:
            conflicts.append(dict(kind="triage-id-reassigned", id=i, before=a, after=b))
    for event_id in sorted(before.events.keys() & after.events.keys()):
        a, b = before.events[event_id][0], after.events[event_id][0]
        if a != b:
            conflicts.append(dict(kind="event-witness-changed", id=event_id, before=a, after=b))
    for height in sorted(before.block_witnesses.keys() & after.block_witnesses.keys()):
        a, b = before.block_witnesses[height], after.block_witnesses[height]
        if a != b:
            conflicts.append(dict(kind="block-witness-changed", id=height, before=a, after=b))
    rules = dict(enabled_changes=[])
    for i in sorted(before.rules.keys() & after.rules.keys()):
        a, b = before.rules[i], after.rules[i]
        for k in ("direction", "asset", "min_raw", "created_at", "name"):
            if a[k] != b[k]:
                conflicts.append(dict(kind="rule-definition-changed", id=i, field=k, before=a[k], after=b[k]))
        if a["enabled"] != b["enabled"]:
            rules["enabled_changes"].append(dict(id=i, before=a["enabled"], after=b["enabled"]))
    return alerts, rules


def compare(before, after):
    """Return scope, ordered tails, evidence conflicts and coverage changes in input order."""
    left, right = _read(before, "before"), _read(after, "after")
    scope_a, scope_b = left.header["scope"], right.header["scope"]
    scope_diff = [k for k in scope_a if scope_a[k] != scope_b[k]]
    report = dict(schema=SCHEMA, before=left.header, after=right.header, origin="unproven", limits=list(LIMITS),
                  scope_differences=scope_diff, metadata_changes=[], conflicts=[], coverage=None,
                  history=None, alerts=None, rules=None)
    if scope_diff:
        return dict(report, relationship="different-scope", direction_evidence="none")
    signs, conflicts = set(), report["conflicts"]
    report["coverage"] = _coverage(left, right, signs, conflicts)
    report["history"] = _tail(left.case["history"], right.case["history"], _history_row)
    _ordered_delta(report["history"], "case-history", signs, conflicts)
    report["alerts"], report["rules"] = _compare_records(left, right, signs, conflicts)
    if left.case["watch"]["name"] != right.case["watch"]["name"]:
        report["metadata_changes"].append(dict(field="watch_name", before=left.case["watch"]["name"],
                                              after=right.case["watch"]["name"]))
    if left.case["title"] != right.case["title"]:
        conflicts.append(dict(kind="immutable-case-title-changed", before=left.case["title"], after=right.case["title"]))
    if left.case["coverage"]["limits"] != right.case["coverage"]["limits"]:
        conflicts.append(dict(kind="coverage-definition-changed", before=left.case["coverage"]["limits"],
                              after=right.case["coverage"]["limits"]))
    if len(signs) > 1:
        conflicts.append(dict(kind="mixed-order", directions=sorted(signs)))
    if conflicts:
        return dict(report, relationship="divergent", direction_evidence="conflict")
    if left.header["sha256"] == right.header["sha256"]:
        return dict(report, relationship="identical", direction_evidence="none")
    if signs:
        direction = signs.pop()
        return dict(report, relationship=direction + "-consistent", direction_evidence=direction)
    return dict(report, relationship="order-indeterminate", direction_evidence="undetermined")


def _series_timeline(snapshots):
    """Use positions, never elapsed time. Unlinked assets contribute zero."""
    amounts, queues = zip(*snapshots)
    assets = []
    for asset in sorted(set().union(*amounts)):
        values = [point.get(asset, 0) for point in amounts]
        low, high = min(values), max(values)
        offset = max(range(1, len(values) - 1), key=lambda i: abs(values[i] - values[0]))
        assets.append(dict(asset=asset, minimum=str(low), minimum_file=values.index(low) + 1,
                           maximum=str(high), maximum_file=values.index(high) + 1,
                           interim_delta=str(values[offset] - values[0]), interim_file=offset + 1,
                           endpoint_delta=str(values[-1] - values[0])))
    pending = []
    for event in sorted(set().union(*queues)):
        spans = []
        reasons = []
        for position, queue in enumerate(queues, 1):
            if event not in queue:
                continue
            if not spans or spans[-1][1] != position - 1:
                spans.append([position, position])
            else:
                spans[-1][1] = position
            if spans[-1][0] == position or queue[event] != reasons[-1]["reasons"]:
                reasons.append(dict(file=position, reasons=queue[event]))
        pending.append(dict(event_id=event, spans=spans, reason_history=reasons,
                            every_file=spans == [[1, len(queues)]]))
    return dict(assets=assets, pending=pending)


def compare_series(packets, *, timeline=False):
    """Keep each step visible even when the two endpoints are identical."""
    if not 3 <= len(packets) <= 8:
        raise ValueError("Choose three to eight exports in file order.")
    steps = []
    for index, (left, right) in enumerate(zip(packets, packets[1:]), 1):
        report = compare_impact(left, right)
        steps.append(dict(start=index, end=index + 1, relationship=report["relationship"],
                          conflicts=report["conflicts"], scope_differences=report["scope_differences"],
                          impact=report["impact"]))
    result = dict(schema="vision/watch-case-series@1", limits=list(LIMITS),
                packets=[p["sha256"] for p in packets], steps=steps,
                endpoints=compare(packets[0], packets[-1])["relationship"],
                review_steps=[s["start"] for s in steps if s["relationship"] not in
                              ("identical", "forward-consistent")])

    if timeline:
        result["schema"] = "vision/watch-case-timeline@1"
        result["limits"].append("File positions only. Absence from the queue does not establish resolution.")
        # Two copies can each agree with an intermediate baseline while
        # disagreeing with one another. Do not bridge such a fork.
        incompatible = []
        for i, left in enumerate(packets):
            for j in range(i + 1, len(packets)):
                if j == i + 1:
                    relation = steps[i]["relationship"]
                elif i == 0 and j == len(packets) - 1:
                    relation = result["endpoints"]
                else:
                    relation = compare(left, packets[j])["relationship"]
                if relation in ("different-scope", "divergent"):
                    incompatible.append(dict(start=i + 1, end=j + 1, relationship=relation))
        result["incompatible_pairs"] = incompatible
        result["timeline"] = None if incompatible else _series_timeline([_snapshot(p) for p in packets])
    return result


def compare_branches(base, left, right):
    """Attribute work on baseline alerts only after verifying both extensions."""
    relations = [compare(base, branch)["relationship"] for branch in (left, right)]
    if any(r not in ("identical", "forward-consistent") for r in relations):
        raise ValueError("Each branch must match or extend the supplied baseline.")
    branches = [{a["id"]: a for a in packet["case"]["alerts"]} for packet in (left, right)]
    rows = []
    for alert in sorted(base["case"]["alerts"], key=lambda a: a["id"]):
        first, second = (side[alert["id"]] for side in branches)
        offset = len(alert["triage"])
        a, b = first["triage"][offset:], second["triage"][offset:]
        if not a and not b:
            continue
        if a and b:
            outcome = "same status" if first["status"] == second["status"] else "disagreement"
        else:
            outcome = "left only" if a else "right only"
        rows.append(dict(alert_id=alert["id"], event_id=alert["event_id"], rule_name=alert["rule_name"],
                         initial=alert["status"], left=a, right=b, outcome=outcome))
    return dict(schema="vision/watch-case-branches@1", limits=list(LIMITS),
                scope="Triage changes on baseline alerts only. Later attachments are outside this comparison.",
                base=base["sha256"], left=left["sha256"], right=right["sha256"],
                left_relationship=relations[0], right_relationship=relations[1],
                peer_relationship=compare(left, right)["relationship"], decisions=rows,
                disagreements=[r["alert_id"] for r in rows if r["outcome"] == "disagreement"])


def _snapshot(packet):
    case = packet["case"]
    amounts = {a["asset"]: int(a["net_raw"]) for a in _flows(case)["assets"]}
    tasks = {row["event_id"]: row["reasons"] for row in _triage_queue(case["alerts"])["follow_up"]}
    return amounts, tasks


def compare_impact(before, after):
    """Compare amounts and pending work in file order, independently of case closure."""
    report = compare(before, after)
    report["schema"] = "vision/watch-case-impact@1"
    report["impact"] = None
    if report["relationship"] in ("different-scope", "divergent"):
        return report

    left, prior = _snapshot(before)
    right, current = _snapshot(after)
    flows = [dict(asset=k, before_net=str(left.get(k, 0)), after_net=str(right.get(k, 0)),
                  delta=str(right.get(k, 0) - left.get(k, 0))) for k in sorted(left.keys() | right.keys())]
    tasks = []
    for key in sorted(prior.keys() | current.keys()):
        if key not in prior:
            change = "entered queue"
        elif key not in current:
            change = "left queue"
        elif prior[key] != current[key]:
            change = "reason changed"
        else:
            change = "still pending"
        tasks.append(dict(event_id=key, change=change, before=prior.get(key, []), after=current.get(key, [])))
    report["impact"] = dict(flows=flows, follow_up=tasks)
    report["limits"].append("Linked net changes and queue changes run from left to right. Leaving the queue need not mean resolution.")
    return report
