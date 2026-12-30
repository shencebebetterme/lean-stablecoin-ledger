# Lean Stablecoin Ledger

[中文](README.zh-CN.md) · [Import RPC and SQL exports](docs/rpc.md) · [Normalized format](docs/profile.md) · [LeanFactory](https://github.com/shencebebetterme/LeanFactory) · [Apache-2.0](LICENSE)

**Every checkout balance agrees at all five commits. Two deposits still went to the wrong orders.**

A payer sends 1,000,000 base units to each of two checkout addresses. The notification for the second payment arrives first. A faulty SQLite worker matches by payer and price and books this transfer to order 4101. Its actual deposit address belongs to **4102**. The next payment hides the mistake in every balance report.

This experiment runs locally on Ganache with both [OpenZeppelin ERC-20](contracts/CheckoutToken.sol) and [Circle's FiatTokenV2_2 through FiatTokenProxy](scripts/circle.mjs). The defect is deliberately introduced in the [merchant's order lookup](scripts/merchant.py). All assets are six-decimal test tokens. No public transactions, customer records or issuer services are involved.

## Reconcile a merchant export

Bring an independent order register, canonical JSON-RPC headers and receipts, token balance reads, journal rows and per-order balances. [The guide](docs/rpc.md) covers CSV and read-only SQLite backups. Use Lean 4.35.0 and Python 3.11+ with the standard library. No RPC endpoint, private key or Node installation is needed for replay.

```sh
lake build
out=$(mktemp -d)
python3 -S scripts/from_rpc.py examples/rpc/circle "$out/audit"
python3 -S scripts/from_rpc.py examples/rpc/circle "$out/audit" --verify
```

In [the Circle example](examples/rpc/circle/), a single transaction pays two orders. The two log indices are 0 and 1. After a fork the same transaction appears in another block. A later refund of 0.250001 leaves the two deposits at **0.984566** and **1.234567**. [The alternate SQL export](examples/rpc/controls/circle-by-amount.csv) has the same balances at all five commits, yet misassigns both receipts.

Exit 0 means closed and reconciled, 1 a proven discrepancy, 2 an input or tool error and 3 pending. Check the outer verdict. A pending window with complete evidence can already have a valid accounting proof. [The receipt proof](StablecoinLedger/Rpc.lean) keeps the full transaction order and original event positions. Large exports use an explicitly reported selection of relevant logs. [The guide](docs/rpc.md#what-the-kernel-checks) describes the evidence boundary.

## Replay a normalized recording

With [Lean 4.35.0](lean-toolchain) and Python 3.11+ installed, run from this repository. The replay needs no Node.js, network or Python packages.

```sh
lake build
python3 -S scripts/verify.py examples/good.json
python3 -S scripts/verify.py examples/bad.json  # expected exit 1
python3 -S scripts/contrast.py examples/circle/good.json examples/circle/bad.json
```

In the [rejected recording](examples/bad.json), inspect `frame: 1`, the second commit. The `journal` diagnostic names the transaction beginning with `0xd563e254`. Its observed posting under order 4101 has one excess copy. The required posting under order 4102 is missing. The checker verifies both count inequalities in Lean. It accepts arbitrary row order inside each atomic batch.

| Commit, zero-based | Chain or service observation | Deposit 4101 | Deposit 4102 | SQL 4101 | SQL 4102 |
|---|---|---:|---:|---:|---:|
| 0 | First payment has one confirmation | 1,000,000 | 0 | 0 | 0 |
| 1 | Both payments confirmed, second notice first | 1,000,000 | 1,000,000 | 1,000,000 | 1,000,000 |
| 2 | Reorg, both transactions mined in different blocks | 1,000,000 | 1,000,000 | 1,000,000 | 1,000,000 |
| 3 | Refund mined, awaiting a second confirmation | 750,000 | 1,000,000 | 1,000,000 | 1,000,000 |
| 4 | Refund confirmed | 750,000 | 1,000,000 | 750,000 | 1,000,000 |

The table applies to **both** workers. A full repair at commit 2 also hides the mistake from an end-of-run audit. In the two JSON files only four order IDs differ, on the credits and their reversals. [The paired proof](scripts/contrast.py) erases only journal order IDs, confirms that everything else agrees, and shows that no Boolean classifier seeing only this projection can decide the full property for all traces.

| OpenZeppelin example | Circle example | Confirmation rule and result |
|---|---|---|
| [baseline](examples/baseline.json) | [baseline](examples/circle/baseline.json) | One confirmation, no notices, both payments found by scan |
| [good](examples/good.json) | [good](examples/circle/good.json) | Two confirmations, seven journal rows, 14 notices across five commits |
| [alternate](examples/alternate.json) | [alternate](examples/circle/alternate.json) | Three confirmations, five journal rows across six commits |
| [bad](examples/bad.json) | [bad](examples/circle/bad.json) | Two confirmations, identical balances, crossed credits at commit 1 |

## Keep or verify the evidence

```sh
out=$(mktemp -d)
python3 -S scripts/verify.py examples/good.json --write "$out/Good.lean"
python3 -S scripts/verify.py examples/good.json --verify "$out/Good.lean"
python3 -S scripts/contrast.py examples/good.json examples/bad.json --write "$out/Pair.lean"
python3 -S scripts/contrast.py examples/good.json examples/bad.json --verify "$out/Pair.lean"
```

The single-record verifier returns **0** for acceptance, **1** for a kernel-checked rejection and **2** for malformed input, certificate mismatch or a tool error. Both `--write` and `--verify` preserve that verdict, including for a rejection. Writes require a new file. The paired command returns 0 only after proving the contrast and 2 on error. Both commands regenerate the source in memory and compare exact bytes. Only regenerated source is passed to Lean with `--trust=0`. Changing even the JSON whitespace requires reissuance.

## What Lean establishes

The [entry point](StablecoinLedger.lean) proves `sound` and `complete` for the typed trace. The checker compares adjacent views for journal changes and all observations of a block for consistency. The specification covers the **whole committed journal at every cut**.

- [Block depth and routing](StablecoinLedger/Model.lean) follow a contiguous suffix after a common anchor. `ready_iff_depth` relates the accepted prefix to a block-height threshold. Each transfer must match a dedicated deposit address and payer. A single full payment may be followed by bounded refunds.
- [Cross-view consistency](tests/History.lean) follows from `Valid.same_block`. Two observations with the same block hash must have identical height, parent and ordered transfers, even across a switch away from a branch and back.
- [Journal transport](StablecoinLedger/Journal.lean) proves that reversing disappeared postings and entering new ones takes any selected net from the previous canonical rebuild to the next. The event identity includes chain, token, block hash, transaction hash and log index. A re-mined transaction has a different occurrence.
- [Prefix reconciliation](StablecoinLedger.lean) proves the amount for every selection of keys and orders. Each eligible occurrence contributes its signed amount exactly once in the net, each absent key nets to zero, and SQLite balances agree. A spurious credit and its immediate reversal in the same commit still violate the required batch.
- [Attribution diagnostics](StablecoinLedger/Diagnostics.lean) compare multiplicities. A rejected certificate proves `¬ Valid sample` and the first failure category. On a journal mismatch it also proves each displayed excess or missing row.

## Recapture with real implementations

```sh
./scripts/check.sh
npm ci --ignore-scripts --no-audit --no-fund
./scripts/check.sh --capture
```

For Circle as well, fetch the pinned [v2.2.0 release](https://github.com/circlefin/stablecoin-evm/tree/405efc100c016ed1a437063b6274b4e24ea7b8b1). The script checks the SHA-256 digest before reading Solidity source files in memory. The archive is never unpacked onto the filesystem.

```sh
out=$(mktemp -d)
rev=405efc100c016ed1a437063b6274b4e24ea7b8b1
curl -fLsS "https://codeload.github.com/circlefin/stablecoin-evm/tar.gz/$rev" -o "$out/circle.tar.gz"
./scripts/check.sh --circle "$out/circle.tar.gz"
```

To save fresh recordings separately, run `python3 -S scripts/capture.py "$out/oz"` and `python3 -S scripts/capture.py --circle "$out/circle.tar.gz" "$out/circle"`. Use new directories. Tested on Node 24.15.0, npm 11.12.1, Python 3.13.2 and SQLite 3.47.1. Ganache can report a µWS native module warning and then use its Node.js fallback. It runs in process without binding a port.

The [capture](scripts/chain.mjs) verifies deployed code, checks successful receipts against viem-decoded events and direct calldata, compares `eth_getLogs` against receipts, reads `balanceOf`, and uses a real local snapshot/revert. [The harness](scripts/capture.py) runs three separate worker processes for each commit. Termination before COMMIT must leave no changes. Termination after COMMIT simulates a lost acknowledgement. A fresh retry must leave the journal, active rows and balances unchanged.

The [offline SQLite regression](tests/check.py) starts with an empty database at a head where both payments and the refund already qualify. Its only notifications are two copies of the refund. The worker finds both deposits by scanning, posts them before the refund, then reverses all three rows when a subsequent view returns to the anchor. Replaying the branch in another notification order restores the correct balances. Each step also checks an immediate retry.

`--capture` compares the four OpenZeppelin records byte for byte. `--circle` also rebuilds the Circle implementation, its library and proxy and compares the other four. Dependencies for these local tests are pinned in [package-lock.json](package-lock.json). The older compiler and contracts in the Circle path reproduce that release's build.

## Scope

The merchant policy is narrower than [ERC-20](https://eips.ethereum.org/EIPS/eip-20). It assumes new, initially empty deposit addresses and complete, ordered receipt scans for the selected checkouts. A confirmation count is an application rule. The node, canonical branch choice, completeness of the RPC and SQL exports, and mapping of external orders to the policy remain trusted. The proof concerns supplied observations. It does not verify consensus, an issuer, SQLite power-loss behavior, token backing or a deployed service. See the [profile and trust boundary](docs/profile.md) before adapting it.
