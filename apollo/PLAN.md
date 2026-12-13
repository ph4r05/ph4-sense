# Apollo R_PRO-1 (74ad08) → Home Assistant integration plan

Device: `http://10.0.1.211/` · Apollo FW 26.3.2.1 · ESPHome 2026.3.1 · **WiFi firmware** · uptime ~203 days
Radars: LD2450 (multi-target x/y tracker, FW 2.04.23101915) + LD2412 (single-target, better at still presence)
Other: LTR390 (lux + UV), SCD40 (CO2/temp/RH), RGB LED.
Stack on rock5: HA (stable), AppDaemon (blinds app), Mosquitto + Z2M, InfluxDB 1.8 (127.0.0.1:8087), Prometheus, Grafana.

Artifacts in this folder:
- `PLAN.md` — this file
- `entities-snapshot.md|json` — all 161 entities + observed push rates (2026-12-13)
- `tools/dump_entities.py` — re-run to refresh the snapshot (stdlib only; host/creds via `.env`)
- `radar-daemon.md` — design of the `ph4_radar` digest daemon
- `ha/study_rpro1.yaml` — HA package (corrected humidity; more derived sensors to come)

Placement (2026-12-13): **Study room, standing on the desk, WiFi.** So: positions are relative to the desk; the desk occupant is usually target 1 at ~0.9 m; the light sensor sees desk lamp + monitor light, so the lux trigger needs the lights-on/UV gates (§3) and primarily drives the **Study** blind.

Goals:
1. **Blinds driven by measured light**, not sunset tables: full-open and privacy-close in a 13:00–24:00 window.
2. **Presence observability** in Grafana: people count, positions/distance, zones, dwell, activity, CO2.
3. **Alarm-like signals**: intrusion while away, unexpected occupancy, sensor health.

---

## 0. Findings from the live device (fix before trusting data)

| # | Finding | Action |
|---|---|---|
| F1 | ~~LD2412 config looked corrupt~~ (garbage thresholds, timeout 772 s). **Resolved 2026-12-13** by *LD2412 Query params*: now gates g02–g13 = 15 %, timeout 10 s, real BT MAC. Firmware string still empty (cosmetic). **Note:** g00 = 0 %, g01 = 100 % → gate 1 (0.75–1.5 m at 0.75 m resolution) is effectively blind, which is exactly where the person at the desk sits (~0.9 m) | Decide in phase 2 whether to lower g01 for desk presence |
| F2 | **Bluetooth ON on both radars** — HLK radar app can reconfigure them from nearby | Turn off `LD2450 Bluetooth` and `LD2412 Bluetooth` |
| F3 | **web_server open, no auth** — anyone on LAN can reboot, factory-reset radars, switch firmware type | Add web_server auth or disable it (see §5) |
| F4 | Native API port 6053 open — encryption key status unknown | Verify `api: encryption:` is set; if not, set one (key in `.env` / HA secrets) |
| F5 | Running WiFi firmware on a PoE device | Stays on WiFi for now (no cable at the desk). Revisit if it gets a fixed mount |
| F6 | SCD40 RH reads ~19 % vs ~50 % reference; temp 21.4 vs 22.3 °C reference | **Root cause:** the temperature offset (18.9 °C) shifts only the temperature, RH stays relative to the ~40 °C sensor die. Fix: `ha/study_rpro1.yaml` template recomputes RH at room temperature (→ 53.6 %, ~4 points high vs reference). Lower the offset to ~18.0 °C to match the 22.3 °C reference. Don't use the additive *Humidity Offset* (the error is multiplicative and temperature-dependent). Proper fix later: firmware overlay passing the offset to the SCD40 itself (§5) |
| F7 | LD2450 zones all 0, zone type Disabled | Define zones in §2 |
| F8 | High-rate entities: per-target x/y/dist/angle/speed ≈ 1 Hz each, `target-N_direction` ≈ 4 Hz, LD2412 distances/energies ≈ 0.8 Hz | Keep these out of the HA recorder (§1) |

## 1. Data plumbing (HA → Influx → Grafana)

Path A (now): **ESPHome integration in HA** (device is Made-for-ESPHome; auto-discovered) → existing HA `influxdb:` integration → Grafana.
- [ ] Confirm the device is adopted in HA; note the real entity-id prefix (likely `sensor.apollo_r_pro_1_74ad08_*`).
- [ ] Confirm the live HA config on rock has `influxdb:` (the repo copy of `configuration.yaml` doesn't show it).
- [ ] **Recorder exclude** (keeps HA DB small): `*_target_*_{x,y,angle,distance,speed,resolution,direction}`, `*_g??_*_energy`, LD2412 distance/energy sensors.
- [ ] **Influx include**: counts, presence binaries, per-target x/y/distance/speed, LD2412 still/move distance+energy, lux, UV, CO2, temp, uptime, ESP temp. Exclude `direction` text sensors and gate energies (only for tuning sessions).
- [ ] Optionally enable the device's *Reduce DB Reporting* switch and compare rates.

Limitation of Path A: HA writes x and y as **separate points with different timestamps**, so XY scatter / heatmaps need fuzzy time joins. → Path B.

Path B (**preferred for tracking**): **`ph4_radar` digest daemon**, same pattern as `ph4_bark`. A systemd service on rock5 subscribes to the device's native API, assembles target frames, computes zones/tracks/occupancy, and publishes only state changes + 60 s digests to MQTT (HA auto-discovery). Raw per-target entities get **disabled in HA**; the raw frames optionally go straight to Influx with 14 d retention for heatmaps. Full design: [`radar-daemon.md`](radar-daemon.md).

## 2. Calibration (1–2 weeks of logging)

- [x] Mounting: Study, on the desk (desk height ≈ wall-mount geometry, fine for LD2450).
- [ ] Note which way it faces and whether the window is in its field of view (matters for lux).
- [ ] Walk the room; capture x/y of corners, door, sofa/desk, pet beds (Apollo Plotly card helps).
- [ ] Define LD2450 zones (3 max): e.g. **door/entry**, **desk/sofa**, and a **Filter** zone over pet beds / fans / AC louvers / curtains.
- [ ] Log lux + UV alongside blind positions, room-light states and `sun.sun` elevation; annotate existing dusk/pre-dusk timer firings in Grafana. Pick thresholds from this data, not guesses.

## 3. Light-driven blinds (AppDaemon `blinds.py`)

Core problem: the LTR390 is **indoors**, so its reading is affected by the blinds themselves and by room lights (feedback loop).

Design:
- Signal: lux smoothed with a 5-min median (rejects lamp switching, passing clouds).
- Window: 13:00–24:00 (`input_datetime` start/end).
- Two thresholds with hysteresis: `L_open` (afternoon light weakening → `blinds_pre_dusk`, full open) and `L_privacy` (getting dark → `blinds_dusk`). Each must hold for N minutes.
- **Latched once per day**: after a scene fires, ignore the rising lux it causes.
- Guards: ignore samples while room lights are on (or use UV > 0 as a "daylight present" indicator — LEDs emit ~no UV; needs checking behind glass); sun-elevation floor so a 14:00 storm can't trigger privacy mode.
- **Fallback**: the current computed timers stay as deadlines — whichever comes first fires, the other is cancelled.
- If indoor readings prove too noisy: a cheap Zigbee lux sensor on a windowsill via Z2M feeds the same logic.

Implementation:
- [ ] `ph4ha/apps/light_trigger.py`: pure state machine (no AppDaemon deps) → unit tests in `tests/` next to `blinds_policy_tests`.
- [ ] Wire into `blinds.py`: `listen_state` on lux, new `input_boolean.blinds_lux_mode_enabled`, `input_number` thresholds/hold time.
- [ ] Publish `sensor.blinds_lux_trigger_state` (idle/armed/fired/fallback) for Grafana annotations.
- [ ] Deploy via `sync_rock.sh` (add the new file to its copy list).

## 4. Presence metrics and alarms

Derived metrics (HA template/statistics sensors first, collector later):
- `people_count` = LD2450 presence target count (cap 3 — hardware limit).
- `occupied_fused` = LD2450 presence OR (LD2412 still presence AND still energy > E), with off-delay → catches people sitting still, where LD2450 tends to drop targets.
- `nearest_target_distance` = min(target distances).
- Zone counts / dwell minutes (`history_stats`) per zone; daily occupancy minutes.
- `activity_index` = mean |speed| over 1 min; moving vs still ratio.
- Entries/exits via transitions through the door zone (collector).
- CO2 slope (ppm/h) as independent occupancy corroboration.
- Ghost-target detector: target with ~zero x/y variance for > 1 h while LD2412 disagrees.

**Pets caveat**: dog and cat will be tracked as targets. mmWave can't reliably tell them apart from people. Use Filter zones over pet areas and don't treat `people_count` as exact.

Alarms (HA automations → notify):
- Intrusion: armed-away (all `person.*` not_home) AND fused presence moving ≥ 20 s AND both radars agree. Because of pets: radar is a **confirmation** signal; door contacts are the primary trigger.
- Unexpected occupancy: count above expected at night.
- Health: device unavailable > 2 min, uptime reset (unexpected reboot), ESP temp > 70 °C, radars disagreeing for > X min.
- CO2 > 1200 ppm → notify / hook into the venting app.

Grafana dashboard v1: occupancy state timeline, people count, nearest distance, XY scatter (Path B), position heatmap per day, zone dwell bars, CO2 vs occupancy, lux/UV with blind-scene annotations, device health row.

## 5. Firmware changes (only if needed)

Per repo rule: any change to Apollo's upstream firmware is a documented overlay, never an edit in place.
- `apollo/firmware/r_pro_1.yaml` using ESPHome `packages:` pointing to `github://ApolloAutomation/R_PRO-1/...@<pinned tag>`, plus our deltas (web_server auth, API key from `secrets.yaml`, optional `prometheus:`).
- `apollo/firmware/README.md`: what changed and why, build/flash commands, re-sync steps when Apollo ships a new version.

## Phases

| Phase | Scope | Done when |
|---|---|---|
| 0 | F1–F5 fixes, HA adoption, entity-id map | LD2412 params sane, BLE off, auth on |
| 1 | Recorder excludes, Influx includes, Grafana v1 | Panels live, HA DB growth flat |
| 2 | Zones + 1–2 weeks lux/presence logging | Thresholds chosen from data |
| 3 | Lux-driven blinds + tests + fallback timers | Runs a week with no manual overrides needed |
| 4 | Fused presence, alarms | Alarm false-positive rate acceptable with pets |
| 5 | `ph4_radar` daemon: digests to HA, entries/exits, raw frames → Influx heatmaps | HA DB growth flat with tracking on |

## Progress log
- 2026-12-13: Device inspected; LD2412 params fixed via *Query params* (F1); humidity root cause found + HA template (F6); placement recorded (Study desk, WiFi); `ph4_radar` daemon designed.
- 2026-12-13: **ph4_bark MQTT hardening** (groundwork for `ph4_radar`, which reuses the pattern):
  discovery is now retained, re-sent on every broker (re)connect and 3 s after HA's birth message, followed by the last
  state; availability topic + last will (`bark/<host>/status`); auto-reconnect with re-subscribe after broker restarts.
  Tests: `tests/ph4_bark_tests/test_bark_mqtt.py`. Deploy: reinstall the package on the bark hosts and restart `ph4bark`.
  Note: `ph4_bark/ha/sensor.yaml` defines the same values as manual MQTT sensors — drop it if discovery is used, to avoid duplicate entities.
- Side finding: `isense_radar/config.yml` holds WiFi + OTA passwords in plain text (untracked in git). Move to `!secret`.

## Next
1. Phase 0 leftovers: radar BLE off (F2), web_server auth (F3), API encryption key status (F4), temp offset → ~18.0 °C.
2. `ph4_radar` milestone 1: collector + frame assembler + `--record` (needs `ESPHOME_API_KEY` in `.env` or confirmation there is none).

## Open questions
- Which way does it face on the desk? Window in view? Desk lamp entity id (for the lux gate)?
- Already adopted in HA? Is the HA `influxdb:` integration active and what does it include today?
- Do the pets have access to this room overnight / when away?
