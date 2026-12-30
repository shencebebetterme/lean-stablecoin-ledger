"""Decode a strict projection of ERC-20 receipt logs and issue a typed Lean replay."""

from collections import Counter
import re

from verify import array, fields, integer, require

TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
KEY = ("chainId", "token", "blockHash", "txHash", "logIndex")


def word(value, size=32):
    require(type(value) is str and re.fullmatch(rf"0x[0-9a-f]{{{2*size}}}", value),
            f"expected lowercase {size}-byte hex value")
    return int(value, 16)


def checkout(row):
    fields(row, "id", "payer", "deposit", "due", "refundCap")
    return (integer(row["id"]), word(row["payer"], 20), word(row["deposit"], 20),
            integer(row["due"]), integer(row["refundCap"]))


def parse_policy(obj):
    fields(obj, "chainId", "token", "confirmations", "anchorHeight", "anchorHash", "orders")
    return (integer(obj["chainId"]), word(obj["token"], 20), integer(obj["confirmations"]),
            integer(obj["anchorHeight"]), word(obj["anchorHash"]),
            [checkout(row) for row in array(obj["orders"], 1, 8)])


def parse_key(obj):
    fields(obj, *KEY)
    return (integer(obj["chainId"]), word(obj["token"], 20), word(obj["blockHash"]),
            word(obj["txHash"]), integer(obj["logIndex"]))


def posting(obj):
    fields(obj, "key", "orderId", "delta")
    return parse_key(obj["key"]), integer(obj["orderId"]), integer(obj["delta"], -(2**63))


def log(obj, chain, block):
    fields(obj, "address", "txHash", "logIndex", "topics", "data")
    key = (chain, word(obj["address"], 20), block, word(obj["txHash"]), integer(obj["logIndex"]))
    signature, src, dst = array(obj["topics"], 3, 3)
    require(signature == TRANSFER, "expected the ERC-20 Transfer event")
    sender, recipient = word(src), word(dst)
    require(max(sender, recipient) < 2**160, "nonzero ABI address padding")
    return key, sender, recipient, word(obj["data"])


def block(obj, chain, seen):
    fields(obj, "height", "hash", "parent", "transfers")
    height, digest = integer(obj["height"]), word(obj["hash"])
    logs = [log(e, chain, digest) for e in array(obj["transfers"], 0, 16)]
    result = height, digest, word(obj["parent"]), logs
    require(seen.setdefault(digest, result) == result, "same block hash with conflicting contents")
    return result


def frame(obj, chain, n, seen):
    fields(obj, "blocks", "wallet", "notices", "batch", "posted")
    blocks = [block(b, chain, seen) for b in array(obj["blocks"], 0, 32)]
    require(sum(len(b[3]) for b in blocks) <= 16, "too many logs in one view")
    return (blocks, [integer(i, 0, 2**256 - 1) for i in array(obj["wallet"], n, n)],
            [parse_key(k) for k in array(obj["notices"], 0, 64)],
            [posting(p) for p in array(obj["batch"], 0, 32)],
            [integer(i, -(2**63)) for i in array(obj["posted"], n, n)])


def decode(data):
    fields(data, "profile", "policy", "frames")
    require(data["profile"] in ("stablecoin-ledger/1", "stablecoin-ledger/mint/1"), "unknown profile")
    policy = parse_policy(data["policy"])
    seen = {}
    frames = [frame(f, policy[0], len(policy[-1]), seen) for f in array(data["frames"], 1, 8)]
    return policy, frames


def distinct(items):
    listed = list(items)
    return len(set(listed)) == len(listed)


def policy_ok(policy):
    chain, token, depth, _, _, orders = policy
    deposits = [o[2] for o in orders]
    return (chain and token and depth and distinct(deposits) and distinct(o[0] for o in orders) and
            all(i and sender and deposit and amount and cap <= amount and sender not in deposits
                for i, sender, deposit, amount, cap in orders))


def headers_ok(policy, blocks):
    chain, token, _, height, parent, _ = policy
    known = {parent}
    in_block = {}
    for n, digest, prev, logs in blocks:
        if n != height + 1 or prev != parent or digest in known:
            return False
        last = -1
        for key, *_ in logs:
            if key[:3] != (chain, token, digest) or key[4] <= last:
                return False
            if in_block.setdefault(key[3], digest) != digest:
                return False
            last = key[4]
        known.add(digest)
        height, parent = n, digest
    return True


def route(orders, event):
    key, src, dst, amount = event
    for invoice, payer, deposit, due, _ in orders:
        if (src, dst, amount) == (payer, deposit, due):
            return key, invoice, amount
        if (src, dst) == (deposit, payer) and amount:
            return key, invoice, -amount
    return None


def permitted(orders, book):
    for invoice, _, _, due, cap in orders:
        ops = [delta for _, order, delta in book if order == invoice]
        if ops and (ops[0] != due or any(x >= 0 for x in ops[1:]) or -sum(ops[1:]) > cap):
            return False
    return True


def balances(orders, book):
    return [sum(delta for _, i, delta in book if i == order[0]) for order in orders]


def qualified(blocks, depth):
    return sum(len(b[3]) for b in blocks[:max(0, len(blocks) + 1 - depth)])


def describe(row):
    if row is None:
        return None
    (chain, token, block_hash, tx, index), order, amount = row
    return dict(chainId=chain, token=f"0x{token:040x}", blockHash=f"0x{block_hash:064x}",
                txHash=f"0x{tx:064x}", logIndex=index, orderId=order, delta=amount)


def mismatch(actual, expected):
    """Select an extra row and a missing partner with the same identity, if available."""
    extra, missing = Counter(actual) - Counter(expected), Counter(expected) - Counter(actual)
    row = next(iter(extra), None)
    partner = next((r for r in missing if row and r[0] == row[0]), next(iter(missing), None))
    return dict(extra=describe(row), missing=describe(partner))


def review(policy, frames, *, mint=False):
    """Independent model for human diagnostics. Lean checks the first failing stage."""
    if not (mint_policy_ok(policy) if mint else policy_ok(policy)):
        return 0, "policy", None
    orders = policy[-1]
    seen = set()
    prior = []
    for index, (blocks, wallet, notices, batch, posted) in enumerate(frames):
        if not headers_ok(policy, blocks):
            return index, "headers", None
        logs = [e for b in blocks for e in b[3]]
        book = [route(orders, e) for e in logs]
        if None in book or not distinct(e[0][3:] for e in logs):
            return index, "route", None
        if not permitted(orders, book):
            return index, "limit", None
        if wallet != balances(orders, book):
            return index, "wallet", None
        seen.update(e[0] for e in logs)
        if not seen.issuperset(notices):
            return index, "notice", None
        active = book[:qualified(blocks, policy[2])]
        expected = [(k, i, -d) for k, i, d in prior if (k, i, d) not in active]
        expected += [line for line in active if line not in prior]
        if Counter(batch) != Counter(expected):
            return index, "journal", mismatch(batch, expected)
        if posted != balances(orders, active):
            return index, "posted", None
        prior = active
    return None, None, None


def literal(obj):
    """Data tokens are typed integers only. No input strings reach the source."""
    if type(obj) is int:
        return str(obj)
    if type(obj) is tuple:
        return "⟨" + ", ".join(map(literal, obj)) + "⟩"
    if type(obj) is list:
        return "[" + ", ".join(map(literal, obj)) + "]"
    raise ValueError("unexpected token")


ACCEPT = """
theorem checked : StablecoinLedger.check sample = true := by decide +kernel

theorem result : StablecoinLedger.Valid sample := StablecoinLedger.sound checked
"""
REJECT = """
theorem rejected : StablecoinLedger.check sample = false := by decide +kernel

theorem refuted : ¬ StablecoinLedger.Valid sample := StablecoinLedger.refute rejected
"""


def issue(data):
    policy, frames = decode(data)
    mint = data["profile"] == "stablecoin-ledger/mint/1"
    index, reason, discrepancy = review(policy, frames, mint=mint)
    report = dict(accepted=reason is None, frame=index, reason=reason, discrepancy=discrepancy,
                  frames=len(frames), orders=len(policy[-1]), confirmations=policy[2],
                  batchRows=sum(len(f[3]) for f in frames), notices=sum(len(f[2]) for f in frames),
                  qualified=[qualified(f[0], policy[2]) for f in frames],
                  lastPosted=frames[-1][4])
    inputs = ",\n    ".join(map(literal, frames))
    statement = "none" if reason is None else f"some ({index}, .{reason})"
    source = f"""import StablecoinLedger{'.Rpc' if mint else ''}

set_option maxRecDepth 65536
set_option maxHeartbeats 20000000

namespace Replay

def sample : StablecoinLedger.Trace where
  policy := {literal(policy)}
  frames := [
    {inputs}]

theorem diagnosis : StablecoinLedger.{'Rpc.mintProblem' if mint else 'problem'} sample = {statement} := by decide +kernel

theorem observations :
    sample.frames.length = {report["frames"]} ∧
    sample.policy.orders.length = {report["orders"]} ∧
    sample.policy.confirmations = {policy[2]} ∧
    (sample.frames.flatMap StablecoinLedger.Frame.batch).length = {report["batchRows"]} ∧
    (sample.frames.flatMap StablecoinLedger.Frame.notices).length = {report["notices"]} ∧
    sample.frames.map (fun f => (f.ready sample.policy).length) = {literal(report["qualified"])} ∧
    sample.frames.getLast?.map StablecoinLedger.Frame.posted = some {literal(report["lastPosted"])} :=
  by decide +kernel
"""
    if discrepancy:
        for label, row in discrepancy.items():
            if row is not None:
                cmp = ">" if label == "extra" else "<"
                expr = literal((parse_key({k: row[k] for k in KEY}), row["orderId"], row["delta"]))
                source += f"""
def {label}Row : StablecoinLedger.Posting := {expr}

theorem {label}Copies :
    (StablecoinLedger.copies sample {index} {label}Row).1 {cmp}
    (StablecoinLedger.copies sample {index} {label}Row).2 := by decide +kernel
"""
    if mint:
        source += MINT_ACCEPT if report["accepted"] else MINT_REJECT
    else:
        source += ACCEPT if report["accepted"] else REJECT
    return report, source + "\nend Replay\n"


def mint_policy_ok(policy):
    chain, token, depth, _, _, orders = policy
    return (chain and token and depth and orders and distinct(o[0] for o in orders) and
            distinct(o[2] for o in orders) and
            all(oid and payer == 0 and deposit and due and cap == 0
                for oid, payer, deposit, due, cap in orders))


MINT_ACCEPT = """
theorem checked : StablecoinLedger.Rpc.mintCheck sample = true := by decide +kernel

theorem result : StablecoinLedger.Rpc.MintValid sample := StablecoinLedger.Rpc.mintSound checked
"""

MINT_REJECT = """
theorem rejected : StablecoinLedger.Rpc.mintCheck sample = false := by decide +kernel

theorem refuted : ¬ StablecoinLedger.Rpc.MintValid sample := by
  intro h
  exact Bool.false_ne_true (rejected.symm.trans (StablecoinLedger.Rpc.mintComplete h))
"""
