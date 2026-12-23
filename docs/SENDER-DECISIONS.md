# Record a sender decision and issue a follow-up

After comparing two returned reviews, the sender can record a decision for every original question. Each decision cites the original alert, the ordered return files, and the sender's reason. A reviewer can receive the resulting follow-up handoff, recover the original case export, and return a checked response using the existing incident-handoff commands.

## Decide each original question

Start with the original handoff and two distinct responses to it. Keep the left and right files in the same order throughout the decision workflow. Read the [paired review](PAIRED-REVIEW.md) to find the question numbers, the fields each reviewer checked, and their recorded values.

| Action | What the sender records |
| --- | --- |
| `--adopt N left\|right REASON` | Retain one reviewer's exact field finding, including whether its literal matched or differed. Select a response with a verified field comparison. |
| `--unresolved N REASON` | Record why the sender leaves the question unresolved. |
| `--follow-up N REASON NEW_QUESTION` | Attach a new question to the original alert and record why another review is needed. |

Supply one action per original question. The numbers refer to the questions in the handoff. Flags can be entered in any order.

In the bundled workflow's receipt example, both reviewers inspected the same incoming event at block 1100005. The left return supported the window `1100004..1100007`. The right return contradicted the earlier window `1100000..1100003`. The sender can retain the right return's finding about that earlier claim and ask a narrower question about the observed amount.

```sh
python3 incident_handoff.py adjudicate handoff.json left.json right.json \
  --by "Originating desk" \
  --adopt 1 right "The proposed earlier window differs from the recorded witness." \
  --follow-up 2 "The source records the amount. It gives no cause for the transfer." \
    "Which asset and exact raw amount appear in this receipt?" \
  -o decisions.json

python3 incident_handoff.py check-decision handoff.json left.json right.json decisions.json
python3 incident_handoff.py check-decision handoff.json left.json right.json decisions.json \
  --format json -o checked-decisions.json
```

The checked report keeps the source question, both return records, the selected side's checksum and literal comparison, and the sender's reason. For the adoption above, its expected window is `1100000..1100003` and the observed window is `1100004..1100007`. An adopted finding about a field can establish that comparison even when the broader question asks about motive or ownership. Those interpretations require separate evidence. The case status remains the value in the original case export.

## Review unused checks or a second decision

```sh
python3 incident_handoff.py check-decision handoff.json left.json right.json decisions.json --unselected
python3 incident_handoff.py check-decision handoff.json left.json right.json decisions.json --compare-with other.json
```

The first view brings together field comparisons from sides the sender did not select. It includes checks on unresolved or deferred questions. An unanswered question contributes no field check. A side may repeat the same literal as the selected response. The sender's reason provides context for interpreting the selection.

The second view verifies both decisions against the same handoff and ordered returns. It lists changed actions, adopted sides and findings, follow-up questions, numbering and reasons. Adding an earlier follow-up can shift later numbers even when the text stays identical. Order the files yourself. Neither record is changed. You can pin the second decision with `--expect-comparison-sha256 DIGEST`. Both views support `--format json` and writing to a new file with `-o`.

## Send only the follow-up handoff

```sh
python3 incident_handoff.py issue-followup handoff.json left.json right.json decisions.json -o next.json
```

The output is a standard incident handoff containing only the newly requested questions in original question order. Each question retains its original alert and evidence anchor. In this example original Q2 becomes follow-up Q1. The handoff purpose records the source handoff digest, decision digest, and numbering map. Its embedded case file is byte-for-byte identical to the original. **Anyone who receives the follow-up receives the complete embedded case**, including evidence for questions that were not reissued.

The recipient needs `next.json` and Vision. These existing offline commands inspect the new question, restore the original export, and return a checked observation.

```sh
python3 incident_handoff.py inspect next.json
python3 incident_handoff.py extract-source next.json -o original-case.json
python3 incident_handoff.py respond next.json --by "Receiving desk" \
  --supported 1 amount native:125000000000000000 "Read the native asset and raw amount from the linked receipt." \
  -o next-return.json
python3 incident_handoff.py check-response next.json next-return.json --format json
```

The amount shown here applies to the documented synthetic receipt. With another handoff, use its observed asset and raw amount. The recipient does not need the initial return files or the sender decision record. The follow-up purpose carries references to its parent files. Independently checking the question-number map and the reason for reissuing a question requires the original handoff, both ordered returns, and the sender decision record. Use `check-decision` with those four files. If every original question has an adoption or an unresolved disposition, there is no follow-up to issue.

## Check provenance and output behavior

- `adjudicate`, `check-decision`, and `issue-followup` accept `--expect-sha256`, `--expect-left-sha256`, and `--expect-right-sha256` for the canonical digests recorded for those three inputs. The latter two commands also accept `--expect-decision-sha256`. Use the value stored in the packet's `sha256` field for these pins. The embedded file's raw-byte checksum is a separate binding.
- The decision binds left and right by their ordered canonical digests. Swapping the files changes that binding even if their self-declared reviewer labels match. An unsigned checksum detects content changes against a previously retained digest. Names and reasons are human-supplied.
- Failed checks return a nonzero exit status before report output. File-producing commands require a new destination. A missing or duplicate decision, adoption of an unresolved answer, or an attempt to issue a handoff with no follow-up questions leaves the proposed destination uncreated.
- The sender decision is a separate file. The issued handoff uses the existing v2.2 incident-handoff format, and its detached return uses the v2.3 response format. The [CLI regression tests](../tests/test_sender_decisions_cli.py) separately exercise each receiving command in this checkout and compare the recovered bytes with the original export.

The sender record has a 512 KiB compact UTF-8 limit. Older case exports can contain opaque event identifiers with significant padding or control characters. Adopting an event comparison preserves the exact observed identifier. When it would exceed the record limit, the sender can leave the question unresolved or request a narrower field comparison. Requested follow-ups must also fit the existing 24 MiB handoff limit. Vision checks both limits before it writes a decision.

Run the sender CLI acceptance tests with `python3 -m unittest discover -s tests -p test_sender_decisions_cli.py -v`.

## Release verification

The recorded v2.4 example handoff had canonical SHA-256 `8eeb6e0d6005a3555bc5b01706b1d131e86cc6ab257629bfcc3b77de39b9962f`. The example commands above produced decision `87cbf97fbf04ee8736aaac9e009535d7c52adfc8b48f3b3c4294310c7c63a5c0` and follow-up `b977e6fbeed73104124636557ab951de412923f0a6c6a7a98fc4b991eedb2803`. After removing the parent files from the receiving directory, the current CLI recovered the original 6,705 bytes and confirmed the new raw-amount response.

A compatibility run used the same original handoff and a separately authored decision, `0adbe93b16f4ba730cacf9592250775b99f5523dcd4089ef3dc0bf67f1c8afba`. Its follow-up digest was `649756780207836a4e1254dc2182ece46c4c3f10bef08068092f162b553d5478`. These are results from specific checkouts and input files.

| Receiver | Commands exercised | Result |
| --- | --- | --- |
| [v2.2 source](https://github.com/EauDoon/Vision/commit/19a27451d05fa92588ca871afc1721e1f3c6bfa6) | `inspect`, `extract-source` | Parsed the issued handoff and recovered the original bytes with SHA-256 `e6f74aeceb38eda56e365803a395ce045b0bc253a93d4474b4723e55cd1a5c89`. |
| [v2.3 source](https://github.com/EauDoon/Vision/commit/7fa52afde96d7a52c3e14268e025d2c2b588f8c5) | `respond`, `check-response` | Created and checked the follow-up's `native:125000000000000000` response. |
| [v2.4 source](https://github.com/EauDoon/Vision/commit/e3c9fad588892b7bcfddb0f6be6448a979f5e9c4) | `check-response` | Verified that same returned response. |

A separate three-question run adopted Q1, reissued Q2 as follow-up Q1, and left Q3 unresolved. Its v2.4 recipient recovered all 6,705 source bytes. Swapping the ordered return files, supplying an incorrect pin, adopting an unresolved response, and omitting a question each failed before producing output.

When the follow-up reviewer returns a response, [reconcile it with the original decisions](FOLLOWUP-RECONCILIATION.md).
