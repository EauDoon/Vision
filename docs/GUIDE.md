# Guide

Every feature, screen by screen, then the command-line tools. Start with the [README](../README.md) if you have not run Vision yet.

- [Chain explorer](#chain-explorer)
- [Address flow dossier](#address-flow-dossier)
- [Watch investigations](#watch-investigations)
- [Compare two address windows](#compare-two-local-address-windows)
- [Inspect the bundled Vault receipts](#inspect-the-bundled-vault-receipts-offline)
- [Compare Balancer Vault replays](#compare-balancer-vault-replays)
- [The fictional cost-basis example](#the-illustrated-report-one-sale-two-cost-lots)
- [Read real blocks](#read-real-blocks)

## How amounts and names appear

Vision stores and exports raw integers. The screens also show a readable amount when the decimals are known:

- ETH always has 18 decimals.
- The fictional UNIT token carries its decimals in the sample records.
- For nine well-known live contracts, such as USDC, WETH and stETH, the decimals come from the sourced **Label directory**. The match is on the exact contract address, so a token that copies a symbol gets no unit.
- Any other token shows raw units and says that its decimals are unverified.

Fictional labels never name a live address. A label does not identify the person behind an address or imply any indexed transfer.

## Chain explorer

**Open sample address** loads six fictional transfers. Search accepts an address, a transaction or block hash, a block number, an event ID or a label. An address search shows its label, the direction of each transfer, and links to its dossier and to a new watch. Select a name in the **Route** column to search that party.

**Transfer source** isolates fictional examples or live observations. **Transfer order** lists the newest or oldest first. **Largest first** compares one asset, so enter that asset under **Filters**.

Open **Filters** for the rest, then choose **Apply filters**:

| Filter | Meaning |
|---|---|
| Account direction | Incoming, outgoing or self transfers of an exact address. Self transfers count only in the self view or the unfiltered view. |
| Counterparty | Transfers between the searched address and a second one. |
| Asset | `native` for ETH, or a token contract. |
| Raw amount limits | Inclusive, in the smallest unit of the chosen asset. |
| From and until UTC | For example `2025-03-12T09:30:00Z` through the instant before `2025-03-15T09:30:00Z`. The end is exclusive. |
| First and last block | Both inclusive. |

Filters apply before paging and carry into the export. Equal timestamps sort by source and event ID. **Next page** continues after the last visible record, even when several records share a timestamp. **Previous page** reloads the earlier results from the current index. **Export indexed evidence** downloads the reviewed page, up to 100 matches, with its filters. Fictional-only exports omit live scan history. Scan history still describes the wider address.

A link such as `http://127.0.0.1:8765/?q=0x1111111111111111111111111111111111111111` opens the explorer with that search.

## Address flow dossier

Open <http://127.0.0.1:8765/dossier>, or choose **Open flow dossier** beside an address. For each asset the dossier shows the totals in, out and net, a diagram of the largest counterparties, and the running net flow over time. The tables below list every counterparty, day and transaction. The charts cover the four assets with the most transfers. All other assets are in a table.

Select an asset, counterparty, day or transaction to narrow the dossier. Each active filter has a link that clears it and keeps the others. **All assets** also clears the amount limits. **More filters** has the same fields as the explorer. Filters apply before the 2,000-event limit. Above that limit the dossier shows no partial totals and asks for a narrower range.

Observed flow is not a balance, and no new blocks are fetched. Scan coverage always refers to the original address.

| Download | Contents |
|---|---|
| Evidence JSON | The full packet with its SHA-256. |
| Transfers | One row per indexed transfer. |
| Timeline | Each asset starts at zero. Incoming amounts add to the running raw net and outgoing amounts subtract. Tied timestamps use block number, then event ID, without inferring execution order. |
| Transactions | Totals by transaction and asset, to reconcile several legs. |
| Daily flows | Totals by observed UTC day and asset. Days without matches have no row. |
| Counterparties | Totals by peer and asset. Self-transfers are omitted. Transfers with no recipient are labeled. |

## Watch investigations

A watch collects a fixed block range for one address, applies your rules and keeps the evidence of each case. **Set up the sample** builds a complete one on the fictional data. [The V2 walkthrough](V2.md) goes through each step.

**Rules.** The minimum is a raw amount. The form shows the readable value as you type. New windows are checked as they are collected.

**Inbox.** Choose **Group matching alerts by event** to count transfers once across rules. Open a group to review individual alerts under the same filters. Use **Case attachment** to isolate unattached alerts before triage. Choose **All alerts for this event** to clear other inbox filters and see the same event across rules, or enter an exact **Alert event ID** to narrow the current view.

**Cases.** Title and note searches show why each investigation matched and its latest matching note. **Attached alert rule** finds cases linked to that rule, even when paused. With an event filter, the same attached alert must match both. Select **Find cases for this event** to see investigations linked through any rule on this watch, including closed cases. This replaces earlier case filters. Compare two exports offline with `python3 compare_cases.py earlier.json later.json`. [Comparison guide](CASE-COMPARISON.md).

**Review rule coverage.** In Watch investigations, select **Find gaps and overlaps** to see which saved transfers match zero, one or several enabled rules. Expand a group for block numbers, transfer IDs and matching rules. These counts reflect the current predicates, including transfers still awaiting evaluation. Pausing a rule removes it from this view and keeps its existing alerts.

**Watches awaiting evaluation** links to watches with pending rules, including watches without alerts. A saved block counts once even if several enabled rules need it. Saved empty blocks count too. Missing observations and paused rules stay out of the total. Open the watch and evaluate the rules individually or together. The same read-only views are available at `/api/watch/rule-map/ID` and `/api/watch/pending-evaluations`.

**Revise a watch rule.** Fill the draft form with the new conditions and a distinct name. Select **Compare with draft** beside an enabled rule. Expand the retained, added and removed lists to inspect the transfer IDs. These reflect matches on the saved blocks, even if no alerts were previously created. If the change looks right, choose **Replace with**. Vision pauses the old rule, saves the new one and evaluates the observed blocks together. Existing alerts, reviews and cases remain available under the paused rule. Even retained matches get fresh alerts. If collection advanced, compare again first. Both rules count toward the 32-rule limit.

**Review a watch case:** [prepare a handoff](INCIDENT-HANDOFF.md), [verify a response](REVIEWER-RESPONSE.md) or [compare two returns](PAIRED-REVIEW.md). Then [record decisions](SENDER-DECISIONS.md), [reconcile follow-up answers](FOLLOWUP-RECONCILIATION.md) and [close the review](FOLLOWUP-RESOLUTION.md). You can [archive and restore the inputs](RESOLUTION-ARCHIVE.md) or [amend a judgment](RESOLUTION-AMENDMENTS.md).

## Compare two local address windows

After starting Vision once to create the sample index, run this command from the checkout.

~~~sh
python3 dossier.py --db data/vision.sqlite3 --address 0x1111111111111111111111111111111111111111 --dataset synthetic --before 1100001 1100003 --after 1100004 1100006
~~~

Both intervals are inclusive. Read the later net minus earlier net for each asset in raw units. The peer list shows addresses observed in only one interval and those whose net flow changes sign for that asset. A missing peer has a null amount. Self transfers and missing recipients are outside the peer list. Add `--asset native:ETH` or a contract address to narrow both intervals.

For the fictional sample, use `--direction in`, `out` or `self` to compare like movements. Add `--asset native:ETH --min-raw 750000000000000000` to compare only transfers of at least that size. Both `--min-raw` and `--max-raw` include their endpoints and require a single asset. All selected reports use the same filters in both windows. Self transfers have no counterparty.

Add `--drivers --csv > peers.csv` to take the fictional comparison into a spreadsheet. Import raw numbers as text to preserve every digit. Each row includes one asset and counterparty, both block ranges, filters, signed nets, their difference and the two packet identifiers. A missing recipient leaves the peer blank. A peer absent on one side contributes zero there. With no matches the file contains only the header. For other reports or self transfers, use JSON.

For the fictional sample, add `--drivers` to see how each counterparty contributes to the net change, including those whose transfers kept the same direction. Each asset is ranked separately by absolute change. A missing recipient has a null peer. Self-transfers have no effect on the net.

Use `--peak-blocks 2` to locate the busiest two consecutive blocks in each fictional window. Results include event IDs in the earlier and later intervals, in that order. Ties use the earliest start. A window without matches has no peak. The width must fit both windows. Both options respect the address, peer and asset filters.

For a fictional comparison, add `--gross-flows` to separate incoming, outgoing and self-transfers for each asset. Each direction shows both raw totals and the later total minus the earlier one. Equal opposing movements can leave a zero net even when both are large.

Add `--quiet-blocks` to find the longest stretch without a matching fictional transfer in each window. The result includes both endpoints, the total number of quiet blocks and the number of distinct quiet stretches. The first stretch wins a tie. A fully occupied window has no quiet stretch. Both options respect the peer and asset filters, so a gap only describes the selected records.

The command opens the selected index read-only. Choose `--dataset live` for locally saved observations. If either range has unscanned heights, the report lists the gaps, withholds both comparisons and exits 1. No provider is contacted. Add `--peer 0x2222222222222222222222222222222222222222` to compare the sample Treasury alone. Address coverage still applies to the original address. Add `--per-block` to compare windows of different lengths. Each asset keeps its totals and gains an exact net rate for each interval and the later rate minus the earlier rate. Rates divide by every block in the inclusive interval, including blocks without matches. A value like `1750000000000000000/3` is an exact fraction of raw units per block.

Use `--concentration` on the fictional sample to rank counterparties by their share of incoming or outgoing raw units in each window. The denominator is the filtered total for that asset and direction. Self-transfers are excluded. A null peer means a missing recipient and a null share means the total is zero.

Add `--omit-transactions` to find comparisons that depend on one fictional transaction. Each row removes all matching events from one transaction and recomputes the later net minus the earlier net for each affected asset. A reversal requires opposite signs. Reaching zero does not count. The index stays unchanged.

Use `--volume-span 70` to find the shortest consecutive span containing at least 70% of each asset's raw volume in each direction. Select any whole percentage from 1 to 100. All events within a block stay together. The earliest span wins a tie and a zero total yields a null span.

With adjacent windows, add `--split-sweep` to see whether moving the dividing line changes the sign of the net difference. Each inclusive range gives possible final block heights of the earlier window and the resulting later net minus earlier net. Counts include splits at empty blocks. Both tools operate only on the selected fictional transfers.

## Inspect the bundled Vault receipts offline

Use `python3 transfer_review.py --flows` to total raw transfers by contract and counterparty across the three saved blocks. Each address includes the block, transaction and log references. A verified empty block is listed separately. An unavailable or mismatched observation prevents a combined total.

Use `python3 transfer_review.py --coverage` to account for every saved log, including the block with zero matches. Each position counts under the first exclusion shown or under Included. A group’s example index is block-wide. Failed and empty receipt counts can overlap.

Run `python3 transfer_review.py --transaction 0xcd474a3f5b5e3995dc1c2c0c6d63ce14787cea8c1203af11c7170a7d62985da4` to see all 30 projected logs in that receipt, the two matches and each exclusion. An empty receipt still has a status. A missing hash only establishes absence from these three blocks.

Compare `python3 transfer_review.py --explain-log 22431084 136` with the same command at index `138`. The first log records an approval and the second records a transfer. The report shows the receipt outcome, topic count, signature, Vault position and the matched transfer or exclusion reasons. The index starts at zero across the block. Both commands use only the bundled data and retain the packet digest.

## Compare Balancer Vault replays

The [local dashboard](http://127.0.0.1:8765/replay/) compares archived Ethereum receipts, a constructed importer replay and dated provider observations for three pinned blocks. For the Vault, the archive found two matching logs in block 22,431,084, two in 17,034,870 and none in 17,034,869. A missing observation is not a zero. The capture summary counts confirmed attempts even if the provider failed to respond. Missing or unreadable attempt flags are reported separately as unknown. Pick a cell to inspect the underlying evidence. A row with two valid addresses unrelated to the Vault is marked outside Vault scope. An unreadable address leaves the direction unavailable.

After inspecting one or more cells in **Compare sources side by side**, choose **Return to previous filters** to restore the selection you had before the first cell. Keyboard focus returns to the last cell you inspected. Changing a filter, switching diagnostics, opening another selection or reloading ends that inspection.

Each block, source and decision choice shows how many comparisons you would get with the other filters unchanged. Counts include diagnostic examples only when enabled. A zero means no comparisons match that combination.

Use **Expand all comparisons** to review every visible comparison together. **Collapse all comparisons** returns to the summaries. Opening cards leaves the share link and downloads unchanged. Changing the filters starts with closed cards.

Expand a comparison and read **Replay witness** to compare the requested height with both returned header heights. Receipt requests include attempts that stopped before a log list arrived. A returned empty list counts as a reply. The comparison decision tells you whether the full evidence matched.

The dashboard displays compact UTC times such as `20261120T0818Z` as `2026-11-20 08:18:00 UTC`. Omitted minutes and seconds display as zero. The downloaded packet retains the original timestamp.

For a selection from a different packet, review the saved criteria before choosing **Apply saved filters to this packet**. This option appears only when all filters are available. The dashboard recomputes the selection from the open packet and ignores the saved rows. Use the original packet to verify those rows.

For a spreadsheet, choose **Download visible rows (CSV)**. Each visible comparison includes the block, source, kind, decision, both counts and packet digest. A blank observed count means unavailable. Read a recorded zero alongside the decision because an incomplete comparison can also show zero. Empty views export just the column headings. Use JSON to reopen a view.

To share a filtered view, choose **Download visible comparison summaries (JSON)**. The selection includes the block, source, decision and diagnostic setting even when there are no matches. An unavailable observed count is saved as `null`. Incomplete comparisons keep any valid partial count, including zero. In the dashboard for the same packet, choose **Open saved selection**. Vision checks every matching row before restoring the filters. Earlier summaries without filters remain readable as JSON but cannot restore a view. The complete reviewer packet stays unchanged.

Changing filters or reopening a selection also puts the packet digest in the shareable address. If that address now serves a different packet, Vision shows the current packet without the shared filters and warns you. Choose **Apply filters to this packet** to run the same filters on the new evidence. The results can change. Older links without a digest still use the available packet. If a link contains conflicting values or a filter is unavailable, Vision warns you and leaves all shared filters off. An empty selection stays empty until you change it. When clearing just one filter would reveal comparisons, the dashboard shows how many. Choose a button to clear only that filter and keep the other settings, including your diagnostic choice. Choose new filters to update the address. To trace how the evidence was assembled, open **Evidence atlas**. The links back to the report keep your filters and packet digest, even after you inspect a different component. **Replay comparisons** and **Open the reviewer packet** bring the selected section into view once its data loads.

To compare the two providers **within one capture**, run `python3 replay_compare.py --capture saved.json --compare-providers`. The provider list gives the left and right order. Only complete observations of the same block hash get row comparisons. Two providers can agree with each other while both disagree with the archive.

To follow a transaction through those windows, use `python3 replay_compare.py --capture saved.json --trace-transaction HASH` with its full hexadecimal hash. Each source and block lists every matching Vault log. An empty list means no matching scoped rows in that evidence. A null result means the observation is unavailable or incomplete. Check block hashes before comparing across sources. Both commands work offline and use the bundled capture when you omit `--capture saved.json`.

To compare two saved provider captures offline, run `python3 replay_compare.py --compare-captures before.json after.json`. The [decision change report](OPERATIONS.md#compare-two-saved-captures) lists which provider and block changed and shows both decisions. To see which observed rows or fields changed even when the decisions agree, use `python3 replay_compare.py --compare-observations before.json after.json`.

To see which windows were skipped, retried or reached a different stage across 2 to 20 files, run `python3 replay_compare.py --attempt-history first.json retry.json later.json`. [Read the attempt history](OPERATIONS.md#track-retries-across-captures).

Export and verify the reviewer packet against the bundled archive:

```bash
python3 replay_compare.py > vision-replay-review.json
python3 replay_compare.py --verify vision-replay-review.json
```

For the earlier [transfer review](http://127.0.0.1:8765/#transfer-review), run `python3 transfer_review.py > vision-balancer-vault-review.json` then `python3 transfer_review.py --verify vision-balancer-vault-review.json`. [Original snapshot](https://eaudoon.github.io/Vision/v1.2/) · [Archive provenance](../fixtures/balancer-vault/README.md) · [Comparison release notes](V1.3.md).

## The illustrated report: one sale, two cost lots

![Fictional $5,000 sale: $2,000 opening-lot cost, $750 from the next lot, and $2,250 realized gain.](../static/report-figure.svg)

A fictional $5,000 sale uses $2,750 of FIFO cost basis, leaving $2,250 of gain. That is not a tax bill. Read the [illustrated report](https://github.com/EauDoon/Vision/raw/refs/heads/main/static/vision-field-note.html) offline, or extract the [source ZIP](https://github.com/EauDoon/Vision/archive/refs/heads/main.zip) and open `static/report.html` with its sibling files. [Worked example](FIELD-NOTE.md).

### Review the fictional example offline

Run `python3 reconcile.py --sale 2026-05-01T00:00:00Z 0.55 2200` to model an extra fictional sale. At USD 2,200 per unit it consumes the remaining half of the February purchase and 0.05 of the April reward. The result separates this sale from annual totals and shows the closing lots. The sale follows existing events at the same instant. Insufficient inventory anywhere in the year blocks the calculation.

Use `python3 reconcile.py --omit buy-2` to see what happens when a source is missing. The March sale falls short by 0.5 units. The diagnostic withholds totals and closing lots when blocked. Repeat `--omit` for different records. Removing only `reward-4` leaves gains unchanged and reduces income to zero. Both commands run on a fresh fictional sample in memory.

To see what a different purchase price would change, run `python3 reconcile.py --price buy-2 1600`. The hypothetical sale basis rises to USD 2,800. The JSON keeps the original prices and identifies each assumption separately. Repeat `--price EVENT USD` for distinct events (`opening-1`, `buy-2`, `sell-3` or `reward-4`). No record is saved.

Run `python3 reconcile.py --price buy-2 1600 --price sell-3 2020 --attribute` to see why the combined fictional gain is unchanged. One assumption lowers the gain by USD 50 and the other raises it by USD 50. The report compares each assumption with the same original sample and shows combined changes to gains, income and closing basis.

Run `python3 reconcile.py --monthly` to follow all twelve months of fictional inventory. Each opening carries over the previous closing. Additions include purchases and income lots. Removals show the quantity and FIFO basis used by sales. Months without activity stay visible. The report stops if quantities or basis do not reconcile.

Run `python3 reconcile.py --period 2026-04-01 2026-06-30` for a quarterly review. The dates include both endpoints in UTC. Earlier sales reduce the opening inventory, so April starts with half a unit and USD 750 of basis. The reward brings closing basis to USD 930. The period report omits annual declarations.

Run `python3 reconcile.py --lots` for a CSV showing each starting purchase or reward, how much of its basis the sale used and how much remains. The opening purchase is exhausted. Half of the second purchase remains alongside the untouched reward.

Compare several hypothetical declarations in one run. Supply a name, realized gains and income in that order, all amounts in USD.

```sh
python3 reconcile.py --scenario original 2000 100 --scenario matched 2250 180 --scenario offset 2251 179
```

The JSON shows reconstructed minus declared values for each field independently. Equal and opposite differences still need review. Choose up to 32 distinct names. Invalid entries stop the whole comparison. Both commands use only the fictional sample, leave saved reviews alone and calculate no tax liability.

## Read real blocks

Imports are off by default. The quickest way to turn them on is the keyless public endpoint:

```bash
python3 app.py --public-rpc
```

This uses `https://ethereum-rpc.publicnode.com`. That provider sees your IP address and every address that you import or watch. Live watches with a saved schedule start to use it as soon as the server starts, so pause them first if that matters. [Provider details](https://ethereum.publicnode.com/).

To use another provider, set `VISION_RPC_URL` in the server environment to a trusted Ethereum mainnet HTTPS endpoint with finalized blocks, transactions, receipts and logs, then restart. It takes priority over `--public-rpc`. Check its quotas and keep credentials out of source and logs. For other trusted hosts, set `VISION_RPC_ALLOWED_HOSTS` to their exact comma-separated hostnames.

```bash
VISION_RPC_URL=https://ethereum-rpc.publicnode.com python3 app.py
```

```powershell
$env:VISION_RPC_URL = "https://ethereum-rpc.publicnode.com"
py -3 app.py
```

The explorer reads 1 to 8 finalized blocks at a time. The [operations guide](OPERATIONS.md) covers longer backfills. Finality is the provider's assertion. Vision indexes successful nonzero top-level ETH transfers and ERC-20-shaped logs involving the queried address. A token contract search is not a download of every transfer it emitted. Empty results apply only to the searched blocks and event types.
