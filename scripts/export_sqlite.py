"""Export one immutable SQLite backup per commit to the four-file importer format."""
import argparse
import csv
from io import StringIO
from pathlib import Path
import sqlite3

import rpc_input
from verify import _read, integer, require


def fixed_decimal(n, scale):
    """Read base units as signed integers, with no SQL REAL conversion."""
    integer(n, -(1 << 63))
    if not scale:
        return str(n)
    whole, fraction = divmod(abs(n), 10 ** scale)
    return ("-" if n < 0 else "") + f"{whole}.{fraction:0{scale}d}"


def snapshot(path, p):
    require(path.is_file() and not path.is_symlink(), "expected an isolated SQLite backup")
    for suffix in ("-journal", "-wal"):
        sidecar = Path(str(path) + suffix)
        require(not sidecar.exists(), f"live SQLite sidecar {sidecar.name}, use an isolated backup")
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        tables = db.execute("SELECT name FROM sqlite_master WHERE type='table' "
                            "AND name IN ('orders', 'journal')").fetchall()
        require(set(tables) == {("orders",), ("journal",)}, "expected orders and journal tables")
        invoices = {o["id"]: o for o in p["orders"]}
        balances = {}
        for oid, payer, deposit, due, cap, balance in db.execute(
                "SELECT id, payer, deposit, due, refund_cap, balance FROM orders ORDER BY id LIMIT 9"):
            invoice = dict(id=integer(oid, 1), payer=rpc_input.fixed(payer, 20, "orders.payer"),
                           deposit=rpc_input.fixed(deposit, 20, "orders.deposit"),
                           due=integer(due), refundCap=integer(cap))
            require(oid not in balances and invoices.get(oid) == invoice, "order registry mismatch")
            balances[oid] = integer(balance, -(1 << 63))
        require(invoices.keys() == balances.keys(), "missing order balance")
        rows = []
        for seq, chain, token, block, tx, pos, order, delta in db.execute(
                "SELECT seq, chain_id, token, block_hash, tx_hash, log_index, order_id, delta "
                "FROM journal ORDER BY seq LIMIT 257"):
            integer(seq, 1)
            require(not rows or seq > rows[-1][0], "duplicate journal sequence")
            rows.append((seq, integer(chain), rpc_input.fixed(token, 20, "journal.token"),
                         rpc_input.fixed(block, 32, "journal.block_hash"),
                         rpc_input.fixed(tx, 32, "journal.tx_hash"), integer(pos),
                         integer(order), integer(delta, -(1 << 63))))
        require(len(rows) <= 256, "journal exceeds window limit")
        return rows, balances
    finally:
        db.close()


def exports(policy, paths):
    """Read all cuts first and fail if a previous journal prefix was rewritten."""
    _, scale, p, _ = rpc_input.read_policy(policy)
    require(1 <= len(paths) <= 8, "expected one to eight SQLite backups")
    journal, balances = StringIO(), StringIO()
    rows = csv.writer(journal, lineterminator="\n")
    positions = csv.writer(balances, lineterminator="\n")
    rows.writerow(rpc_input.JOURNAL.split(","))
    positions.writerow(rpc_input.POSITIONS.split(","))
    previous = []
    for i, path in enumerate(paths):
        current, posted = snapshot(path, p)
        require(current[:len(previous)] == previous, f"journal prefix changed at view {i}")
        batch = current[len(previous):]
        require(len(batch) <= 32, f"more than 32 new postings at view {i}")
        for _, *fields, units in batch:
            rows.writerow((i, *fields, fixed_decimal(units, scale)))
        for order, units in posted.items():
            positions.writerow((i, order, fixed_decimal(units, scale)))
        previous = current
    return {"journal.csv": journal.getvalue().encode(), "balances.csv": balances.getvalue().encode()}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("policy", type=Path)
    parser.add_argument("views", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("snapshots", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        policy = _read(args.policy, 4 << 20)
        views = _read(args.views, 32 << 20)
        data = rpc_input.json_file(views)
        cuts = data["views"] if type(data) is dict and data.keys() == {"views"} else [data]
        require(type(cuts) is list and len(cuts) == len(args.snapshots),
                "expected one backup per canonical view, in the same order")
        files = exports(policy, args.snapshots)
        files.update({"policy.json": policy, "views.json": views})
        args.output.mkdir(mode=0o700)
        for name, value in files.items():
            with (args.output / name).open("xb") as out:
                out.write(value)
    except (OSError, ValueError, TypeError, KeyError, RecursionError, sqlite3.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
