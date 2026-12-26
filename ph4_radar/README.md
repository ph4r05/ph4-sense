# ph4_radar

Digest daemon for the Apollo R_PRO-1 mmWave sensor in the study. Design: [../apollo/radar-daemon.md](../apollo/radar-daemon.md).
Same idea as `ph4_bark`: sample continuously, publish only digests, so HA's database doesn't flood.

## Status
- **Milestone 1 (done 2026-12-17):** ESPHome native-API collector with reconnects, frame assembler
  (latest-value table sampled at 4 Hz, stale/NA slots dropped), JSONL recording, offline replay,
  rate / frame / slot-jump statistics. Tests: `tests/ph4_radar_tests`.
- Next: zones + fused occupancy + MQTT `state` topic (milestone 2), digests + HA discovery + systemd (3),
  tracker / entries / exits / events (4), raw frames to Influx (5).

## Requirements
- Python >= 3.11 and `aioesphomeapi` >= 40. Older aioesphomeapi (e.g. 36 on Python 3.10) times out in the
  handshake against ESPHome 2026.x (it still sends the removed password-login step).
- Network access to the sensor's API port 6053. Plaintext today; set `ESPHOME_API_KEY` once the firmware
  overlay adds encryption.

## Usage
```bash
pip install -e ph4_radar            # or: python -m ph4_radar ... from inside ph4_radar/
ph4-radar live --duration 120 --record study-$(date +%F-%H%M).jsonl   # record a session
ph4-radar live --frames                                              # print frames with targets (JSON lines)
ph4-radar replay study-....jsonl [--frames]                          # offline: same assembler + stats
```
Config from env, `/etc/ph4radar.env` or `./.env` (never hardcoded): `APOLLO_HOST` (default 192.0.2.20),
`ESPHOME_PORT` (6053), `ESPHOME_API_KEY` (optional).

Recording format (JSONL, one state update per line): `{"t": unix_ts, "id": object_id, "v": value}`.
Object ids are ESPHome's, e.g. `ld2450_target-1_x`, `ld2412_still_distance`, `co2`.

Stats line: `radar_rate` = radar entity updates/s; `frames/with_targets/max_targets`; `slot_jumps=a/b` =
how often a slot moved > 0.8 m between consecutive frames (a) out of consecutive same-slot pairs (b).
Many jumps = slots swap between people, i.e. the tracker in milestone 4 is needed.

## Notes
- The ESPHome API allows several clients; HA stays connected while ph4_radar runs.
- Device-side rate: each LD2450 target value is pushed ~1 Hz (no throttle in Apollo firmware).
