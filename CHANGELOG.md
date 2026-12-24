# Changelog

Changes that affect how Vision is used, newest first. Release evidence and limits live in the [verification record](docs/VERIFICATION.md).

## Unreleased

Group linked evidence by transaction or see which events and asset amounts would disappear without each case. Both reports run on local case exports.

Use `compare_cases.py --then … --timeline` to find temporary net changes by asset and consecutive runs of pending work across a sequence of case exports.

Compare fictional address windows by direction and exact amount. Export the change for every asset and counterparty to CSV with the source packet identifiers.

Use, change and share Vision under the MIT license.

Use one layout and navigation on every workbench screen, in light and dark themes, from 320 pixels up.

See readable amounts, dates and party names in the explorer, dossier and watch pages. Raw integers stay in the records and exports. Decimals for nine well-known live contracts come from the sourced label directory, by exact address.

Read an address dossier as charts: the largest counterparties and the running net flow of each asset. A rejected form now returns the form with your entries instead of raw JSON.

Search first: results open above the import form, and the less common ledger filters sit behind **Filters**. An address search names the address and links to its dossier and a new watch.

Build a complete sample investigation with one button.

Import real blocks with `python3 app.py --public-rpc`. The keyless public endpoint stays off unless you ask for it.

Search large indexes faster. On 200,000 events an exact address, hash or block lookup took 151 to 176 ms before and takes under 4 ms now.

Fix the watch page and an unscoped search on Python 3.10, where every request without a query string failed.

Print case comparisons and handoff reports to a redirected Windows console, which failed on the arrow character.

Open `/watch` and `/dossier/` without a 404, and enter `native` for ETH in the dossier as in the explorer.

Page through indexed transfers oldest first and export a UTC timeline of running raw net flows for each asset in an address dossier.

Group matching alerts by transfer and look up investigations by an attached alert’s rule.

Filter address dossiers and all their downloads by a UTC interval or an exact single-asset amount range.

Recover unselected reviewer checks and compare two sender decisions, including changes to follow-up numbering.

Inspect an entire bundled receipt by transaction hash and account for every included and excluded log by block.

Find every alert for an event across rules and read the latest matching note in investigation search results.

Trace queue reversals across saved case exports and reconcile competing decisions on two copies in text or printable HTML.

Filter address dossiers by transfer direction and download transaction totals with a separate row for each asset.

Trace temporary row changes across saved captures and locate the files where two providers disagree or lack comparable evidence.

Reconcile a review shift from saved cases and rank alerts by total waiting time across reopenings.

Preview capped backfills offline and compare how much work remains when saved checkpoints have different widths.

Retry interrupted alert and investigation filters from the first page. Changing filters clears previous selections, while a failed request for older results keeps the rows already loaded.

Reconcile month-by-month inventory in the fictional FIFO example and isolate each hypothetical price change's effect on gains, income and closing basis.

Find the shortest block interval covering a chosen share of fictional volume and compare net changes at every possible split between adjacent windows.

Trace changes between consecutive saved case exports and identify differing triage decisions on two copies of an earlier case.

Reconstruct alert wait times at a shift cutoff and identify events shared or covered exclusively by each rule in saved cases.

Rank fictional flows by counterparty share and test how omitting each transaction changes an address comparison.

Read related case histories together and measure time to first alert decisions from saved exports.

Explain net changes by counterparty and find the busiest consecutive blocks in each fictional address window.

Recover an earlier fictional sender snapshot from the latest history and follow open questions across all corrections.

Compare standalone fictional resolution ZIPs and reissue the original open questions from an archive alone.

Find observed fictional transfers absent from case exports and calculate the minimum opening quantity for each asset in order.

Model an additional fictional sale across FIFO lots and diagnose the first inventory shortfall when source events are omitted.

Review transfers in a UTC time interval and rank one asset by exact raw amounts across pages and exports.

Summarize the bundled Vault receipts by contract and counterparty, and inspect why a specific log qualified or was excluded.

Compare the net change in linked transfers and the review queue across two versions of an investigation.

Reconcile counterparties across linked case exports and find reopened or reversed review decisions.

Compare flows for one counterparty across two windows and see exact per-block changes across unequal spans.

Find saved transfers missed by all enabled rules or matched by several, and locate watches with unevaluated blocks before alerts appear.

Export a complete corrected resolution archive and separate state disagreements from judgment and reason changes on amendment branches.

Read a verified resolution ZIP directly and group open questions by event with the reason each remains open.

Reuse saved windows of different sizes in one backfill and choose to process the most recent window first.

Model a price correction in the fictional FIFO example or reconcile a shorter period with its opening and closing lots.

Find watches with new alerts or open cases and reuse a watch’s rules on another watch of the same source type.

Triage selected alerts together or open one investigation with multiple linked alerts in a single operation.

Compare the two saved provider observations directly or trace one transaction through the archive and both observations with `replay_compare.py`.

Inspect historical checkpoints offline with `backfill.py --plan`. Pause and resume after a chosen number of new windows with `--max-new-windows`.

Separate fictional examples from live observations in the transfer ledger. Page past the first 100 matches and export the current page with its source filter.

Preview an unsaved rule against observed transfers. Evaluate a single enabled rule on saved blocks without advancing the other rules.

Use `watch_cases.py --verify FILE --report flows` for deduplicated case transfers or `--report timeline` for the combined case and triage history.

Focus the alert inbox on one rule and triage status. Find open or closed investigations by a phrase in their titles or notes across all pages.

Open a transaction in the local address dossier to inspect and export its transfers. Download per-asset counterparty totals without regrouping the event CSV.

Isolate one token contract or native ETH in the local address dossier and both downloads. Keep a counterparty or block range selected while switching assets.

Filter an address dossier and both downloads by counterparty. The optional `peer` address filters transfers in both directions before the event limit. Scan coverage stays tied to the original address.

Track skipped windows, retries and stage changes across 2 to 20 saved captures with `--attempt-history`.

Compare observed rows from two saved captures offline, including changed amounts when both decision labels stay the same.

Compare two saved provider captures offline to see which block decisions changed and the counts on each side.

Return to the original filtered comparisons after visiting several cells in the replay matrix. The restored downloads use that original selection.

Reuse the filters from an older selection on a new replay packet. Reviewers must choose to rerun the filters, and the new results use only the open packet.

Open or close all visible replay comparisons together. Filtered-out evidence stays outside the selection.

Preview the number of matching comparisons for every block, source and decision before changing a replay filter.

The replay dashboard exports visible comparisons to CSV. Each row identifies its packet and distinguishes unavailable counts from zero.

Editing either declared amount clears the fictional case preview. A calculation that finishes after the edit can no longer show differences for old amounts.

When a replay view is empty, reviewers can see which single filters would restore results and clear one without losing the rest of the view.

The Evidence atlas opens the selected report section even when the replay packet loads after the rest of the page.

The replay dashboard shows both header heights and separates receipt requests from receipts with returned log lists.

The Evidence atlas now keeps the selected replay comparisons when you return to the report.

The replay dashboard opens captures with compact UTC times that omit seconds or specify only the hour.

The replay dashboard no longer labels an unrelated transfer as outgoing when an incomplete observation includes a row outside the Vault.

The capture summary now distinguishes confirmed provider attempts from unknown attempt status, matching the individual comparison cards.

A saved comparison now reopens when the packet contains an unreadable count. The original observation stays in the full packet.

Recipients can reopen a saved replay selection, including an empty result, on a dashboard with the same packet. Vision checks the filters and matching rows before replacing the current view.

The replay dashboard displays compact UTC timestamps such as 20261120T081754Z and preserves the exact original packet for download.

The static replay exporter accepts `--capture FILE`. Reviewers can open the dashboard for that observation and verify its downloaded packet with the same capture. [Static export commands](docs/OPERATIONS.md#v13-capture-and-comparison).

The offline case comparison accepts `-o FILE` to save a text, JSON or HTML report. It verifies both exports before saving and preserves any file already at the destination. [Compare two case exports](docs/CASE-COMPARISON.md).

The search view and evidence export reject an unknown or repeated filter. This lets readers catch a mistyped query before downloading a broader set of transfers.

Recipients can accept a verified amendment history that extends their current copy. The CLI refuses an older or divergent branch and preserves the incoming bytes for existing readers. [Receive updates](docs/RESOLUTION-AMENDMENTS.md#receive-updates-from-another-desk).

## 2.9.0 (1 Dec 2026)

- Correct selected sender judgments against a verified archive. The detached history preserves who changed each question, the reason for the correction, and its predecessor.
- Verify the full history against a trusted revision checksum and export the effective final for existing readers. [Correction workflow](docs/RESOLUTION-AMENDMENTS.md).

## 2.8.0 (1 Dec 2026)

- Pack a verified final review and its five supporting inputs into one offline exchange archive. A receiving operator can restore all six original files together and recheck the final disposition in Vision 2.7.
- The archive records the raw byte count and SHA-256 of each input. The receiver can pin the archive file and the canonical sender resolution. [Recovery workflow](docs/RESOLUTION-ARCHIVE.md).

## 2.7.0 (1 Dec 2026)

- Record how the sender uses each returned field comparison and whether review of the original question stays open. Unanswered follow-ups retain an explicit open disposition.
- Verify the detached sender record against the original review files and recover the open-question list. [Workflow and compatibility evidence](docs/FOLLOWUP-RESOLUTION.md).

## 2.6.0 (1 Dec 2026)

- Reconcile a returned follow-up with the sender's original questions and decisions. See which field checks need sender judgment and which questions reviewers left unresolved.
- Recover the exact issued handoff from the original files when the outgoing copy is missing. A saved copy can also be verified against that reconstruction. [Workflow and compatibility evidence](docs/FOLLOWUP-RECONCILIATION.md).

## 2.5.0 (1 Dec 2026)

- After comparing two returned reviews, record a justified decision for each original question. A later reader can verify the chosen field comparison against both returns and the source.
- Issue a follow-up handoff containing only the questions the sender requests, with their original alert anchors and exact case bytes. Existing handoff readers can open it. [Sender decision workflow](docs/SENDER-DECISIONS.md).

## 2.4.0 (30 Nov 2026)

- Compare two distinct returned reviews against the original handoff. See both reviewers' literal claims, exact observations, dispositions and notes in one question-by-question report.
- The report identifies different expected values, different fields and unresolved answers. It preserves each response checksum and makes no inference about authorship or the meaning of prose.
- Existing case, handoff and response formats are unchanged. [Workflow, independent oracle and acceptance record](docs/PAIRED-REVIEW.md).

## 2.3.0 (30 Nov 2026)

- Return a detached reviewer response against an existing incident handoff. Each question has one disposition, including an explicit unresolved reason when the case lacks evidence.
- Check a submitted field claim against its linked event and window. Text, JSON and offline HTML show the original question, self-reported reviewer note, claimed value, observed value and exact result.
- Existing handoffs and case exports keep their formats. The [acceptance example](docs/REVIEWER-RESPONSE.md) includes an independent source check, false support claim, unresolved motive and a different handoff with colliding local IDs. No database migration is required.

## 2.2.0 (30 Nov 2026)

- Prepare a read-only incident handoff containing an existing case export and up to 12 questions tied to specific alert evidence.
- Verify and inspect a received handoff offline in text, JSON or printable HTML. Check a previously recorded handoff digest or recover the original case bytes for independent verification.
- Existing 2.0 and 2.1 case exports are accepted in their original format. [Handoff guide and limits](docs/INCIDENT-HANDOFF.md). No database migration is necessary.

## 2.1.0 (30 Nov 2026)

- Compare two exported case packets offline. Text, JSON and self-contained HTML reports show coverage, evidence and review-history changes in the supplied order. The reader distinguishes compatible extensions, reversals, conflicting records, different scopes and changes whose order cannot be established.
- Fixed case verification for synthetic parent-block hashes and source-specific coverage claims. The stricter reader also checks measurement types, rule and event consistency, and local history links. Genuine 2.0 exports keep their original checksums.
- [Run a comparison and interpret the result](docs/CASE-COMPARISON.md). No database migration is necessary.

## 2.0.0 (30 Nov 2026)

- Save, rename, archive and restore bounded address watches. Collect or schedule read-only windows with durable cursors, block witnesses and explicit observed, empty and unobserved ranges.
- Seek and replay saved blocks offline. Use exact-unit rules to create deduplicated alerts, triage the inbox, and attach observations from one watch to a case.
- Keep case notes and decision history through closure, reopening and server restarts. Download and independently verify the evidence packet with `watch_cases.py --verify`.
- Existing databases gain the new tables when opened. See the [workflow, migration and acceptance ledger](docs/V2.md).

### Earlier work included in 2.0.0

- Fixed: `python3 app.py --db PATH` now stops with `Cannot start Vision: ...` and exit status 1 when the path is a directory or is not an SQLite database. It used to end in a Python traceback.
- Changed: `python3 app.py --help` describes `--port` and `--db`.
- Docs: the README opens with what Vision is, who it is for and a quick start. Per-release notes moved from the top of the README to this file.

## 1.4.0 (26 Nov 2026)

- Added the [evidence atlas](https://eaudoon.github.io/Vision/atlas.html): a map from the pinned archive to the verifier, with a source directory that works without JavaScript and a read-only JSON view of the selected component.
- Added **Compare sources side by side** and **Download visible comparison summaries** to the replay comparison.
- Replay filters travel with the page URL and survive the local redirect from `/replay` to `/replay/`.
- Release check: reopen a filtered public link and confirm that the complete downloaded packet still matches the pinned digest.

## 1.3 (20 Nov 2026)

- Added the replay comparison for the Balancer Vault across three pinned Ethereum mainnet blocks, with a reviewer packet and `python3 replay_compare.py --verify`. See the [v1.3 notes](docs/V1.3.md).

## 1.2

- Added the Balancer Vault transfer review against archived receipts, with `python3 transfer_review.py --verify`. See the [archive notes](fixtures/balancer-vault/README.md).

## 1.1

- Added the illustrated field note for the fictional case. See the [v1.1 notes](docs/V1.1.md).
