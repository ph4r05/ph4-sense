#!/usr/bin/env bash
# Build the AWS Lambda package: build.sh [OUTPUT.zip]   (default: build/function.zip)
# Pure Python wheels only, so the result does not depend on this machine.
# The zip contains config.json with the Home Assistant token: it is git-ignored, do not share it.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
umask 077
OUT="${1:-build/function.zip}"
rm -rf build
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
python3 -m pip install -q --disable-pip-version-check --target "$W/src" --platform any --only-binary=:all: \
  --python-version 3.14 --implementation py --no-compile -r requirements.txt
cp haaska/haaska.py haaska/config.json "$W/src/"
chmod -R a+rX "$W/src"   # Lambda runs as another user
(cd "$W/src" && zip -qr "$W/function.zip" . -x '*/__pycache__/*')
mkdir -p "$(dirname "$OUT")" && cp "$W/function.zip" "$OUT"
echo "built $(basename "$OUT") ($(wc -c < "$OUT" | tr -d ' ') bytes)"
