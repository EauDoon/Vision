"""Human-readable comparison of verified sender amendment branches."""
from amendment_report import _action
from handoff_review import _display


def render_text(report):
    lines = ["Vision amendment comparison", "Relationship · " + report["relation"],
             f'Last shared revision · {report["shared_revisions"]} · {report["shared_head_sha256"]}',
             "Left head · " + report["left_head_sha256"], "Right head · " + report["right_head_sha256"]]
    if "triage" in report:
        for key, label in (("state", "Open versus complete"), ("judgment", "Different judgment"),
                           ("reason", "Reason only"), ("same", "Same final action")):
            numbers = report["triage"][key]
            lines.append(label + " · " + (", ".join(f"Q{n}" for n in numbers) or "none"))
    for row in report["questions"]:
        lines.extend(("", f'Original Q{row["number"]}', "Shared action · " + _action(row["shared_action"])))
        for side in ("left", "right"):
            lines.append(side.title() + " final action · " + _action(row[side + "_action"]))
            for change in row[side]:
                lines.append(f'  Revision {change["revision"]} · {_display(change["author"])} · '
                             f'{_display(change["because"])} · {_action(change["action"])}')
    if not report["questions"]:
        lines.append("No changes after the common revision.")
    lines.extend(("", "Author labels are self-declared. Reviewers decide which account to retain."))
    return "\n".join(lines) + "\n"
