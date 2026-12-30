# Reconcile a merchant's JSON-RPC and accounting exports

[中文](rpc.zh-CN.md) · [Runnable directory](../examples/rpc/circle/) · [Importer](../scripts/from_rpc.py) · [Receipt theorems](../StablecoinLedger/Rpc.lean)

Use this offline check for a small batch of dedicated checkout addresses. It answers which order each observed transfer affected, what the journal should contain after every commit and whether all transfers have reached the configured confirmation depth. No network connection, transaction signing, private keys or database writes are required. Keep customer exports and generated evidence private. Both include addresses and order data.

## Try the accepted and rejected cases

Use the [pinned Lean toolchain](../lean-toolchain) and Python 3.11+ from the repository root. The examples use local contracts and test units.

```sh
lake build
out=$(mktemp -d)
python3 -S scripts/from_rpc.py examples/rpc/circle "$out/accepted"
python3 -S scripts/from_rpc.py examples/rpc/circle "$out/accepted" --verify
cp -R examples/rpc/circle "$out/crossed"
cp examples/rpc/controls/circle-by-amount.csv "$out/crossed/journal.csv"
python3 -S scripts/from_rpc.py "$out/crossed" "$out/rejected"  # exit 1
python3 -S scripts/from_rpc.py examples/rpc/circle-duplicate "$out/duplicate"  # exit 1
```

In `crossed`, view 1 is the first wrong credit. Both payments were in a single transaction. The log at index 0 belongs to order 4102 and the log at 1 to 4101. An alternate SQLite lookup matched by payer and amount. Read `ledger.discrepancy.extra` and `missing` to see the exact block, transaction, log index and incorrect order. In `circle-duplicate`, a second full payment to an already paid address violates the order policy even though the token accepts it.

## Interpret the outer verdict

| Exit | Status | What was established |
|---|---|---|
| 0 | `accepted` | Every supplied journal cut reconciles. Every order has a qualified full payment and no selected log is awaiting depth, including refunds. |
| 1 | `rejected` | The kernel proved a violation on the supplied ledger. Check `ledger.frame`, `ledger.reason` and its optional row discrepancy. |
| 2 | input or tool error | Malformed or contradictory exports, unavailable tooling, limits or byte mismatch. No successful decision was issued. |
| 3 | `pending` | If `verified=true`, the ledger reconciles so far. Check `confirmations`, `unseenOrder` or `orphaned`. If `verified=false`, read `detail` and obtain the missing evidence. |

A valid accounting prefix can contain zero posted funds. A fully refunded order can also reconcile. Inspect each order's `state`, `posted` and `wallet` in base units. `accepted` is a statement about this closed accounting window. It does not establish spendability, statutory finality, issuer backing or permission to credit funds again.

The output directory must be new. A complete input produces four files.

- `trace.json` is the normalized trace. The [ordinary payment profile](profile.md) remains unchanged. Direct mints use `stablecoin-ledger/mint/1`.
- `Proof.lean` is the normalized ledger certificate. Recheck with `python3 -S scripts/verify.py "$out/accepted/trace.json" --verify "$out/accepted/Proof.lean"`. This command covers ledger consistency alone.
- `Evidence.lean` binds the four input files, normalized trace and ledger proof by SHA-256. It also contains typed header, receipt, log, balance and decimal observations, the projection proof, coverage counts and decision theorems.
- `report.json` includes the outer verdict, inner ledger diagnosis, input and output hashes, per-order event keys, removed occurrences and confirmation counts. Missing evidence produces this file alone.

To check a prior audit, repeat `from_rpc.py INPUT_DIR OUTPUT_DIR --verify`. It compares the entire output set byte for byte and runs only locally regenerated Lean source. JSON whitespace and CSV line endings affect the binding. Retain the repository revision and toolchain with archived results.

## Prepare four UTF-8 files

### 1. Independent policy

Start with [policy.json](../examples/rpc/circle/policy.json). Read the registration from your order system before examining receipts. Use exactly these fields.

| Field | Meaning |
|---|---|
| `version`, `kind` | Integer 1 and either `payment` or `mint`. |
| `chainId`, `token`, `decimals` | Positive EVM chain ID, 20-byte contract address, token decimals from 0 through 18. The anchor's `decimals()` response must agree. |
| `anchorHeight`, `anchorHash`, `confirmations` | Common starting height and hash plus a positive depth including the transaction's own block. Every deposit must start at zero and the journal must be empty at this cut. |
| `orders` | One to eight entries with unique positive integer `id`, distinct nonzero `deposit`, `payer`, and decimal strings `due` and `refundCap`. |

For ordinary payments, the permitted payer is a nonzero address outside the deposit register. A payment must equal the amount due. Refunds go back to that payer, after payment and within the aggregate cap. A direct mint uses a zero sender and zero refund cap. [MintValid.distinct](../StablecoinLedger/Rpc.lean) separates these policies. A mint alone does not identify a bridge order or authenticate a CCTP source. Verify the bridge source, asset registration and full order-to-receipt association separately.

### 2. Canonical RPC observations

Use [views.json](../examples/rpc/mint/views.json) for one snapshot or [a list of views](../examples/rpc/circle/views.json) for multiple commits. The latter has one top-level key `views`. Each view covers the entire segment from the same excluded anchor to that cut's head, in increasing block order. Include empty blocks. An empty `blocks` list represents a return to the anchor. For a reorganization retain both the old and replacement views. A log key includes chain, token, block hash, transaction hash and block-wide log index.

| Key in each view | Export |
|---|---|
| `chainId` | Raw hex quantity from `eth_chainId`. |
| `anchor`, `blocks` | Full `eth_getBlockByNumber(height, false)` results. Keep `number`, `hash`, `parentHash` and `transactions` with ordered hashes. |
| `receipts` | One `eth_getTransactionReceipt` result per transaction in the listed blocks. Include reverted and unrelated transactions. Preserve every log, emitter, topic, data, block and transaction position. |
| `transactions` | Optional full set of `eth_getTransactionByHash` results. When supplied, every position must agree. Contract calls can emit transfers internally. |
| `decimals` | Object with `token`, anchor `blockHash`, `result` from `eth_call decimals()`. |
| `balances` | For every deposit at the anchor and head, an object with `blockNumber`, `blockHash`, `token`, `account`, `result` from `eth_call balanceOf(account)`. If these blocks coincide, include one read per deposit. Additional intermediate reads are checked against event deltas. |

Use lowercase `0x` followed by hex digits. RPC quantities use minimal encoding. Addresses are 20 bytes, hashes, topics and call return values 32 bytes. Preserve ABI zero padding. Bare method results and JSON-RPC 2.0 result envelopes are accepted. A null result or provider error is pending. Never replace missing receipts with empty logs. The importer validates transaction membership, global log order and successful event emission. A removed log is inconsistent with a canonical receipt. If a provider omits the optional `removed` field, the log is treated as active only inside its matching canonical block and receipt.

For the configured token, retain every Transfer involving either side of a watched deposit. Transfers to unrelated addresses such as a separate fee collector are excluded. Missing transaction receipts or balance observations block the audit. A complete journal export with a missing required posting is a proven accounting failure.

### 3. Journal increments and 4. Posted balances

Export [journal.csv](../examples/rpc/circle/journal.csv) and [balances.csv](../examples/rpc/circle/balances.csv) from the same database snapshot per view. Preserve these exact headers.

```csv
view,chain_id,token,block_hash,tx_hash,log_index,order_id,delta
```

```csv
view,order_id,balance
```

- `view` starts at 0. Include each newly committed journal row exactly once, without deduplication or reassigning its order. A reversal negates the original amount at its original key. A view with no changes has no journal rows. Export a balance for every order in every view, including zero.
- IDs and indices use unsigned decimal integers. Amounts are decimal text in token units, for example `1.234567` and `-0.250001` for six decimals. Negative journal amounts can be refunds or reversals. Extra precision, exponents, grouping separators, rounding and negative zero are rejected. After exact scaling the SQL integers must fit signed int64. Wallet values are uint256.
- The policy deliberately excludes partial payments, shared deposit addresses, unrelated deposit activity, nonzero starting balances, rebasing and transfer taxes. Zero transfers touching a deposit fail the policy.

**SQLite alternative.** For the [sample schema](../scripts/merchant.py) use isolated, checkpointed SQLite backups with no WAL or journal sidecars, one per commit in chronological order. Supply the independent policy and RPC views. The [read-only converter](../scripts/export_sqlite.py) checks the order register and every prior journal prefix before exporting new rows and positions. It reads exact integer base units. Do not point it at a running database.

```sh
python3 -S scripts/export_sqlite.py policy.json views.json "$out/input" cut0.sqlite cut1.sqlite
python3 -S scripts/from_rpc.py "$out/input" "$out/proof"
```

For other databases, export the equivalent two CSV files directly. Restrict the journal to the checkout window, preserve full event identities and select all four files from the same operation. Do not build expected journal rows from the events you intend to check.

## What the kernel checks

[Bound.observed](../StablecoinLedger/Rpc.lean) connects a selected transfer to its successful receipt, block, transaction slot, original log index, token, indexed addresses and integer payload. `Bound.exact_entry` proves decimal scaling with no rounding. `settle` traces every registered payment to a raw event and proves its exact contribution to its own order and zero contribution to every other order. Refunds have separate occurrence keys. `Accounted.uncredited` gives zero net exposure for every occurrence absent from the qualified head. A [typed counterexample](../tests/Rpc.lean) preserves balances, IDs and amounts while assigning both payments to one log index.

The input envelope allows 1–8 views, 32 blocks and 16 selected transfers per view, 32 new journal entries per commit and 2,048 receipts with 8,192 logs across the entire export, including repeated observations. `views.json` is capped at 32 MiB, each other file at 4 MiB. Resource limits also apply to Lean replay. The [scale test](../tests/rpc_scale.py) combines two local mint receipts with synthetic unrelated traffic across three blocks.

At up to 128 receipts and 512 logs, Lean inspects every typed receipt and log. Larger exports use a sparse projection. The Python adapter scans all transactions and logs and selects events involving the registered deposits. Lean retains the **entire ordered header transaction list**, every transaction's log count, and the selected receipt and event positions. It verifies that each retained index falls in its own transaction's log range. `allReceipts`, `receipts`, `logs`, `kernelReceipts` and `kernelLogs` are checked in the evidence. When `allReceipts=false`, the absence of omitted relevant events depends on the Python selection.

The node's branch, header authenticity, observation completeness, contract registration, order policy and SQL snapshots are trusted. The JSON, CSV and ABI adapter performs syntax, width and cross-read checks outside Lean. Extra receipt fields and opaque non-word event payloads remain in the byte binding. Human-readable status details are Python diagnostics. No consensus, oracle, balance backing or production service is proved.

## Recreate the local cases

Install the locked development packages as in [the README](../README.md#recapture-with-real-implementations). The [batch contract](../contracts/BatchCheckout.sol) calls `transferFrom` twice in one Ganache transaction. [The capture](../scripts/rpc_chain.mjs) compares the full range scan with receipts, switches branches and mines a refund and a second payment. The merchant runs SQLite and exports read-only backups.

```sh
python3 -S scripts/capture_rpc.py "$out/live"
python3 -S scripts/capture_rpc.py --circle /path/to/circle.tar.gz "$out/fiat"
./scripts/check.sh --circle /path/to/circle.tar.gz
```

The bridge snapshots come from the [lean-cctp local capture](https://github.com/shencebebetterme/lean-cctp/blob/main/scripts/capture_rpc.mjs). With that sibling's locked EVM dependencies and pinned contract sources installed, run `./scripts/check.sh --mint ../lean-cctp` for both destination token implementations. To try the pending and rollback cases without Node, use the recorded inputs.

```sh
python3 -S scripts/capture_mint.py examples/rpc/mint/views.json "$out/wait" --pending
python3 -S scripts/from_rpc.py "$out/wait" "$out/wait-proof"  # exit 3
python3 -S scripts/capture_mint.py examples/rpc/mint/views.json "$out/reorg" \
  --rollback examples/rpc/controls/rollback.json
python3 -S scripts/from_rpc.py "$out/reorg" "$out/reorg-proof"  # exit 3
```

The fixture exporters construct demonstration books only. Use your independent accounting export for customer records.
