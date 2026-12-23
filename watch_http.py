"""Loopback HTTP routes for bounded watch collection and case review."""
import re
from urllib.parse import parse_qs


def fields(data, *expected):
    if set(data) != set(expected):
        raise ValueError("Expected fields: " + ", ".join(expected))
    return [data[key] for key in expected]


def identifier(value):
    if not re.fullmatch(r"[1-9][0-9]{0,15}", value):
        raise ValueError("Choose a positive record ID.")
    return int(value)


def handle(handler, path, query, write):
    """Called after the existing loopback Host and write-origin checks."""
    collection, cases = handler.server.collection, handler.server.investigations
    parts = path.removeprefix("/api/watch/").split("/")
    action, *rest = parts
    if query and (write or action not in {"replay", "inbox", "cases", "explain"}):
        raise ValueError("Unexpected query parameters.")
    if write:
        data = handler.payload()
        if rest:
            return handler.json(404, {"error": "Watch operation not found."})
        commands = {
            "create": (collection.create_watch, ("name", "source", "address", "start", "end")),
            "rename": (collection.rename, ("watch_id", "name")),
            "archive": (collection.set_archived, ("watch_id", "archived")),
            "advance": (collection.run, ("watch_id",)),
            "schedule": (collection.schedule, ("watch_id", "interval_seconds")),
            "rule": (cases.create_rule, ("watch_id", "name", "direction", "asset", "min_raw")),
            "copy-rules": (cases.copy_rules, ("watch_id", "source_id")),
            "rule-state": (cases.set_rule, ("rule_id", "enabled")),
            "preview": (cases.preview, ("watch_id", "direction", "asset", "min_raw")),
            "compare-rule": (cases.compare_rule, ("watch_id", "rule_id", "direction", "asset", "min_raw")),
            "replace-rule": (cases.replace_rule, ("watch_id", "rule_id", "direction", "asset", "min_raw",
                                                  "name", "revision")),
            "evaluate-rule": (cases.evaluate_rule, ("watch_id", "rule_id")),
            "evaluate": (cases.evaluate, ("watch_id",)),
            "triage": (cases.triage, ("alert_id", "status")),
            "triage-many": (cases.triage_many, ("watch_id", "alert_ids", "status")),
            "open-many": (cases.open_many, ("watch_id", "alert_ids", "title")),
            "open": (cases.open_case, ("alert_id", "title")),
            "attach-many": (cases.attach_many, ("case_id", "alert_ids")),
            "attach": (cases.attach, ("case_id", "alert_id")),
            "note": (cases.note, ("case_id", "text")),
            "case-state": (cases.set_case, ("case_id", "status")),
        }
        if action in commands:
            method, names = commands[action]
            args = fields(data, *names)
            if any(key.endswith("_id") and (type(val) is not int or not 1 <= val <= 2**53-1)
                   for key, val in zip(names, args)):
                raise ValueError("Choose an existing positive record ID.")
            result = method(*args)
            return handler.json(201 if action in {"create", "rule", "open", "open-many", "note"} else 200, result)
    elif action == "pending-evaluations" and not rest:
        return handler.json(200, cases.pending_evaluations())
    elif action == "workload" and not rest:
        return handler.json(200, cases.workload())
    elif action == "list" and not rest:
        return handler.json(200, collection.watches())
    elif len(rest) == 1:
        number = identifier(rest[0])
        reads = {"overview": collection.overview, "rules": cases.rules,
                 "case": cases.detail, "rule-coverage": cases.rule_coverage, "rule-map": cases.rule_map}
        if action in reads:
            return handler.json(200, reads[action](number))
        if action == "export":
            return handler.json(200, cases.export(number), f"vision-investigation-{number}.json")
        # Strict parsing rejects an empty query on Python 3.10.
        params = parse_qs(query, keep_blank_values=True, strict_parsing=bool(query), max_num_fields=6)
        if any(len(values) != 1 for values in params.values()):
            raise ValueError("Specify each filter once.")
        if action == "explain":
            if set(params) != {"event"} or not params["event"][0]:
                raise ValueError("Choose one saved event.")
            return handler.json(200, cases.explain_event(number, params["event"][0]))
        if action in {"inbox", "cases"}:
            allowed = {"before", "status", "event", "rule"} | ({"group", "linked"} if action == "inbox" else {"q", "context"})
            if set(params) - allowed:
                raise ValueError("Unexpected list filter.")
            before = identifier(params["before"][0]) if "before" in params else None
            status = params.get("status", [None])[0]
            rule = identifier(params["rule"][0]) if "rule" in params else None
            if action == "inbox":
                if "group" in params and params["group"] != ["event"]:
                    raise ValueError("Group alerts by event.")
                rows = cases.inbox(number, status, before_id=before, rule_id=rule, grouped="group" in params,
                                   linked=params.get("linked", [None])[0], event=params.get("event", [None])[0])
            else:
                if "context" in params and params["context"] != ["yes"]:
                    raise ValueError("Choose context=yes to see matching notes.")
                rows = cases.cases(number, before_id=before, status=status, rule_id=rule, q=params.get("q", [None])[0],
                                   event=params.get("event", [None])[0], context="context" in params)
            return handler.json(200, rows)
        if action == "replay":
            start, end = fields(params, "start", "end")
            bounds = [start[0], end[0]]
            if any(not re.fullmatch(r"[0-9]{1,16}", bound) for bound in bounds):
                raise ValueError("Choose integer block heights.")
            return handler.json(200, collection.replay(number, *map(int, bounds)))
    return handler.json(404, {"error": "Watch operation not found."})
