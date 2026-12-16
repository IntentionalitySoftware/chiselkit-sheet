#!/usr/bin/env bash
# One-time user-space tool setup for the benchmark: nothing goes into /Applications, brew or system python.
#   venv with openpyxl, portable LibreOffice (official dmg, checksum verified, extracted), workerd from npm.
set -euo pipefail
bench="${CHISELKIT_BENCH:-$HOME/chiselkit-bench}"
lo_version="${LO_VERSION:-26.8.3}"
mkdir -p "$bench/tools" "$bench/work"
if [[ ! -x "$bench/venv/bin/python" ]]; then
  uv venv "$bench/venv" --python 3.13
  uv pip install --python "$bench/venv/bin/python" openpyxl
fi
if [[ ! -x "$bench/tools/LibreOffice.app/Contents/MacOS/soffice" ]]; then
  base="https://download.documentfoundation.org/libreoffice/stable/$lo_version/mac/aarch64/LibreOffice_${lo_version}_MacOS_aarch64.dmg"
  curl -fL -o "$bench/work/lo.dmg" "$base"
  want="$(curl -fsL "$base.sha256" | awk '{print $1}')"
  got="$(shasum -a 256 "$bench/work/lo.dmg" | awk '{print $1}')"
  [[ "$want" == "$got" ]] || { echo "LibreOffice checksum mismatch: $want vs $got" >&2; exit 1; }
  hdiutil attach "$bench/work/lo.dmg" -nobrowse -readonly -mountpoint /tmp/lo-mount >/dev/null
  ditto /tmp/lo-mount/LibreOffice.app "$bench/tools/LibreOffice.app"
  hdiutil detach /tmp/lo-mount >/dev/null
  xattr -dr com.apple.quarantine "$bench/tools/LibreOffice.app" || true
fi
if [[ ! -x "$bench/tools/node_modules/.bin/workerd" ]]; then
  npm install --no-audit --no-fund --prefix "$bench/tools" workerd@1.20261209.1
fi
"$bench/tools/LibreOffice.app/Contents/MacOS/soffice" --version
"$bench/venv/bin/python" -c "import openpyxl; print('openpyxl', openpyxl.__version__)"
"$bench/tools/node_modules/.bin/workerd" --version
