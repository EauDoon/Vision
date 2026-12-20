"""Inspect a correction lineage in original question order."""
from handoff_review import _display


def _action(action):
    state = action.get("state", "open")
    return f'{action["action"]} / {state} · {_display(action["reason"])}'


def render_text(report):
    if report["schema"] == "vision/sample-amendment-backlog@1":
        def show(values):
            return ", ".join(f"Q{i}" for i in values) or "none"
        lines = ["Fictional review backlog", report["scope"],
                 "History head · " + report["source"]["head_sha256"]]
        for step in report["steps"]:
            lines.append(f'Revision {step["number"]} · Open {show(step["open"])} · '
                         f'Completed {show(step["completed"])} · Reopened {show(step["reopened"])}')
        lines.append("Continuously open · " + show(report["continuously_open"]))
        lines.append("Currently reopened · " + show(report["reopened_now"]))
        return "\n".join(lines) + "\n"
    source = report["source"]
    lines = [
        "Vision sender corrections",
        "Archived final author (self-declared) · " + _display(report["base_author"]),
        "Current snapshot author (self-declared) · " + _display(report["author"]),
        "Base archive SHA-256 · " + source["base_archive_sha256"],
        "Archived final SHA-256 · " + source["base_resolution_sha256"],
        "Verified revision head SHA-256 · " + report["head_sha256"],
        "Current final SHA-256 · " + source["resolution_sha256"],
    ]
    for revision in report["revisions"]:
        lines.extend(("", f'Revision {revision["number"]} · {_display(revision["author"])}',
                      "Reason for correction · " + _display(revision["because"]),
                      "Parent · " + revision["parent_sha256"], "Revision · " + revision["sha256"]))
        for change in revision["changes"]:
            lines.extend((f'Original Q{change["number"]}', "  Before · " + _action(change["old"]),
                          "  After  · " + _action(change["new"])))
    lines.extend(("", "Effective review by original question"))
    for key, label in (("open", "Open"), ("complete", "Marked complete"), ("prior_retained", "Prior finding retained")):
        numbers = report["current_queues"][key]
        lines.append(label + " · " + (", ".join(f"Q{n}" for n in numbers) or "none"))
    for row in report["questions"]:
        revision = row["last_changed_revision"]
        origin = ("earlier decision" if revision is None else
                  "archived final" if revision == 0 else f"revision {revision}")
        lines.extend(("", f'Original Q{row["number"]} · {_display(row["question"])}',
                      f'{row["sender_state"]} · {_display(row["last_changed_by"])} · {origin}'))
        selected = row["resolution"]
        lines.append("Effective disposition · " + _action(selected) if selected else
                     "Earlier reason · " + _display(row["decision"]["reason"]))
    return "\n".join([*lines, "", *report["limits"]]) + "\n"
