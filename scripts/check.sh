#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ $# != 0 && !( $# == 1 && $1 == --capture ) && !( $# == 2 && $1 == --circle ) ]]; then
    echo 'Usage: scripts/check.sh [--capture | --circle ARCHIVE.tar.gz]' >&2
    exit 2
fi
export LEAN_NUM_THREADS="${LEAN_NUM_THREADS:-4}"
lake --wfail build
lake env lean -DwarningAsError=true tests/Audit.lean
lake env lean --trust=0 -DwarningAsError=true tests/History.lean
lake env leanchecker --verbose StablecoinLedger
python3 -S tests/check.py
if [[ $# != 0 ]]; then
    tmp=$(mktemp -d)
    trap 'rm -rf -- "$tmp"' EXIT
    python3 -S scripts/capture.py "$tmp/local"
    for name in baseline good alternate bad; do
        cmp "examples/$name.json" "$tmp/local/$name.json"
    done
    if [[ $1 == --circle ]]; then
        python3 -S scripts/capture.py --circle "$2" "$tmp/circle"
        for name in baseline good alternate bad; do
            cmp "examples/circle/$name.json" "$tmp/circle/$name.json"
        done
    fi
fi
