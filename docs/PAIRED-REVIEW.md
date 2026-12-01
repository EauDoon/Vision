# Compare two returned reviews

A sender can read two verified responses to the **same original incident handoff** together. The report aligns answers by their bound question numbers, wording, and alert evidence. Each question shows the two reviewer notes and dispositions alongside the exact fields, claims and observed values.

## Run offline

```sh
python3 incident_handoff.py compare-responses handoff.json left.json right.json
python3 incident_handoff.py compare-responses handoff.json left.json right.json --format json
python3 incident_handoff.py compare-responses handoff.json left.json right.json --format html -o reviews.html
```

Use the original handoff and two different returned responses in the existing 2.2 and 2.3 formats. The sender can run the command with only those three files and Vision. Text prints to the terminal by default. The self-contained HTML supports local reading and printing. It includes both reviewers' notes and the evidence they cite.

Supply `--expect-sha256`, `--expect-left-sha256` or `--expect-right-sha256` to check previously recorded digests. A duplicate response, changed handoff, invalid predicate or mismatched pin produces exit status 1 before report output. Formatting the same response differently still counts as a duplicate. For `--output`, select a new filename. Existing files are preserved.

## Interpret a question

| JSON category | What the two returns contain |
| --- | --- |
| `same-literal` | Both check the same field against the same literal. They can both support or both contradict that literal. |
| `different-literals-same-field` | Both check the same observed field using different expected values. The observation still comes from the one shared handoff. |
| `different-fields` | The reviewers tested different fields on the linked observation. |
| `one-field-check` | One returned a field predicate and one explicitly left the question unresolved. |
| `both-unresolved` | Neither submitted a field predicate. Both explanations are shown. |

The inspection list includes different comparisons, unresolved or contradicted claims, and notes whose text differs. For a shared question, two identical supported claims and identical notes produce no flag. A flag identifies something to inspect, and an unflagged result still requires human judgment about the question. Equality of note text is literal. Distinct notes can mean the same thing.

The report preserves each self-declared reviewer label and checksum. Different files can have the same label; different labels can come from one author. No ranking, vote, authorship authentication or case-state update takes place. A predicate about amount cannot establish motive or ownership.

## Worked round-5 acceptance

On unchanged public Vision 2.3, the synthetic watch collected both four-block windows across a process restart. The case export contained the second incoming fixture receipt at block 1100005. The released CLI prepared two questions against this alert and independently verified two genuine response-format files.

| Question | Left response | Right response | Expected comparison |
| --- | --- | --- | --- |
| Which window contains this receipt? | Supports `1100004..1100007` | Contradicts `1100000..1100003` | Different literals on the same field. Both read `1100004..1100007` from the witness. |
| What explains this transfer? | Unresolved, motive unknown | Supports `native:125000000000000000` | One field check. The recorded amount supplies no motive determination. |

The source case canonical digest was `af6665181e5d7ae78b8b3b70d2b89a5d7f6cb7130df1dda45b23d0b0afd0ddfa`. The handoff digest was `d48741ef98979bd93d0c89fccf559050464cd7e9c7946687a809d6d877edeb20`. The two response digests were `d96469e7d387758962e4a4b8012cd1dcb7fe6947b03915d5696260c61e13ecef` and `b739bc78dfbef438338a6f268844491151e90712f7ad3697e4dcf166c0f530f6`. A fresh run produces different digests because its observation times differ.

A second acceptance used two responses created by 2.3 with the same reviewer label and five questions on one alert. It produced all five categories. All ten answers matched the original case and the two single-response checks. Swapping the responses preserved the categories. A reformatted duplicate, a return to a reworded handoff, and a rehashed one-unit false claim each exited with status 1 and produced no report.

### Check independently

1. Use the [handoff and returned-response example](REVIEWER-RESPONSE.md) to create the sample handoff and left return. Use `respond` again for the right return with the dispositions in the table.
2. Run `check-response handoff.json left.json --format json` and the equivalent command for the right file. For each question, compare the two reports' selected field, claimed value and observed value.
3. Run `extract-source handoff.json -o original.json`. Use an independent JSON reader to find `fixture:eth:5` under `case.alerts[].evidence`. Its witness range is 1100004–1100007 and its raw amount is 125000000000000000 in the native asset.
4. Swap left and right. Their comments and claims must swap; the category and original observation must stay the same. Present the same response reserialized under another filename, or a return to a handoff with changed wording. Neither pair may produce a report.
5. Run `python3 -m unittest discover -s tests -p 'test_compare_returns_cli.py' -v` for the separate-process oracle and disconfirming cases, including a rehashed false claim and a wrong expected digest.

The output schema is `vision/paired-review@1`. No input conversion or database migration is needed.

After reading the comparison, the sender can [record justified decisions and prepare a follow-up handoff](SENDER-DECISIONS.md).
