"""Local demonstration only. Export SQLite rows for the lean-cctp Ganache fixture."""
import argparse
import json
from pathlib import Path

from rpc_fixtures import export

DEPOSITS = ("0x22d491bde2303f2f43325b2108d26f1eaba1e32b", "0xe11ba2b4d45eaed5996cd0823791e0c93114882d")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("destination", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--swap-orders", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--pending", action="store_true")
    group.add_argument("--rollback", type=Path)
    args = parser.parse_args()
    addresses = reversed(DEPOSITS) if args.swap_orders else DEPOSITS
    orders = [dict(id=i, payer="0x" + "00" * 20, deposit=addr, due=1_000_000, refundCap=0)
              for i, addr in enumerate(addresses, 4101)]
    raw = args.destination.read_bytes()
    views = [json.loads(raw)]
    if int(views[0]["chainId"], 16) != 31337 or int(views[0]["decimals"]["result"], 16) != 6:
        parser.error("expected local lean-cctp Ganache deployment")
    if args.rollback:
        views.append(json.loads(args.rollback.read_bytes()))
    export(args.output, views, orders, "mint", 5 if args.pending else 2,
           original=None if args.rollback else raw)


if __name__ == "__main__":
    main()
