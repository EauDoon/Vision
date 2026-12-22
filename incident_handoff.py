"""Exchange a read-only incident handoff and check a reviewer's response against its evidence."""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
import sys
import tempfile

from file_output import write_new
from handoff_packet import build, inspect_packet, read_checked, read_source
import handoff_review
from reviewer_response import build_response, check_response, read_response
import reviewer_response_report
from paired_review import compare_returns
import paired_review_report
import decision_record
import decision_report
import followup_reconciliation
import reconciliation_report
import followup_resolution
import resolution_report
import resolution_archive
import resolution_amendments
import amendment_report
import amendment_comparison_report


def restore_inputs(destination, members):
    """Publish the six files together inside an exclusively reserved recipient directory."""
    destination = Path(destination)
    with tempfile.TemporaryDirectory(prefix=".vision-receive-", dir=destination.parent) as scratch:
        staged = Path(scratch) / "inputs"
        staged.mkdir(mode=0o700)
        for name in resolution_archive.ROLE_NAMES:
            with (staged / name).open("xb") as stream:
                stream.write(members[name])
                stream.flush()
                os.fsync(stream.fileno())
        destination.mkdir(mode=0o700)
        try:
            staged.rename(destination / "inputs")
        except BaseException:
            # Only remove our empty reservation. Existing and concurrently created files survive.
            destination.rmdir()
            raise


def _sample_exchange(path):
    members, _, reconciled, final = resolution_archive.unpack_verified(resolution_archive.read_archive(path))
    if reconciled["watch"]["source"] != "synthetic":
        raise ValueError("Choose a fictional watch exchange.")
    return members, followup_resolution.verify_resolution(reconciled, final)


def compare_resolutions(left, right):
    """Compare final judgments with identical upstream evidence in file order."""
    _, a = _sample_exchange(left)
    _, b = _sample_exchange(right)
    def sources(report):
        return {k:v for k,v in report["source"].items() if k != "resolution_sha256"}
    if sources(a) != sources(b):
        raise ValueError("Choose exchanges with the same original evidence, returns and decision.")
    before, after = set(a["queues"]["open"]), set(b["queues"]["open"])
    changes = [dict(number=x["number"], question=x["question"], left=x["resolution"], right=y["resolution"])
               for x, y in zip(a["questions"], b["questions"]) if x["resolution"] != y["resolution"]]
    return dict(schema="vision/sample-resolution-comparison@1", left=a["source"], right=b["source"],
                closed=sorted(before - after), reopened=sorted(after - before), still_open=sorted(before & after),
                retained=b["queues"]["prior_retained"], changes=changes,
                scope="Fictional snapshots in file order. No chronology or shared history is inferred.")


def reissue_open(args):
    members, report = _sample_exchange(args.archive)
    numbers = report["queues"]["open"]
    if args.only:
        selected = [positive_id(n) for n in args.only]
        if len(set(selected)) != len(selected) or not set(selected) <= set(numbers):
            raise ValueError("Choose each open original question at most once.")
        numbers = [n for n in numbers if n in selected]
    if not numbers:
        raise ValueError("No open questions to issue.")
    _, _, source = inspect_packet(json.loads(members["handoff.json"]))
    questions = [dict(alert_id=row["alert_id"], question=row["question"])
                 for row in report["questions"] if row["number"] in numbers]
    resolution = report["source"]["resolution_sha256"]
    brief = dict(title="Open questions from the fictional review", prepared_by=args.by,
                 purpose="Review remaining original questions from resolution " + resolution +
                         " in this order: " + ", ".join(map(str, numbers)), questions=questions)
    packet = build(source, brief)
    write_new(args.output, packet_bytes(packet))
    return dict(original_numbers=numbers, resolution_sha256=resolution, handoff_sha256=packet["sha256"])


def archive_command(args):
    if args.command == "pack-resolution":
        paths = {name: getattr(args, Path(name).stem) for name in resolution_archive.ROLE_NAMES}
        data, manifest = resolution_archive.pack(paths, args.expect_resolution_sha256)
        checksum = hashlib.sha256(data).hexdigest()
        write_new(args.output, data)
        print("Packed verified resolution", manifest["resolution_sha256"])
    else:
        data = resolution_archive.read_archive(args.archive)
        checksum = hashlib.sha256(data).hexdigest()
        require_digest(args.expect_archive_sha256, checksum, "archive file")
        members, manifest, reconciled, final = resolution_archive.unpack_verified(data, args.expect_resolution_sha256)
        if args.command == "inspect-resolution":
            resolution_output(args, reconciled, final)
            return
        restore_inputs(args.output, members)
        print("Restored six verified inputs for resolution", manifest["resolution_sha256"])
    print("Archive SHA-256", checksum)


def positive_id(value):
    if not (value.isascii() and value.isdecimal() and 1 <= len(value) <= 19):
        raise ValueError("Use a positive decimal identifier.")
    result = int(value)
    if not 1 <= result <= 2**63 - 1:
        raise ValueError("Identifier is outside the supported range.")
    return result


def command_line():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", help="Package a verified case and questions for a reviewer")
    prepare.add_argument("case", metavar="CASE.json", help="An existing Vision case export")
    prepare.add_argument("--title", required=True, help="Handoff title")
    prepare.add_argument("--by", dest="prepared_by", required=True, help="Self-reported sender or team")
    prepare.add_argument("--purpose", required=True, help="Reason for the handoff")
    prepare.add_argument("--question", action="append", nargs=2, required=True, metavar=("ALERT_ID","TEXT"),
                         help="One question tied to an alert already attached to this case (repeatable)")
    prepare.add_argument("--output", "-o", type=Path, required=True, help="New handoff JSON file")
    intake = commands.add_parser("inspect", help="Verify all source links and show the reviewer's brief")
    intake.add_argument("handoff", metavar="HANDOFF.json")
    extract = commands.add_parser("extract-source", help="Verify the handoff and recover the exact original bytes")
    extract.add_argument("handoff", metavar="HANDOFF.json")
    extract.add_argument("--output", "-o", type=Path, required=True, help="New file for the source export")
    respond = commands.add_parser("respond", help="Return a disposition for every numbered handoff question")
    respond.add_argument("handoff", metavar="HANDOFF.json")
    respond.add_argument("--by", dest="reviewer", required=True, help="Self-reported reviewer or team")
    for disposition in ("supported", "contradicted"):
        respond.add_argument("--" + disposition, nargs=4, action="append", default=[],
                             metavar=("QUESTION", "FIELD", "CLAIM", "NOTE"),
                             help="Compare event, block, window, amount, or direction with the anchored observation")
    respond.add_argument("--unresolved", nargs=2, action="append", default=[], metavar=("QUESTION", "REASON"),
                         help="Record why the available evidence cannot answer this question")
    respond.add_argument("--output", "-o", type=Path, required=True, help="New detached response JSON file")
    check = commands.add_parser("check-response", help="Check a returned response against the original handoff")
    check.add_argument("handoff", metavar="HANDOFF.json")
    check.add_argument("response", metavar="RESPONSE.json")
    check.add_argument("--expect-response-sha256", metavar="DIGEST", help="Require a previously recorded response checksum")
    pair = commands.add_parser("compare-responses", help="Compare two distinct returns to the same verified handoff")
    decide = commands.add_parser("adjudicate", help="Record one sender decision per original question")
    decision_check = commands.add_parser("check-decision", help="Recheck the sender's decisions against the original returns")
    issue = commands.add_parser("issue-followup", help="Make a reviewer handoff from the requested follow-up questions")
    reconcile = commands.add_parser("reconcile-followup", help="Trace a follow-up response to the original sender questions")
    resolve = commands.add_parser("resolve-followup", help="Record final sender dispositions by original question number")
    final_check = commands.add_parser("check-resolution", help="Verify final sender dispositions and show open questions")
    amend = commands.add_parser("amend-resolution", help="Record a correction against an exact sender disposition or history head")
    amend_check = commands.add_parser("check-amendments", help="Verify the correction history and show the effective judgments")
    amend_export = commands.add_parser("export-amended", help="Export the verified corrected final for an existing Vision reader")
    receive = commands.add_parser("receive-amendments", help="Accept a verified update that preserves the entire local amendment history")
    compare = commands.add_parser("compare-amendments", help="Review the changes on each side of a verified amendment split")
    for command in (amend, amend_check, amend_export, receive, compare):
        command.add_argument("archive", metavar="BASE.zip", help="Original verified resolution archive")
        command.add_argument("--expect-archive-sha256", metavar="DIGEST", help="Require the original archive file checksum")
        command.add_argument("--expect-right-sha256" if command is compare else "--expect-head-sha256",
                             dest="expect_head_sha256", required=command is amend, metavar="DIGEST",
                             help="Expected current revision checksum, or the archived final checksum for the first amendment")
    amend_export.add_argument("--revision", type=int, metavar="N",
                              help="Recover a fictional snapshot by number. Zero selects the archived resolution.")
    amend_check.add_argument("--backlog", action="store_true",
                             help="Track open fictional questions at every revision.")
    amend_export.add_argument("--zip", action="store_true", help="Bundle the corrected final with the five original inputs")
    compare.add_argument("--triage", action="store_true", help="Group final differences by state, judgment and reason")
    compare.add_argument("left", metavar="LEFT.json")
    compare.add_argument("right", metavar="RIGHT.json")
    compare.add_argument("--expect-left-sha256", metavar="DIGEST", help="Require the left revision head")
    receive.add_argument("local", metavar="LOCAL.json", help="History already held by the recipient")
    receive.add_argument("incoming", metavar="INCOMING.json", help="History offered as its continuation")
    receive.add_argument("--expect-local-head-sha256", metavar="DIGEST", help="Require this trusted local revision head")
    amend.add_argument("--history", metavar="PRIOR.json", help="Previously recorded amendments to extend")
    amend.add_argument("--because", required=True, help="Reason for correcting the previous record")
    for command in (amend_check, amend_export):
        command.add_argument("history", metavar="HISTORY.json", help="Detached amendment history")
    for command in (pair, decide, decision_check, issue, reconcile, resolve, final_check):
        command.add_argument("handoff", metavar="HANDOFF.json")
        command.add_argument("left", metavar="LEFT.json")
        command.add_argument("right", metavar="RIGHT.json")
        command.add_argument("--expect-left-sha256", metavar="DIGEST", help="Require the previously recorded left checksum")
        command.add_argument("--expect-right-sha256", metavar="DIGEST", help="Require the previously recorded right checksum")
    decide.add_argument("--by", dest="author", required=True, help="Self-declared sender or team")
    decide.add_argument("--adopt", nargs=3, action="append", default=[], metavar=("NUMBER", "SIDE", "REASON"),
                        help="Adopt the left or right field comparison and explain its use")
    decide.add_argument("--unresolved", nargs=2, action="append", default=[], metavar=("NUMBER", "REASON"),
                        help="Leave this question unresolved and explain why")
    decide.add_argument("--follow-up", nargs=3, action="append", default=[], metavar=("NUMBER", "REASON", "NEW_QUESTION"),
                        help="Request further review of the same alert with a specific question")
    views = decision_check.add_mutually_exclusive_group()
    views.add_argument("--unselected", action="store_true", help="List field checks outside the sender's selections")
    views.add_argument("--compare-with", metavar="OTHER.json", help="Compare a second decision for the same inputs")
    decision_check.add_argument("--expect-comparison-sha256", metavar="DIGEST", help="Require the second decision checksum")
    for command in (decision_check, issue, reconcile, resolve, final_check):
        command.add_argument("decision", metavar="DECISIONS.json")
        command.add_argument("--expect-decision-sha256", metavar="DIGEST", help="Require a previously recorded decision checksum")
    for command in (reconcile, resolve, final_check):
        command.add_argument("returned", metavar="RETURN.json", help="Response to the issued follow-up")
        command.add_argument("--issued", metavar="ISSUED.json", help="Also verify a saved copy of the outgoing follow-up")
        command.add_argument("--expect-issued-sha256", metavar="DIGEST", help="Require the issued handoff checksum")
        command.add_argument("--expect-return-sha256", metavar="DIGEST", help="Require the returned response checksum")
    for command in (resolve, amend):
        command.add_argument("--by", dest="author", required=True, help="Self-declared sender recording the dispositions")
        command.add_argument("--accept", nargs=3, action="append", default=[], metavar=("ORIGINAL_N", "STATE", "REASON"),
                             help="Accept the field comparison and mark the original review open or complete")
        command.add_argument("--decline", nargs=2, action="append", default=[], metavar=("ORIGINAL_N", "REASON"),
                             help="Decline to use the returned comparison and keep the original question open")
        command.add_argument("--keep-open", nargs=2, action="append", default=[], metavar=("ORIGINAL_N", "REASON"),
                             help="Keep a question open after the reviewer returned an unresolved answer")
    final_check.add_argument("resolution", metavar="FINAL.json", help="Sender's detached final disposition")
    final_check.add_argument("--expect-resolution-sha256", metavar="DIGEST", help="Require the recorded final checksum")
    for command in (decide, issue, resolve, amend, amend_export, receive):
        command.add_argument("--output", "-o", type=Path, required=True, help="New destination for the generated file")
    inspect = commands.add_parser("inspect-resolution", help="Read a verified exchange without restoring its inputs")
    inspect.add_argument("archive", metavar="EXCHANGE.zip")
    inspect.add_argument("--expect-archive-sha256", metavar="DIGEST", help="Require an exact ZIP file checksum")
    for command in (inspect, final_check):
        command.add_argument("--worklist", action="store_true", help="Group open questions by evidence event and explain why they remain open")
    for command in (decision_check, reconcile, final_check, amend_check, compare, inspect):
        command.add_argument("--format", choices=("text", "json"), default="text")
        command.add_argument("--output", "-o", type=Path, help="Write to a new report file instead of stdout")
    for report in (intake, check, pair):
        report.add_argument("--format", choices=("text","json","html"), default="text",
                            help="Plain text, structured JSON, or self-contained printable HTML")
        report.add_argument("--output", "-o", type=Path, help="Write a new report file instead of stdout")
    for reader in (intake, extract, respond, check, pair, decide, decision_check, issue, reconcile, resolve, final_check):
        reader.add_argument("--expect-sha256", metavar="DIGEST",
                            help="Also require this previously recorded handoff checksum")
    pack = commands.add_parser("pack-resolution", help="Verify a final exchange and pack its six exact files into one archive")
    for name, role in zip(resolution_archive.ROLE_NAMES, ("HANDOFF", "LEFT", "RIGHT", "DECISION", "RETURN", "FINAL")):
        pack.add_argument(Path(name).stem, metavar=role + ".json")
    pack.add_argument("--output", "-o", type=Path, required=True, help="New ZIP file")
    restore = commands.add_parser("restore-resolution", help="Verify an exchange archive and restore its six original inputs")
    restore.add_argument("archive", metavar="EXCHANGE.zip")
    restore.add_argument("--output", "-o", type=Path, required=True, help="New directory for the verified inputs folder")
    restore.add_argument("--expect-archive-sha256", metavar="DIGEST", help="Require a previously recorded archive file checksum")
    for command in (pack, restore, inspect):
        command.add_argument("--expect-resolution-sha256", metavar="DIGEST", help="Require a previously recorded canonical final checksum")
    pair_files = commands.add_parser("compare-resolutions", help="Compare two fictional exchange ZIPs in file order")
    pair_files.add_argument("left", metavar="LEFT.zip")
    pair_files.add_argument("right", metavar="RIGHT.zip")
    again = commands.add_parser("reissue-open", help="Start a fictional review of the original open questions")
    again.add_argument("archive", metavar="EXCHANGE.zip")
    again.add_argument("--by", required=True, help="Sender of the new handoff")
    again.add_argument("--only", action="append", metavar="NUMBER", help="Open original question to include. Repeat as needed.")
    again.add_argument("--output", "-o", required=True, type=Path, help="New handoff JSON file")
    return parser


def require_digest(expected, actual, subject):
    if expected is None:
        return
    if not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
        raise ValueError("Expected checksum must be 64 hexadecimal characters.")
    if actual != expected.lower():
        raise ValueError(f"The verified {subject} differs from the previously recorded checksum.")


def packet_bytes(packet):
    return (json.dumps(packet, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()


def write_report(args, model, renderer):
    if args.format == "json":
        report = json.dumps(model, ensure_ascii=True, indent=2, allow_nan=False) + "\n"
    elif args.format == "html":
        report = renderer.render_html(model)
    else:
        report = renderer.render_text(model)
    if args.output:
        write_new(args.output, report.encode("utf-8"))
    else:
        sys.stdout.write(report)


def responses(args):
    rows = []
    for disposition in ("supported", "contradicted"):
        for number, field, claim, note in getattr(args, disposition):
            rows.append(dict(number=positive_id(number), disposition=disposition, field=field, claim=claim, note=note))
    for number, reason in args.unresolved:
        rows.append(dict(number=positive_id(number), disposition="unresolved", note=reason))
    return rows


def paired_input(path, expected, side):
    try:
        response = read_response(path)
        require_digest(expected, response["sha256"], side + " response")
    except (OSError, ValueError, RecursionError) as error:
        raise ValueError(f"{side.capitalize()} response is unavailable, invalid or differs from its expected digest.") from error
    return response


def sender_actions(args):
    entries = []
    for number, side, reason in args.adopt:
        entries.append(dict(number=positive_id(number), action="adopt", side=side, reason=reason))
    for number, reason in args.unresolved:
        entries.append(dict(number=positive_id(number), action="unresolved", reason=reason))
    for number, reason, question in args.follow_up:
        entries.append(dict(number=positive_id(number), action="follow-up", reason=reason, question=question))
    return entries


def final_actions(args):
    actions = [dict(number=positive_id(number), action="accept", state=state, reason=reason)
               for number, state, reason in args.accept]
    for action, choices in (("decline", args.decline), ("keep-open", args.keep_open)):
        for number, reason in choices:
            actions.append(dict(number=positive_id(number), action=action, reason=reason))
    return actions


def amendment_command(args):
    archive = resolution_archive.read_archive(args.archive)
    require_digest(args.expect_archive_sha256, hashlib.sha256(archive).hexdigest(), "base archive")
    base = resolution_amendments.open_base(archive)
    if args.command == "compare-amendments":
        left = resolution_amendments.read_history(args.left)
        right = resolution_amendments.read_history(args.right)
        report = resolution_amendments.compare(base, left, right, args.expect_left_sha256, args.expect_head_sha256)
        if args.triage:
            report = resolution_amendments.triage(report)
        write_report(args, report, amendment_comparison_report)
        return
    if args.command == "receive-amendments":
        local = resolution_amendments.read_history(args.local)
        raw, incoming = resolution_amendments.read_history_file(args.incoming)
        added = resolution_amendments.receive(base, local, incoming, local_head=args.expect_local_head_sha256,
                                              incoming_head=args.expect_head_sha256)
        write_new(args.output, raw)
        print(f"Accepted amendment history with {added} new revision(s).")
        print("Amendment head SHA-256", incoming["head_sha256"])
        return
    history = resolution_amendments.read_history(args.history) if args.history is not None else None
    if args.command == "amend-resolution":
        revised = resolution_amendments.append(base, history, args.expect_head_sha256,
                                              args.author, args.because, final_actions(args))
        write_new(args.output, packet_bytes(revised))
        print("Amendment head SHA-256", revised["head_sha256"])
        return
    if args.command == "export-amended":
        if args.revision is None:
            _, final = resolution_amendments.inspect(base, history, args.expect_head_sha256)
        else:
            final = resolution_amendments.snapshot_at(base, history, args.revision, args.expect_head_sha256)
        data = packet_bytes(final)
        if args.zip:
            data, _ = resolution_archive.repack_final(archive, data, final["sha256"])
        write_new(args.output, data)
        print("Exported amended resolution", final["sha256"])
        if args.zip:
            print("Archive SHA-256", hashlib.sha256(data).hexdigest())
    else:
        report, _ = resolution_amendments.inspect(base, history, args.expect_head_sha256)
        if args.backlog:
            if base["reconciliation"]["watch"]["source"] != "synthetic":
                raise ValueError("Choose a fictional watch exchange.")
            report = resolution_amendments.backlog(report)
        write_report(args, report, amendment_report)


def resolution_output(args, reconciled, final):
    report = followup_resolution.verify_resolution(reconciled, final)
    if args.worklist:
        report = resolution_report.worklist(report)
    write_report(args, report, resolution_report)


def followup_command(args, checked, left, right, decision):
    returned = paired_input(args.returned, args.expect_return_sha256, "follow-up return")
    issued = read_checked(args.issued) if args.issued is not None else None
    model = followup_reconciliation.reconcile(checked, left, right, decision, returned, issued)
    require_digest(args.expect_issued_sha256, model["source"]["issued_handoff_sha256"], "issued handoff")
    if args.command == "reconcile-followup":
        write_report(args, model, reconciliation_report)
    elif args.command == "resolve-followup":
        final = followup_resolution.build_resolution(model, args.author, final_actions(args))
        write_new(args.output, packet_bytes(final))
        print("Recorded sender dispositions", final["sha256"])
    else:
        final = followup_resolution.read_resolution(args.resolution)
        require_digest(args.expect_resolution_sha256, final["sha256"], "sender resolution")
        resolution_output(args, model, final)


def paired_command(args, checked):
    left = paired_input(args.left, args.expect_left_sha256, "left")
    right = paired_input(args.right, args.expect_right_sha256, "right")
    if args.command == "compare-responses":
        write_report(args, compare_returns(checked, left, right), paired_review_report)
    elif args.command == "adjudicate":
        record = decision_record.build_decision(checked, left, right, args.author, sender_actions(args))
        write_new(args.output, packet_bytes(record))
        print("Recorded sender decisions", record["sha256"])
    else:
        record = decision_record.read_decision(args.decision)
        require_digest(args.expect_decision_sha256, record["sha256"], "decision record")
        if args.command == "check-decision":
            model = decision_record.verify_decision(checked, left, right, record)
            if args.compare_with is not None:
                other = decision_record.read_decision(args.compare_with)
                require_digest(args.expect_comparison_sha256, other["sha256"], "second decision record")
                comparison = decision_record.verify_decision(checked, left, right, other)
                model = decision_report.compare_decisions(model, comparison)
            elif args.expect_comparison_sha256 is not None:
                raise ValueError("Supply --compare-with to check the second decision checksum.")
            elif args.unselected:
                model = decision_report.unselected(model)
            write_report(args, model, decision_report)
        elif args.command in ("reconcile-followup", "resolve-followup", "check-resolution"):
            followup_command(args, checked, left, right, record)
        else:
            handoff = decision_record.build_followup(checked, left, right, record)
            write_new(args.output, packet_bytes(handoff))
            print("Issued follow-up handoff", handoff["sha256"])


def main(argv=None):
    parser = command_line()
    args = parser.parse_args(argv)
    try:
        if args.command in ("amend-resolution", "check-amendments", "export-amended", "receive-amendments", "compare-amendments"):
            amendment_command(args)
            return 0
        if args.command in ("pack-resolution", "restore-resolution", "inspect-resolution"):
            archive_command(args)
            return 0
        if args.command in ("compare-resolutions", "reissue-open"):
            result = reissue_open(args) if args.command == "reissue-open" else compare_resolutions(args.left, args.right)
            print(json.dumps(result, indent=2))
            return 0
        if args.command == "prepare":
            questions = [dict(alert_id=positive_id(ident), question=text) for ident, text in args.question]
            brief = dict(title=args.title, prepared_by=args.prepared_by, purpose=args.purpose, questions=questions)
            handoff = build(read_source(args.case), brief)
            write_new(args.output, packet_bytes(handoff))
            print("Prepared incident handoff", handoff["sha256"])
            return 0
        checked = read_checked(args.handoff)
        handoff, case, brief, source_bytes = checked
        require_digest(args.expect_sha256, handoff["sha256"], "handoff")
        if args.command == "respond":
            response = build_response(checked, args.reviewer, responses(args))
            write_new(args.output, packet_bytes(response))
            print("Prepared reviewer response", response["sha256"])
            return 0
        if args.command in ("compare-responses", "adjudicate", "check-decision", "issue-followup",
                            "reconcile-followup", "resolve-followup", "check-resolution"):
            paired_command(args, checked)
            return 0
        if args.command == "check-response":
            response = read_response(args.response)
            require_digest(args.expect_response_sha256, response["sha256"], "response")
            rows = check_response(checked, response)
            model = reviewer_response_report.make_report(checked, response, rows)
            write_report(args, model, reviewer_response_report)
            return 0
        source = handoff["source"]
        if args.command == "extract-source":
            write_new(args.output, source_bytes)
            print("Recovered verified source", source["raw_sha256"])
            return 0
        info = {key:source[key] for key in ("byte_length","raw_sha256","packet_sha256")}
        model = handoff_review.make_review(case, brief, {**info, "handoff_sha256":handoff["sha256"]})
        write_report(args, model, handoff_review)
        return 0
    except FileExistsError:
        if args.command == "restore-resolution":
            parser.exit(1, "Destination already exists. Choose a new directory.\n")
        parser.exit(1, "Destination already exists. Choose a new filename.\n")
    except OSError:
        parser.exit(1, "Unable to read the input or create the output. Check the path, permissions and available space.\n")
    except (ValueError, RecursionError) as error:
        parser.exit(1, f"Handoff failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
