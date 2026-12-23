"""Replay sparse amendments against an intact resolution archive; export standard complete resolutions."""
import copy
import hashlib

from followup_resolution import _action, build_resolution, verify_resolution
from handoff_packet import MAX_QUESTIONS, _bounded_read, _checksum, _fields, _parse, _text
from resolution_archive import unpack_verified
from store import digest, encode

SCHEMA = "vision/resolution-amendments@1"
MAX_REVISIONS = 32
MAX_HISTORY_BYTES = 2 * 1024 * 1024
INTEGRITY = ("Each revision binds an unsigned actor label and reason to the archive bytes, parent head and both "
             "resolution snapshots. A trusted external head can distinguish the expected branch from a valid "
             "sibling or earlier prefix. A checksum alone cannot authenticate an author or establish the latest head.")


def open_base(archive_bytes):
    """Check the entire archive once. No source database or unpack directory is required."""
    _, _, reconciliation, final = unpack_verified(archive_bytes)
    return dict(archive_sha256=hashlib.sha256(archive_bytes).hexdigest(), reconciliation=reconciliation, final=final)


def _seal(body):
    return {**body, "sha256": digest(body)}


def _check_seal(obj, label):
    if _checksum(obj["sha256"]) != digest({k:v for k,v in obj.items() if k != "sha256"}):
        raise ValueError(f"{label} checksum mismatch.")


def _pin(value, head, *, required):
    if value is None and not required:
        return
    if type(value) is not str or _checksum(value.lower()) != head:
        raise ValueError("Expected head SHA-256 does not match this amendment history.")


def _inputs(action):
    keys = ("number","action","state","reason") if action["action"] == "accept" else ("number","action","reason")
    return {k:action[k] for k in keys}


def _changes(actions, *, require_sorted):
    if type(actions) is not list or not 1 <= len(actions) <= MAX_QUESTIONS:
        raise ValueError("Supply 1 to 12 changed actions per revision.")
    numbered = {}
    for action in actions:
        _action(action, bound=False)
        number = action["number"]
        if number in numbered:
            raise ValueError("Repeated original question number within a revision.")
        numbered[number] = _inputs(action)
    if require_sorted and list(numbered) != sorted(numbered):
        raise ValueError("Stored changes must be in original question order.")
    return [numbered[n] for n in sorted(numbered)]


def _validate(history):
    _fields(history, {"schema","base_archive_sha256","base_resolution_sha256","integrity","revisions",
                      "head_sha256","sha256"}, "amendment history")
    if history["schema"] != SCHEMA or history["integrity"] != INTEGRITY:
        raise ValueError("Unsupported amendment schema or integrity statement.")
    archive_hash = _checksum(history["base_archive_sha256"])
    head = snapshot = _checksum(history["base_resolution_sha256"])
    revisions = history["revisions"]
    if type(revisions) is not list or not 1 <= len(revisions) <= MAX_REVISIONS:
        raise ValueError("An amendment history contains 1 to 32 revisions.")
    for number, step in enumerate(revisions, 1):
        _fields(step, {"number","base_archive_sha256","parent_sha256","before_resolution_sha256",
                       "after_resolution_sha256","author","because","actions","sha256"}, "revision")
        if type(step["number"]) is not int or step["number"] != number:
            raise ValueError("Revisions must be consecutive and ordered.")
        if (step["base_archive_sha256"] != archive_hash or step["parent_sha256"] != head
                or step["before_resolution_sha256"] != snapshot):
            raise ValueError("Broken archive, parent or before-snapshot binding.")
        _text(step["author"], "Revision author", 120)
        _text(step["because"], "Revision reason", 1000)
        _changes(step["actions"], require_sorted=True)
        snapshot = _checksum(step["after_resolution_sha256"])
        _check_seal(step, "Revision")
        head = step["sha256"]
    if history["head_sha256"] != head:
        raise ValueError("History head differs from the last revision.")
    # The production writer emits compact UTF-8 JSON and one newline.
    if len(encode(history).encode("utf-8")) + 1 > MAX_HISTORY_BYTES:
        raise ValueError("Amendment history exceeds the 2 MiB file limit.")
    _check_seal(history,"History")


def read_history_file(path):
    """Return one bounded file snapshot and the history parsed from those exact bytes."""
    raw = _bounded_read(path, MAX_HISTORY_BYTES, "Amendment history")
    history = _parse(raw, max_items=4096)
    _validate(history)
    return raw, history


def read_history(path):
    return read_history_file(path)[1]


def _replace(base, current, author, actions):
    full = {a["number"]:_inputs(a) for a in current["actions"]}
    changed = []
    for item in actions:
        # Match released CLI wire order even if the history or base final was reformatted.
        new = _inputs(item)
        number = new["number"]
        if number not in full:
            raise ValueError("Only original questions with a follow-up resolution can be amended.")
        old = full[number]
        if old == new:
            raise ValueError(f"Original question {number} has an unchanged action, state and reason.")
        changed.append(dict(number=number, old=old, new=new))
        full[number] = new
    # Reuse the legacy producer: each complete snapshot is re-bound to all original question and return evidence.
    return build_resolution(base["reconciliation"], author, list(full.values())), changed


def _replay(base, history, expected_head=None, *, snapshots=None):
    initial = base["final"]
    current = previous = initial
    head = initial["sha256"]
    timeline, attribution = [], {}
    if history is not None:
        _validate(history)
        if history["base_archive_sha256"] != base["archive_sha256"] or history["base_resolution_sha256"] != head:
            raise ValueError("History belongs to a different archive or initial resolution.")
        _pin(expected_head, history["head_sha256"], required=False)
        for step in history["revisions"]:
            if step["before_resolution_sha256"] != current["sha256"] or step["parent_sha256"] != head:
                raise ValueError("Revision does not follow the reconstructed prior snapshot.")
            previous = current
            current, changes = _replace(base, previous, step["author"], step["actions"])
            if step["after_resolution_sha256"] != current["sha256"]:
                raise ValueError("Revision after-snapshot does not match its evidence-bound changes.")
            if snapshots is not None:
                snapshots.append(current)
            head = step["sha256"]
            timeline.append({**{k:v for k,v in step.items() if k not in ("actions","base_archive_sha256")},
                             "changes": changes})
            for change in changes:
                attribution[change["number"]] = (step["author"], step["number"])
    else:
        _pin(expected_head,head,required=False)
    return current, previous, head, timeline, attribution


def append(base, history_or_None, expected_head, author, because, actions):
    """Append to the pinned parent, leaving the base and input history unchanged."""
    _text(author, "Revision author", 120)
    _text(because, "Revision reason", 1000)
    if expected_head is None:
        raise ValueError("Appending requires the expected parent head.")
    current, _, parent, _, _ = _replay(base, history_or_None, expected_head)
    prior = history_or_None["revisions"] if history_or_None is not None else []
    if len(prior) >= MAX_REVISIONS:
        raise ValueError("An amendment history cannot exceed 32 revisions.")
    normalized = _changes(actions, require_sorted=False)
    updated, _ = _replace(base, current, author, normalized)
    step = _seal(dict(number=len(prior)+1, base_archive_sha256=base["archive_sha256"],parent_sha256=parent,
                      before_resolution_sha256=current["sha256"], after_resolution_sha256=updated["sha256"],
                      author=author, because=because, actions=normalized))
    result = _seal(dict(schema=SCHEMA, base_archive_sha256=base["archive_sha256"],
                        base_resolution_sha256=base["final"]["sha256"], integrity=INTEGRITY,
                        revisions=[*copy.deepcopy(prior),step], head_sha256=step["sha256"]))
    _validate(result)
    return result


def snapshot_at(base, history, number, expected_head=None):
    """Validate the entire correction chain before returning any historical snapshot."""
    if base["reconciliation"]["watch"]["source"] != "synthetic":
        raise ValueError("Choose a fictional watch exchange.")
    snapshots = [base["final"]]
    _replay(base, history, expected_head, snapshots=snapshots)
    if type(number) is not int or not 0 <= number < len(snapshots):
        raise ValueError(f"Choose a revision from 0 through {len(snapshots) - 1}.")
    return snapshots[number]


def backlog(report):
    """Follow question state across a single verified amendment history."""
    pending = set(report["base_queues"]["open"])
    continuous = pending.copy()
    steps = [dict(number=0, open=sorted(pending), completed=[], reopened=[])]
    for revision in report["revisions"]:
        before = pending.copy()
        for change in revision["changes"]:
            number = change["number"]
            if change["new"].get("state", "open") == "complete":
                pending.discard(number)
            else:
                pending.add(number)
        continuous.intersection_update(pending)
        steps.append(dict(number=revision["number"], open=sorted(pending),
                          completed=sorted(before - pending), reopened=sorted(pending - before)))
    if sorted(pending) != report["current_queues"]["open"]:
        raise ValueError("Backlog disagrees with the final resolution.")
    return dict(schema="vision/sample-amendment-backlog@1", source=report["source"], steps=steps,
                continuously_open=sorted(continuous), reopened_now=sorted(pending - continuous),
                scope="Original question numbers in revision order. Retained findings are outside the open queue.")


def inspect(base, history, expected_head=None):
    """Rebuild effective actions and attribution; return the report and independently usable V2.7 snapshot."""
    current, previous, head, timeline, attribution = _replay(base,history,expected_head)
    reconciliation, initial = base["reconciliation"], base["final"]
    effective = verify_resolution(reconciliation,current)
    base_report = verify_resolution(reconciliation,initial) if timeline else effective
    if len(timeline) < 2:
        previous_report = base_report
    else:
        previous_report = verify_resolution(reconciliation,previous)
    questions = []
    for row in effective["questions"]:
        if row["resolution"] is None:
            actor, revision = reconciliation["author"], None
        else:
            actor, revision = attribution.get(row["number"], (initial["author"], 0))
        questions.append({**row, "last_changed_by":actor, "last_changed_revision":revision})
    source = {**effective["source"], "base_archive_sha256":base["archive_sha256"],
              "base_resolution_sha256":initial["sha256"], "head_sha256":head,
              "history_sha256":history["sha256"] if history is not None else None}
    report = dict(schema="vision/resolution-amendment-report@1",author=current["author"],base_author=initial["author"],
                  source=source,head_sha256=head,revision_count=len(timeline),base_queues=base_report["queues"],
                  previous_queues=previous_report["queues"],current_queues=effective["queues"],
                  counts=effective["counts"],questions=questions,revisions=timeline,final_resolution=current,
                  limits=[INTEGRITY, "The exported snapshot names the latest assembler. Per-question attribution "
                          "records the last action change; carried-forward rows keep their earlier authors."])
    return report, current



def receive(base, local, incoming, *, local_head=None, incoming_head=None):
    """Verify both accounts against the archive and accept only a continuation of local."""
    _replay(base, local, local_head)
    _replay(base, incoming, incoming_head)
    before = local["revisions"]
    after = incoming["revisions"]
    common_head = base["final"]["sha256"]
    for previous, received in zip(before, after):
        if previous["sha256"] != received["sha256"]:
            raise ValueError(f"Histories diverge at revision {previous['number']}. Last shared head: {common_head}.")
        common_head = previous["sha256"]
    if len(after) < len(before):
        raise ValueError(f"Incoming history ends at revision {len(after)}; local history already has {len(before)}.")
    return len(after) - len(before)


def compare(base, left, right, left_head=None, right_head=None):
    """Describe verified changes since the last common revision, including changes later undone."""
    left_final, _, left_tip, left_steps, _ = _replay(base, left, left_head)
    right_final, _, right_tip, right_steps, _ = _replay(base, right, right_head)
    shared = 0
    for first, second in zip(left_steps, right_steps):
        if first["sha256"] != second["sha256"]:
            break
        shared += 1
    rows = {}
    for side, steps in (("left", left_steps), ("right", right_steps)):
        for step in steps[shared:]:
            for change in step["changes"]:
                number = change["number"]
                row = rows.setdefault(number, dict(number=number, shared_action=change["old"], left=[], right=[]))
                row[side].append(dict(revision=step["number"], author=step["author"], because=step["because"],
                                      head_sha256=step["sha256"], action=change["new"]))
    for row in rows.values():
        for side in ("left", "right"):
            changes = row[side]
            row[side + "_action"] = changes[-1]["action"] if changes else row["shared_action"]
        row["same_final_action"] = row["left_action"] == row["right_action"]
    if shared == len(left_steps) == len(right_steps):
        relation = "identical"
    elif shared == len(left_steps):
        relation = "right_extends_left"
    elif shared == len(right_steps):
        relation = "left_extends_right"
    else:
        relation = "diverged"
    return dict(schema="vision/amendment-comparison@1", relation=relation,
                base_archive_sha256=base["archive_sha256"], shared_revisions=shared,
                shared_head_sha256=left_steps[shared-1]["sha256"] if shared else base["final"]["sha256"],
                left_head_sha256=left_tip, right_head_sha256=right_tip,
                left_final_sha256=left_final["sha256"], right_final_sha256=right_final["sha256"],
                questions=[rows[n] for n in sorted(rows)])


def triage(comparison):
    """Group final differences by effect while preserving the full comparison."""
    queues = {k: [] for k in ("state", "judgment", "reason", "same")}
    for row in comparison["questions"]:
        left, right = row["left_action"], row["right_action"]
        # Only accepted comparisons carry an explicit state. The other actions stay open.
        if left.get("state", "open") != right.get("state", "open"):
            key = "state"
        elif left["action"] != right["action"]:
            key = "judgment"
        elif left["reason"] != right["reason"]:
            key = "reason"
        else:
            key = "same"
        queues[key].append(row["number"])
    return {**comparison, "schema": "vision/amendment-triage@1", "triage": queues}
