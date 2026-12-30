"""Create test-only CSV exports by querying the SQLite merchant after each commit.

The importer never calls this file. Customers supply their actual registration,
journal and balances, independently of any expected receipt projection.
"""
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from export_sqlite import exports, fixed_decimal
from merchant import initialize, refresh

TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


def merchant_view(data, policy):
    """Decode in chain order for SQLite. This path only consumes test receipts."""
    receipts = {tx["transactionHash"]: tx for tx in data["receipts"]}
    deposits = {order["deposit"] for order in policy["orders"]}
    blocks = []
    for header in data["blocks"]:
        transfers = []
        for tx_hash in header["transactions"]:
            for log in receipts[tx_hash]["logs"]:
                if log["address"] != policy["token"] or log["topics"][:1] != [TRANSFER]:
                    continue
                if not deposits.intersection("0x" + t[-40:] for t in log["topics"][1:]):
                    continue
                transfers.append(dict(address=log["address"], txHash=tx_hash,
                                      logIndex=int(log["logIndex"], 16), topics=log["topics"],
                                      data=log["data"]))
        blocks.append(dict(height=int(header["number"], 16), hash=header["hash"], transfers=transfers))
    return dict(blocks=blocks, notices=[])


def export_sql(path, orders, views, policy, by_amount):
    """Exercise the same read-only SQLite export used by customers."""
    with TemporaryDirectory(prefix="merchant-export-") as tmp:
        dbfile = Path(tmp) / "merchant.sqlite"
        initialize(dbfile, orders)
        copies = []
        for i, view in enumerate(views):
            refresh(dbfile, policy, merchant_view(view, policy), by_amount=by_amount)
            copy = Path(tmp) / f"cut{i}.sqlite"
            source = sqlite3.connect(dbfile.as_uri() + "?mode=ro", uri=True)
            dest = sqlite3.connect(copy)
            try:
                source.backup(dest)
            finally:
                dest.close()
                source.close()
            copies.append(copy)
        for name, data in exports((path / "policy.json").read_bytes(), copies).items():
            with (path / name).open("xb") as output:
                output.write(data)


def save(path, data):
    with path.open("x", encoding="utf-8") as out:
        out.write(json.dumps(data, indent=2) + "\n")


def export(directory, views, orders, kind, depth, by_amount=False, original=None):
    directory = directory.resolve()
    directory.mkdir()
    source = views[0]
    policy = dict(version=1, kind=kind, chainId=int(source["chainId"], 16),
                  token=source["decimals"]["token"], decimals=6, confirmations=depth,
                  anchorHeight=int(source["anchor"]["number"], 16), anchorHash=source["anchor"]["hash"],
                  orders=[dict(o, due=fixed_decimal(o["due"], 6),
                               refundCap=fixed_decimal(o["refundCap"], 6)) for o in orders])
    save(directory / "policy.json", policy)
    if original is None:
        save(directory / "views.json", {"views": views})
    else:
        with (directory / "views.json").open("xb") as output:
            output.write(original)
    export_sql(directory, orders, views, policy, by_amount)
