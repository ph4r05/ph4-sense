#!/usr/bin/env bash
# Update the firmware files of the `bed` ESP32 over USB. Keeps the board's config.json.
# Usage: isense_esp32_bed/deploy.sh [serial-device]
set -euo pipefail
DEV="${1:-auto}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
command -v mpremote >/dev/null || { echo "ERROR: mpremote missing: pipx install mpremote"; exit 1; }
mp() { mpremote connect "$DEV" "$@"; }

ID="$(mp exec 'import json; print(json.load(open("config.json")).get("sensorId"))' | tr -d '\r\n')"
[ "$ID" = "bed" ] || { echo "ERROR: connected board has sensorId '$ID', expected 'bed'"; exit 1; }
mp exec 'import sys
try:
    import uasyncio as a
except ImportError:
    import asyncio as a
a.wait_for, a.open_connection
print("[+] bed board,", sys.version)'

WORK="$HERE/build/$(date +%Y%m%d-%H%M%S)"   # git-ignored; the backup holds the WiFi password
mkdir -p "$WORK/backup" "$WORK/stage"
chmod 700 "$WORK"
for f in config.json main.py boot.py; do mp cp ":$f" "$WORK/backup/$f"; done
mp cp -r :ph4_sense "$WORK/backup/"
echo "[+] backup: $WORK/backup"

# .py only: no __pycache__ or .DS_Store on the flash
(cd "$ROOT" && find ph4_sense -name '*.py' -print | tar cf - -T -) | tar xf - -C "$WORK/stage"
(cd "$WORK/stage" && mp cp -r ph4_sense :)
mp cp "$HERE/main.py" "$HERE/boot.py" :
mp exec 'import ph4_sense.sense_mp, ph4_sense.async_mqtt, gc; gc.collect(); print("[+] imports OK, free heap", gc.mem_free())'
mp reset
echo "[+] flashed and reset. Readings should appear on sensors/*_bed within ~2 minutes."
echo "    Live log: mpremote connect $DEV repl   (Ctrl-] to exit)"
echo "    Roll back: cd $WORK/backup && mpremote connect $DEV cp -r ph4_sense : + cp main.py boot.py : + reset"
