#!/usr/bin/env bash
# Update ph4bark on a remote host: ship this directory over one ssh login, back up the installed files,
# run the regular install.sh <instance> there, restart and wait for the first published state.
# Usage: ph4_bark/deploy.sh <ssh-host> <instance>    (instance = directory in 4instances/ or ../private/ph4_bark/4instances/)
# Telegram: an instance with BOT_USER_IDS gets the token from ~/.claude.env (or TOKEN_FILE), key = its BOT_TOKEN_KEY.
set -euo pipefail
HOST="${1:?Usage: $0 <ssh-host> <instance>}"
INSTANCE="${2:?Usage: $0 <ssh-host> <instance>, see 4instances/}"
cd "$(dirname "${BASH_SOURCE[0]}")"
INSTANCES="../private/ph4_bark/4instances"   # real ones, not in this public repo
[ -f "$INSTANCES/$INSTANCE/ph4bark.env" ] || INSTANCES=4instances
[ -f "$INSTANCES/$INSTANCE/ph4bark.env" ] || { echo "ERROR: no such instance: $INSTANCE"; exit 1; }

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
cp -R install.sh ph4bark.sh ph4bark.service logrotate "$STAGE/"
cp -R "$INSTANCES" "$STAGE/4instances"
mkdir "$STAGE/ph4_bark" && cp ph4_bark/bark.py "$STAGE/ph4_bark/"

TOKEN_FILE="${TOKEN_FILE:-$HOME/.claude.env}"
if grep -q '^BOT_USER_IDS=.' "$INSTANCES/$INSTANCE/ph4bark.env"; then
  KEY="$(sed -n 's/^BOT_TOKEN_KEY=//p' "$INSTANCES/$INSTANCE/ph4bark.env")"
  KEY="${KEY:-BARK_BOT_APIKEY}"
  TOKEN="$(sed -nE "s/^(export )?$KEY=[\"']?([0-9]+:[A-Za-z0-9_-]+).*/\\2/p" "$TOKEN_FILE" 2>/dev/null | tail -1)" || true
  if [ -n "$TOKEN" ]; then
    (umask 077 && printf 'BOT_APIKEY=%s\n' "$TOKEN" > "$STAGE/ph4bark.secret.env")
    echo "[+] Telegram token found in $TOKEN_FILE"
  else
    echo "[!] no $KEY token in $TOKEN_FILE, keeping the one on the host"
  fi
fi
cat > "$STAGE/remote.sh" <<'REMOTE'
set -euo pipefail
cd "$(dirname "$0")"
INSTANCE="$1"
LOG=/var/log/ph4bark.log
TOPIC="$(sed -n 's/^MQTT_TOPIC=//p' "4instances/$INSTANCE/ph4bark.env")"
TOPIC="${TOPIC:-bark/$(hostname)}"

BAK="/var/backups/ph4bark-$(date +%Y%m%d-%H%M%S).tgz"
mkdir -p /var/backups
OLD=()
for f in usr/local/bin/ph4-bark etc/ph4bark etc/ph4bark.env etc/logrotate.d/ph4bark etc/systemd/system/ph4bark.service; do
  if [ -e "/$f" ]; then OLD+=("$f"); fi
done
if [ ${#OLD[@]} -gt 0 ]; then tar czf "$BAK" -C / "${OLD[@]}"; echo "[+] backup: $BAK"; fi

bash install.sh "$INSTANCE"
if [ -f ph4bark.secret.env ]; then
  install -m 600 -o root -g root ph4bark.secret.env /etc/ph4bark.secret.env
fi
OFFSET=$(stat -c %s "$LOG")
systemctl restart ph4bark
echo "[+] restarted, waiting for the first state on $TOPIC (takes 1-2 minutes)"
for _ in $(seq 48); do
  sleep 5
  if tail -c "+$((OFFSET + 1))" "$LOG" | grep -F "Published $TOPIC: {" >/dev/null; then
    echo "[+] OK, publishing to $TOPIC"
    if tail -c "+$((OFFSET + 1))" "$LOG" | grep -F "Telegram bot started" >/dev/null; then
      echo "[+] OK, Telegram bot started"
    elif [ -f /etc/ph4bark.secret.env ]; then
      echo "ERROR: the Telegram bot did not start, see: grep -i telegram $LOG"
      exit 1
    fi
    exit 0
  fi
done
echo "ERROR: no state on $TOPIC. Last log lines:"
tail -c "+$((OFFSET + 1))" "$LOG" | tail -n 15 | cut -c1-200
echo "Roll back: sudo tar xzf $BAK -C / && sudo systemctl daemon-reload && sudo systemctl restart ph4bark"
exit 1
REMOTE

COPYFILE_DISABLE=1 tar czf - -C "$STAGE" . |
  ssh "$HOST" "d=\$(mktemp -d) && tar --warning=no-unknown-keyword -xzf - -C \$d && sudo bash \$d/remote.sh '$INSTANCE'; rc=\$?; sudo rm -rf \$d; exit \$rc"
