#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
check() { bash scripts/check-oracle-types.sh "$1"; }
reject() { if check "$1"; then echo "unexpected pass: $1" >&2; exit 1; fi; }
mkdir -p "$tmp/oracle/sub"
touch "$tmp/oracle/sub/file"
check "$tmp/oracle"
reject "$tmp/missing"
ln -s file "$tmp/oracle/sub/link"
reject "$tmp/oracle"
rm "$tmp/oracle/sub/link"
mkfifo "$tmp/oracle/sub/pipe"
reject "$tmp/oracle"
