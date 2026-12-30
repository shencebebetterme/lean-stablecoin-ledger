"""Record a local two-payment transaction, fork, refund and SQL controls."""
import argparse
import json
from pathlib import Path
import subprocess

from capture import circle_sources
from rpc_fixtures import export


def capture(archive, output):
    cmd = ["node", str(Path(__file__).with_name("rpc_chain.mjs"))]
    payload = b""
    if archive:
        cmd.append("--circle")
        payload = json.dumps(circle_sources(archive)).encode("utf-8")
    proc = subprocess.run(cmd, input=payload, stdout=subprocess.PIPE, check=True, timeout=120)
    data = json.loads(proc.stdout)
    orders, views = data["orders"], data["views"]
    output.mkdir()
    export(output / "good", views, orders, "payment", 2)
    export(output / "by-amount", views, orders, "payment", 2, by_amount=True)
    export(output / "duplicate", [data["duplicate"]], orders, "payment", 2)
    export(output / "refund-pending", views[:-1], orders, "payment", 2)
    for name in ("policy.json", "views.json", "balances.csv"):
        if (output / "good" / name).read_bytes() != (output / "by-amount" / name).read_bytes():
            raise ValueError(f"misallocation control changed {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--circle", type=Path, metavar="ARCHIVE.tar.gz")
    args = parser.parse_args()
    capture(args.circle, args.output)


if __name__ == "__main__":
    main()
