# Carry a verified resolution in one file

A recipient needs six inputs to reproduce a sender’s final follow-up review. A resolution archive packages them as one deterministic, uncompressed ZIP. The recipient can restore all six files to a new directory and read the final report offline using the existing `check-resolution` command.

**The archive contains the entire original case.** The handoff embeds the source export, including attachments, observations and notes outside the final questions. The copies of the returns include reviewer notes and the decision records include the sender’s reasons. Anyone with the ZIP can read these files using an ordinary ZIP reader. Account for the entire case when deciding who may receive it.

## Read the exchange without extracting files

Run `python3 incident_handoff.py inspect-resolution exchange.zip` for the same verified report as `check-resolution` on the six original files. Both `--expect-archive-sha256` and `--expect-resolution-sha256` apply. Use `--format json` for machine-readable output or `-o review.txt` to save a new file.

Add `--worklist` to either reader to plan the next review. It groups open questions by evidence event. Each question keeps its original number, alert, evidence reference and sender’s reason. The list distinguishes an accepted comparison still awaiting review, a declined comparison, a question left unresolved before follow-up and an unresolved return. Multiple questions about one event count as one event. A retained finding or completed review stays in the full report. Neither command updates the case.

## Pack and restore

Pass the original two returns in their recorded left/right order, followed by the first sender decision, the detached response to the follow-up, and the final sender record.

```sh
python3 incident_handoff.py pack-resolution \
  handoff.json left.json right.json decision.json reply.json final.json \
  -o exchange.zip
```

Copy `exchange.zip` to the recipient. On the recipient’s machine:

```sh
python3 incident_handoff.py restore-resolution exchange.zip -o received
python3 incident_handoff.py check-resolution \
  received/inputs/handoff.json received/inputs/left.json received/inputs/right.json \
  received/inputs/decision.json received/inputs/reply.json received/inputs/final.json
```

Choose a new filename for packing and a new directory name for restoration. An existing restore directory is refused even if empty. The recipient does not need a running Vision server, a database, the saved issued follow-up, or the sender’s original file paths. Vision reconstructs the issued handoff from the recorded decision and original inputs, verifies the particular returned response and checks every final action.

The unpacked files preserve their input bytes, including whitespace, key order and CRLF line endings. The six filenames are fixed by their roles. The restore directory contains only `inputs/` and those six files. The manifest stays in the ZIP. Repacking those same six byte sequences in the same roles reproduces the archive byte for byte.

## What the checksums bind

| Value | Contents being checked |
| --- | --- |
| `--expect-resolution-sha256` on pack or restore | Canonical final record digest, the value of `sha256` inside `final.json`. The final review binds the exact follow-up return and its upstream evidence. |
| `--expect-archive-sha256` on restore | SHA-256 of the complete ZIP file’s raw bytes. Use a digest obtained or retained separately. |
| `files[].sha256` in `manifest.json` | Raw bytes of each of the six files. Each entry also records its exact byte count. |

For example, formatting a return as indented CRLF JSON can preserve the same canonical final resolution. It changes that return’s raw checksum and the resulting archive checksum. The archiver keeps the bytes it was given.

The fixed ZIP members are `handoff.json`, `left.json`, `right.json`, `decision.json`, `reply.json`, `final.json`, and `manifest.json`, in that order at the ZIP root. The manifest uses schema `vision/resolution-archive@1` and contains `resolution_sha256` plus the six `name`, `size`, and `sha256` entries. An ordinary ZIP tool can inspect these members. Vision’s restore command additionally validates the archive format, the manifest and the complete evidence chain. Substituting a genuine response to the same issued handoff fails if the final sender record binds a different response, even when every member hash in the altered manifest matches.

All checksums are unsigned. A valid archive supplies the recorded data and the sender’s selected actions. The labels and reasons are self-declared. Transferring or restoring it does not authenticate authors, sign off the case, change its status, or resolve a question about why a transfer occurred.

## Failure handling

Validation and staging finish before the complete `inputs/` set is published. Concurrent restores targeting the same new directory allow a single winner. Expected failures clean up the staging files. An abrupt process termination before publication can leave a private stage or an empty reserved directory. A fresh destination allows another attempt.

Packing uses ZIP-stored members and bounded input sizes. A handoff can be up to 24 MiB, a sender decision up to 512 KiB, and each return or final record up to 256 KiB. The manifest is limited to 4 KiB. A failed check writes no new archive or restored inputs.

Run the separate-process acceptance tests with `python3 -m unittest discover -s tests -p test_resolution_archive_cli.py -v`. They use generated synthetic inputs, Python’s standard ZIP reader and independent SHA-256 calculations to check exact recovery and deterministic repacking. They also exercise altered manifests, canonical versus raw pins, and collisions with existing destinations.

## Compatibility receipt

A sender packed six genuine fixture files totaling 18,552 bytes. A recipient began with only the resulting 20,063-byte ZIP. Python’s standard ZIP reader confirmed seven stored members, and independent SHA-256 calculations matched every input file to its manifest entry. After restoration, the [pristine v2.7 checkout](https://github.com/EauDoon/Vision/commit/5641404528c1c8ee7cce1f5c1a4110a2c1a7b776) ran `check-resolution` from the restored input directory. Its complete JSON report matched the report from those six files before packing.

| Checked value | SHA-256 |
| --- | --- |
| Raw ZIP, identical on repack | `a2446a5d5296015c393dbd7b5d55e25f25fd1702da9146b0498babf300740cfe` |
| Canonical final sender record | `07f73f71bd18817f3686aef2b345ef9514a9a1e07ac5dc965e7ed600826bccc5` |

The original case was open. Q1 carried a previously retained finding, Q2 had an accepted field comparison and remained open, Q3 remained open, and the sender had explicitly kept Q4 open. Restoring the archive preserved those decisions. A separate test packed an indented CRLF return, recovered the exact bytes, and reproduced that archive too.

To revise a sender judgment after archiving, [record and verify an amendment](RESOLUTION-AMENDMENTS.md).

## Continue a fictional review from ZIP files alone

With two fictional exchanges, run `python3 incident_handoff.py compare-resolutions first.zip second.zip`. JSON lists closures, reopenings, questions still open, prior retained findings and changed dispositions, including edits to reasons. The command requires the same upstream handoff, returns and decision. File order sets the direction. You do not need detached history and the comparison cannot establish chronology.

Run `python3 incident_handoff.py reissue-open second.zip --by Desk -o next.json` to ask the original open questions again. The new handoff includes earlier unresolved questions. To select a subset, repeat `--only NUMBER` using original numbers. The printed list maps the new questions in order to their original numbers. The handoff keeps the full embedded fictional case, including unrelated notes. Use `inspect`, `respond` and `check-response` on the new handoff. The command sends nothing and leaves both original archives intact.
