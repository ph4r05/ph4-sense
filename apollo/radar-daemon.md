# ph4_radar — radar digest daemon (design)

Same pattern as `ph4_bark`: a systemd service samples continuously, aggregates
over a window, and publishes **digests** to MQTT with HA auto-discovery. HA and
its recorder see a handful of low-rate sensors instead of ~20 updates/s of raw
target coordinates.

```
R_PRO-1 ──native API (aioesphomeapi, push)──► ph4_radar on the HA host
   │                                            ├─ frame assembler (latest-state, 4 Hz tick)
   │                                            ├─ tracker / zone engine / stats windows
   │                                            ├─► MQTT  ph4radar/<room>/{state,digest,event} ──► HA (auto-discovery)
   │                                            └─► Influx 1.8 `radar_raw` (14 d retention, optional) ──► Grafana heatmaps
   └──native API──► HA ESPHome integration (keeps config/buttons/env sensors; raw target entities DISABLED in HA)
```

## Handover

State on 2026-12-27: milestones 1-3 run as a service, see [Milestones](#milestones). How to use it: `ph4_radar/README.md`.

Next steps:
1. After a few days of data: tune `exit_delay_s`, the zones and the room box.
2. Milestone 4: tracker, entries and exits, events for alarms. Then 5: raw frames to Influx.
3. Test with two people (crossing paths, swapped target slots).

Good to know:
- ESPHome sends values only on change, so an empty room is silent. Only the uptime (every 60 s) tells that the sensor lives. The daemon went offline in an
  empty room until the fix of 2026-12-27, `occupied` recorded before it is not reliable.
- With `ESPHOME_API_KEY` set there is no fallback to plaintext: flash the key to the device and set it in the env file together.

## Input
- Requires Python >= 3.11 and aioesphomeapi >= 40 (older clients time out in the handshake against ESPHome 2026.x).
- **aioesphomeapi** subscription (ESPHome allows several API clients, so HA stays connected).
  Encryption key from `/etc/ph4radar.env` (`ESPHOME_API_KEY`), never in code.
- Alternative with no deps: `/events` SSE as in `tools/dump_entities.py` (needs web_server, which we want locked down → second choice).
- Rate limit: the Apollo firmware pushes each target attribute at ~1 Hz (device-side throttle). That is enough for
  occupancy, dwell and zones. Smooth tracks/heatmaps need a firmware overlay with a lower `ld2450` throttle (~200 ms), see [README.md](README.md).

## Frame assembly
ESPHome pushes per-entity updates, not frames. Keep a latest-value table per target
(x, y, speed, distance, resolution) + LD2412 (presence, still/move distance+energy) and
sample it on a fixed 4 Hz tick into a `Frame(ts, targets[≤3], ld2412)`. A target is
dropped when its coordinates go NA or stop updating for > 2 s.

## Processing
- **Zones as polygons in the daemon config**, not limited to the 3 rectangles the LD2450 supports
  (desk, door, sofa, pet bed, window…). Coordinates in mm, sensor frame.
- **Tracker**: nearest-neighbour association frame-to-frame (LD2450 target slots can swap),
  gives track ids, track start/end, path length.
- **Entry/exit**: track born or dies inside the door polygon / at the edge of view.
- **Fused occupancy**: LD2450 any target OR (LD2412 still presence AND still energy > E), with hold time.
- **Ghost detection**: track with ~zero x/y variance for > N min and no LD2412 support.
- Pet handling (experimental): tag tracks in pet zones; keep raw frames in Influx to try classifying later
  (speed profile, track shape). Not reliable enough for alarms.

## Outputs (MQTT, JSON, HA discovery like ph4_bark)
| Topic | When | Fields |
|---|---|---|
| `ph4radar/<room>/state` | on change (debounced, max 1/s), retained | `occupied`, `people_count` (median of last 3 s), `zone_<name>` occupied flags |
| `ph4radar/<room>/event` | immediately, not retained | `entry`, `exit`, `presence_start`, `presence_end`, `ghost_suspected` (for alarms) |
| `ph4radar/<room>/digest` | every 60 s | `count_max/mean`, `occupied_s`, `nearest_mm_min/mean`, `speed_mean/max`, `moving_s`, `path_m`, `tracks_started`, `entries`, `exits`, `zone_<name>_dwell_s`, `ld2412_agree_ratio`, `frames`, `gaps`, `last_frame_age_s` |
| `ph4radar/<room>/status` | LWT | `online` / `offline` |

Recorder: keep `state` + `digest` sensors (≈ 1/min). `event` → HA event entities / device triggers.

## Raw store (optional)
Influx DB `radar`, retention policy `raw` 14 d: one point per frame per target
`target,track=<id>,zone=<z> x=,y=,speed=,dist=` → Grafana XY scatter and daily heatmaps.
Continuous query → 1-min rollups with infinite retention.

## Deployment (mirrors ph4_bark)
- Package `ph4_radar/` in this repo (`ph4_radar/ph4_radar/*.py`, `setup.py`, `README.md`).
- `ph4radar.service` (dedicated `ph4radar` system user, `Restart=always`, `EnvironmentFile=/etc/ph4radar.env`).
- `config.yaml`: device host, zones, thresholds, windows. Secrets only in the env file:
  `ESPHOME_API_KEY`, `MQTT_BROKER`, `MQTT_USER`, `MQTT_PASSWORD`, `INFLUX_URL`, `INFLUX_USER`, `INFLUX_PASSWORD`.
- Encryption: `ESPHOME_API_KEY` (device `api: encryption: key:`) and `ESPHOME_EXPECTED_NAME`; no plaintext fallback once a key is set.
- Re-send discovery when HA publishes `homeassistant/status = online` (fixes the "discovery only once" gap in ph4_bark).
- Unit tests: tracker, zones, digest windows fed with recorded frames
  (record a session with a `--record frames.jsonl` flag, replay in tests).

## Milestones
1. Collector + frame assembler + `--record` (validate rates, slot swaps). Done 2026-12-17.
2. Zones + fused occupancy + `state` topic → HA. Done 2026-12-26 (plus a room box against targets outside the window).
3. Digest windows + discovery + systemd install. Done 2026-12-26 (see `ph4_radar/README.md`). Logging like `ph4_bark`: throttle a dead sensor,
   log errors with `repr` (a timeout has no text), warn when no state updates arrive, logrotate with `copytruncate`.
4. Tracker, entries/exits, events → alarm automations.
5. Influx raw + Grafana heatmap; firmware throttle overlay if 1 Hz is too coarse.
