# Return a reviewer response

A Vision incident handoff can contain several questions about one alert. A detached response gives the sender one disposition per numbered question. The sender checks the small response file against their own original handoff. The case, handoff and database stay unchanged.

## Review and return

Inspect the handoff and read its questions, evidence and coverage. The following example assumes question 1 asks which window observed the second incoming sample ETH receipt, and question 2 asks why the transfer occurred. Use the question numbers and evidence from the handoff you actually received.

```sh
python3 incident_handoff.py inspect handoff.json
python3 incident_handoff.py respond handoff.json --by "Review desk" \
  --supported 1 window 1100004..1100007 "The committed window contains the receipt." \
  --unresolved 2 "The source contains transfer observations but gives no reason for the transfer." \
  --output response.json
```

Return `response.json`. It includes your notes, claims and references to the handoff. It does not contain the original case bytes. You must submit exactly one entry per question. A skipped question is rejected. Use `--unresolved N "reason"` when the question needs evidence outside the packet.

| Disposition | What the checker does |
| --- | --- |
| `--supported N FIELD CLAIM "note"` | Requires exact equality between the claim and the selected field of the question's linked event. |
| `--contradicted N FIELD CLAIM "note"` | Requires a well-formed claim that differs from the selected field. The report gives both values. |
| `--unresolved N "reason"` | Retains the reviewer's explanation and records that no field comparison was performed. |

| Field | Accepted literal |
| --- | --- |
| `event` | Exact event identifier, such as `fixture:eth:5` |
| `block` | Canonical unsigned decimal block height, such as `1100005` |
| `window` | Inclusive source witness range, such as `1100004..1100007` |
| `amount` | Asset and raw integer together, such as `native:125000000000000000` or `0x…:48000000` using a full lowercase token contract |
| `direction` | `in`, `out`, or `self` relative to the watched address |

## Check the returned file

```sh
python3 incident_handoff.py check-response handoff.json response.json
python3 incident_handoff.py check-response handoff.json response.json --format json
python3 incident_handoff.py check-response handoff.json response.json --format html -o reviewed.html
```

The sender's original file must verify through the 2.2 handoff reader. The returned file identifies its handoff digest, exact source-file digest and canonical case digest. Each answer also binds the question number, wording, alert and block witness in the handoff. Two different questions about the same alert remain distinct.

The report separates the sender's question, the reviewer's self-declared disposition and note, and the mechanical evidence check. A true amount claim can be irrelevant to a question about motive. Vision can check that exact amount and asset. A human must judge whether the reviewer answered the question. Completeness means every question has a disposition. An unresolved question remains unresolved, and the original case state is the state at export.

Optionally pass `--expect-sha256` with a previously recorded handoff digest and `--expect-response-sha256` with a previously recorded response digest. The latter is available on `check-response`. Checksums are unsigned. An internally valid response can be reauthored by a different person who has the handoff. An independently obtained digest can distinguish a different file, but a name in the file does not authenticate the reviewer.

When two responses arrive for the same handoff, use the [paired review workflow](PAIRED-REVIEW.md) to inspect both field claims and reviewer notes on each question.

## Reproduce the acceptance check

1. Using the [watch walkthrough](V2.md), collect both fictional windows, attach the incoming alert at block 1100005, and export the case. With the [2.2 handoff command](INCIDENT-HANDOFF.md), make a handoff with two questions pointing to that alert. Ask which window recorded it, then ask why the transfer occurred.
2. Recover the original file with `python3 incident_handoff.py extract-source handoff.json -o recovered.json`. The following independent check uses only the standard library and the original case fields.

   ```python
   import json
   from pathlib import Path
   case = json.loads(Path("recovered.json").read_bytes())["case"]
   event = next(a["evidence"] for a in case["alerts"] if a["event_id"] == "fixture:eth:5")
   print(event["block_number"], event["witness"]["window_start"], event["witness"]["window_end"])
   print(event["contract"] or "native", event["raw_amount"])
   ```

   The expected lines are `1100005 1100004 1100007` and `native 125000000000000000`.
3. Create the response in the example above and inspect it alongside the original handoff in a separate directory. The report should show two submitted dispositions, one equal field check, and one unresolved question. The original 2.0-format source and the actual 2.2 handoff were used in the release check.
4. Repeat with `--supported 1 window 1100000..1100003`, or omit question 2. Both attempts must fail before creating the response. A well-formed `--contradicted 1 window 1100000..1100003` can pass because the observed window differs.
5. Change only question 2's wording when preparing a second genuine handoff. Checking the first response against the second handoff must fail even if its case, alert IDs and observations are identical.
6. Run `python3 -m unittest discover -s tests -p 'test_response_cli.py' -v` for the separate-process coverage, including a rehashed false claim and the true-but-irrelevant amount example.

### Release observations

The pre-edit 2.2 checkout passed 201 tests and recovered the original case byte-for-byte. Its incident tool ended at intake and source recovery. There was no returned-answer command in that release. A separate recipient checked a 1,208-byte detached response against the handoff produced by that unchanged checkout.

| Evidence from this run | Observed value |
| --- | --- |
| Original case canonical SHA-256 | `0187383e892ac36428c9aefda3280591fbded00582f9e0d7cbc0d57c7b1cea0f` |
| Source bytes SHA-256 | `2640dad86fb2acaf54d79de69831eeb029046d79e2b603cd4819a31c260edc50` |
| Handoff SHA-256 | `e7d4e714b76c51e8992d373ecf2caeb604bec3a674bbd5f056e42f516baaaae9` |
| Detached response SHA-256 | `912e076142a7e61d13983b4a0fe6d796357e83c5d2ec50986875f37773427c22` |
| Direct observation | `fixture:eth:5`, block 1100005, window 1100004–1100007, native raw amount 125000000000000000 |
| Returned dispositions | Two of two submitted, one supported window predicate, one unresolved motive, zero case mutations |

Independent intake also rejected a one-unit amount error, an omitted second answer and substitution of a handoff with different wording but the same source and local IDs. A comparison of an actual amount against a motive question returned an equal amount predicate and left semantic relevance for human judgment. Regenerating a fresh case changes observation timestamps and digests.

The detached format is `vision/reviewer-response@1`. The checked JSON view is `vision/reviewer-response-report@1`. Existing handoffs and case exports need no migration. Response inputs are bounded to 256 KiB. Output paths use the existing create-only behavior.
