# ph4_radar

Digest daemon for the Apollo R_PRO-1 mmWave sensor. Design: [../apollo/radar-daemon.md](../apollo/radar-daemon.md).
Same idea as `ph4_bark`: sample continuously, publish only digests, so HA's database doesn't flood.

## Status
- **Milestone 1 (2026-12-17):** ESPHome native-API collector with reconnects, frame assembler
  (latest-value table sampled at 4 Hz, stale/NA slots dropped), JSONL recording, offline replay,
  rate / frame / slot-jump statistics.
- **Milestones 2-3 (2026-12-26, running on the home server since then):** `ph4-radar run`: room box (drops targets outside the room, the radar sees
  through windows), 1 s persistence filter (drops single-reading reflections), zones, fused occupancy (LD2450 targets,
  held by LD2412 presence, exit delay), people count (3 s median), 60 s digests, MQTT with HA discovery,
  availability (offline when the sensor is silent), systemd service, deploy script.
  Checked against the 2026-12 test recordings: no false occupancy (empty room, dog, person behind the door,
  movement outside the window), entry in ~1 s, exit = last presence + exit delay.
- Next: tracker / entries / exits / events (4), raw frames to Influx (5).

## How occupancy works
1. Targets outside `occupancy.room` are dropped (counted as `outside_s` in the digest).
   Targets closer than `min_distance_mm` are dropped as well (default 0 = off): cables or other things right in front
   of the sensor look like a person sitting still for hours.
2. A target slot counts after `persist_s` (1 s) of presence; gaps up to `gap_s` (0.6 s) don't restart it.
3. `occupied` turns on with a counted target, stays on while there is one or the LD2412 reports presence
   (someone sitting still), and turns off `exit_delay_s` (60 s) after both are gone.
4. `people_count` = median of the counted targets over `count_window_s` (3 s), at least 1 while a target is counted.
5. A zone is occupied while a counted target is inside it, plus `zone_hold_s` (5 s).
The LD2450 moving/still split is not used: it flaps about once a second for a person sitting still.

## MQTT and Home Assistant
| Topic | When | Content |
|---|---|---|
| `ph4radar/<room>/state` | on change, at least every `state_every_s`, retained | `occupied`, `people_count`, `zone_<z>`, `nearest_mm` |
| `ph4radar/<room>/digest` | every `digest_s` (60 s) | `count_max/mean`, `occupied_s`, `moving_s`, `nearest_mm_min/mean`, `speed_mean/max` (mm/s), `path_m`, `ld2412_agree`, `outside_s`, `zone_<z>_dwell_s`, `frames`, `window_s` |
| `ph4radar/<room>/status` | LWT, and offline while the sensor sends nothing for `silent_after_s` (an empty room is not silent: uptime comes every 60 s) | `online` / `offline` |

HA discovery (retained, re-sent on reconnect and 3 s after `homeassistant/status` = online) creates the device
"Radar <room>": `binary_sensor.radar_<room>_occupied`, `sensor.radar_<room>_people`,
`binary_sensor.radar_<room>_zone_<z>` and one sensor per digest field (`sensor.radar_<room>_people_max`, ...).
Digest sensors use `force_update`, so HA records (and sends to InfluxDB) every digest, also when it equals the last one;
otherwise per-hour sums in Grafana come out too low.

## Deploy (systemd, like ph4_bark)
```bash
ph4_radar/deploy.sh <ssh-host> <instance>   # one ssh login: ships the package, installs, restarts, waits for the state
```
- Instances: `../private/ph4_radar/4instances/<name>/` (real ones, not in this repo) or `4instances/example`.
  Each has `ph4radar.env` (address, MQTT, keys; installed as `/etc/ph4radar.env`, mode 640) and `config.yaml`
  (room, zones, thresholds; `/etc/ph4radar/config.yaml`).
- `install.sh` creates the `ph4radar` system user and a venv in `/opt/ph4radar/venv` with Python >= 3.11
  (system Python if new enough, else uv with a managed Python). Log: `/var/log/ph4radar.log` (logrotate, copytruncate).
- Stop: `sudo systemctl disable --now ph4radar`.

## Requirements
- Python >= 3.11 and `aioesphomeapi` >= 40. Older aioesphomeapi (e.g. 36 on Python 3.10) times out in the
  handshake against ESPHome 2026.x (it still sends the removed password-login step).
- Network access to the sensor's API port 6053. Plaintext today; set `ESPHOME_API_KEY` once the firmware
  overlay adds encryption.

## Usage
```bash
pip install -e ph4_radar            # or: python -m ph4_radar ... from inside ph4_radar/
ph4-radar live --duration 120 --record session-$(date +%F-%H%M).jsonl   # record a session
ph4-radar live --frames                                              # print frames with targets (JSON lines)
ph4-radar replay session-....jsonl [--frames]                          # offline: same assembler + stats
ph4-radar replay session-....jsonl --occupancy --config config.yaml   # offline: occupancy states + digests
ph4-radar run --config config.yaml                                     # the daemon (MQTT_BROKER etc. from env)
```
Config from env, `/etc/ph4radar.env` or `./.env` (never hardcoded): `APOLLO_HOST` (required, or `--host`, or
`host:` in the config), `ESPHOME_PORT` (6053), `ESPHOME_API_KEY` (optional), `MQTT_BROKER`, `MQTT_PORT`,
`MQTT_USER`, `MQTT_PASSWORD`, `RADAR_CONFIG` (default `/etc/ph4radar/config.yaml`). Example: `4instances/example/`.

Recording format (JSONL, one state update per line): `{"t": unix_ts, "id": object_id, "v": value}`.
Object ids are ESPHome's, e.g. `ld2450_target-1_x`, `ld2412_still_distance`, `co2`.

Stats line: `radar_rate` = radar entity updates/s; `frames/with_targets/max_targets`; `slot_jumps=a/b` =
how often a slot moved > 0.8 m between consecutive frames (a) out of consecutive same-slot pairs (b).
Many jumps = slots swap between people, i.e. the tracker in milestone 4 is needed.

## Encryption (ready for the firmware key)
- `ESPHOME_API_KEY` = the device's `api: encryption: key:` (base64 of 32 bytes, as `esphome` generates it). With it the
  native API session is encrypted and both sides prove they know the key. The format is checked at start; the key is
  never logged (only `encryption=yes/no`).
- No downgrade: with a key set, a device that answers in plaintext is an error (`EncryptionPlaintextAPIError`), not a
  fallback. Wrong key, missing key, or a different device retry only every 5 min, with a clear log line.
- `ESPHOME_EXPECTED_NAME` (or `device_name:` in the config): the connection fails if another device answers on the address.
- Switching on: flash the firmware with the key, put the same key into HA (ESPHome integration, reconfigure) and into
  `/etc/ph4radar.env` (the instance's `ph4radar.env`, then `deploy.sh`). Until both have it, they log the mismatch and retry.
- MQTT: `MQTT_USER` / `MQTT_PASSWORD` if the broker needs a login (no TLS; the broker is on the same host).
- Checked 2026-12-26 against the real sensor: a key against the plaintext device is refused, a wrong expected name is
  refused, the right one connects, a malformed key stops at start.

## Notes
- The ESPHome API allows several clients; HA stays connected while ph4_radar runs.
- Device-side rate: each LD2450 target value is pushed ~1 Hz (no throttle in Apollo firmware).
