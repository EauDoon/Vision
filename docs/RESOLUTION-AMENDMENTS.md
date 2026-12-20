# Amend a final sender review

A sender can change the action on an original question after a final review has been archived. Vision keeps the [six-input base ZIP](RESOLUTION-ARCHIVE.md) intact. A separate history records each change, the supplied author label, the reason for the revision, and the resulting final-record digest.

You need the exact base ZIP. To extend a revision, you also need the history you are extending and its expected head digest. You can transfer just the base ZIP and the latest history to a fresh directory and check or export them offline.

## First revision

The retained receipt example has an accepted field on original Q2, with sender state `open`. Original Q4 has no checked predicate and remains open. Suppose the sender finishes reviewing the amount on Q2.

For the first amendment only, set `BASE_FINAL_SHA` to the canonical resolution digest from the independently checked archive manifest or your existing copy of `final.json`. The base ZIP’s raw SHA-256 can additionally be pinned with `--expect-archive-sha256` on every command.

```sh
python3 incident_handoff.py amend-resolution base.zip \
  --expect-head-sha256 "$BASE_FINAL_SHA" \
  --by "First desk" --because "Revisit the recorded quantity." \
  --accept 2 complete "Quantity review completed." \
  -o history-1.json

python3 incident_handoff.py check-amendments base.zip history-1.json --format json
```

Record the new `head_sha256` from the checked report. That value is the first revision’s checksum. The history file has its own `sha256`, and the resulting conventional final sender record has another checksum. Use the revision head to extend the history.

## Later revisions and export

The second desk in this example declines the checked amount as an answer to the original motive question. Set `HEAD_1` to the first revision head you retained.

```sh
python3 incident_handoff.py amend-resolution base.zip --history history-1.json \
  --expect-head-sha256 "$HEAD_1" \
  --by "Second desk" --because "Review the scope of the original question." \
  --decline 2 "The amount does not answer the original motive question." \
  -o history-2.json
```

Record the new head as `HEAD_2`. Check the changes and export a conventional final record:

```sh
python3 incident_handoff.py check-amendments base.zip history-2.json \
  --expect-head-sha256 "$HEAD_2"
python3 incident_handoff.py export-amended base.zip history-2.json \
  --expect-head-sha256 "$HEAD_2" -o amended-final.json
```

Only original questions that received follow-ups can change. Supply each changed original number once. `--accept N open|complete REASON` and `--decline N REASON` apply to a checked returned field. Declining leaves the question open. `--keep-open N REASON` applies to an unresolved return. Actions omitted from an amendment carry forward. The action reason explains the sender’s choice on the question. The separate `--because` explains why the sender created this revision. Revising an action reason changes the row. Repeating the existing action, state and reason is refused even under a different revision author or explanation.

In the two revisions above, the accepted amount on Q2 first moves from open to complete. It then becomes a declined finding with sender state open. The original checked quantity, event, and block witness remain available, and the case keeps its status at export. Q4 retains its previous action and reason throughout. A change in human judgment about relevance establishes no new fact about who controlled an address or why a transfer occurred.

## Verify a handoff between desks

The checked report exposes the base, preceding and current queues, the old and new action on each changed row, and each question’s last-changing revision and author label. Revision 0 identifies the base final record for reissued questions. Questions that never received a follow-up keep their earlier sender decision. The standard export uses the latest revision’s author label and the complete set of current actions. Keep the amendment history to preserve earlier author labels, reasons and exact differences.

Each revision binds the raw base ZIP digest, its parent head, and the before/after canonical resolution digests. Vision replays the sparse changes against the original verified evidence. It rejects a mismatched head or archive before writing output, including a valid repacked ZIP with the same canonical final but different input bytes. Output destinations must be new.

Two desks can independently create valid branches from the same matching head. The expected-head check guards the **history presented to that command**. A separately retained head can detect substitution of an older prefix or a different branch. Without such a reference, a valid fork or valid older history can verify. These hashes are unsigned, the author names are self-declared, and no shared service declares a globally latest head.

## Read the exported final record with earlier Vision

Restore the original base ZIP and use the first five files from its input set together with the amended final file:

```sh
python3 incident_handoff.py restore-resolution base.zip -o restored
python3 incident_handoff.py check-resolution \
  restored/inputs/handoff.json restored/inputs/left.json restored/inputs/right.json \
  restored/inputs/decision.json restored/inputs/reply.json amended-final.json --format json
```

An independent reader can rebuild the same conventional record with the existing `resolve-followup` command, supplying all current actions and the latest author label. Its `actions` and canonical `sha256` should equal those of `amended-final.json`. The ordinary final file does not carry the amendment history. The base ZIP contains the complete original case and notes, and the separate history contains the authors’ explanations.

Run the offline CLI regression tests with `python3 -m unittest discover -s tests -p test_resolution_amendments_cli.py -v`.

## Compatibility receipt

The commands above ran on the retained 20,063-byte archive with raw SHA-256 `a2446a5d5296015c393dbd7b5d55e25f25fd1702da9146b0498babf300740cfe`. The base final digest, and initial expected head, was `07f73f71bd18817f3686aef2b345ef9514a9a1e07ac5dc965e7ed600826bccc5`.

| Revision | Checked revision head | Exported canonical final |
| --- | --- | --- |
| 1, Q2 accepted and complete | `f5aca711fc34bc7ab4c3e61193cf4793e84efbacb77900ae5adf89e0c63662c9` | `0c1ada15435de56ccf8820f8e6828fbd25b0c843521ed93daa2d81e952488efc` |
| 2, Q2 declined and open | `24d13033cd4d63913e6dbff1952c6efc2325496cd2e86dd53a630ae345dc5094` | `15c96ea32d7241f4a7597c82ed6847758f602368912e909370c2f24aeb4ac4d6` |

The [unmodified v2.8 CLI](https://github.com/EauDoon/Vision/commit/7c87cc03c72ab89aa38dafe17c9d40517162d908) restored the original archive, rebuilt both conventional final records from their full action sets and respective author labels, and checked both exported files. For these inputs, the two rebuilds each matched the corresponding export byte for byte. After revision 2 the open queue contained Q2, Q3 and Q4. Q1 remained previously retained. Q4’s recorded action and reason were identical to the base record.

In a separate compatibility check, only Q4’s reason changed and Q2’s accepted action carried forward. The history was reformatted with sorted JSON keys before export. The resulting 2,181-byte final matched the original 2.8 CLI byte for byte (raw SHA-256 `911800ab947f2cd8a015988572596c60109507f54fd07248f0531ddcb9504c1f`). A further three-step independent example compared all three exports with files generated by the 2.7 CLI.

## Receive updates from another desk

Keep the base archive and the last verified amendment history. When another desk sends a longer history, run the following command from the receiving directory.

```sh
python3 incident_handoff.py receive-amendments base.zip current.json incoming.json -o accepted.json
python3 incident_handoff.py check-amendments base.zip accepted.json
```

The first command replays both histories against the base archive, then checks every local revision against the corresponding incoming revision. A continuation produces a new file containing the exact incoming bytes and prints the number of new revisions and the accepted head checksum. Receiving an identical history to a new destination reports zero new revisions. Retain the accepted file for your next comparison. Output paths must be new.

An older history or a sibling branch is refused before any output file is created. A sibling can reach exactly the same judgment through a different rationale. The refusal identifies the first differing revision and the last shared head so the desks can review their decisions independently. If you have trusted checksums, use `--expect-local-head-sha256` for the retained history, `--expect-head-sha256` for the incoming history, and `--expect-archive-sha256` for the base ZIP. The command checks ancestry within these files. Authors are self-declared and the check cannot establish which branch is authoritative.

### Review a refused fork

Give the receiving desk the original archive and both amendment histories. The following read-only command checks both histories and prints the actions on each original question since their last shared revision.

```sh
python3 incident_handoff.py compare-amendments base.zip current.json incoming.json
```

Each side lists its final action and the author label, revision and rationale of each intervening change. An empty list on one side means its shared action carried forward. Two branches can reach the same final action after different reviews. The report preserves both trails. It also distinguishes an identical history from either direction of continuation. Use `--format json` for structured output, `--expect-left-sha256` and `--expect-right-sha256` to pin the left and right heads respectively, and `--expect-archive-sha256` for the original archive. To accept a continuation, use `receive-amendments`. Choosing between conflicting judgments remains a reviewer decision.

## Transfer a corrected exchange

To give another reader a complete snapshot in one file, run `python3 incident_handoff.py export-amended base.zip history-1.json --expect-head-sha256 "$HEAD_1" --zip -o corrected.zip`. The new archive contains the five original inputs byte for byte, the corrected final and a new manifest. It includes the entire original case. Verify the printed archive digest separately and use `inspect-resolution` or `restore-resolution` to read it.

Keep the original ZIP and detached history together for further corrections. The snapshot names the latest assembler. Only the separate history records the individual revisions and authors.

## Triage a split

Run `python3 incident_handoff.py compare-amendments base.zip left.json right.json --triage`. The report first lists questions where one reviewer would keep the review open and the other would complete it. The remaining groups cover a different judgment at the same state, a reason change alone and matching final actions after edits. Each changed question appears in just one group. A reverted edit can therefore have a history even when no decision remains to reconcile. Each side’s timeline follows the summary. The command leaves both histories intact.

## Recover earlier work in the fictional example

Run `python3 incident_handoff.py export-amended base.zip history-2.json --revision 1 --zip -o first.zip`. You can recover the first corrected exchange even if only the latest history remains. Revision zero selects the archived resolution. Omitting the number keeps the usual latest export. The entire history must verify, including later revisions. An optional `--expect-head-sha256` still refers to the latest head.

Run `python3 incident_handoff.py check-amendments base.zip history-2.json --backlog` to follow the open questions through every revision. Add `--format json` for the same lists by original number. A question that closed and reopened is separate from work that stayed open throughout. A reason change alone does not interrupt a question’s open status. Both options use fictional watch exchanges only.
