"""Recapture the four deterministic branch/merchant traces in a fresh directory."""

import argparse
from hashlib import sha256
from io import BytesIO
import json
import multiprocessing
from pathlib import Path
import subprocess
import tarfile
from tempfile import TemporaryDirectory

from merchant import KEY_NAMES, initialize, readback, refresh

HERE = Path(__file__).resolve().parent


def notifications(policy, snapshots):
    def keys(frame):
        return [dict(zip(KEY_NAMES, (policy["chainId"], e["address"], b["hash"],
                                     e["txHash"], e["logIndex"]), strict=True))
                for b in snapshots[frame]["blocks"] for e in b["transfers"]]
    old_a, old_b = keys("original")
    new_a, new_b, refund = keys("settled")
    return {
        "pending": [old_a],
        "original": [old_b, old_a, old_b],
        "adopted": [old_a, new_a, new_b, old_b, new_b],
        "refundPending": [new_a, refund, old_a],
        "settled": [refund, refund],
        "deeper": [],
    }


def worker(path, policy, frame, by_amount, crash):
    proc = multiprocessing.get_context("spawn").Process(
        target=refresh, args=(path, policy, frame, by_amount, crash))
    proc.start()
    proc.join(20)
    if proc.is_alive():
        proc.kill()
        proc.join()
        raise TimeoutError("merchant replay timed out")
    expected = {"none": 0, "before": 74, "after": 75}[crash]
    if proc.exitcode != expected:
        raise RuntimeError(f"merchant exited {proc.exitcode}, expected {expected}")
    proc.close()


def submit(path, policy, frame, by_amount):
    """Read back each atomic boundary, including an immediate retry after a lost ack."""
    def read():
        return readback(path, policy["orders"])
    original = read()
    worker(path, policy, frame, by_amount, "before")
    assert read() == original, "uncommitted rows survived a process exit"
    worker(path, policy, frame, by_amount, "after")
    committed = read()
    worker(path, policy, frame, by_amount, "none")
    assert read() == committed, "retry changed committed state"
    journal, posted, _ = committed
    size = len(original[0])
    assert journal[:size] == original[0]
    return dict(frame, batch=journal[size:], posted=posted)


def record(source, depth, cuts, by_amount=False, quiet=False):
    policy = dict(source["policy"], confirmations=depth)
    snapshots = source["snapshots"]
    queues = notifications(policy, snapshots)
    with TemporaryDirectory(prefix="checkout-") as tmp:
        path = Path(tmp) / "merchant.sqlite"
        initialize(path, policy["orders"])
        frames = []
        for cut in cuts:
            request = dict(snapshots[cut], notices=[] if quiet else queues[cut])
            frames.append(submit(path, policy, request, by_amount))
    return {"profile": "stablecoin-ledger/1", "policy": policy, "frames": frames}


CIRCLE_REV = "405efc100c016ed1a437063b6274b4e24ea7b8b1"
CIRCLE_SHA256 = "aa59901b83d45a7c8bfc67e9483f7ba13f6d651cba87f9664b55e278ca482277"


def circle_sources(archive):
    """Check exact bytes before opening the archive. Never extract paths to disk."""
    with archive.open("rb") as f:
        raw = f.read(1024 * 1024)
    if sha256(raw).hexdigest() != CIRCLE_SHA256:
        raise ValueError("expected Circle stablecoin-evm v2.2.0 source archive")
    root = "stablecoin-evm-" + CIRCLE_REV + "/"
    with tarfile.open(fileobj=BytesIO(raw), mode="r:gz") as tar:
        return {m.name[len(root):]: tar.extractfile(m).read().decode("utf-8")
                for m in tar if m.isfile() and m.name.startswith(root + "contracts/")
                and m.name.endswith(".sol")}


def capture(archive=None):
    cmd = ["node", str(HERE / "chain.mjs")]
    payload = b""
    if archive:
        cmd.append("--circle")
        payload = json.dumps(circle_sources(archive)).encode("utf-8")
    result = subprocess.run(cmd, input=payload, check=True, stdout=subprocess.PIPE, timeout=90)
    source = json.loads(result.stdout)
    path = ["pending", "original", "adopted", "refundPending", "settled"]
    good = record(source, 2, path)
    bad = record(source, 2, path, by_amount=True)
    assert good != bad
    assert [f["posted"] for f in good["frames"]] == [f["posted"] for f in bad["frames"]]
    assert good["frames"][-1]["posted"] == [750000, 1000000]
    return {
        "baseline": record(source, 1, ["original"], quiet=True),
        "good": good,
        "alternate": record(source, 3, [*path, "deeper"]),
        "bad": bad,
    }


def main():
    if not __debug__:
        raise RuntimeError("capture requires Python assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--circle", metavar="ARCHIVE.tar.gz", type=Path,
                        help="deploy the pinned Circle v2.2.0 release through its proxy")
    args = parser.parse_args()
    args.output.mkdir()
    for name, data in capture(args.circle).items():
        with (args.output / (name + ".json")).open("x", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        print(name, [cut["posted"] for cut in data["frames"]])


if __name__ == "__main__":
    main()
