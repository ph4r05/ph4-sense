#!/usr/bin/env bash
# Install/update ph4radar on a remote host over one ssh login: ship the package + instance, back up the
# installed files, run install.sh there, restart, wait for the first published state.
# Usage: ph4_radar/deploy.sh <ssh-host> <instance>   (instance in ../private/ph4_radar/4instances/ or 4instances/)
set -euo pipefail
HOST="${1:?Usage: $0 <ssh-host> <instance>}"
INSTANCE="${2:?Usage: $0 <ssh-host> <instance>}"
cd "$(dirname "${BASH_SOURCE[0]}")"
INSTANCES="../private/ph4_radar/4instances"   # real ones, not in this public repo
[ -f "$INSTANCES/$INSTANCE/config.yaml" ] || INSTANCES=4instances
[ -f "$INSTANCES/$INSTANCE/config.yaml" ] || { echo "ERROR: no such instance: $INSTANCE"; exit 1; }

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
cp -R install.sh ph4radar.service logrotate "$STAGE/"
mkdir -p "$STAGE/4instances" "$STAGE/src"
cp -R "$INSTANCES/$INSTANCE" "$STAGE/4instances/"
cp -R setup.py README.md ph4_radar "$STAGE/src/"
find "$STAGE/src" -name __pycache__ -prune -exec rm -rf {} +
cat > "$STAGE/remote.sh" <<'REMOTE'
set -euo pipefail
cd "$(dirname "$0")"
INSTANCE="$1"
LOG=/var/log/ph4radar.log
BAK="/var/backups/ph4radar-$(date +%Y%m%d-%H%M%S).tgz"
mkdir -p /var/backups
OLD=()
for f in etc/ph4radar etc/ph4radar.env etc/logrotate.d/ph4radar etc/systemd/system/ph4radar.service; do
  if [ -e "/$f" ]; then OLD+=("$f"); fi
done
if [ ${#OLD[@]} -gt 0 ]; then tar czf "$BAK" -C / "${OLD[@]}"; echo "[+] backup of config: $BAK"; fi
bash install.sh "$INSTANCE"
touch "$LOG"; OFFSET=$(stat -c %s "$LOG")
systemctl restart ph4radar
echo "[+] restarted, waiting for the sensor connection and the first state"
for _ in $(seq 24); do
  sleep 5
  NEW="$(tail -c "+$((OFFSET + 1))" "$LOG")"
  if grep -q "connected to .* entities" <<<"$NEW" && grep -q "discovery sent" <<<"$NEW"; then
    grep -E "run:|MQTT connected|discovery sent|connected to|state " <<<"$NEW" | tail -n 6 | cut -c1-200
    echo "[+] OK"
    exit 0
  fi
done
echo "ERROR: not connected yet. Last log lines:"
tail -c "+$((OFFSET + 1))" "$LOG" | tail -n 15 | cut -c1-200
echo "Stop: sudo systemctl disable --now ph4radar.   Config backup: $BAK"
exit 1
REMOTE

COPYFILE_DISABLE=1 tar czf - -C "$STAGE" . |
  ssh "$HOST" "d=\$(mktemp -d) && tar --warning=no-unknown-keyword -xzf - -C \$d && sudo bash \$d/remote.sh '$INSTANCE'; rc=\$?; sudo rm -rf \$d; exit \$rc"
