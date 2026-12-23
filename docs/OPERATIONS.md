# Running Vision

The dashboard and API share the same local origin. Start in the repository root using `python3 app.py`, or `py -3 app.py` on Windows. Python 3.10 or higher includes all runtime dependencies. Node is only needed for optional frontend checks. Press Ctrl+C to stop.

## Configuration

| Name | Default | Purpose |
| --- | --- | --- |
| `VISION_DB`, or `--db` | `./data/vision.sqlite3` | Local index and synthetic review history. |
| `--port` | `8765` | HTTP listens only on 127.0.0.1. |
| `--public-rpc` | off | Allow imports through the keyless `https://ethereum-rpc.publicnode.com`. It sees your IP address and every address you import or watch, including live watches that are already on a schedule. `VISION_RPC_URL` takes priority. |
| `VISION_RPC_URL` | unset | Operator-supplied mainnet HTTPS RPC URL; no provider call occurs until a crawl. |
| `VISION_RPC_ALLOWED_HOSTS` | built-in public hostnames | Additional exact trusted hosts. No URL from the client, localhost, redirects, plain HTTP or userinfo. |

The provider is read-only. No signing library, private keys, wallets or write RPC methods are used. Some paid providers put a secret in their URL; supply it outside the repository. Don't paste it into issue threads, review notes or URLs sent to others. An allowlisted provider can still be unavailable or supply incomplete data.

## Crawling and resuming

The dashboard and `POST /api/crawl` index a single bounded account window. Omit `end` for the latest finalized window. To inspect meaningful historical activity, use a known block height from your research instead of assuming a quiet address will transact in the most recent eight blocks. To select an account, match its full Ethereum address, not a token symbol. An ERC-20 amount is indexed if that account was sender or recipient of the token transfer.

Use the bundled historical backfill CLI from the same directory:

```bash
python3 backfill.py --help
# With VISION_RPC_URL set, substitute the public address and finalized range of interest:
python3 backfill.py 0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48 --start 21000000 --end 21000015 --window 8 --retries 1
```

Add `--plan` to inspect the exact range without RPC credentials or a provider call. It prints `resumed_windows` and `pending_windows` from one read-only snapshot. A missing index leaves every window pending and creates no files. A pending window can require multiple provider requests. The plan gives no price or finality guarantee.

Combine `--plan --max-new-windows 1` to see the next batch without collecting it. The full pending list stays visible. `next_run` lists the new windows within the allowance, `deferred_windows` lists the rest and `next_window` is the first deferred interval or null. With `--newest-first`, the latest unsaved interval comes first. A later run checks local evidence again.

Use `--max-new-windows 1` in an ingestion run to save at most one new window at a time. Saved windows do not use the allowance. If work remains, status `paused` and exit 2 identify `next_window`. Repeat the same command to continue. Provider and commit failures still exit 1. Complete runs exit 0. The cap counts saved windows, including empty ones. Calls and retries within each window remain possible.

The CLI accepts up to 128 inclusive blocks per invocation, 1–8 blocks per window and at most two retries. Rerunning the same command resumes an exact saved account/range window after checking its block headers, event count, and links to the stored live event rows. New scans also record a SHA-256 over those rows. A nonempty scan from an older database is read again once to establish that record. Empty windows can resume with zero linked events. A matching checkpoint is local evidence, not independent provider corroboration. Each window is committed in one SQLite write transaction. Its headers must agree with both adjacent stored windows wherever present, including when importing older blocks after newer ones. Older databases retain parent evidence in saved scan records. A missing parent for an existing successor requires re-observing that successor. Failed windows leave earlier evidence intact. Repeated identical events are deduplicated.

A successful token transfer observation must match its receipt log by transaction, block, log index, emitting contract, topics and raw amount. Every scoped transfer in an already fetched successful receipt must also appear in the corresponding address filter replies. A self-transfer must appear in both directions but is indexed once. A known omission withholds the entire window; this check does not prove coverage of receipts that were never fetched. Receipts from before Byzantium can contain a state root without a success status. A window that needs such a receipt is withheld because Vision cannot establish execution success from it.

Each crawl attempt has a 60-second acceptance deadline, a request-count budget, and caps on blocks, events and response bytes. The transport checks remaining time between reads. If an operating-system DNS or socket call returns late, Vision discards the result before handing it to the index. Retries, backoff, SQLite lock waits and commit time are additional elapsed time. A provider can omit an observation without exposing the omission; the data is not a full node or independently verified proof.

### Inspect historical coverage and choose a window size

Use the same local database, address and inclusive bounds you would use for a backfill. This command works offline, even before the first collection.

~~~sh
python3 backfill.py 0x1111111111111111111111111111111111111111 --db data/vision.sqlite3 --start 10 --end 25 --compare-windows
~~~

Read `coverage` to find observed heights, gaps and overlap between distinct valid window bounds. Repeat scans of the same interval count once. The range includes only local evidence for that address that passes the existing checkpoint checks.

Inspect `options` for the exact work remaining at each allowed window size. A saved interval that covers only part of a proposed window cannot resume it. Use the size in `fewest_blocks` to minimize the total number of heights in pending windows or `fewest_windows` to minimize pending windows. Ties favor the smaller other count, then the wider size. The counts exclude retries and do not estimate provider requests or cost. Inspect specific intervals with `--plan --window N` in place of `--compare-windows`.

Use `--compare-windows --adaptive` to compare maximum widths instead of fixed widths. Each row uses the same mixed-width partition as `--plan --adaptive --window N`. For example, exact checkpoints 10–13 and 14–20 cover the range 10–20 at maximum width 7 or 8, even though no fixed width reuses both.

### Reuse different checkpoint sizes and collect recent blocks first

Add `--adaptive` to the offline `--plan` command or a bounded backfill. The window size becomes a ceiling. Vision partitions the requested span to minimize blocks needing fresh observations, then new windows, then total windows. Ties favor a wider first window. Only complete, exact checkpoints inside the request can be reused. For example, if 10–14, 15–16, 17–20 and 23–25 are saved for one address, the only missing window is 21–22.

Add `--newest-first` to reverse the chosen order without shifting boundaries. With blocks 30–45, `--window 6 --newest-first --max-new-windows 1` collects 42–45 first and pauses before 36–41. Rerun to continue. Use `--plan` without the pause limit to inspect the pending order offline. The default remains fixed windows from oldest to newest. The comparison table still describes the eight uniform sizes.

## Optional two-provider check for the Vault

### v1.3 capture and comparison

Open `/replay/` on the local workbench or visit the [static dashboard](https://eaudoon.github.io/Vision/). Both use the same release packet. Loading or filtering the report reads bundled evidence. The JSON includes the complete set of comparison sources and explicitly labels the diagnostic examples.

To reproduce the bundled comparison from the repository root, run the following commands.

```sh
python3 replay_compare.py > vision-replay-review.json
python3 replay_compare.py --verify vision-replay-review.json
```

To collect a **new dated observation**, these commands contact the two fixed, public Ethereum endpoints. They use the actual importer, the three single-block windows and both Vault topic filters. A provider-wide preflight transport failure stops further attempts against that endpoint. Keep the capture alongside the review so a reviewer can reproduce your export using that input.

```sh
VISION_RPC_ALLOWED_HOSTS=public.1rpc.io python3 capture_providers.py --public > capture.json
python3 replay_compare.py --capture capture.json > my-replay.json
python3 replay_compare.py --capture capture.json --verify my-replay.json
python3 app.py --replay-capture capture.json
```

An unsuccessful public capture writes its evidence and exits with status 1. The other commands work offline with that file. The dashboard server accepts the capture path at startup and uses that snapshot until restart. A verifier given the same capture can reproduce the decisions. Establishing who collected an independently supplied file requires its provenance.

### Compare two saved captures

Run `python3 replay_compare.py --compare-captures before.json after.json` with two provider capture files. The command rebuilds each replay offline against the pinned archive. Argument order defines the direction, even if the timestamps are identical.

The JSON report identifies each capture by its time and digest. It compares all six provider and block pairs and lists only changes in the decision label. A count of zero is distinct from an unavailable count (`null`). Read the label alongside the count because an incomplete observation may include a partial count. An empty `changes` list means the decisions agree. Use the individual packets to inspect differences in witnesses, amounts or timing. Fixture and diagnostic rows stay outside this comparison.

Run `python3 replay_compare.py --compare-observations before.json after.json` to see changes in the observed rows themselves. Two captures can have the same count and both disagree with the archive while reporting different amounts. The report pairs each provider and block, then matches rows by block-wide log index. It lists removed and added rows and shows both values for each changed field. A moved index appears as a removal and an addition. Raw amounts remain decimal strings.

Check `skipped` before interpreting an empty `changes` list. Only complete observations of the same block hash count toward `compared`. Missing or partial observations and different block hashes are listed separately with both decision labels. Skipping a comparison never implies a count of zero.

### Track retries across captures

Run `python3 replay_compare.py --attempt-history first.json retry.json later.json` with 2 to 20 saved captures. A skipped window and a failed connection can both yield `unavailable`. The history distinguishes them, including a retry that happened between two skipped windows.

The six provider and block pairs each have one `history` entry per file in argument order. Match positions with the times and digests in `captures`. Each entry shows the recorded attempt flag, recorded stage and rebuilt decision. A missing or invalid flag is `null`. If the observation identifies a different window, the flag and stage are both `null`. Read the decision before relying on a recorded stage. A `complete` stage alone does not establish a complete observation.

`transitions` counts adjacent changes in any of those three fields, once per pair of entries. Timestamps, error text and row contents alone do not count. Use `--compare-observations` to inspect row changes.

### Find temporary disagreements

Run `python3 replay_compare.py --observation-history first.json retry.json later.json` to compare each adjacent pair. A changed amount that later returns to its initial value appears twice even if the decision label never changed. Inspect each step's skipped windows. The report never compares across a gap.

Run `python3 replay_compare.py --provider-history first.json retry.json later.json` to locate files in which the two providers disagree with each other. Each block lists conflicts (`different` rows or a `different_block`) separately from unavailable evidence (`incomplete`). Equal observations can both disagree with the archive. Use `--compare-providers --capture retry.json` for the individual rows.

Both commands use 2 to 20 files in argument order. File numbers start at 1 and refer to the capture list, including repeated files.

### Capture sources and static reports

The operators publish keyless endpoints. The host override applies to this capture command and permits Automata's public endpoint. [Allnodes PublicNode](https://ethereum.publicnode.com/) · [Automata 1RPC network table](https://docs.1rpc.io/using-the-web3-api/networks)

For a static copy of the bundled comparison, run `python3 publish_report.py --output vision-site` with a new output directory. To give a reviewer the comparison from your saved capture, use the same capture for export and verification.

```sh
python3 publish_report.py --capture capture.json --output review-site
python3 replay_compare.py --capture capture.json --verify review-site/packet.json
```

To update the public site, a maintainer runs the **Publish the replay report** workflow on `main`. It rebuilds and verifies the bundled report, then copies it over the `gh-pages` branch. The `v1.2` archive on that branch stays in place. The workflow never runs by itself.

Serve all exported files together. For independent verification, give the reviewer the original capture separately. The static directory contains the derived packet, dashboard, atlas and license. An invalid capture leaves the output unwritten, and an existing output directory is preserved. The dashboard and atlas use relative links under a project subpath. Export and verification both run offline. The published [v1.2 report](https://eaudoon.github.io/Vision/v1.2/) and [original download](https://eaudoon.github.io/Vision/vision-balancer-vault-review.json) remain available.

### v1.2 provider comparison

Two-provider live importer verification remains open. To collect a separate public observation, run this from the repository root. The command contacts both public Ethereum endpoints and writes its results to the named local file.

```bash
VISION_RPC_ALLOWED_HOSTS=eth.drpc.org python3 provider_review.py --public > vault-providers.json
```

PublicNode and dRPC publish keyless HTTPS endpoints. The command grants the importer access to dRPC for this process. PublicNode is already on its allowlist. Each provider receives the Vault address in two log filters per block. Historical data access and quotas depend on the provider. [PublicNode Ethereum endpoint](https://ethereum.publicnode.com/) · [dRPC Ethereum API](https://drpc.org/docs/ethereum-api)

The command starts a fresh importer run for each provider and each of blocks 22,431,084, 17,034,870 and 17,034,869. It checks the provider’s finalized height, bypasses the SQLite index and checkpoints, then compares the block hash and full transfer rows with the pinned archive observations. The JSON keeps each provider’s decisions, expected rows and observed rows. A provider failure has a null observed count and an error. Incomplete archive coverage yields a null expected count while retaining the provider observation. Exit status 0 requires agreement for all six provider/block comparisons. A mismatch or unavailable result gives exit status 1 and preserves the other comparisons.

## API

| Method | Resource | Result |
| --- | --- | --- |
| GET | `/api/status` | Version, row counts, demo address, RPC configured flag (not a connectivity check). |
| GET | `/api/search?q=...` | Up to 100 events, matching labels, detected identifier, coverage and truncation flag. |
| GET | `/api/search-export?q=...` | Bounded search evidence, supporting crawl windows and checksum. `event_witnesses` maps each exported live event ID to a local `scan_id` in `crawl_windows`. A null witness means that the index lacks a saved link. Address searches can also include the 50 latest windows, including empty ones. |
| GET | `/api/labels` | Every label, with a symbol and decimals where a sourced value exists. Display only. |
| GET | `/api/scans` | Last 20 live crawl records. |
| GET | `/api/transfer-review` | Offline Balancer Vault review for the three fixed Ethereum blocks. Returns the versioned packet used by the dashboard download. |
| GET | `/api/replay-compare` or `/replay/packet.json` | v1.3 comparison with dated source observations, witness checks, field-level differences and an outer canonical SHA-256. |
| POST | `/api/crawl` | JSON `{"address":"0x…","blocks":2,"end":22500000}`; optional end. Returns window, observed event count, coverage and block hashes. |
| GET | `/api/case` | Fixed, fictional input, computed outputs, review history and boundary. |
| POST | `/api/simulate` | JSON `{"realized_gains":"3000","income":"180"}`. Recompute the demo with alternate declarations; never saves a case or review. |
| POST | `/api/review` | JSON `{"decision":"needs_data","note":"Review the fictional acquisition record."}`. Allowed decisions: needs_data, reviewed. Local baseline case only. |
| GET | `/api/evidence` | Fictional-case evidence; not an assessment, notice or verified court record. |

Valid money fields are **decimal strings**, not floating-point JSON numbers. `raw_amount` is an integer string; look at `decimals` before display or comparison. A 64-hex query might be a block or transaction hash, not proof that a matching transaction exists.

In an export, recompute the outer `sha256` by removing that field and hashing UTF-8 JSON using lexicographic keys, compact separators and unescaped Unicode (see `store.encode`). The nested calculation hash has its own defined payload in `reconcile.py`. Hashes are integrity checks, not independent authentication or tamper-proof audit custody. No export signs or transmits a transaction.

### Reviewing a transfer packet offline

Start Vision, open the transfer review and expand a block. Each decision compares the block hash and every transfer’s transaction hash, block-wide log index, emitting contract, indexed sender, indexed recipient and raw integer amount. Native ETH and internal movements fall outside the predicate. The report reads its evidence from the bundled fixtures and leaves the index and scan history untouched.

| Decision | Interpretation |
| --- | --- |
| `matched` | Both observations completed and their block hash and transfer rows agree. |
| `verified_zero` | The archive covers every receipt and log in the block. Both directional filter reads completed and the importer also returned zero matching transfers at the same hash. |
| `mismatch` | Both observations completed, with different block hashes or transfer rows. Inspect the two sides even when the counts agree. |
| `unavailable` | Evidence or replay coverage is incomplete. The missing observation has a JSON null count. |

To check a downloaded packet, run `python3 transfer_review.py --verify vision-balancer-vault-review.json` from a trusted checkout. The verifier checks the outer digest and rebuilds the packet against the pinned evidence, including coverage and witnesses. A successful exit validates the supplied packet for this fixture version. Two-provider live importer verification remains open.

## Troubleshooting

- **503 / no provider:** restart with `--public-rpc`, or configure `VISION_RPC_URL`. Synthetic examples remain available without it.
- **502 / provider unavailable:** verify your mainnet provider, allowed hostname, egress, quota and finalized/log/receipt method support. Try a smaller range. No partial success is committed. Do not paste the URL with credentials into a bug report.
- **409 / crawl in progress:** wait for the current local request to finish. The dashboard allows one crawl at a time.
- **0 events:** check the range and search the exact address. Zero means no supported match in that range, not inactivity everywhere.
- **Unknown token decimals:** inspect raw units. Do not infer decimals or price.
- **403 / local only:** use exactly the printed loopback URL. This server isn't intended to be exposed, multiuser, or put behind a proxy.
- **Data handling:** the SQLite file is local and unencrypted. Review notes persist; use fictional content only. Backups and deletion are operator-managed. There is no production access or retention policy.
