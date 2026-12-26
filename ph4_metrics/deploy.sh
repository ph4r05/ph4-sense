#!/usr/bin/env bash
# Update ph4metrics on a remote host: ship this directory over one ssh login, back up the installed files,
# run the regular install.sh <instance> there, restart and wait for the first published state.
# Usage: ph4_metrics/deploy.sh <ssh-host> <instance>    (instance = directory in 4instances/ or ../private/ph4_metrics/4instances/)
set -euo pipefail
HOST="${1:?Usage: $0 <ssh-host> <instance>}"
INSTANCE="${2:?Usage: $0 <ssh-host> <instance>, see 4instances/}"
cd "$(dirname "${BASH_SOURCE[0]}")"
INSTANCES="../private/ph4_metrics/4instances"   # real ones, not in this public repo
[ -f "$INSTANCES/$INSTANCE/ph4metrics.env" ] || INSTANCES=4instances
[ -f "$INSTANCES/$INSTANCE/ph4metrics.env" ] || { echo "ERROR: no such instance: $INSTANCE"; exit 1; }

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
cp -R install.sh ph4metrics.sh ph4metrics.service logrotate "$STAGE/"
cp -R "$INSTANCES" "$STAGE/4instances"
mkdir "$STAGE/ph4_metrics" && cp ph4_metrics/metrics.py "$STAGE/ph4_metrics/"
cat > "$STAGE/remote.sh" <<'REMOTE'
set -euo pipefail
cd "$(dirname "$0")"
INSTANCE="$1"
LOG=/var/log/ph4metrics.log
TOPIC="$(sed -n 's/^MQTT_TOPIC=//p' "4instances/$INSTANCE/ph4metrics.env")"
TOPIC="${TOPIC:-metrics/$(hostname)}"

BAK="/var/backups/ph4metrics-$(date +%Y%m%d-%H%M%S).tgz"
mkdir -p /var/backups
OLD=()
for f in usr/local/bin/ph4-metrics etc/ph4metrics etc/ph4metrics.env etc/logrotate.d/ph4metrics etc/systemd/system/ph4metrics.service; do
  if [ -e "/$f" ]; then OLD+=("$f"); fi
done
if [ ${#OLD[@]} -gt 0 ]; then tar czf "$BAK" -C / "${OLD[@]}"; echo "[+] backup: $BAK"; fi

bash install.sh "$INSTANCE"
OFFSET=$(stat -c %s "$LOG")
systemctl restart ph4metrics
echo "[+] restarted, waiting for the first state on $TOPIC (takes 1-2 minutes)"
for _ in $(seq 48); do
  sleep 5
  if tail -c "+$((OFFSET + 1))" "$LOG" | grep -F "Published $TOPIC: {" >/dev/null; then
    echo "[+] OK, publishing to $TOPIC"
    exit 0
  fi
done
echo "ERROR: no state on $TOPIC. Last log lines:"
tail -c "+$((OFFSET + 1))" "$LOG" | tail -n 15 | cut -c1-200
echo "Roll back: sudo tar xzf $BAK -C / && sudo systemctl daemon-reload && sudo systemctl restart ph4metrics"
exit 1
REMOTE

COPYFILE_DISABLE=1 tar czf - -C "$STAGE" . |
  ssh "$HOST" "d=\$(mktemp -d) && tar --warning=no-unknown-keyword -xzf - -C \$d && sudo bash \$d/remote.sh '$INSTANCE'; rc=\$?; sudo rm -rf \$d; exit \$rc"
