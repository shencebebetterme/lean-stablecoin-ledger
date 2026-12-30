# Adapting a merchant export

[中文](profile.zh-CN.md) · [Replay commands](../README.md) · [Smallest trace](../examples/baseline.json) · [Fork example](../examples/good.json)

Use a read-only export from a controlled test environment. Pick a small window starting before the first transfer to each checkout. Capture the order register independently of SQL postings. Preserve one complete branch view per committed refresh and read the journal and per-order balances in the same database snapshot. When a transfer or journal source is incomplete, obtain the missing evidence before making an attribution claim.

The scenario is inspired by [single-use payment intents](https://developers.circle.com/cpn/stablecoin-payments/concepts/how-stablecoin-payments-work). Each order has a fresh deposit address and a single payer. A checkout may be unpaid or paid once in full. Subsequent refunds can go back to that payer up to the order's aggregate cap. The profile excludes partial deposits, zero transfers, shared addresses, rebasing, transfer taxes, nonzero opening balances and unrelated flows. This narrower policy can reject otherwise legal [ERC-20 transfers](https://eips.ethereum.org/EIPS/eip-20).

## Record structure

The root fields are `profile` with the exact value `stablecoin-ledger/1`, one `policy` and a list `frames` of 1–8 refreshes. Use UTF-8 JSON with precisely the keys listed here. Duplicate and unknown keys, floats and non-finite values are rejected. Addresses and hashes use lowercase `0x` hex with exactly 20 or 32 bytes respectively. Numeric JSON fields are integers from 0 to 2⁶³−1 unless noted. Use base units throughout.

| Object | Exact keys | Requirements |
|---|---|---|
| Policy | `chainId`, `token`, `confirmations`, `anchorHeight`, `anchorHash`, `orders` | One nonzero chain and token address. Positive depth includes the containing block. The anchor has empty deposit balances and an empty merchant journal. |
| Order | `id`, `payer`, `deposit`, `due`, `refundCap` | 1–8 orders. Distinct positive IDs and distinct nonzero deposits. No payer is zero or a registered deposit. Positive due, cap at most due. |
| Frame | `blocks`, `wallet`, `notices`, `batch`, `posted` | Wallet values are uint256. SQL positions are signed int64. Both vectors have one element per order in the register's declared order. |
| Block | `height`, `hash`, `parent`, `transfers` | Supply the entire contiguous suffix after the anchor, including empty blocks, at most 32 blocks and 16 transfers per view. Reusing a block hash requires identical contents. |
| Transfer | `address`, `txHash`, `logIndex`, `topics`, `data` | Successful token receipt log in ascending block-level log index order. The three topics are the ERC-20 Transfer signature, sender and recipient. Encode both indexed addresses as zero-padded ABI words and units as a 32-byte word. |
| Key | `chainId`, `token`, `blockHash`, `txHash`, `logIndex` | A mined occurrence. Notifications are a list of 0–64 such keys from current or past observations. A missing notice is allowed because scans drive reconciliation. |
| Posting | `key`, `orderId`, `delta` | A frame's `batch` is exactly the newly committed list of 0–32 postings. Signed int64 delta, positive for payments and negative for refunds. A reversal negates the original delta at its original key and order. |

For each frame, query deposit balances at the recorded head. These include transfers that have not reached the configured depth. The SQL journal must reflect only transfers with enough confirmations. On a reorg, submit the replacement view from the same anchor. Rebooking a re-mined payment needs both the old reversal and the new credit, even when the transaction hash and final balances are unchanged.

## Interpreting a failure

`frame` is zero-based. A `policy` failure is attached to frame 0. Other stages run in table order.

| Reason | Inspect |
|---|---|
| `policy` | Order registry, chain, token and confirmation threshold |
| `headers` | Contiguity, log order, conflicting block membership or token |
| `route` | Sender, recipient, exact amount and unambiguous assignment |
| `limit` | Extra deposit, refund before payment or cumulative refund cap |
| `wallet` | On-chain balance at the supplied head with pending transfers included |
| `notice` | An unknown notification key in the supplied history |
| `journal` | Multiset differences in newly committed postings. Inspect `discrepancy.extra` and `discrepancy.missing`. The report gives one witness per available side. |
| `posted` | SQL balances after the batch |

A rejection establishes a violation of this profile for the supplied observations. Adapter failures, including contradictory readings of one block hash, exit 2. The [typed Lean checker](../StablecoinLedger.lean) independently checks repeated hashes. On direct Lean input, it reports `headers` at the first frame whose block conflicts with a later observation. `Valid.same_block` applies to all pairs of views. An RPC log alone cannot establish chain authenticity or complete scanning.

## Evidence boundary

[The chain capture](../scripts/chain.mjs) uses a single in-process Ganache 7.9.2 provider on chain 31337. It checks successful receipt positions and code, decodes with viem 2.58.15, compares transfer calls to logs, and checks the range scan and `balanceOf` at each head. Its direct-call fixture mines at most one transfer per block. The verifier also accepts ordered multiple logs. The RPC checks rely on the same node. A forged or incomplete view can be internally consistent. [The adapter](../scripts/model.py) validates JSON, checks ABI widths and projects raw words to typed integers. The Lean checker works on those integers.

OpenZeppelin Contracts 5.6.1 uses solc 0.8.35. The second capture uses [Circle v2.2.0](https://github.com/circlefin/stablecoin-evm/tree/405efc100c016ed1a437063b6274b4e24ea7b8b1) with its OpenZeppelin 3.4.2 and solc 0.6.12 versions. [The deployment script](../scripts/circle.mjs) links the library, initializes both implementation and proxy, and mints local test units through the proxy. The Circle source archive digest is `aa59901b83d45a7c8bfc67e9483f7ba13f6d651cba87f9664b55e278ca482277`. No external account or live stablecoin is used.

[SQLite](https://www.sqlite.org/lang_transaction.html) records the active occurrences and append-only journal in one transaction. A trigger updates order balances. The harness exercises process exits around COMMIT and independently reads back all three tables. It does not simulate a disk failure or establish serializability across multiple database systems. The order instruction, anchor, canonical branch, node completeness, decoder and truthfulness of the captured database state remain external assumptions.
