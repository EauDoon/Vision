# Compare two case exports offline

An investigator can save a case, continue collecting and reviewing, then compare the original export with a later one. The comparison reads two JSON files. It works after the local server is stopped and with the database unavailable.

## Run a comparison

In **Watch investigations**, open a case and choose **Download case packet**. Save it as `earlier.json`. After more collection or review, save a second export as `later.json`. Run these commands from the Vision checkout, using paths to your files.

```sh
python3 compare_cases.py earlier.json later.json
python3 compare_cases.py earlier.json later.json --format json -o changes.json
python3 compare_cases.py earlier.json later.json --format html -o review.html
```

With `-o` or `--output`, Vision saves the completed report to a new file. An occupied filename produces an error and preserves the existing file. Omit `-o` to print the report to standard output. The HTML opens directly in a browser, prints without a server, and includes case notes from the compared history. It works with JavaScript and network access disabled.

Each input must pass the same evidence verification as `python3 watch_cases.py --verify FILE`. The command reports which input failed and exits with status 1 before writing a comparison. It accepts files up to 16 MiB each. In a two-file comparison, valid differing or incompatible inputs produce an ordinary comparison and exit with status 0. Automation can read the JSON `relationship` field.

### Review a sequence of exports

Run `python3 compare_cases.py first.json second.json --then third.json --then fourth.json --format json` to see each adjacent change in queue and linked amounts. Supply three to eight exports in the order you want to inspect. The report compares the endpoints separately. Each number in `review_steps` marks the start of a step that needs attention, counting from 1. Inspect the step's relationship and conflicts. An incompatible pair has no impact calculation. File order cannot prove chronology.

For a printable handoff, replace `--format json` with `--format html -o sequence.html` or omit the format for text. **Reverses step** identifies the earlier entry or exit undone by this queue change, even when the endpoints match. An incompatible step resets that tracking. Leaving the queue need not mean resolution.

Add `--timeline` to a sequence to see changes hidden by matching endpoints. For example, `python3 compare_cases.py first.json second.json --then third.json --timeline` shows the lowest and highest linked net for each asset, the largest absolute departure from the first file among intermediate files (shown with its sign), and the final change. Ties use the earliest position. An asset absent from a file contributes zero linked units there.

The queue history groups each event into consecutive file ranges, flags events pending in every file and lists reasons at each entry or change. Positions start at 1 and do not measure elapsed time. If any pair differs in scope or conflicts, the combined tables are withheld and the report identifies those pairs. The adjacent steps remain available. JSON with this option uses `vision/watch-case-timeline@1`.

### Compare work on two copies

Run `python3 compare_cases.py left.json right.json --base original.json --format json` to isolate decisions recorded since the original on either copy. Both copies must match or extend the baseline, or the command exits 1. For each changed baseline alert, compare the two sequences of new decisions. Only changes on both sides ending in different states count as disagreements. Later attachments are outside this view. The report leaves the copies untouched and cannot establish shared origin.

Use `--format html -o copies.html` for a worksheet that separates disagreements, one-sided work and matching final states. Text shows the same groups by default. Read both decision trails, including intermediate changes. Keep the report with the original evidence.

## Read the result

| JSON relationship | Meaning |
| --- | --- |
| `identical` | Both verified packets have the same canonical content digest. |
| `forward-consistent` | The right packet contains additions consistent with extending the left packet. Shared observations and review history agree. |
| `reverse-consistent` | The left packet contains additions consistent with extending the right packet. |
| `order-indeterminate` | The content differs, but reversible settings such as a watch name or rule toggle do not establish which snapshot came first. |
| `divergent` | The records conflict. The report identifies differences such as a rewritten review history, contradictory evidence, or changes pointing in opposite directions. |
| `different-scope` | The case, watch, source, range or opening record differs. Both packets are summarized individually and cross-case changes are withheld. |

Both inputs identify the watched source, address and inclusive block range. A watch or case number identifies a record locally. Independent SQLite databases can reuse these numbers, and a backup can be opened and edited along two different paths. Every comparison reports `origin: unproven`. Even identical packets cannot authenticate a database, author or export time.

The coverage section identifies newly observed, newly observed empty, and left-only blocks. Observed event counts cover the entire bounded watch. Attached alerts represent a subset of that evidence and several alerts can reference the same event. The JSON includes attachment event IDs, per-alert evidence hashes, rule information, triage changes and history after the shared prefix. Joined records with contradictory witnesses are reported as conflicts.

## Worked acceptance case

Vision 2.0 produced the two input files during a real watch session. The first contained one alert from four observed blocks. The app was terminated, reopened against the same database, and collected its second window. A reviewer attached another alert, added a note and closed the case.

Vision 2.1 verified both original digests. It identified the four additional observed blocks (1100004–1100007), the newly observed empty block (1100007), the increase from three events to six, and the second attached alert on block 1100005. Swapping the files reversed the reported direction. An independent exercise also compared branch histories from a database backup and cases from separate databases with the same local IDs.

The earlier verifier accepted a recalculated synthetic packet checksum after its parent hash and coverage wording had been changed. The updated verifier checks the parent against the bundled synthetic source and the coverage statement against the declared source. It also checks links and measurements across the evidence, rules and histories. For RPC sources, it verifies internal consistency using the exported evidence. The comparison does not contact a provider.

## Compatibility

The `vision/watch-case@1` input format is unchanged. Existing genuine Vision 2.0 exports remain readable. Malformed or contradictory inputs that previously passed can now fail. The comparison emits a separate `vision/watch-case-comparison@1` report. It reads no SQLite database and requires no migration.

## Review separate investigations from one watch

Run `python3 watch_cases.py --verify first.json --with-case second.json --report counterparties` to group linked transfers by address and asset. Each event contributes its raw amount once. Each matching alert keeps its own case reference. Dismissed alerts remain linked. Self transfers and missing recipients are separate groups, and self transfers leave the net unchanged.

Use `--report rework` to find decisions that changed even when the current queue is empty. A return to new counts as a reopening. Moving directly between reviewed and dismissed counts as a reversal. Each entry retains the transition ID, timestamp, originating case, alert and current status.

Both reports accept a single verified export or up to four distinct cases with matching watch and coverage. To compare two versions of the same case use `compare_cases.py`.

## Compare what changed for the reviewer

Run `python3 compare_cases.py earlier.json later.json --impact` to add two tables. The first compares net raw amounts per asset across linked transfers. A second rule matching a transfer already attached adds no amount. The second table lists events entering or leaving review, changing reasons or remaining pending. Closing a case can still leave unreviewed alerts. Swapping the files reverses the comparison.

Use `--format json` for `vision/watch-case-impact@1` or `--format html` for a printable report. A divergent history or different scope withholds both tables and returns a null impact in JSON. The original report stays available without `--impact`.

## Recover the context of a fictional watch

Run `python3 watch_cases.py --verify case.json --report fixture-context` to see observed sample transfers absent from the export. Add `--with-case other.json` to combine cases from the same watch and coverage. The report preserves multiple links to the same transfer, including dismissed alerts. An unlinked transfer might still have been reviewed elsewhere.

Choose `--report fixture-funding` to find the minimum hypothetical opening quantity that keeps each asset nonnegative at every observed step. A later credit cannot cover an earlier debit. The result shows the first deficit, running changes and closing quantity after that opening amount. Both reports require the bundled synthetic watch. They omit unseen heights and make no claims about actual holdings.
