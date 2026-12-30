"""Reconcile a read-only payment evidence directory and generate Lean certificates."""
from __future__ import annotations

import argparse
import csv
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

import model
import rpc_input
import verify
from verify import require


def render(data):
    return (json.dumps(data, indent=2, allow_nan=False) + "\n").encode()


def sha(data):
    return sha256(data).hexdigest()


def literal(value):
    """Untrusted strings never enter Lean syntax."""
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int:
        return str(value) if abs(value) < 10 ** 12 else hex(value)
    if isinstance(value, tuple):
        return "⟨" + ", ".join(map(literal, value)) + "⟩"
    if type(value) is list:
        return "[" + ", ".join(map(literal, value)) + "]"
    if value is None:
        return "none"
    if isinstance(value, rpc_input.Some):
        return "some " + literal(value.value)
    raise ValueError("unexpected Lean token")


def evidence(capture, trace, hashes, accepted, closed, coverage):
    policy, frames = model.decode(trace)
    rail = ".mint" if capture.kind == "mint" else ".payment"
    if rail == ".mint":
        check = "StablecoinLedger.Rpc.mintCheck"
        sound = "StablecoinLedger.Rpc.mintSound"
        complete = "StablecoinLedger.Rpc.mintComplete"
    else:
        check, sound, complete = "StablecoinLedger.check", "StablecoinLedger.sound", "StablecoinLedger.complete"
    decision = (f"""theorem accounted : StablecoinLedger.Rpc.Accounted capture.kind sample :=
  {sound} (t := sample) (by decide +kernel)
""" if accepted else f"""theorem refused : ¬ StablecoinLedger.Rpc.Accounted capture.kind sample := by
  intro h
  have bad : {check} sample = false := by decide +kernel
  exact Bool.false_ne_true (bad.symm.trans ({complete} (t := sample) h))
""")
    if accepted:
        decision += """
theorem noUnconfirmedCredit {f : StablecoinLedger.Frame} (head : sample.frames.getLast? = some f)
    {k : StablecoinLedger.Key} (missing : k ∉ (f.ready sample.policy).map StablecoinLedger.Transfer.key) :
    StablecoinLedger.net (StablecoinLedger.onKey k)
      (sample.frames.flatMap StablecoinLedger.Frame.batch) = 0 :=
  StablecoinLedger.Rpc.Accounted.uncredited accounted head missing
"""
    if accepted and closed:
        decision += """
theorem settled : StablecoinLedger.Rpc.Settled capture sample :=
  StablecoinLedger.Rpc.settle bound accounted closed
"""
    binding = "".join(f"-- {filename} sha256 {digest}\n" for filename, digest in hashes.items())
    counts = [coverage[k] for k in ("receipts", "logs", "kernelReceipts", "kernelLogs")]
    text = f"""{binding}import StablecoinLedger.Rpc

set_option maxRecDepth 65536
set_option maxHeartbeats 40000000
namespace RpcReplay

def capture : StablecoinLedger.Rpc.Capture :=
  ⟨{rail}, {', '.join(map(literal, capture[1:]))}⟩

def sample : StablecoinLedger.Trace :=
  ⟨{model.literal(policy)}, {model.literal(frames)}⟩

theorem bound : StablecoinLedger.Rpc.Bound capture sample := by decide +kernel

theorem allReceipts : capture.allReceipts = {literal(coverage["allReceipts"])} := by decide +kernel

theorem counts : capture.counts = {literal(counts)} := by decide +kernel

theorem closed : StablecoinLedger.Rpc.closed sample = {literal(closed)} := by decide +kernel

{decision}
end RpcReplay
"""
    source = text.encode()
    require(len(source) <= verify.MAX_PROOF, "receipt evidence too large")
    result = subprocess.run(
        ["lake", "env", "lean", "--trust=0", "-s64000", "-DwarningAsError=true", "--stdin"],
        cwd=verify.ROOT, input=source, capture_output=True, timeout=240,
        env={**os.environ, "LEAN_NUM_THREADS": os.environ.get("LEAN_NUM_THREADS", "4")},
    )
    require(result.returncode == 0, "receipt replay failed: " +
            (result.stdout + result.stderr).decode("utf-8", "replace")[-2000:])
    return source


def at_head(t, capture):
    policy, frames = model.decode(t)
    blocks = frames[-1][0]
    depth = policy[2]
    head = blocks[-1][0] if blocks else policy[3]
    slots = {(b.digest, tx): i for b in capture.views[-1].blocks for i, tx in enumerate(b.transactions)}
    present = {digest for _, digest, _, _ in blocks}
    final = True
    out = []
    for j, (oid, payer, deposit, due, _) in enumerate(policy[-1]):
        events = []
        orphaned = {}
        for past in frames[:-1]:
            for number, digest, _, logs in past[0]:
                if digest in present:
                    continue
                for key, sender, recipient, units in logs:
                    if deposit in (sender, recipient):
                        orphaned[key] = dict(height=number, blockHash=f"0x{digest:064x}",
                                             txHash=f"0x{key[3]:064x}", logIndex=key[4], units=units)
        paid = False
        for number, digest, _, logs in blocks:
            confirmations = head - number + 1
            for key, sender, recipient, units in logs:
                if confirmations < depth:
                    final = False
                if deposit not in (sender, recipient):
                    continue
                pay = (sender, recipient, units) == (payer, deposit, due)
                paid |= pay and confirmations >= depth
                events.append(dict(height=number, blockHash=f"0x{digest:064x}", txHash=f"0x{key[3]:064x}",
                                   transactionIndex=slots[digest, key[3]],
                                   logIndex=key[-1], confirmations=confirmations, units=units,
                                   incoming=recipient == deposit, confirmed=confirmations >= depth))
        final &= paid
        posted = frames[-1][-1][j]
        if not events:
            state = "orphaned" if orphaned else "unseen"
        elif not paid:
            state = "confirming"
        elif any(not event["confirmed"] for event in events):
            state = "refundPending"
        elif posted == 0:
            state = "refunded"
        elif posted < due:
            state = "partiallyRefunded"
        else:
            state = "paid"
        out.append(dict(orderId=oid, deposit=f"0x{deposit:040x}", state=state,
                        due=due, wallet=frames[-1][1][j], posted=posted, events=events,
                        orphaned=list(orphaned.values())))
    return final, out

def reconcile(source):
    inputs = {}
    for file in rpc_input.INPUTS:
        path = source / file
        require(not path.is_symlink(), f"symlink input {file}")
        if path.exists():
            limit = 32 << 20 if file == "views.json" else verify.MAX_INPUT
            inputs[file] = verify._read(path, limit)
    hashes = {k: sha(v) for k, v in inputs.items()}
    try:
        trace, capture, counts = rpc_input.load(inputs)
    except rpc_input.Pending as missing:
        return 3, dict(status="pending", verified=False, accepted=False, reason="missingEvidence",
                       detail=str(missing), inputs=hashes), {}
    raw = render(trace)
    require(len(raw) <= verify.MAX_INPUT, "normalized trace too large")
    ledger, proof = verify.replay(raw)
    closed, orders = at_head(trace, capture)
    hashes["trace.json"] = sha(raw)
    hashes["Proof.lean"] = sha(proof)
    receipt = evidence(capture, trace, hashes, ledger["accepted"], closed, counts)
    if not ledger["accepted"]:
        status, code, reason = "rejected", 1, ledger["reason"]
        for item in orders:
            item["state"] = "unreconciled"
    elif not closed:
        status, code = "pending", 3
        states = {o["state"] for o in orders}
        reason = "confirmations"
        if "unseen" in states:
            reason = "unseenOrder"
        if "orphaned" in states:
            reason = "orphaned"
    else:
        status, code, reason = "accepted", 0, None
    report = dict(status=status, accepted=code == 0, verified=True, reason=reason, kind=capture.kind,
                  chainId=trace["policy"]["chainId"], token=trace["policy"]["token"], decimals=capture.decimals,
                  ledger=ledger, orders=orders, **counts,
                  inputs={name: hashes[name] for name in rpc_input.INPUTS},
                  traceSHA256=hashes["trace.json"], proofSHA256=hashes["Proof.lean"],
                  evidenceSHA256=sha(receipt))
    return code, report, {"trace.json": raw, "Proof.lean": proof, "Evidence.lean": receipt}


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("input", type=Path, help="directory of four raw exports")
    parser.add_argument("output", type=Path, help="new evidence directory, or existing with --verify")
    parser.add_argument("--verify", action="store_true", help="compare all outputs with regenerated bytes")
    args = parser.parse_args()
    try:
        require(args.input.is_dir(), "expected an input directory")
        if not args.verify:
            require(not args.output.exists(), "output directory already exists")
        status, report, files = reconcile(args.input)
        files["report.json"] = render(report)
        if args.verify:
            require(args.output.is_dir() and not args.output.is_symlink() and
                    {p.name for p in args.output.iterdir()} == set(files), "certificate file set mismatch")
            for name, raw in files.items():
                path = args.output / name
                require(not path.is_symlink() and verify._read(path, verify.MAX_PROOF) == raw,
                        f"certificate mismatch: {name}")
        else:
            args.output.mkdir(mode=0o700)
            for name, raw in files.items():
                with (args.output / name).open("xb") as out:
                    out.write(raw)
        print(json.dumps(report, allow_nan=False))
        return status
    except (OSError, ValueError, TypeError, KeyError, IndexError, ArithmeticError, AttributeError,
            RuntimeError, subprocess.TimeoutExpired, csv.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    sys.exit(main())
