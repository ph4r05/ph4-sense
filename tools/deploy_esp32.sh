#!/usr/bin/env bash
# Update an ESP32 of the air monitoring over USB: library, main.py, boot.py, and on request its config.json.
#
#   tools/deploy_esp32.sh <instance> [--config | --install] [serial-device]      instance = isense_esp32_bed, ...
#     (nothing)   update the code, keep the config.json of the board
#     --config    update the code and the config.json
#     --install   first install, for a board without config.json
#
# config.json is made by tools/render_config.py from private/<instance>/config.json and .env, right before the copy, and
# removed from this computer afterwards. Without a private template <instance>/config.json is used as it is.
# A board with another sensorId is refused.
set -euo pipefail
usage() { sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 1; }
MODE=update; INSTANCE=""; DEV=auto
for a in "$@"; do
  case "$a" in
    --config) MODE=config ;;
    --install) MODE=install ;;
    -*) usage ;;
    *) if [ -z "$INSTANCE" ]; then INSTANCE="${a%/}"; else DEV="$a"; fi ;;
  esac
done
[ -n "$INSTANCE" ] || usage
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTANCE="$(basename "$INSTANCE")"
HERE="$ROOT/$INSTANCE"
[ -f "$HERE/main.py" ] || { echo "ERROR: no $INSTANCE/main.py"; exit 1; }
command -v mpremote >/dev/null || { echo "ERROR: mpremote missing: pipx install mpremote"; exit 1; }
mp() { mpremote connect "$DEV" "$@"; }

umask 077
WORK="$HERE/build/$(date +%Y%m%d-%H%M%S)"   # git-ignored; the backup holds the WiFi password
mkdir -p "$WORK/stage"
CONF="$WORK/config.json"
trap 'rm -f "$CONF"' EXIT

# 1. the config, before anything is written to the board
TEMPLATE="${PH4_PRIVATE_DIR:-$ROOT/private}/$INSTANCE/config.json"
if [ -f "$TEMPLATE" ]; then
  if [ "$MODE" = update ]; then cp "$TEMPLATE" "$CONF"; else "$ROOT/tools/render_config.py" "$INSTANCE" --out "$CONF"; fi
elif [ -f "$HERE/config.json" ]; then cp "$HERE/config.json" "$CONF"
else echo "ERROR: no config: neither $TEMPLATE nor $INSTANCE/config.json"; exit 1; fi
WANT="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["sensorId"])' "$CONF")"

# 2. is it the right board?
ID="$(mp exec 'import json
try:
    print(json.load(open("config.json")).get("sensorId"))
except OSError:
    print("NO-CONFIG")' | tr -d '\r\n')"
if [ "$ID" = NO-CONFIG ]; then
  [ "$MODE" = install ] || { echo "ERROR: the board has no config.json. First install: --install"; exit 1; }
elif [ "$ID" != "$WANT" ]; then
  echo "ERROR: connected board has sensorId '$ID', expected '$WANT'"; exit 1
elif [ "$MODE" = install ]; then
  echo "ERROR: the board is already installed ('$ID'). Use --config"; exit 1
fi
mp exec 'import sys
try:
    import uasyncio as a
except ImportError:
    import asyncio as a
a.wait_for, a.open_connection
print("[+] board OK,", sys.version)'

# 3. backup
if [ "$MODE" != install ]; then
  mkdir -p "$WORK/backup"
  for f in config.json main.py boot.py; do mp cp ":$f" "$WORK/backup/$f"; done
  mp cp -r :ph4_sense "$WORK/backup/"
  echo "[+] backup: $WORK/backup"
fi

# 4. copy; .py only: no __pycache__ or .DS_Store on the flash
(cd "$ROOT" && find ph4_sense -name '*.py' -print | tar cf - -T -) | tar xf - -C "$WORK/stage"
(cd "$WORK/stage" && mp cp -r ph4_sense :)
[ "$MODE" = update ] || { mp cp "$CONF" :config.json; echo "[+] config.json written"; }
mp cp "$HERE"/*.py :
mp exec 'import ph4_sense.sense_mp, ph4_sense.async_mqtt, gc; gc.collect(); print("[+] imports OK, free heap", gc.mem_free())'
mp reset
echo "[+] flashed and reset. Topics end with _$WANT, readings should appear within ~2 minutes."
echo "    Live log: mpremote connect $DEV repl   (Ctrl-] to exit)"
[ "$MODE" = install ] || echo "    Roll back: cd $WORK/backup && mpremote connect $DEV cp -r ph4_sense : + cp main.py boot.py config.json : + reset"
