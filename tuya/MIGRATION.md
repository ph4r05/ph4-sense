# Tuya → Home Assistant migration guide

How to move a household from the Tuya cloud to local control in Home Assistant (HA), with the tools in this
directory. It comes from a real migration of about 95 devices. The list of our devices, addresses and the state of
our migration are in a private repo, not here.

## 1. Sort the devices into buckets

| Bucket | What to do | Cloud needed afterwards |
|---|---|---|
| **Zigbee behind a Tuya gateway** (`sub: true` in the export): contacts, PIR, leak and smoke sensors, TRVs, wall switches, bulbs | Pair again directly with HA's Zigbee radio (ZHA or Zigbee2MQTT) | No |
| **WiFi with local control**: most plugs, power strips, LED controllers | [LocalTuya](https://github.com/rospogrigio/localtuya), no hardware change | No, but it stays available |
| **WiFi, cloud only**: no answer on port 6668 or the handshake fails | HA's official Tuya integration. Keep this bucket small, it sometimes stops receiving updates | Yes |
| **Loads that can be rewired** | A local relay, for example our `ph4_tuyaopen_esp32bridge` | No |

**Cloud event → local HA signal.** For a cloud-only device: make a Tuya automation that sends a `dpIssue` to a spare
switch channel of `ph4_tuyaopen_esp32bridge`. The bridge publishes it over MQTT, so HA sees it without the cloud integration.

**RGB strips that are cloud only**: do not proxy them through a relay. Make a few Tuya scenes and call them from HA.

## 2. Export and convert

1. Set up the account and `.env`, see [Repeating this in N years](#repeating-this-in-n-years-whats-actually-needed-to-re-run-the-export).
2. `export.ipynb` pulls devices, datapoints (DPs), scenes and automations from the cloud ([README-export.md](README-export.md)).
3. `localtuya_config.ipynb` finds the devices on the LAN, resolves the DP ids and writes one LocalTuya template
   per device ([README-localtuya.md](README-localtuya.md)).
4. Import: copy the templates to `custom_components/localtuya/templates/`, then **Add device → Use saved template**.
5. Check: `read_all_status.py` reads every device, `socket_poc.py "<device name>"` switches one plug 10 times.

**The export contains `local_key`s, device ids, MACs and coordinates. Keep it out of public repos.** `export_dir.py` decides where it goes.

## 3. Lessons learned

### "Broken" devices were a protocol version mismatch
`tinytuya` and LocalTuya default to protocol 3.3. Plugs that speak 3.4 answer a 3.3 request with
`Unexpected Payload from Device` (Err 904), which looks like an incompatible device. `tuya_local.connect()` tries
3.3, 3.4 and 3.1. Set the version that worked in LocalTuya.

### Only one local session per device
Many WiFi modules accept a single local TCP session. Once a device is in HA's LocalTuya, scripts get
`901 Unable to Connect` although a plain TCP connect works. That is not a fault. Stop LocalTuya before you probe such a device,
and remove stale LocalTuya entries of devices that no longer exist.

### DP map of a typical energy-monitoring plug
| dp_id | code | notes |
|---|---|---|
| 1 | switch_1 | |
| 9 | countdown_1 | |
| 17 | add_ele | energy counter. **Not** the current power |
| 18 | cur_current | mA |
| 19 | cur_power | W, scaling 0.1 |
| 20 | cur_voltage | V, scaling 0.1 |
| 22–25 | voltage_coe, electric_coe, power_coe, electricity_coe | calibration, not useful in HA |
| 26 | fault | bitmask, 0 = no fault |
| 38 | relay_status | enum `off`/`on`/`memory`: state after a power cut, **not** the switch state |
| 41 | child_lock | |
| 42–44 | cycle_time, random_time, switch_inching | encoded, set them in the app |

- Other products use other ids: check with `read_all_status.py`.
- Check the scaling with the voltage: a raw 2426 has to be 242.6 V. The generated 0.01 was wrong for these plugs.
- LocalTuya's switch has fields for current, consumption and voltage: here 18, 19 and 20. With 17 as consumption the
  entity broke after an HA restart.

### "Unknown DPS index" after an HA restart
The device did not send its full status when HA connected: warnings about once a second, entity unavailable.
Reload LocalTuya (Settings → Devices & services → LocalTuya → Reload).

### Devices that are not found on the LAN
If a device is online in the cloud but does not show up after a UDP scan and a port 6668 scan of the whole subnet, more scanning does not
help. Check which SSID or VLAN it uses: guest and IoT networks often isolate clients.
A new export tells a changed `local_key` (device was paired again) from a network problem.
Entries with a `vdevo` id prefix are virtual devices, ignore them.

## Advanced device settings (inching, timers, reports) — do we still need Tuya?

Short answer: for WiFi devices, yes for some things, and that's fine —
cloud and local control coexist on the same device rather than being
exclusive. For Zigbee, no, but it's a one-way door.

### WiFi/LocalTuya devices: cloud and local are not exclusive

Adding a device to LocalTuya does **not** unlink it from the Tuya
account. The device's firmware keeps running two independent control
channels at the same time against the same underlying DP state:

- a cloud MQTT session back to Tuya (app, scenes, cloud automations,
  remote access)
- a local TCP listener on port 6668 (LocalTuya, our scripts, anything
  else on the LAN)

Observed in practice: plugs added to LocalTuya keep a local session *and*
stay online in the Tuya cloud, and cloud automations still control them.

For a typical energy-monitoring plug, this is reachable where:

| Capability | LocalTuya-accessible? | Why |
|---|---|---|
| On/off, read current state | Yes | plain DP read/write (`switch_1`) |
| Power monitoring (`cur_power`/`cur_voltage`/`cur_current`/`add_ele`) | Yes | plain periodic DP reports, no cloud needed |
| `fault`, `child_lock`, `relay_status` (power-on behavior) | Yes | plain DP values — raw booleans/enum strings, no nice UI but functional |
| **Inching / auto-off timer** (`switch_inching`) | **No, not really** | value is an **opaque encoded binary blob** the app constructs from a "duration" field in its UI; LocalTuya only shows/sets the raw string, it doesn't know the encoding |
| **Cycle timer / random timer** (`cycle_time`/`random_time`) | **No** | same story — encoded schedule blob, app-only to configure |
| Scheduled "Timer" tab in the app (separate from the DP-level countdown) | No — cloud-only | these are cron jobs living in Tuya's cloud that fire a `dpIssue` at the scheduled time; if Tuya's cloud is down or the device is unlinked, they silently don't fire |
| Firmware OTA updates | No — cloud-only | always pushed over the cloud channel |

Practical rule: once an inching duration or a cycle/random timer is set
*through the app*, the device executes it locally from then on (its own
MCU/RTC, no live cloud dependency to *run* it) — but to *change* that
setting again later, the app/cloud is needed. Day-to-day switching is
fully local and cloud-independent either way.

**Maintenance caveat**: if a device is ever removed/factory-reset from
the Tuya app, its `local_key` rotates, breaking LocalTuya until the
export is re-run. So keeping a device in the app isn't entirely a
non-event — just don't tap "remove device" casually on anything also
wired into LocalTuya.

### Zigbee: this is the actual one-way door

This is the real asymmetry vs. WiFi. Once a Zigbee device is re-paired
from Tuya's gateway directly to HA's own Zigbee coordinator, there is
**no cloud, no app, and no dual-homing option** — it's a different
Zigbee network entirely than Tuya's gateway was running. No "one foot in
each" the way WiFi devices allow.

Tuya's Zigbee devices lean heavily on a manufacturer-specific cluster
(`0xEF00`, often called "the Tuya cluster") that carries DP-like raw data
over Zigbee, the same way the WiFi devices do over TCP. Whether a given
advanced feature (a TRV calibration offset, an LED effect, an uncommon
config bit) is reachable depends entirely on whether HA's Zigbee stack
has a **quirk** (ZHA) or **converter** (Zigbee2MQTT) written for that
exact feature on that exact device. If nobody's written it, it's just
not reachable — there's no cloud fallback to lean on, since the device
isn't Tuya's to talk to at all after re-pairing.

**Takeaway**: WiFi → LocalTuya migration is low-risk and effectively
reversible (cloud stays as a free, permanent config/advanced-feature
fallback). Zigbee migration is a one-time, more final decision — worth
checking a device's ZHA quirk or Z2M converter coverage *before*
re-pairing it if it has any non-obvious settings relied on, since
there's no "ask the cloud" fallback afterward (though the device can
always be re-paired back to Tuya's gateway if a feature turns out to be
missing).

## Zigbee scene switches (click/double-click/press mapping)

Battery scene switches (Tuya category `wxkg`, 1/2/4 buttons) report each button as `switch_modeN` = `click`, `double_click` or `press`.

- **No need to pair them again for automations.** HA's Tuya cloud integration has an `event.<device>_button_<N>` entity per button
  with the `event_type` values above. They are easy to miss: look in the entity registry
  (`config/entity_registry/list` over the WebSocket API), not in `/api/states`.
- `mode` has to be `remote_control`. With `wireless_switch` the gateway probably handles the press itself and reports nothing.
- **Write down the button mapping in the app before you remove a switch.** The gateway stores it locally. The cloud API returns an
  empty result for it (`/v1.0/devices/{id}/scenes`) and it cannot be recovered.
- Many are rebrands of the well supported `TS0041`/`TS0042`/`TS0044` (1/2/4 buttons), for example the Tesla Smart `TSL-SWI-SCENEZG*`
  (not verified by pairing). `TS004F` needs its `operation_mode` set in Zigbee2MQTT to send actions.

Tools: `scene_switches_worklist.py` writes a table to fill in, `gen_button_automations.py` turns `switch_bindings.json` into HA automations.

## Scenes and the "armed" state

- `gen_scenes_backup.py` writes the cloud scenes as HA `scene:`/`script:` config, so they survive without Tuya.
- Tuya's home-level arm/disarm (`armedState`) is not a device DP and has no HA equivalent. Recreate it with HA's Manual Alarm Control Panel.
- IR remote scenes come with empty actions and cannot be exported.

## Files that describe your home

All of them live in the private export directory (`export_dir.py`: `TUYA_EXPORT_DIR`, else `../private/tuya`, else `tuya_export`):

| File | Made by |
|---|---|
| `tuya_export_*.json`, `devices_*.csv` | `export.ipynb` |
| `localtuya_*.json/.yaml/.md`, `localtuya_templates/` | `localtuya_config.ipynb` |
| `ha/ha_state_snapshot.json` | `ha_map_state.py` |
| `ha/switch_bindings.json`, `ha/channel_overrides.json` | by hand |
| `ha/SCENE_SWITCHES.md`, `ha/automations_buttons.yaml`, `ha/scenes_backup.yaml`, `ha/scripts_backup.yaml` | generated by the scripts |

## Repeating this in N years (what's actually needed to re-run the export)

Checked against the code on 2026-09-29. The exact variable names are in
`.env.example`.

### 1. A Tuya IoT Platform developer account + Cloud Project

- Account at [iot.tuya.com](https://iot.tuya.com) (free).
- A Cloud Project under **Cloud → Development → Create Cloud Project**.
  **The project's Data Center/region must match the region the
  Smart Life/Tuya Smart app account is registered in** — picking the wrong one means the device-linking step below
  fails with a permission error, and there's no way to change a project's
  region after creation (have to make a new one).
- Industry: "Smart Home" — this determines which API products
  (IoT Core, Authorization, etc.) get auto-subscribed.

**The IoT Core subscription is a free trial that needs manual renewal**
(see `ph4_tuyaopen_esp32bridge/LIMITS.md`). If it has lapsed, the API
calls in `export.ipynb` fail: check **Cloud → Project Management** and
renew first.

### 2. Link the real Tuya Smart/SmartLife app account to the project

The project's own API credentials can't see your devices until the app
account that actually owns them is linked:

- In the Cloud Project: **Devices → Link Tuya App Account** (exact label
  varies by console version) → shows a QR code → scan it with the
  Tuya Smart or SmartLife app (whichever one the real devices are in)
  while logged into the account that owns them.
- After linking, a **Users** tab appears showing that app account's real
  UID — this is `TUYA_APP_USER_UID`. Don't confuse it with the Cloud
  Project's own service-account `uid` (`connect()`'s return value, see
  `README-export.md`'s gotcha #2) — they look similar but are different
  things and are not interchangeable.

### 3. Credentials → `.env` at the **repo root** (not `tuya/.env`)

`export.ipynb` does `load_dotenv("../.env")`, i.e. one level up from this
directory. See the corrected `tuya/.env.example` for the exact variable
names (`TUYA_ACCESS_ID`, `TUYA_ACCESS_KEY`, `TUYA_APP_USER_UID`, etc.) --
`TUYA_ACCESS_ID`/`TUYA_ACCESS_KEY` come from the Cloud Project's own
**Overview** page (labelled "Access ID"/"Access Secret" there).

### 4. Software — pinned in `tuya/requirements.txt`

`tuya-connector-python` (cloud OpenAPI calls, `export.ipynb`) and
`tinytuya` + `PyYAML` (LAN polling / dp_id resolution / template
generation, `localtuya_config.ipynb`), plus `python-dotenv`. Versions
matter — both `tinytuya`'s local protocol handling and
`tuya-connector-python`'s request-signing scheme have changed across
versions before, so install from the pinned file rather than latest:
`pip install -r tuya/requirements.txt`.

### 5. Physical requirement: LAN presence

The cloud API **never** returns numeric `dp_id`s for Smart Home consumer
devices (see `README-localtuya.md`'s "Known issues" section) — this is
not a credentials/permissions problem, no API key fixes it. Resolving
dp_ids requires actually running `localtuya_config.ipynb`'s polling
cells (or `read_all_status.py`/the rescan scripts) **from a machine on
the same LAN subnet as the devices**. An API key alone gets you device
lists, names, and `local_key`s — not working LocalTuya configs.

### Summary: what you actually need

1. Tuya IoT Platform account + Cloud Project (right region).
2. That project's Access ID / Access Secret, in `.env` at the repo root.
3. The Smart Life/Tuya Smart app account linked to the project (one-time
   QR scan), giving `TUYA_APP_USER_UID`.
4. The project's IoT Core subscription currently active (check/renew
   first if it's been a while).
5. `pip install -r tuya/requirements.txt`.
6. Physical presence on the same LAN to resolve dp_ids — the API
   key alone is not sufficient for that step.
