# Record the sender’s final review of a returned follow-up

Use [follow-up reconciliation](FOLLOWUP-RECONCILIATION.md) to see the receiver’s returned comparisons alongside the sender’s original questions. The sender can then retain or decline a particular field comparison and record whether the original question remains open for their review. This creates a detached sender record. The source case keeps the status it had at export.

## Choose an action for every reissued question

Pass the **original question number** shown by `reconcile-followup`. A follow-up can renumber several questions that cite the same alert.

| Returned result | Action | What the sender records |
| --- | --- | --- |
| Supported or contradicted field | `--accept N open REASON` | Accept the field finding and leave the original question open. |
| Supported or contradicted field | `--accept N complete REASON` | Accept the field finding and mark the original question complete for this sender’s workflow. |
| Supported or contradicted field | `--decline N REASON` | Decline the field finding for the sender’s purpose. The original question remains open and the report preserves the receiver’s checked claim. |
| Unresolved return | `--keep-open N REASON` | Record why the original question stays open. The receiver supplied no field comparison to adopt or decline. |

Every reissued question needs exactly one action. Original questions that received no follow-up keep their earlier disposition automatically. A previously retained finding appears in `prior_retained`, and an earlier unresolved question remains in `open`.

## Work through the receipt example

The retained case has two questions for alert 2. The sender already retained the window finding for original Q1. Original Q2 asked **“Why did it move?”** and became follow-up Q1, **“Which exact raw amount appears in this receipt?”** The receiver tested `native:125000000000000000` against the linked native transfer. The claim matched the observed integer amount. A sender who accepts that field finding can keep the original motive question open.

```sh
python3 incident_handoff.py resolve-followup \
  handoff.json left.json right.json decisions.json next-return.json \
  --by "Offline desk" \
  --accept 2 open "Amount verified. Motive remains unknown." \
  -o final.json

python3 incident_handoff.py check-resolution \
  handoff.json left.json right.json decisions.json next-return.json final.json

python3 incident_handoff.py check-resolution \
  handoff.json left.json right.json decisions.json next-return.json final.json \
  --format json -o checked-final.json
```

If a second reissued question received an unresolved return, include `--keep-open` with its original number and a reason in the same `resolve-followup` command. Use the left and right responses in the order recorded by the sender decision.

## Read the checked record

The terminal report and `--format json` show the original questions, the first sender decision, the returned note and literal check, and the final sender action. `finding_status` reports acceptance, rejection, a prior retained finding, or the absence of an adopted finding. `sender_state` records whether the sender treats each original question as open, complete, or previously retained. The checked report keeps original and follow-up numbers side by side.

In the receipt example, Q1 remains previously retained and receives no final action. Q2 appears in both `accepted` and `open`. Those queues answer different questions. `complete` records a human workflow decision. Neither an accepted quantity nor that workflow state establishes ownership or a cause for the transfer.

## Recheck lineage

Both commands accept `--issued next.json` when a saved copy is available. They can also reconstruct the issued handoff from the original handoff, ordered returns and sender decision. The resolution binds the original handoff, exact source case bytes, canonical case packet, ordered returns, sender decision, issued handoff and **the particular detached follow-up return**. A separately valid return to the same issued handoff has its own checksum and needs its own sender record.

Use previously recorded canonical digests through `--expect-sha256`, `--expect-left-sha256`, `--expect-right-sha256`, `--expect-decision-sha256`, `--expect-issued-sha256` and `--expect-return-sha256`. On `check-resolution`, use `--expect-resolution-sha256` to pin the exact final action record. Names, reasons and choices are self-declared. A checksum provides a comparison to retained content and supplies no authorship authentication.

The final artifact uses `vision/followup-resolution@1`. The checked report uses `vision/followup-resolution-report@1`. A complete successful check precedes publication. Missing, duplicate or ineligible actions, a mismatched binding, an incorrect pin, or an output path that already exists produce no new file. No database, RPC connection, case edit or new follow-up issuance is required.

To check the result independently:

1. Run the existing `reconcile-followup` command with the first five input files. Verify the original question number, follow-up question number, receiver note, selected field, claim and observed value.
2. Use `extract-source` on the original handoff. Read the alert ID, event ID, raw amount and block witness in the recovered JSON. For the receipt above, `fixture:eth:5` is in block 1100005.
3. Match the final action’s original and follow-up question digests and its evidence digest with those same rows. The final record additionally binds the complete verified returned-answer row, including the checked observation, through `returned_answer_sha256`.
4. Run `python3 -m unittest discover -s tests -p test_followup_resolution_cli.py -v` for a separate-process check against generated local fixtures, including a different genuine return to the same handoff.


## Retained-file acceptance

The v2.7 example above ran on the retained files. Its report preserved every field of the two original-question rows independently read with the [v2.6 reconciliation checkout](https://github.com/EauDoon/Vision/commit/954d7b0a625ffef69b9cea5e5d3142125a122066), including the block witness, evidence digest, and checked returned amount. The original case status was `open`. In the final sender queues, original Q1 was previously retained, Q2 was accepted and open, and no question was marked complete.

| Checked content | Canonical SHA-256 |
| --- | --- |
| Follow-up handoff issued by the prior decision | `649756780207836a4e1254dc2182ece46c4c3f10bef08068092f162b553d5478` |
| Receiver return on which the final sender acted | `523ff838c20b7cbdfaaeb8fdc734e27af487766649a93725f1fd5debefcfcdf7` |
| Final record for the author, reason and action shown above | `90af229dc471bb96ce708694aed7c5e306f159106f625150598f9fea50d3fda4` |
| Separately valid v2.6 return to the same issued handoff | `bb070a533671739c92eac11ca5424d46c4b2a8f6e17ad6aff0ad3273928faa59` |

The alternative return changed reviewer prose. Checking the existing final record against that return failed, although the alternative was valid against the issued handoff. The original embedded case file retained its raw-byte SHA-256 of `e6f74aeceb38eda56e365803a395ce045b0bc253a93d4474b4723e55cd1a5c89`.

For offline transfer or backup, [pack and restore the complete verified exchange](RESOLUTION-ARCHIVE.md).
