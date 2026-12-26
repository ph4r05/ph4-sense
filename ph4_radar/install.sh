#!/usr/bin/env bash
# Install or update ph4radar on this host (run as root, from this directory): bash install.sh <instance>
# Instance = directory in 4instances/ with ph4radar.env and config.yaml.
# Needs Python >= 3.11 (aioesphomeapi). Uses python3.13/3.12/3.11/python3 if new enough, else uv.
set -euo pipefail
INSTANCE="${1:?Usage: $0 <instance>}"
cd "$(dirname "${BASH_SOURCE[0]}")"
[ -f "4instances/$INSTANCE/ph4radar.env" ] && [ -f "4instances/$INSTANCE/config.yaml" ] \
  || { echo "ERROR: 4instances/$INSTANCE needs ph4radar.env and config.yaml"; exit 1; }

getent group ph4radar >/dev/null || groupadd --system ph4radar
id ph4radar >/dev/null 2>&1 || useradd --system -M -g ph4radar -s /usr/sbin/nologin -c "ph4radar service" ph4radar

PY=""
for c in python3.13 python3.12 python3.11 python3; do
  if command -v "$c" >/dev/null && "$c" -c 'import sys, venv; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    PY="$(command -v "$c")"; break
  fi
done
VENV=/opt/ph4radar/venv
mkdir -p /opt/ph4radar
if [ -n "$PY" ]; then
  echo "[+] Python: $PY ($("$PY" -V))"
  [ -x "$VENV/bin/python" ] && "$VENV/bin/python" -c 'import sys; sys.exit(sys.version_info < (3, 11))' || "$PY" -m venv --clear "$VENV"
  "$VENV/bin/pip" install -q --upgrade pip
  "$VENV/bin/pip" install -q --upgrade ./src
elif UV="$(command -v uv || ls /usr/local/bin/uv /root/.local/bin/uv 2>/dev/null | head -1)"; [ -n "$UV" ]; then
  echo "[+] no Python >= 3.11 here, using $UV with a managed Python 3.13 in /opt/ph4radar/python"
  export UV_PYTHON_INSTALL_DIR=/opt/ph4radar/python
  [ -x "$VENV/bin/python" ] || "$UV" venv -q -p 3.13 "$VENV"
  "$UV" pip install -q -p "$VENV/bin/python" --upgrade ./src
else
  echo "ERROR: needs Python >= 3.11 or uv. Install uv (https://docs.astral.sh/uv/) to /usr/local/bin and run again."
  exit 1
fi
"$VENV/bin/ph4-radar" --help >/dev/null

install -d -m 755 /etc/ph4radar
install -m 644 "4instances/$INSTANCE/config.yaml" /etc/ph4radar/config.yaml
install -m 640 -o root -g ph4radar "4instances/$INSTANCE/ph4radar.env" /etc/ph4radar.env
install -d -m 750 -o ph4radar -g ph4radar /var/lib/ph4radar
touch /var/log/ph4radar.log && chown ph4radar:ph4radar /var/log/ph4radar.log
install -m 644 logrotate/ph4radar /etc/logrotate.d/ph4radar
install -m 644 ph4radar.service /etc/systemd/system/ph4radar.service
systemctl daemon-reload
systemctl enable ph4radar.service >/dev/null 2>&1
echo "[+] installed, restart with: systemctl restart ph4radar"
