<p align="center"><img src=".github/assets/banner.svg" alt="Vision. An evidence-first workbench for Ethereum: search an address or transaction, inspect the transfers behind a label, and export exactly what the local index saw. A replay comparison checks an importer against archived receipts block by block. Shown as two rows of three blocks under a scanning frame; two pairs match in green and one differs in amber." width="100%"></p>

# Vision

Search an Ethereum address, see where its money moved, and export the evidence behind every number. Vision runs on your computer with Python and SQLite. It has no packages to install, no account and no wallet connection.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/dossier-dark.png">
  <img src=".github/assets/dossier-light.png" alt="The address flow dossier for a fictional wallet. It shows 48 UNIT in, 19.25 out and 28.75 net, a diagram of the counterparties and a running net flow chart." width="100%">
</picture>

## Quick start

You need Git and Python 3.10 or later.

```bash
git clone https://github.com/EauDoon/Vision.git
cd Vision
python3 app.py
```

Open <http://127.0.0.1:8765>. On Windows, use `py -3 app.py`.

Vision starts with six fictional transfers, so every screen works offline. To look around without a clone, open the [published replay report](https://eaudoon.github.io/Vision/).

## Three things to try

1. **Follow an address.** Choose **Open sample address**, then **Open flow dossier**. Select any counterparty, asset, day or transaction to narrow the view.
2. **Run an investigation.** Open **Watch investigations** and choose **Set up the sample**. Vision collects eight blocks, applies two rules and leaves four alerts for you to review or turn into a case.
3. **Read real blocks.** Restart with `python3 app.py --public-rpc`, then import up to eight finalized blocks for any address. This uses a public endpoint that sees your IP address and every address you import or watch. To use your own provider, set `VISION_RPC_URL`.

## What each screen answers

| Screen | Question |
|---|---|
| Chain explorer | Which saved transfers involve this address, transaction or label? |
| Address flow dossier | Who sent and received each asset, when, and what is the net? |
| Watch investigations | Which transfers match my rules, and what did we decide about them? |
| Vault transfer review | Does the importer find the same transfers as archived receipts? |
| Replay dashboard | Where do two providers and the archive agree or differ? |
| Reconciliation | How does a fictional FIFO cost basis differ from a declaration? |

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/watch-dark.png">
  <img src=".github/assets/watch-light.png" alt="The alert inbox of the sample investigation, with filters, a case form and an alert for 0.125 ETH." width="100%">
</picture>

## Work from the command line

Each tool runs offline on local files. Add `--help` for its options.

| Command | Use |
|---|---|
| `dossier.py` | Compare the flows of one address across two block windows. |
| `backfill.py` | Import a longer block range, with resume and retry. |
| `transfer_review.py` | Inspect the bundled Balancer Vault receipts, or verify a packet. |
| `replay_compare.py` | Compare or verify saved provider captures. |
| `watch_cases.py`, `compare_cases.py` | Verify a case export, or compare two. |
| `incident_handoff.py` | Prepare a case for another reviewer. |
| `reconcile.py` | Test sales, prices and missing records in the fictional example. |

`backfill.py` needs a provider for new blocks. The [guide](docs/GUIDE.md) has examples and explains how to read each result.

## What you can rely on

- **Observed, never inferred.** Vision lists the blocks it has read. A missing row does not prove inactivity.
- **Exact amounts.** Raw integers are stored and exported. A readable amount appears only when the decimals are known.
- **Fiction stays separate.** Sample data is labeled and never mixes with live observations.
- **Checkable exports.** Each JSON packet carries a SHA-256. It detects changed bytes. It does not prove who made them.

Vision reads native ETH transfers at the top level of a transaction and ERC-20 transfer logs. It does not see internal calls, prices, other chains or the person behind an address.

![Vision's two separate paths: public chain observations flow into indexed evidence; fictional priced records flow into deterministic reconciliation and human review.](docs/flow.svg)

## Documentation

- [Guide](docs/GUIDE.md): every screen and command
- [Watch investigations](docs/V2.md) and [case handoffs](docs/INCIDENT-HANDOFF.md)
- [Operations](docs/OPERATIONS.md): settings, API, backfills and troubleshooting
- [Verification record](docs/VERIFICATION.md), [UI tests](docs/UI-TESTS.md) and [changelog](CHANGELOG.md)
- [Worked example](docs/FIELD-NOTE.md): one fictional sale, two cost lots

## Development

```bash
python3 -m unittest discover -s tests
python3 report.py --check
```

The unit tests are offline and use the standard library. The browser tests need Playwright. See [UI tests](docs/UI-TESTS.md).

**Local research only.** The server listens on loopback and has no login. Do not put it behind a proxy, and do not load taxpayer, KYC or private case data.

## License

[MIT](LICENSE). The Balancer Vault archive in `fixtures/` keeps its [own MIT notice](fixtures/balancer-vault/LICENSE).
