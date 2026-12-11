#!/usr/bin/env bash
set -euo pipefail
root=${1:-oracle}
unexpected=$(find "$root" ! -type f ! -type d -print)
if [[ -n $unexpected ]]; then
    echo 'Oracle must contain only regular files and directories' >&2
    exit 1
fi
