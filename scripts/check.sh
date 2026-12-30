#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $# != 0 && !( $# == 1 && $1 == --capture ) && !( $# == 2 && ( $1 == --circle || $1 == --mint ) ) ]]; then
    echo 'Usage: scripts/check.sh [--capture | --circle ARCHIVE.tar.gz | --mint LEAN_CCTP_DIR]' >&2
    exit 2
fi
export LEAN_NUM_THREADS="${LEAN_NUM_THREADS:-4}"
lake --wfail build
lake env lean -DwarningAsError=true tests/Audit.lean
lake env lean --trust=0 -DwarningAsError=true tests/History.lean
lake env lean --trust=0 -DwarningAsError=true tests/Rpc.lean
lake env leanchecker --verbose StablecoinLedger StablecoinLedger.Rpc
python3 -S tests/check.py
python3 -S tests/rpc_cases.py
python3 -S tests/rpc_scale.py
if [[ $# != 0 ]]; then
    tmp=$(mktemp -d)
    trap 'rm -rf -- "$tmp"' EXIT
    if [[ $1 == --mint ]]; then
        node "$2/scripts/capture_rpc.mjs" "$tmp/bridge"
        node "$2/scripts/capture_rpc.mjs" "$tmp/plain" --plain
        cmp "$tmp/bridge/rollback.json" examples/rpc/controls/rollback.json
        python3 -S scripts/capture_mint.py "$tmp/bridge/destination.json" "$tmp/mint"
        python3 -S scripts/capture_mint.py "$tmp/plain/destination.json" "$tmp/mint-circle"
        for name in mint mint-circle; do
            for file in views.json policy.json journal.csv balances.csv; do
                cmp "examples/rpc/$name/$file" "$tmp/$name/$file"
            done
        done
        exit 0
    fi
    python3 -S scripts/capture_rpc.py "$tmp/rpc"
    python3 -S tests/rpc_cases.py --compare "$tmp/rpc" openzeppelin
    python3 -S scripts/capture.py "$tmp/local"
    for name in baseline good alternate bad; do
        cmp "examples/$name.json" "$tmp/local/$name.json"
    done
    if [[ $1 == --circle ]]; then
        python3 -S scripts/capture_rpc.py --circle "$2" "$tmp/rpc-circle"
        python3 -S tests/rpc_cases.py --compare "$tmp/rpc-circle" circle
        python3 -S scripts/capture.py --circle "$2" "$tmp/circle"
        for name in baseline good alternate bad; do
            cmp "examples/circle/$name.json" "$tmp/circle/$name.json"
        done
    fi
fi
