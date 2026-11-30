# Hand off a case for independent review

A sender can package an existing Vision case export with questions for another reviewer. The reviewer needs only the handoff file and a copy of Vision 2.2 or later. The workflow runs locally without a server, database, or provider connection.

## Prepare the handoff

In **Watch investigations**, open a case and download its case packet. Expand **Hand off this case for review** for a command containing that case's filename and a valid attached alert ID. Replace the example text with the purpose and questions for the recipient.

```sh
python3 incident_handoff.py prepare vision-investigation-1.json \
  --title "Incoming receipt review" --by "Research desk" \
  --purpose "Check the recorded coverage for the case" \
  --question 2 "Which block window supports the second receipt?" \
  --output handoff.json
```

Use `--question ALERT_ID "Question"` once per question, up to 12 times. The alert must already belong to the exported case. Each question carries its alert ID, rule ID, event ID, block height and event-evidence checksum. Multiple distinct questions can reference the same alert.

The command writes a new file and prints its handoff checksum. The file includes the **entire original export**, including other attached alerts and case notes. Selecting an alert focuses the recipient's attention and does not redact the source. The preparer name, purpose and questions are supplied by the person making the file.

## Receive and inspect

```sh
python3 incident_handoff.py inspect handoff.json
python3 incident_handoff.py inspect handoff.json --format html --output review.html
python3 incident_handoff.py inspect handoff.json --format json --output intake.json
```

The text and HTML views show the sender's questions, links to their supporting alerts, exact asset quantities, rule thresholds, block witnesses and triage history. Other case attachments appear separately. Coverage identifies unobserved blocks and observed blocks with zero supported events. The HTML file opens directly in a browser with JavaScript and networking disabled. It includes case notes and review questions.

Each intake validates the original case packet, byte length, embedded-file digest, canonical case digest, handoff digest and every question's references. If you have already recorded an expected handoff checksum, supply `--expect-sha256 DIGEST` to `inspect` or `extract-source`. A mismatch stops the command before output. The checksums are unsigned. A person who replaces both the source and brief can produce a different internally consistent package. A preparer label does not authenticate that person's identity.

## Return the review

With Vision 2.3, the recipient can return a detached response tied to each numbered question in this handoff. [Review dispositions, evidence checks and worked example](REVIEWER-RESPONSE.md).

## Recover the original file

```sh
python3 incident_handoff.py extract-source handoff.json --output recovered-case.json
python3 watch_cases.py --verify recovered-case.json
```

Recovery preserves the exact UTF-8 bytes, including whitespace, line endings and the final newline. The canonical case checksum identifies the parsed case content. The source-file checksum identifies these exact bytes. The handoff checksum also covers the brief and its evidence references.

Every `--output` must be a new file. Concurrent writers cannot overwrite one another. A verification failure produces no reviewer output. For a fresh intake, choose another filename or omit `--output` to print the text or JSON to the terminal. Create-only outputs use a temporary file and a hard link in the destination directory.

## Compatibility and limits

The source remains a `vision/watch-case@1` export. Vision 2.0 and 2.1 case files can be handed off without changing the file or database. Open a `vision/incident-handoff@1` file with `incident_handoff.py inspect`; use `watch_cases.py --verify` and `compare_cases.py` on the recovered case export. The JSON intake view has its own `vision/incident-review@1` schema. It is a reviewer report and does not embed the source bytes.

Inputs are ordinary local files. An original case can be up to 16 MiB. A handoff can be up to 24 MiB. Unknown fields, repeated JSON keys, broken digests, invalid original cases, missing alerts and mismatched evidence references are rejected. No database migration is required.
