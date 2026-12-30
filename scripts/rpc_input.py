"""Strict offline extraction from JSON-RPC result objects and merchant CSV.

All RPC observations are supplied by the operator. No network service, account,
SQL execution or third-party Python package is used by this importer.
"""
import csv
from collections import namedtuple
from io import StringIO
import json
import re

import model
from verify import _invalid_number, _object, array, fields, integer, require

INPUTS = ("policy.json", "views.json", "journal.csv", "balances.csv")
JOURNAL = "view,chain_id,token,block_hash,tx_hash,log_index,order_id,delta"
POSITIONS = "view,order_id,balance"
MAX_TX = 2048
MAX_LOGS = 8192
FULL_TX = 128
FULL_LOGS = 512

# Field order is shared with StablecoinLedger/Rpc.lean. Keep positional
# constructors for Lean emission, and use named fields for projections.
Log = namedtuple("Log", "tx index block height log_index emitter topics word removed")
Receipt = namedtuple("Receipt", "tx index block height success logs")
Block = namedtuple("Block", "height digest parent transactions receipts log_counts")
View = namedtuple("View", "ordinal chain anchor_height anchor_hash scale_token scale_block "
                          "decimals opening blocks wallet entries positions")
Capture = namedtuple("Capture", "kind chain token decimals confirmations anchor_height anchor_hash orders views")


class Pending(ValueError):
    """A required observation is unavailable. No credit decision is possible."""


def json_file(data):
    return json.loads(data.decode("utf-8"), object_pairs_hook=_object,
                      parse_constant=_invalid_number, parse_float=_invalid_number)


def field(obj, name, where):
    if obj is None:
        raise Pending(f"missing {where}")
    require(type(obj) is dict, f"{where} must be an object")
    if name not in obj or obj[name] is None:
        raise Pending(f"missing {where}.{name}")
    return obj[name]


def result(x, where):
    """Accept bare provider results or complete JSON-RPC result envelopes."""
    if type(x) is dict and "jsonrpc" in x:
        require(x["jsonrpc"] == "2.0" and "id" in x, f"invalid RPC envelope at {where}")
        if "error" in x:
            require("result" not in x, f"ambiguous RPC response at {where}")
            raise Pending(f"RPC error at {where}")
        x = field(x, "result", where)
    if x is None:
        raise Pending(f"missing RPC result at {where}")
    return x


def fixed(x, size, where):
    require(type(x) is str and len(x) == 2 + size * 2 and
            re.fullmatch(r"0x[0-9a-fA-F]+", x), f"expected {size}-byte hex {where}")
    return x.lower()


def quantity(x, where):
    require(type(x) is str and re.fullmatch(r"0x(?:0|[1-9a-fA-F][0-9a-fA-F]{0,15})", x),
            f"expected canonical RPC quantity {where}")
    return integer(int(x, 16))


def qfield(row, name, where):
    return quantity(field(row, name, where), f"{where}.{name}")


def hfield(row, name, where, size=32):
    return fixed(field(row, name, where), size, f"{where}.{name}")


def decimal(x, scale, where, signed=False):
    require(type(x) is str and len(x) <= 40 and
            re.fullmatch(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", x),
            f"{where}: expected plain ASCII decimal text")
    whole, _, fraction = x.partition(".")
    require(len(fraction) <= scale, f"{where}: exceeds token precision {scale}")
    coefficient = int(whole + fraction)
    require(not x.startswith("-") or (signed and coefficient < 0),
            f"{where}: unexpected negative sign")
    units = coefficient * 10 ** (scale - len(fraction))
    integer(units, -(1 << 63) if signed else 0)
    return units, (coefficient, len(fraction))


def read_policy(raw):
    obj = json_file(raw)
    fields(obj, "version", "kind", "chainId", "token", "decimals", "confirmations",
           "anchorHeight", "anchorHash", "orders")
    integer(obj["version"], 1, 1)
    require(obj["kind"] in ("payment", "mint"), "expected payment or mint")
    scale = integer(obj["decimals"], 0, 18)
    p = dict(chainId=integer(obj["chainId"], 1), token=fixed(obj["token"], 20, "policy.token"),
             confirmations=integer(obj["confirmations"], 1), anchorHeight=integer(obj["anchorHeight"]),
             anchorHash=fixed(obj["anchorHash"], 32, "policy.anchorHash"), orders=[])
    invoices = []
    for i, item in enumerate(array(obj["orders"], 1, 8)):
        fields(item, "id", "payer", "deposit", "due", "refundCap")
        due, q = decimal(item["due"], scale, f"orders[{i}].due")
        cap, r = decimal(item["refundCap"], scale, f"orders[{i}].refundCap")
        oid = integer(item["id"], 1)
        payer = fixed(item["payer"], 20, "payer")
        deposit = fixed(item["deposit"], 20, "deposit")
        invoices.append((oid, int(payer, 16), int(deposit, 16), q, r))
        p["orders"].append(dict(id=oid, payer=payer, deposit=deposit, due=due, refundCap=cap))
    policy = model.parse_policy(p)
    if obj["kind"] == "payment":
        require(model.policy_ok(policy), "invalid payment policy or zero payer")
    else:
        require(model.mint_policy_ok(policy),
                "mint policy requires zero sender and refund cap, unique IDs and deposits")
    return obj["kind"], scale, p, invoices


def natural(x, where):
    require(type(x) is str and re.fullmatch(r"0|[1-9][0-9]{0,18}", x),
            f"{where}: expected unsigned decimal integer")
    return integer(int(x))


def csv_rows(raw, expected, name, maximum):
    rows = csv.reader(StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
    header = next(rows, None)
    if header is None:
        raise Pending(f"missing header of {name}")
    require(header == expected.split(","), f"{name}: expected header {expected}")
    for i, values in enumerate(rows, 2):
        require(i <= maximum + 1, f"too many rows in {name}")
        require(len(values) == len(header), f"{name}:{i}: wrong column count")
        yield i, values


def read_sql(inputs, count, p, scale):
    batches = [[] for _ in range(count)]
    positions = [{} for _ in range(count)]
    ids = [o["id"] for o in p["orders"]]
    for line, values in csv_rows(inputs["journal.csv"], JOURNAL, "journal.csv", 256):
        where = f"journal.csv:{line}"
        frame, chain, token, block, tx, index, order, amount = values
        i = integer(natural(frame, where), 0, count - 1)
        key = dict(chainId=natural(chain, where), token=fixed(token, 20, where),
                   blockHash=fixed(block, 32, where), txHash=fixed(tx, 32, where),
                   logIndex=natural(index, where))
        oid = natural(order, where)
        units, dec = decimal(amount, scale, where, signed=True)
        batches[i].append((dict(key=key, orderId=oid, delta=units), (i, model.parse_key(key), oid, dec)))
        require(len(batches[i]) <= 32, f"view {i}: more than 32 postings")
    for line, values in csv_rows(inputs["balances.csv"], POSITIONS, "balances.csv", 64):
        where = f"balances.csv:{line}"
        frame, order, amount = values
        i = integer(natural(frame, where), 0, count - 1)
        oid = natural(order, where)
        require(oid in ids and oid not in positions[i], f"{where}: unknown or repeated order")
        units, dec = decimal(amount, scale, where, signed=True)
        positions[i][oid] = units, (i, oid, dec)
    for i, table in enumerate(positions):
        for oid in ids:
            if oid not in table:
                raise Pending(f"balances.csv: missing view {i} order {oid}")
    return batches, [[table[oid] for oid in ids] for table in positions]

def header(row, where):
    block = result(row, where)
    txs = [fixed(tx, 32, where + ".transactions") for tx in
           array(field(block, "transactions", where), maximum=4096)]
    require(model.distinct(txs), f"{where}: duplicate transaction in header")
    return (qfield(block, "number", where), hfield(block, "hash", where),
            hfield(block, "parentHash", where), txs)


def keyed(items, key, where):
    found = {}
    for i, item in enumerate(array(items, maximum=MAX_TX)):
        tx = result(item, f"{where}[{i}]")
        digest = hfield(tx, key, where)
        require(digest not in found, f"{where}: duplicate {digest}")
        found[digest] = tx
    return found


def linked(obj, height, digest, position, where):
    require(qfield(obj, "blockNumber", where) == height and
            hfield(obj, "blockHash", where) == digest and
            qfield(obj, "transactionIndex", where) == position,
            f"{where}: wrong block or transaction index")


class Some:
    """A typed ABI word, kept distinct from an absent payload."""
    def __init__(self, n):
        self.value = n


def event(raw, tx, pos, height, digest, index, token, deposits):
    where = f"log {index} in {tx}"
    linked(raw, height, digest, pos, where)
    require(hfield(raw, "transactionHash", where) == tx, f"{where}: transaction mismatch")
    ordinal = qfield(raw, "logIndex", where)
    require(ordinal == index, f"{where}: expected block-wide logIndex {index}, got {ordinal}")
    require(raw.get("removed", False) is False, f"{where}: removed log in canonical receipt")
    emitter = hfield(raw, "address", where, 20)
    topics = [fixed(t, 32, where + ".topics") for t in array(field(raw, "topics", where), maximum=4)]
    data = field(raw, "data", where)
    require(type(data) is str and len(data) <= 262146 and re.fullmatch(r"0x(?:[0-9a-fA-F]{2})*", data),
            f"{where}: malformed data")
    payload = Some(int(data, 16)) if len(data) == 66 else None
    record = Log(int(tx, 16), pos, int(digest, 16), height, ordinal, int(emitter, 16),
                 [int(t, 16) for t in topics], payload, False)
    selected = None
    if emitter == token and topics[:1] == [model.TRANSFER]:
        require(len(topics) == 3 and payload is not None and
                all(int(t, 16) < 2 ** 160 for t in topics[1:]), f"{where}: malformed Transfer ABI")
        if any("0x" + t[-40:] in deposits for t in topics[1:]):
            selected = dict(address=emitter, txHash=tx, logIndex=ordinal, topics=topics, data=data.lower())
    return record, selected


def read_block(desc, receipts, txs, p, deposits, budget, seen):
    height, digest, parent, hashes = desc
    native, selected, count = [], [], 0
    consistency = []
    for pos, tx in enumerate(hashes):
        if tx not in receipts:
            raise Pending(f"missing receipt {tx} for block {digest}")
        obj = receipts[tx]
        where = f"receipt {tx}"
        linked(obj, height, digest, pos, where)
        if txs is not None:
            if tx not in txs:
                raise Pending(f"missing transaction {tx}")
            linked(txs[tx], height, digest, pos, f"transaction {tx}")
            if "chainId" in txs[tx]:
                require(qfield(txs[tx], "chainId", where) == p["chainId"], "wrong transaction chain")
        status = integer(qfield(obj, "status", where), 0, 1)
        logs = array(field(obj, "logs", where), maximum=MAX_LOGS)
        budget[0] += 1
        budget[1] += len(logs)
        require(budget[0] <= MAX_TX and budget[1] <= MAX_LOGS,
                f"window exceeds {MAX_TX} receipts or {MAX_LOGS} logs")
        require(status or not logs, f"{where}: reverted receipt has events")
        typed = []
        for raw in logs:
            entry, transfer = event(raw, tx, pos, height, digest, count, p["token"], deposits)
            if transfer is not None:
                selected.append(transfer)
            typed.append(entry)
            count += 1
        native.append(Receipt(int(tx, 16), pos, int(digest, 16), height, bool(status), typed))
        consistency.append((tx, status, [(x["address"].lower(), [t.lower() for t in x["topics"]],
                                         x["data"].lower()) for x in logs]))
    canonical = (height, parent, consistency)
    require(seen.setdefault(digest, canonical) == canonical, "inconsistent repeated block observations")
    return (dict(height=height, hash=digest, parent=parent, transfers=selected),
            Block(height, int(digest, 16), int(parent, 16), [int(h, 16) for h in hashes], native,
                  [len(receipts[tx]["logs"]) for tx in hashes]))


def read_wallet(items, p, headers, projected):
    token = p["token"]
    tracked = [o["deposit"] for o in p["orders"]]
    heights = {h[1]: h[0] for h in headers}
    reads = {}
    for n, row in enumerate(array(items, maximum=264)):
        where = f"balanceOf[{n}]"
        account = hfield(row, "account", where, 20)
        digest = hfield(row, "blockHash", where)
        height = qfield(row, "blockNumber", where)
        require(account in tracked and hfield(row, "token", where, 20) == token and
                heights.get(digest) == height, f"{where}: unexpected contract, account or block")
        value = int(fixed(result(field(row, "result", where), where), 32, where), 16)
        require((digest, account) not in reads, f"{where}: duplicate balance observation")
        reads[digest, account] = value

    def required(digest):
        values = []
        for address in tracked:
            if (digest, address) not in reads:
                raise Pending(f"missing balanceOf for {address} at {digest}")
            values.append((int(token, 16), int(address, 16), heights[digest], int(digest, 16),
                           reads[digest, address]))
        return values

    start, end = required(headers[0][1]), required(headers[-1][1])
    require(all(w[-1] == 0 for w in start), "nonzero deposit balance at anchor")
    # Provider exports sometimes include intermediate reads. Reconcile these
    # against the selected event deltas even when they are not a SQL cut.
    net = {account: 0 for account in tracked}
    for b in projected[:-1]:
        for e in b["transfers"]:
            amount = int(e["data"], 16)
            for topic, delta in zip(e["topics"][1:], [-amount, amount], strict=True):
                account = "0x" + topic[-40:]
                if account in net:
                    net[account] += delta
        for account, balance in net.items():
            require(reads.get((b["hash"], account), balance) == balance,
                    f"intermediate balanceOf mismatch for {account} at {b['hash']}")
    return start, end

def read_view(raw, i, p, scale, journal, balances, budget, seen):
    where = f"views[{i}]"
    if raw is None:
        raise Pending(f"missing {where}")
    names = {"chainId", "anchor", "blocks", "receipts", "decimals", "balances", "transactions"}
    require(type(raw) is dict and raw.keys() <= names, f"{where}: unexpected fields")
    chain = quantity(result(field(raw, "chainId", where), where), where)
    require(chain == p["chainId"], f"{where}: policy chain differs from eth_chainId")
    anchor = header(field(raw, "anchor", where), f"{where}.anchor")
    require(anchor[:2] == (p["anchorHeight"], p["anchorHash"]), f"{where}: wrong anchor")
    scale_read = field(raw, "decimals", where)
    scale_token = hfield(scale_read, "token", "decimals", 20)
    scale_block = hfield(scale_read, "blockHash", "decimals")
    observed = int(fixed(result(field(scale_read, "result", "decimals"), "decimals"), 32, "decimals"), 16)
    require((scale_token, scale_block, observed) == (p["token"], p["anchorHash"], scale),
            f"{where}: decimals() binding mismatch")
    blocks = [header(row, f"{where}.blocks[{n}]")
              for n, row in enumerate(array(field(raw, "blocks", where), maximum=32))]
    previous = anchor
    for b in blocks:
        if b[0] > previous[0] + 1:
            raise Pending(f"{where}: missing canonical block {previous[0] + 1}")
        require(b[0] == previous[0] + 1 and b[2] == previous[1], f"{where}: disconnected branch")
        previous = b
    require(model.distinct(b[1] for b in [anchor, *blocks]), f"{where}: repeated block in view")
    expected = [tx for b in blocks for tx in b[3]]
    require(len(expected) <= MAX_TX and model.distinct(expected), f"{where}: too many or repeated transactions")
    receipts = keyed(field(raw, "receipts", where), "transactionHash", where + ".receipts")
    txs = keyed(field(raw, "transactions", where), "hash", where + ".transactions") if "transactions" in raw else None
    require(receipts.keys() <= set(expected), f"{where}: receipt outside canonical branch")
    require(txs is None or txs.keys() <= set(expected), f"{where}: transaction outside canonical branch")
    deposits = {o["deposit"] for o in p["orders"]}
    projected, typed = [], []
    for b in blocks:
        view_block, raw_block = read_block(b, receipts, txs, p, deposits, budget, seen)
        projected.append(view_block)
        typed.append(raw_block)
    opening, wallet = read_wallet(field(raw, "balances", where), p, [anchor, *blocks], projected)
    frame = dict(blocks=projected, wallet=[w[-1] for w in wallet], notices=[],
                 batch=[j[0] for j in journal], posted=[z[0] for z in balances])
    evidence = View(i, chain, anchor[0], int(anchor[1], 16), int(scale_token, 16), int(scale_block, 16),
                    observed, opening, typed, wallet, [j[1] for j in journal], [z[1] for z in balances])
    return frame, evidence


def coverage(frames, views, budget):
    """For large inputs retain all header positions and original per-tx log counts.

    Every raw receipt and log has already passed the parser. Reduce only
    the proof payload, preserving original transaction and block log indices.
    """
    counts = dict(receipts=budget[0], logs=budget[1], kernelReceipts=0, kernelLogs=0)
    sparse = budget[0] > FULL_TX or budget[1] > FULL_LOGS
    for frame, view in zip(frames, views, strict=True):
        for selected, block in zip(frame["blocks"], view.blocks, strict=True):
            native = block.receipts
            if sparse:
                keep = {e["logIndex"] for e in selected["transfers"]}
                filtered = []
                for receipt in native:
                    watched = [event for event in receipt.logs if event.log_index in keep]
                    if watched:
                        filtered.append(receipt._replace(logs=watched))
                native[:] = filtered
            counts["kernelReceipts"] += len(native)
            counts["kernelLogs"] += sum(len(r.logs) for r in native)
    counts["allReceipts"] = counts["kernelReceipts"] == budget[0] and counts["kernelLogs"] == budget[1]
    return counts


def load(inputs):
    for name in INPUTS:
        if name not in inputs:
            raise Pending(f"missing file {name}")
    kind, scale, p, invoices = read_policy(inputs["policy.json"])
    data = json_file(inputs["views.json"])
    source = data["views"] if type(data) is dict and data.keys() == {"views"} else [data]
    if source is None or source == []:
        raise Pending("no canonical views")
    array(source, 1, 8)
    batches, positions = read_sql(inputs, len(source), p, scale)
    frames, views, seen, budget = [], [], {}, [0, 0]
    for i, raw in enumerate(source):
        frame, view = read_view(raw, i, p, scale, batches[i], positions[i], budget, seen)
        frames.append(frame)
        views.append(view)
    profile = "stablecoin-ledger/1" if kind == "payment" else "stablecoin-ledger/mint/1"
    t = dict(profile=profile, policy=p, frames=frames)
    capture = Capture(kind, p["chainId"], int(p["token"], 16), scale, p["confirmations"],
                      p["anchorHeight"], int(p["anchorHash"], 16), invoices, views)
    return t, capture, coverage(frames, views, budget)
