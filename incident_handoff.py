"""Prepare, inspect or recover a portable, read-only Vision incident handoff."""
import argparse
import json
import os
import re
from pathlib import Path
import sys
import tempfile

from handoff_packet import build, read_checked, read_source
from handoff_review import make_review, render_html, render_text


def write_new(destination, data):
    """Expose a complete file once, even if two local operators pick the same name."""
    destination = Path(destination)
    staged = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".vision-handoff-", delete=False) as stream:
            staged = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # The exclusive hard-link operation fails if a file or symlink exists.
        os.link(staged, destination)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def positive_id(value):
    if not (value.isascii() and value.isdecimal() and 1 <= len(value) <= 19):
        raise ValueError("Use a positive decimal alert ID.")
    result = int(value)
    if not 1 <= result <= 2**63 - 1:
        raise ValueError("Alert ID is outside the supported range.")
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
    intake.add_argument("--format", choices=("text","json","html"), default="text",
                        help="Plain text, structured reviewer JSON, or self-contained printable HTML")
    intake.add_argument("--output", "-o", type=Path, help="Write a new report file instead of stdout")
    extract = commands.add_parser("extract-source", help="Verify the handoff and recover the exact original bytes")
    extract.add_argument("handoff", metavar="HANDOFF.json")
    extract.add_argument("--output", "-o", type=Path, required=True, help="New file for the source export")
    for reader in (intake, extract):
        reader.add_argument("--expect-sha256", metavar="DIGEST",
                            help="Also require this previously recorded handoff checksum")
    return parser


def main(argv=None):
    parser = command_line()
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare":
            questions = [dict(alert_id=positive_id(ident), question=text) for ident, text in args.question]
            brief = dict(title=args.title, prepared_by=args.prepared_by, purpose=args.purpose, questions=questions)
            handoff = build(read_source(args.case), brief)
            raw = (json.dumps(handoff, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode()
            write_new(args.output, raw)
            print("Prepared incident handoff", handoff["sha256"])
            return 0
        handoff, case, brief, source_bytes = read_checked(args.handoff)
        if args.expect_sha256 is not None:
            if not re.fullmatch(r"[0-9a-fA-F]{64}", args.expect_sha256):
                raise ValueError("Expected checksum must be 64 hexadecimal characters.")
            if handoff["sha256"] != args.expect_sha256.lower():
                raise ValueError("The verified handoff differs from the previously recorded checksum.")
        source = handoff["source"]
        if args.command == "extract-source":
            write_new(args.output, source_bytes)
            print("Recovered verified source", source["raw_sha256"])
            return 0
        info = {key:source[key] for key in ("byte_length","raw_sha256","packet_sha256")}
        model = make_review(case, brief, {**info, "handoff_sha256":handoff["sha256"]})
        if args.format == "json":
            report = json.dumps(model, ensure_ascii=True, indent=2, allow_nan=False) + "\n"
        elif args.format == "html":
            report = render_html(model)
        else:
            report = render_text(model)
        if args.output:
            write_new(args.output, report.encode("utf-8"))
        else:
            sys.stdout.write(report)
        return 0
    except FileExistsError:
        parser.exit(1, "Destination already exists. Choose a new filename.\n")
    except OSError:
        parser.exit(1, "Unable to read the input or create the output. Check the path, permissions and available space.\n")
    except (ValueError, RecursionError) as error:
        parser.exit(1, f"Handoff failed: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
