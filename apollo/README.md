# Apollo R_PRO-1 with Home Assistant

Notes from integrating an [Apollo R_PRO-1](https://github.com/ApolloAutomation/R_PRO-1) presence sensor: LD2450 (up to 3 tracked
targets with x/y), LD2412 (one target, better at still presence), LTR390 (lux, UV), SCD40 (CO2, temperature, humidity).
Checked with Apollo firmware 26.3.2.1 / ESPHome 2026.3.1. Our room map, recordings and the state of our setup are private.

## Check these before you trust the data

| Finding | Action |
|---|---|
| LD2412 settings can show garbage after start | Press *LD2412 Query params*, then check thresholds and timeout |
| Bluetooth of both radars is on, the vendor app can change their settings from nearby | Turn off `LD2450 Bluetooth` and `LD2412 Bluetooth` |
| Web server without login, native API (port 6053) without encryption | Firmware overlay with `web_server` auth and an API key (below) |
| The SCD40 temperature offset shifts only the temperature, humidity stays relative to the ~40 °C sensor chip and reads far too low | Template sensor that computes RH at room temperature, see [apollo_study.yaml](../ph4ha/config-ha/packages/apollo_study.yaml). The additive *Humidity Offset* does not fix it |
| *Reduce DB Reporting* does nothing in this firmware | Use recorder excludes |
| LD2450 zones are not set, zone counters stay 0 | Walk the room and define zones |
| LD2412 gate threshold of 100 % makes that distance blind | Lower the threshold of the gate where people sit |

## Keep the radar out of the HA database

Each target value arrives about once a second. In `recorder:` and `influxdb:` exclude the LD2450 `*_target_*` entities and the LD2412
`*_distance`/`*_energy` entities. Keep counts, presence, CO2, lux, temperature. For plots, sample the targets every 5 s with a trigger template
([apollo_study.yaml](../ph4ha/config-ha/packages/apollo_study.yaml)). HA writes x and y as separate points, so for real tracking use
[`ph4_radar`](../ph4_radar/README.md) ([design](radar-daemon.md)): it reads the native API and publishes only digests.

List all entities with their update rates: `APOLLO_HOST=<address> python3 apollo/tools/dump_entities.py --seconds 15`

## Test it in your room

Record sessions with `ph4-radar live --record <file>` and note the time of each step:

1. Empty room, window and blinds in view: are there ghost targets?
2. Come in and sit still for a minute: time to detection, does presence hold?
3. Stand at the door, window, corners: gives the coordinates for the zones.
4. A pet alone in the room, and somebody outside the door.
5. Leave: how long until each radar reports no presence?
6. Lamps on and off after dark: how much lux do they add?

What to expect: LD2450 reacts faster, LD2412 holds still presence better and clears later, so use both. Single-reading ghost targets
happen: require a target to last about 1 s. The moving/still split flips about once a second for a sitting person, use the target
count and presence instead. Radar cannot reliably tell pets from people, so use door contacts as the main alarm trigger and radar only to confirm.

**Recordings and coordinates describe your home and habits. Keep them out of public repos.**

## Blinds driven by light

The lux sensor is indoors, so the blinds and lamps affect it. What works (`ph4ha/apps/lux_dusk.py`):

- Only count readings while the blind in front of the sensor lets daylight in.
- The value has to stay below the threshold for some minutes, and fires once a day.
- Set the threshold well below what a lamp adds. With a lamp on it then never fires, and the sunset timer stays as the fallback.
- Log 1-2 weeks of lux before you choose the threshold.

## Firmware changes

Never edit Apollo's YAML in place. Use an own YAML with ESPHome `packages:` that points to a pinned tag of
`github://ApolloAutomation/R_PRO-1`, plus your changes (API key, web login, zones, faster LD2450 updates) with secrets in `secrets.yaml`.

## Alarms

Intrusion = everyone away AND a door contact, confirmed by both radars seeing movement for some time. Also useful: device unavailable,
unexpected reboot, radars that disagree for minutes, high CO2.
