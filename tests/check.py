"""Exercise two real token captures, cross-bindings, theorems and independent replay."""

from collections import Counter
from copy import deepcopy
from itertools import permutations, product
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"
sys.path.insert(0, str(ROOT / "scripts"))
import merchant
import model
import verify


def case(label="good", source=EXAMPLES):
    return json.loads((source / f"{label}.json").read_bytes())


def cli(status, *args, script="verify", reason=""):
    proc = subprocess.run([sys.executable, "-S", ROOT / f"scripts/{script}.py", *args],
                          capture_output=True, cwd=ROOT, timeout=240)
    assert proc.returncode == status, (status, *args, proc.stdout, proc.stderr[-1600:])
    assert reason.encode() in proc.stderr, (reason, proc.stderr)
    if status == 2:
        assert not proc.stdout
        return None
    report = json.loads(proc.stdout)
    assert report["verified"] is True
    return report


def evidence(data):
    """Rebuild keyed activity at every head without the adapter or its routing code."""
    policy = data["policy"]
    by_address = {o["deposit"]: o["id"] for o in policy["orders"]}
    actual = Counter()
    defects = []
    for i, f in enumerate(data["frames"]):
        expected = Counter()
        height = f["blocks"][-1]["height"] if f["blocks"] else policy["anchorHeight"]
        for b in f["blocks"]:
            if height - b["height"] + 1 < policy["confirmations"]:
                continue
            for tx in b["transfers"]:
                sender, dest = ("0x" + x[-40:] for x in tx["topics"][1:])
                positive = dest in by_address
                order = by_address[dest if positive else sender]
                amount = int(tx["data"], 16)
                pos = (policy["chainId"], tx["address"], b["hash"], tx["txHash"], tx["logIndex"])
                expected[pos, order] += amount if positive else -amount
        for leg in f["batch"]:
            event = leg["key"]
            key = tuple(event[k] for k in ("chainId", "token", "blockHash", "txHash", "logIndex"))
            actual[key, leg["orderId"]] += leg["delta"]
        for j, o in enumerate(policy["orders"]):
            for table in [expected, actual]:
                net = sum(n for (_, oid), n in table.items() if oid == o["id"])
                assert net == f["posted"][j]
        keys = actual.keys() | expected.keys()
        if any(actual[k] != expected[k] for k in keys):
            defects.append(i)
    return defects


def cold_sweep(tmp):
    """Start SQLite at the refund head, unwind to the anchor and scan again."""
    for label, folder in [("local", EXAMPLES), ("circle", EXAMPLES / "circle")]:
        data = case("good", folder)
        policy = data["policy"]
        settled = data["frames"][-1]
        head = {k: settled[k] for k in ("blocks", "wallet", "notices")}
        refund, repeated = head["notices"]
        assert refund == repeated
        empty = dict(blocks=[], wallet=[0, 0], notices=[refund])
        path = tmp / f"{label}.sqlite"
        merchant.initialize(path, policy["orders"])
        frames = []

        def submit(frame):
            before = merchant.readback(path, policy["orders"])[0]
            merchant.refresh(path, policy, frame)
            committed = merchant.readback(path, policy["orders"])
            merchant.refresh(path, policy, frame)
            assert merchant.readback(path, policy["orders"]) == committed
            journal, posted, active = committed
            assert journal[:len(before)] == before
            assert posted == frame["wallet"]
            assert len(active) == (3 if frame["blocks"] else 0)
            frames.append(dict(frame, batch=journal[len(before):], posted=posted))

        # A duplicated refund notice is the only wake-up. Both original
        # payments have to be discovered in the same catch-up transaction.
        submit(head)
        rows = frames[0]["batch"]
        assert [(r["orderId"], r["delta"]) for r in rows] == [
            (4101, 1000000), (4102, 1000000), (4101, -250000)]
        assert rows[-1]["key"] == refund
        submit(empty)
        assert frames[1]["batch"] == [dict(r, delta=-r["delta"]) for r in rows]
        submit(dict(head, notices=[r["key"] for r in reversed(rows)]))
        assert frames[2]["batch"] == [rows[1], rows[0], rows[2]]
        data["frames"] = frames
        assert evidence(data) == []
        src = tmp / f"{label}-cold.json"
        src.write_text(json.dumps(data))
        report = cli(0, src)
        assert report["accepted"] and report["qualified"] == [3, 0, 3]
    print("SQLite cold sweeps, empty-branch reversals and retries checked for both tokens.")


def roundtrips(tmp):
    proofs = []
    stats = {
        "baseline": ([2], 2, 0),
        "good": ([0, 2, 2, 2, 3], 7, 14),
        "alternate": ([0, 1, 1, 2, 2, 3], 5, 14),
        "bad": ([0, 2, 2, 2, 3], 7, 14),
    }
    for family, folder in enumerate([EXAMPLES, EXAMPLES / "circle"]):
        for name, (qualified, count, notices) in stats.items():
            path = folder / f"{name}.json"
            raw = path.read_bytes()
            data = json.loads(raw)
            assert evidence(data) == ([1] if name == "bad" else [])
            proof = tmp / f"Case{family}{name}.lean"
            status = int(name == "bad")
            report = cli(status, path, "--write", proof)
            assert report == cli(status, path, "--verify", proof)
            assert report["accepted"] == (status == 0)
            assert report["qualified"] == qualified
            assert report["batchRows"] == count
            assert report["notices"] == notices
            if status:
                assert (report["frame"], report["reason"]) == (1, "journal")
                extra, missing = (report["discrepancy"][k] for k in ["extra", "missing"])
                assert (extra["orderId"], missing["orderId"]) == (4101, 4102)
                assert extra["txHash"] == missing["txHash"]
                assert b"theorem extraCopies" in proof.read_bytes()
                assert b"theorem missingCopies" in proof.read_bytes()
            else:
                assert report["frame"] is None and report["reason"] is None
            proofs.append((raw, proof.read_bytes()))
        contrast = tmp / f"Contrast{family}.lean"
        pair = [folder / "good.json", folder / "bad.json"]
        cli(0, *pair, "--write", contrast, script="contrast")
        assert b"theorem impossible" in contrast.read_bytes()
        if family == 0:
            cli(0, *pair, "--verify", contrast, script="contrast")
    mismatches = 0
    for i, (raw, _) in enumerate(proofs):
        for j, (_, proof) in enumerate(proofs):
            if i != j:
                try:
                    verify.replay(raw, proof)
                except ValueError as e:
                    assert "certificate mismatch" in str(e)
                    mismatches += 1
    assert mismatches == 56
    raw, proof = proofs[1]
    forged = tmp / "Edited.lean"
    forged.write_bytes(proof + b"not Lean syntax\n")
    cli(2, EXAMPLES / "good.json", "--verify", forged, reason="certificate mismatch")
    cli(2, EXAMPLES / "good.json", "--write", forged)
    assert forged.read_bytes() == proof + b"not Lean syntax\n"
    forged.write_bytes(proof.splitlines(keepends=True)[0] + proofs[-1][1].split(b"\n", 1)[1])
    cli(2, EXAMPLES / "good.json", "--verify", forged, reason="certificate mismatch")
    encoded = tmp / "Encoded.json"
    encoded.write_bytes(json.dumps(json.loads(raw), sort_keys=True).encode())
    cli(2, encoded, "--verify", tmp / "Case0good.lean", reason="certificate mismatch")
    cli(0, encoded, "--write", tmp / "Encoded.lean")
    assert (tmp / "Encoded.lean").read_bytes().splitlines()[1:] == proof.splitlines()[1:]
    print("Eight kernel round-trips, two paired proofs and 56 mismatched certificates checked.")


def malformed(tmp):
    raw = (EXAMPLES / "baseline.json").read_bytes()
    invalid = [b"", b"{", b"{}", b"[]", b"null", b"{\xff}", raw + b"{}",
               b'{"profile":null,' + raw[1:], raw.replace(b'31337', b'31.0', 1),
               raw.replace(b'31337', b'NaN', 1), raw.replace(b'31337', b'true', 1)]
    for edit in [
        lambda t: t.update(unexpected_field=True),
        lambda t: t.update(profile="v2"),
        lambda t: t["policy"].update(chainId=-1),
        lambda t: t["policy"].update(orders=[]),
        lambda t: t["policy"].update(confirmations=2**63),
        lambda t: t.update(frames=[]),
        lambda t: t.update(frames=t["frames"] * 9),
        lambda t: t["frames"][0].pop("notices"),
        lambda t: t["frames"][0].update(wallet=[]),
        lambda t: t["frames"][0]["batch"][0].update(delta=True),
        lambda t: t["frames"][0]["batch"][0]["key"].update(txHash="0x1"),
        lambda t: t["frames"][0]["batch"][0]["key"].update(other=123),
        lambda t: t["frames"][0]["blocks"][0].update(parent="0xBAD"),
        lambda t: t["frames"][0]["blocks"][0]["transfers"][0].update(data="0x01"),
        lambda t: t["frames"][0]["blocks"][0]["transfers"][0].update(topics=[]),
        lambda t: t["frames"][0]["blocks"][0]["transfers"][0]["topics"].__setitem__(1, "0x" + "f"*64),
        lambda t: t["frames"][0]["blocks"][0]["transfers"][0]["topics"].__setitem__(0, "0x" + "0"*64),
        lambda t: t["frames"][0]["blocks"][0].update(hash=t["frames"][0]["blocks"][1]["hash"]),
    ]:
        obj = json.loads(raw)
        edit(obj)
        invalid.append(json.dumps(obj).encode())
    # Keep the CLI's format-level rejection even for nonadjacent observations.
    conflicting = case()
    conflicting["frames"].append(deepcopy(conflicting["frames"][0]))
    conflicting["frames"][-1]["blocks"][0]["transfers"] = []
    conflicting["frames"][-1].update(wallet=[0, 0], notices=[])
    invalid.append(json.dumps(conflicting).encode())
    src, dst = tmp / "invalid.json", tmp / "invalid.lean"
    for buf in invalid:
        src.write_bytes(buf)
        cli(2, src, "--write", dst)
        assert not dst.exists()
    print(f"Rejected {len(invalid)} malformed inputs before issuing any proof.")


def mutations(tmp):
    """Construct independent small examples with new keys, policies and batch orders."""
    tests = []

    def add(trace, reason=None, index=0):
        tests.append((trace, reason, index if reason else None))

    def baseline(reason, edit):
        data = case("baseline")
        edit(data["policy"], data["frames"][0])
        add(data, reason)

    baseline("policy", lambda p, f: p.update(confirmations=0))
    baseline("policy", lambda p, f: p["orders"][1].update(id=4101))
    baseline("policy", lambda p, f: p["orders"][1].update(deposit=p["orders"][0]["deposit"]))
    baseline("headers", lambda p, f: f["blocks"][2].update(height=5))
    baseline("headers", lambda p, f: f["blocks"][0].update(parent="0x" + "a"*64))
    baseline("headers", lambda p, f: p.update(token="0x" + "e"*40))
    baseline("headers", lambda p, f: f["blocks"][1]["transfers"][0].update(
        txHash=f["blocks"][0]["transfers"][0]["txHash"], logIndex=1))
    baseline("route", lambda p, f: p["orders"][0].update(due=1000001))
    baseline("route", lambda p, f: p["orders"][0].update(payer="0x" + "0"*39 + "1"))
    baseline("wallet", lambda p, f: f.update(wallet=[2, 3]))
    baseline("journal", lambda p, f: f["batch"][0]["key"].update(chainId=1))
    baseline("journal", lambda p, f: f.update(batch=f["batch"] + f["batch"]))
    baseline("journal", lambda p, f: f.update(batch=[]))
    baseline("posted", lambda p, f: f.update(posted=[1000001, 1000000]))
    baseline(None, lambda p, f: f["batch"].reverse())

    trace = case()
    trace["policy"]["orders"][0]["refundCap"] -= 1
    add(trace, "limit", 3)
    trace = case()
    trace["frames"][0]["notices"][0]["logIndex"] += 1
    add(trace, "notice")
    trace = case()
    trace["frames"][2]["batch"] = []
    add(trace, "journal", 2)  # no rebooking although both block identities changed
    trace = case()
    trace["frames"][2]["batch"][0]["key"] = trace["frames"][2]["batch"][3]["key"]
    add(trace, "journal", 2)
    trace = case()
    trace["frames"][0]["batch"] = [trace["frames"][1]["batch"][1]]
    add(trace, "journal")  # credit before the second confirmation
    trace = case()
    trace["frames"][3]["batch"] = trace["frames"][4]["batch"]
    add(trace, "journal", 3)
    trace = case()
    trace["frames"][4]["batch"] *= 2
    add(trace, "journal", 4)
    trace = case()
    trace["frames"][0]["notices"] *= 3
    for f in trace["frames"]:
        f["batch"].reverse()
        f["notices"].reverse()
    add(trace)

    # A new trace with two transfers in one transaction and a wide integer.
    trace = case("baseline")
    f = trace["frames"][0]
    tx1, tx2 = [b["transfers"][0] for b in f["blocks"][:2]]
    tx2.update(txHash=tx1["txHash"], logIndex=1)
    f["blocks"] = f["blocks"][:1]
    f["blocks"][0]["transfers"].append(tx2)
    f["batch"][1]["key"] = dict(f["batch"][0]["key"], logIndex=1)
    amount = 2**62 + 9
    tx2["data"] = "0x" + format(amount, "064x")
    trace["policy"]["orders"][1].update(id=77, due=amount)
    f["batch"][1].update(orderId=77, delta=amount)
    f["wallet"][1] = f["posted"][1] = amount
    add(deepcopy(trace))
    tx2["logIndex"] = 0
    add(trace, "headers")

    # Actual equality to the rebuilt net still fails for a compensating pair
    # of spurious postings inside a single committed batch.
    trace = case("baseline")
    ops = trace["frames"][0]["batch"]
    ops.extend([dict(ops[0], delta=7), dict(ops[0], delta=-7)])
    assert evidence(trace) == []
    add(trace, "journal")

    # Check all reports and their claimed diagnostic facts in one kernel process.
    merged = ["import StablecoinLedger", "set_option maxRecDepth 65536",
              "set_option maxHeartbeats 20000000"]
    for i, (trace, reason, frame) in enumerate(tests):
        report, source = model.issue(trace)
        assert (report["reason"], report["frame"]) == (reason, frame), (i, report)
        ns = source.split("namespace Replay\n")[1].removesuffix("end Replay\n")
        merged += [f"namespace Case{i}", ns, f"end Case{i}"]
    replay = tmp / "Mutations.lean"
    replay.write_text("\n".join(merged))
    subprocess.run(["lake", "env", "lean", "--trust=0", "-s64000", "-DwarningAsError=true",
                    str(replay)], cwd=ROOT, check=True, timeout=240)
    print(f"Kernel checked all {len(tests)} derived cases and their diagnostic witnesses.")


def combinations():
    good = case()
    for credits, changes in product(permutations(good["frames"][1]["batch"]),
                                    permutations(good["frames"][2]["batch"])):
        trace = deepcopy(good)
        trace["frames"][1]["batch"] = list(credits)
        trace["frames"][2]["batch"] = list(changes)
        assert model.review(*model.decode(trace)) == (None, None, None)
    passed, hidden = 0, 0
    for mask in range(64):
        trace = deepcopy(good)
        rows = trace["frames"][1]["batch"] + trace["frames"][2]["batch"]
        for j, row in enumerate(rows):
            if mask & (1 << j):
                row["orderId"] = 8203 - row["orderId"]
        decision = model.review(*model.decode(trace))
        passed += int(decision[1] is None)
        actual = Counter()
        matches = True
        for f in trace["frames"]:
            for row in f["batch"]:
                actual[row["orderId"]] += row["delta"]
            matches &= [actual[4101], actual[4102]] == f["posted"]
        hidden += int(mask != 0 and matches)
    assert passed == 1 and hidden > 0
    print(f"Python sweep: 48 valid batch orders. Of 64 assignments, {passed} passes, "
          f"{hidden} incorrect ones preserve every per-order balance.")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("tests require assertions")
    with TemporaryDirectory(prefix="merchant-tests-") as directory:
        tmp = Path(directory)
        cold_sweep(tmp)
        combinations()
        malformed(tmp)
        mutations(tmp)
        roundtrips(tmp)
