#!/usr/bin/env bash
# Update the ph4_sense library of the air monitoring service (ph4sense) on a Raspberry/Rock Pi over one ssh login.
# Replaces the library and the logrotate rule: config, launcher and unit from isense_*/install.sh stay as they are.
# 1. loads the host's config with the new code, 2. records the topics published now, 3. backs up and installs,
# 4. checks that every topic seen before is published again.
# Usage: tools/deploy_sense.sh <ssh-host>
set -euo pipefail
HOST="${1:?Usage: $0 <ssh-host>}"
cd "$(dirname "${BASH_SOURCE[0]}")/.."

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
mkdir "$STAGE/src"
cp setup.py README.md "$STAGE/src/"
cp isense_rock5/logrotate/ph4sense "$STAGE/logrotate"  # the same file in all isense_*
find ph4_sense ph4_sense_py -name '*.py' -print | tar cf - -T - | tar xf - -C "$STAGE/src"

cat > "$STAGE/topics.py" <<'PY'
"""topics.py <config> <out> record | topics.py <config> <out> check : list or verify the live sensor topics."""
import sys
import time

import paho.mqtt.client as mqtt
import yaml

config, path, mode = sys.argv[1:]
cfg = yaml.safe_load(open(config))
suffix = "_" + cfg["sensorId"] if cfg.get("sensorId") else ""
names = "sgp30 sgp30_raw sgp30_filt sgp41 ccs811_raw ccs811_filt scd40 sps30 zh03b".split()
mine = {"sensors/" + n + suffix for n in names}
alias = {"scd4x": "scd40", "scd41": "scd40", "ccs811": "ccs811_raw", "ccs": "ccs811_raw", "spg30": "sgp30", "spg41": "sgp41"}
configured = {"sensors/" + alias.get(s.lower(), s.lower()) + suffix for s in cfg.get("sensors", [])} & mine
want = set(open(path).read().split()) if mode == "check" else mine
seen = set()


def on_message(client, userdata, msg):
    if msg.topic in mine and not msg.retain:
        seen.add(msg.topic)


c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, f"ph4sense-deploy-{time.time():.0f}")
c.on_connect = lambda client, *a: client.subscribe("sensors/+")
c.on_message = on_message
m = cfg["mqtt"]
if m.get("username"):
    c.username_pw_set(m["username"], m.get("password"))
c.connect(m["host"], m.get("port", 1883))
c.loop_start()
end = time.time() + (300 if mode == "check" else 75)
while time.time() < end and not want | configured <= seen:
    time.sleep(1)
if mode == "record":
    open(path, "w").write("\n".join(sorted(seen)))
    print("[+] publishing now:", " ".join(sorted(seen)) or "NOTHING")
    sys.exit(0 if seen else 1)
print("[+] seen after the update:", " ".join(sorted(seen)) or "NOTHING")
for topic in sorted(configured - seen - want):
    print("WARNING: configured, but silent before and after the update:", topic)
if want - seen:
    print("ERROR: missing:", " ".join(sorted(want - seen)))
    sys.exit(1)
PY

cat > "$STAGE/remote.sh" <<'REMOTE'
set -euo pipefail
cd "$(dirname "$0")"
CONFIG=/etc/ph4sense/config.yaml
LOG=/var/log/ph4sense.log
PY="$(command -v python3.13 || echo /usr/local/bin/python3.13)"
export PYTHONDONTWRITEBYTECODE=1 PYTHONWARNINGS=ignore PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_ROOT_USER_ACTION=ignore

echo "[+] loading $CONFIG with the new code"
PYTHONPATH="$PWD/src" "$PY" - "$CONFIG" <<'CHECK'
import sys

from ph4_sense_py.sense_py import SenseiPy

app = SenseiPy(config_file=sys.argv[1])
app.load_config()
app.build_modules()
print("[+] config OK, sensors:", " ".join(s.name for s in app.modules))
CHECK

echo "[+] listening for the current topics (75 s)"
"$PY" topics.py "$CONFIG" before.txt record || { echo "ERROR: ph4sense publishes nothing now, fix that first"; exit 1; }

SITE="$(cd / && "$PY" -c 'import os, ph4_sense; print(os.path.dirname(os.path.dirname(os.path.abspath(ph4_sense.__file__))))')"
BAK="/var/backups/ph4sense-$(date +%Y%m%d-%H%M%S).tgz"
mkdir -p /var/backups
(cd "$SITE" && tar czf "$BAK" ph4_sense ph4_sense_py ph4_sense-*-info)
ROLLBACK="sudo $PY -m pip uninstall -q -y ph4-sense && sudo tar xzf $BAK -C $SITE && sudo systemctl restart ph4sense"
echo "[+] backup of $SITE: $BAK"

# --no-deps: leave the installed drivers alone (Blinka may be patched by hand, see isense_rock/README.md)
"$PY" -m pip install --quiet --no-deps --force-reinstall ./src
(cd / && "$PY" -c 'import ph4_sense.async_mqtt, ph4_sense.mods') || { echo "ERROR: new code not active in $SITE. Roll back: $ROLLBACK"; exit 1; }

install -o root -g root -m 0644 logrotate /etc/logrotate.d/ph4sense
touch "$LOG"
OFFSET=$(stat -c %s "$LOG")
systemctl restart ph4sense
echo "[+] restarted, waiting for all topics (2-3 minutes, at most 5)"
RC=0
"$PY" topics.py "$CONFIG" before.txt check || RC=1
echo "--- errors logged since the restart:"
tail -c "+$((OFFSET + 1))" "$LOG" | grep -iE 'err|fail|unavailable|not connected|stopped|SCD40 no data' | grep -v ' INFO ' | sed -E 's/^[0-9-]{10} [0-9:]{8} //' | cut -c1-160 | sort | uniq -c | sort -rn | head -15 || true
[ "$RC" = 0 ] && echo "[+] OK" || echo "[!] FAILED"
echo "--- SCD40:"
tail -c "+$((OFFSET + 1))" "$LOG" | grep SCD40 | cut -c1-200 | tail -12 || echo "(nothing logged)"
echo "Roll back: $ROLLBACK"
exit "$RC"
REMOTE

COPYFILE_DISABLE=1 tar czf - -C "$STAGE" . |
  ssh "$HOST" "d=\$(mktemp -d) && tar --warning=no-unknown-keyword -xzf - -C \$d && sudo bash \$d/remote.sh; rc=\$?; sudo rm -rf \$d; exit \$rc"
