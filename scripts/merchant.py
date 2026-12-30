"""Local SQLite merchant used by capture.py. Only accepts its fixture's decoded inputs."""

import os
import sqlite3


SCHEMA = """
CREATE TABLE orders (
  id INTEGER PRIMARY KEY,
  payer TEXT NOT NULL,
  deposit TEXT NOT NULL UNIQUE,
  due INTEGER NOT NULL,
  refund_cap INTEGER NOT NULL,
  balance INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE journal (
  seq INTEGER PRIMARY KEY,
  chain_id INTEGER NOT NULL, token TEXT NOT NULL,
  block_hash TEXT NOT NULL, tx_hash TEXT NOT NULL, log_index INTEGER NOT NULL,
  order_id INTEGER NOT NULL REFERENCES orders(id), delta INTEGER NOT NULL
);
CREATE TABLE active (
  chain_id INTEGER NOT NULL, token TEXT NOT NULL,
  block_hash TEXT NOT NULL, tx_hash TEXT NOT NULL, log_index INTEGER NOT NULL,
  order_id INTEGER NOT NULL REFERENCES orders(id), delta INTEGER NOT NULL,
  PRIMARY KEY (chain_id, token, block_hash, tx_hash, log_index)
);
CREATE TRIGGER post AFTER INSERT ON journal
BEGIN
  UPDATE orders SET balance = balance + NEW.delta WHERE id = NEW.order_id;
END;
"""
KEY_NAMES = ("chainId", "token", "blockHash", "txHash", "logIndex")
BY_KEY = "chain_id=? AND token=? AND block_hash=? AND tx_hash=? AND log_index=?"


def initialize(path, orders):
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            db.executemany("INSERT INTO orders VALUES (:id,:payer,:deposit,:due,:refundCap,0)", orders)
    finally:
        db.close()


def readback(path, orders):
    db = sqlite3.connect(path)
    try:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        rows = db.execute("SELECT * FROM journal ORDER BY seq")
        journal = [{"key": dict(zip(KEY_NAMES, key, strict=True)), "orderId": order, "delta": delta}
                   for _, *key, order, delta in rows]
        balances = dict(db.execute("SELECT id, balance FROM orders"))
        live = db.execute("SELECT * FROM active ORDER BY rowid").fetchall()
        return journal, [balances[o["id"]] for o in orders], live
    finally:
        db.close()


def eligible(policy, frame):
    """The worker looks at mined heights. The verifier separately takes a prefix."""
    if not frame["blocks"]:
        return {}  # Back at the anchor. Any previous active rows must be reversed.
    head = frame["blocks"][-1]["height"]
    result = {}
    for block in frame["blocks"]:
        if head - block["height"] + 1 < policy["confirmations"]:
            continue
        for row in block["transfers"]:
            key = (policy["chainId"], row["address"], block["hash"], row["txHash"], row["logIndex"])
            sender, recipient = ("0x" + topic[-40:] for topic in row["topics"][1:])
            result[key] = (sender, recipient, int(row["data"], 16))
    return result


def lookup(db, sender, recipient, units, by_amount):
    if db.execute("SELECT 1 FROM orders WHERE deposit=?", (recipient,)).fetchone():
        if by_amount:
            # Deliberate defect. Two different checkouts from one payer have
            # the same price. Allocation now depends on notification order.
            matched = db.execute("""
                SELECT id FROM orders
                WHERE payer=? AND due=? AND NOT EXISTS
                  (SELECT 1 FROM active WHERE order_id=id AND delta>0)
                ORDER BY id LIMIT 1
            """, (sender, units)).fetchone()
        else:
            matched = db.execute("""
                SELECT id FROM orders WHERE payer=? AND deposit=? AND due=?
            """, (sender, recipient, units)).fetchone()
        if matched:
            return matched[0], units
    else:
        matched = db.execute("""
            SELECT id FROM orders WHERE deposit=? AND payer=?
            AND due - balance + ? <= refund_cap AND balance >= ?
        """, (sender, recipient, units, units)).fetchone()
        if matched:
            return matched[0], -units
    raise ValueError("unmatched transfer in local fixture")


def refresh(path, policy, frame, by_amount=False, crash="none"):
    """Use complete receipt scans for catch-up. A stale notification cannot add an orphan."""
    db = sqlite3.connect(path)
    db.execute("PRAGMA synchronous=FULL")
    db.execute("PRAGMA foreign_keys=ON")
    candidates = eligible(policy, frame)
    queue = [tuple(note[k] for k in KEY_NAMES) for note in frame["notices"]]
    # On a cold scan the payment and its refund can first qualify together.
    # Keep first-notice order among payments, then handle refunds against
    # the funded orders. The scan supplies every missing notification.
    pending = dict.fromkeys(k for k in queue + list(candidates) if k in candidates)
    deposits = {o["deposit"] for o in policy["orders"]}
    ordered = sorted(pending, key=lambda k: candidates[k][1] not in deposits)
    db.execute("BEGIN IMMEDIATE")
    for *key, order, delta in db.execute("SELECT * FROM active ORDER BY rowid").fetchall():
        if tuple(key) not in candidates:
            db.execute("INSERT INTO journal VALUES (NULL,?,?,?,?,?,?,?)", (*key, order, -delta))
            db.execute("DELETE FROM active WHERE " + BY_KEY, key)
    for key in ordered:
        if db.execute("SELECT 1 FROM active WHERE " + BY_KEY, key).fetchone():
            continue
        order, delta = lookup(db, *candidates[key], by_amount)
        row = (*key, order, delta)
        db.execute("INSERT INTO active VALUES (?,?,?,?,?,?,?)", row)
        db.execute("INSERT INTO journal VALUES (NULL,?,?,?,?,?,?,?)", row)
    if crash == "before":
        os._exit(74)  # real process termination before COMMIT
    db.commit()
    if crash == "after":
        os._exit(75)  # no client acknowledgement
    db.close()
