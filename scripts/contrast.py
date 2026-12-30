"""Prove that hiding only journal order IDs makes two recorded outcomes indistinguishable."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess

import verify


def export(raw, name, expected):
    report, source = verify.replay(raw)
    verify.require(report["accepted"] is expected, f"wrong verdict for {name}")
    # Only take bodies just issued in memory by the trusted local model.
    front, marker, body = source.decode("utf-8").partition("namespace Replay\n")
    verify.require(marker and body.endswith("end Replay\n"), "unexpected local template")
    lean = f"namespace {name}\n" + body.removesuffix("end Replay\n") + f"end {name}\n"
    return front, lean


def proof(left, right):
    front, good = export(left, "Settled", True)
    _, bad = export(right, "Crossed", False)
    return (front + "-- rejected-input-sha256 " + sha256(right).hexdigest() + "\n" + good + bad + """
open StablecoinLedger

theorem indistinguishable :
    withoutAttribution Settled.sample = withoutAttribution Crossed.sample := by decide +kernel

theorem impossible :
    ¬ ∃ test : Trace → Bool, ∀ t, test (withoutAttribution t) = true ↔ Valid t :=
  attribution_necessary Settled.result Crossed.refuted indistinguishable
""").encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("accepted", type=Path)
    parser.add_argument("rejected", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", metavar="NEW.lean", type=Path)
    mode.add_argument("--verify", metavar="PROOF.lean", type=Path)
    args = parser.parse_args()
    try:
        left, right = (verify._read(p, verify.MAX_INPUT) for p in (args.accepted, args.rejected))
        fresh = proof(left, right)
        if args.verify:
            verify.require(verify._read(args.verify, verify.MAX_PROOF) == fresh, "certificate mismatch")
        proc = subprocess.run(
            ["lake", "env", "lean", "--trust=0", "-s64000", "-DwarningAsError=true", "--stdin"],
            cwd=verify.ROOT, input=fresh, capture_output=True, timeout=180,
            env={**os.environ, "LEAN_NUM_THREADS": os.environ.get("LEAN_NUM_THREADS", "4")},
        )
        verify.require(proc.returncode == 0, "contrast replay failed: " +
                       (proc.stdout + proc.stderr).decode(errors="replace")[-1200:])
        if args.write:
            with args.write.open("xb") as dst:
                dst.write(fresh)
        print(json.dumps(dict(verified=True, erased="frames[*].batch[*].orderId",
                              acceptedSHA256=sha256(left).hexdigest(),
                              rejectedSHA256=sha256(right).hexdigest())))
    except (OSError, ValueError, TypeError, ImportError, KeyError, IndexError, ArithmeticError,
            AttributeError, RuntimeError, subprocess.TimeoutExpired) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
