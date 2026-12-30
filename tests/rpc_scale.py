"""A deterministic parser and kernel load test. Synthetic traffic is not on-chain evidence."""
import argparse
import csv
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
MINT = ROOT / "examples/rpc/mint"


def expand(folder, count=2048):
    """Keep the two real destination receipts. Prepend unrelated receipts in each block."""
    folder.mkdir()
    for name in ("policy.json", "balances.csv"):
        (folder / name).write_bytes((MINT / name).read_bytes())
    raw = json.loads((MINT / "views.json").read_text())
    assert len(raw["receipts"]) == 2
    raw["blocks"].pop()
    del raw["balances"][-2:]
    transfer = raw["receipts"][0]["logs"][0]["topics"][0]
    recipients = ["0x" + "0" * 24 + f"{i:040x}" for i in (11, 22)]
    token = raw["decimals"]["token"]
    offsets = {}
    for index, header in enumerate(raw["blocks"]):
        block = dict(blockNumber=header["number"], blockHash=header["hash"])
        numbers = range(index, count - 2, 3)
        offset = len(numbers)
        first = 1 if index == 0 else 0
        shift = 4 * offset + first
        offsets[header["hash"]] = shift
        if index < 2:
            tx, receipt = raw["transactions"][index], raw["receipts"][index]
            receipt["transactionIndex"] = tx["transactionIndex"] = hex(offset)
            for log in receipt["logs"]:
                log["transactionIndex"] = hex(offset)
                log["logIndex"] = hex(shift + int(log["logIndex"], 16))
        extra = []
        start = 0
        for i, n in enumerate(numbers):
            digest = f"0x{(1 << 251) + n:064x}"
            extra.append(digest)
            position = dict(block, transactionIndex=hex(i))
            raw["transactions"].append(dict(position, hash=digest))
            key = dict(position, transactionHash=digest)
            length = 4 + (first if i == 0 else 0)
            logs = [dict(key, address=token, topics=[transfer, *recipients],
                         data=f"0x{1+k:064x}", logIndex=hex(start+k), removed=False)
                    for k in range(length)]
            raw["receipts"].append(dict(key, logs=logs, status="0x1"))
            start += length
        header["transactions"][:0] = extra
    with (MINT / "journal.csv").open() as f:
        rows = list(csv.reader(f))
    for row in rows[1:]:
        row[5] = str(int(row[5]) + offsets[row[3]])
    output = StringIO()
    csv.writer(output).writerows(rows)
    (folder / "journal.csv").write_text(output.getvalue())
    (folder / "views.json").write_text(json.dumps(raw, separators=(",", ":")))


def run(count):
    with TemporaryDirectory(prefix="ledger-scale-") as directory:
        src, out = Path(directory) / "input", Path(directory) / "proof"
        expand(src, count)
        started = monotonic()
        proc = subprocess.run([sys.executable, "-S", ROOT / "scripts/from_rpc.py", src, out],
                              cwd=ROOT, capture_output=True, timeout=300)
        assert proc.returncode == 0, proc.stderr.decode()[-1400:]
        report = json.loads(proc.stdout)
        assert report["verified"] and report["accepted"]
        assert report["receipts"] == count and report["logs"] == 4 * count
        assert report["allReceipts"] == (count <= 128)
        if not report["allReceipts"]:
            assert report["kernelReceipts"] == report["kernelLogs"] == 2
        assert report["ledger"]["lastPosted"] == [1_000_000, 1_000_000]
        assert all(x["events"][0]["logIndex"] > 0 and x["events"][0]["transactionIndex"] > 0
                   for x in report["orders"])
        print(f"{count} receipts, {count*4} logs, {(src/'views.json').stat().st_size} RPC bytes, "
              f"{(out/'Evidence.lean').stat().st_size} proof source bytes in {monotonic()-started:.2f}s")
        # Sparse proofs rely on the adapter to check every omitted receipt.
        # Perturb one unrelated event, leaving the selected transfers intact.
        data = json.loads((src / "views.json").read_bytes())
        data["receipts"][-1]["logs"][0]["logIndex"] = "0xdead"
        (src / "views.json").write_text(json.dumps(data))
        changed = Path(directory) / "invalid"
        proc = subprocess.run([sys.executable, "-S", ROOT / "scripts/from_rpc.py", src, changed],
                              cwd=ROOT, capture_output=True, timeout=300)
        assert proc.returncode == 2 and b"block-wide logIndex" in proc.stderr and not changed.exists()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, choices=range(8, 2049), default=2048, metavar="N")
    run(parser.parse_args().count)
