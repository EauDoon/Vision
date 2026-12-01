# Reconcile a returned follow-up

A follow-up recipient answers newly numbered questions. The original sender needs to see which original question each answer belongs to, what the recipient checked, and which questions still need judgment. `reconcile-followup` reconstructs that chain from five files. It produces a local report and leaves the original case and decision intact.

## Read the return

Use the original handoff, the original two reviewer responses in their recorded left/right order, the [sender decision](SENDER-DECISIONS.md), and the detached response to the issued follow-up. In this example `next-return.json` is the receiver’s response to `next.json`.

```sh
python3 incident_handoff.py reconcile-followup \
  handoff.json left.json right.json decisions.json next-return.json

python3 incident_handoff.py reconcile-followup \
  handoff.json left.json right.json decisions.json next-return.json \
  --issued next.json --format json -o reconciliation.json
```

The first command also works when the sender has lost `next.json`. Vision rechecks the original decision and reconstructs the follow-up handoff deterministically from its questions, order, alert anchors and exact source case bytes. It checks the detached return against that reconstructed handoff. Supplying `--issued` additionally verifies the saved copy against the reconstruction. The JSON report records that extra check in `issued_copy_checked`. Reformatting the outer JSON preserves its canonical digest. Changing the embedded source file’s bytes changes its binding, even if those bytes parse to the same case.

For the retained receipt example, sorting the outer original handoff’s JSON keys and reissuing still produced the same 10,029 bytes as the 2.5 CLI. The raw issued-file SHA-256 was `6699a7cda3ea72f7481939746570b6ff9b5a8ec47b558a11b49e9aeb86e59fd1`. Digest pins use the canonical checksum inside the packet.

## Read by original question number

| Queue | Meaning |
| --- | --- |
| `retained-finding` | The sender previously adopted one side’s checked literal finding. The original decision and selected finding remain available. |
| `earlier-unresolved` | The sender recorded an unresolved question and requested no follow-up for it. |
| `returned-field` | The receiver tested a specific literal in the linked source. The report shows the claim, observed value, supported or contradicted disposition, and reviewer note. The sender still assesses its relevance. |
| `returned-unresolved` | The receiver explicitly left the follow-up unresolved. The report preserves the explanation and records no field comparison. |

`queues` uses original question numbers. Every row in `questions` carries its original text, question checksum, alert ID, evidence anchor, sender decision, and queue category. Reissued rows also carry their `followup_number` and `returned` record. For a question that was not reissued, both fields are null. Several original questions can cite the same alert. Question checksums, ordinals and the specific decision distinguish their follow-ups.

### The receipt example

The sender retained a window finding for original Q1. Original Q2 asked **“Why did it move?”** Both questions referred to alert 2. The sender reissued Q2 as follow-up Q1 asking **“Which exact raw amount appears in this receipt?”** The recipient checked `native:125000000000000000` against the native transfer’s integer raw amount. The values matched. The original Q2 therefore appears in `returned-field`, with its motive question and the narrower returned answer both visible. The amount supplies evidence of quantity. The reason for the transfer remains for the sender to assess.

### Acceptance with retained files

The retained sender decision `0adbe93b16f4ba730cacf9592250775b99f5523dcd4089ef3dc0bf67f1c8afba` reproduced issued handoff `649756780207836a4e1254dc2182ece46c4c3f10bef08068092f162b553d5478`. The CLI verified the detached return `523ff838c20b7cbdfaaeb8fdc734e27af487766649a93725f1fd5debefcfcdf7` both with the saved handoff and without supplying it. The queues contained original Q1 under `retained-finding` and original Q2 under `returned-field`. Both reports traced the quantity to event `fixture:eth:5` and the embedded source bytes to SHA-256 `e6f74aeceb38eda56e365803a395ce045b0bc253a93d4474b4723e55cd1a5c89`.

A separate three-question run used two follow-ups issued from v2.5 files. Original Q1 retained its earlier finding. Original Q2 mapped to follow-up Q1, whose receiver left ownership unresolved. Original Q3 mapped to follow-up Q2, whose receiver checked `native:125000000000000000`. The amount remained in the sender’s review queue. The returned notes and question digests matched the prior-version readbacks.

## Verify the inputs independently

If you previously retained the canonical checksums, pass any of `--expect-sha256` (original handoff), `--expect-left-sha256`, `--expect-right-sha256`, `--expect-decision-sha256`, `--expect-issued-sha256`, and `--expect-return-sha256`. The issued pin also works when its saved copy is unavailable. The report separately lists the raw source file checksum and the canonical case packet checksum. These unsigned digests bind file contents. The sender and reviewer names are self-declared.

To check the chain using the existing v2.5 commands:

1. Run `check-decision handoff.json left.json right.json decisions.json --format json` using `python3 incident_handoff.py`. Read the original question, action, selected finding and follow-up number.
2. Run `issue-followup handoff.json left.json right.json decisions.json -o reproduced.json`. The new file contains the deterministic follow-up. The command requires a fresh destination.
3. Run `check-response reproduced.json next-return.json --format json`. Compare its follow-up question checksum, anchor, disposition, field, expected value, observed value and note with the reconciliation row’s returned record.
4. To inspect the observations, run `extract-source reproduced.json -o recovered-case.json`. For the example above, find event `fixture:eth:5` in the attached alert’s evidence and read its raw amount and witness. Its block is 1100005 within window 1100004–1100007.

A mismatched sibling decision or return, swapped original sides, incorrect pin, rehashed false predicate, or decision without follow-ups fails before report output. File output requires a new destination. The workflow checks the entire chain before publishing the report. It performs no case-status transition and assigns no finding about an address owner or transfer cause.

Run the independent CLI acceptance suite with `python3 -m unittest discover -s tests -p test_reconcile_followup_cli.py -v`. The suite creates local fixtures, exercises four original questions citing the same alert, removes the saved issued handoff, and compares the new output with the prior decision and single-response readbacks.

After reconciliation, [record the sender’s final disposition](FOLLOWUP-RESOLUTION.md) to preserve which original reviews remain open.
