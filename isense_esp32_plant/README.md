# Plant watering (ESP32)

Pumps controlled over MQTT. Uses the regular `ph4_sense` app, so sensors work too (`"sensors": []` = none).

**Not tested on a board yet, only with fake pins.** First test: pumps disconnected, an LED or a meter on the outputs.

## Install
```shell
tools/deploy_esp32.sh isense_esp32_plant --install     # first time
tools/deploy_esp32.sh isense_esp32_plant               # update the code
tools/deploy_esp32.sh isense_esp32_plant --config      # update code and config.json
```
The config comes from `private/isense_esp32_plant/config.json` and `.env`, see "Device configs" in the
[main README](../README.md#device-configs), or from `isense_esp32_plant/config.json` (start with `config-example.json`).

## Config `water`

| Key | Meaning |
|---|---|
| `wpins` | Output pins of the pumps. The index in the list is the pump number |
| `level_pins` | Optional input pins of the water level sensors, in the same order. `null` = none |
| `level_high` | Value of the input when there is enough water, default 1 |
| `max_seconds` | Longest run, default 10. Longer commands are cut |
| `pause_seconds` | Shortest time between two runs of a pump, default 60 |
| `active_low` | `true` for relay boards that switch on with 0 |

## Commands
```shell
T=sensors/esp32_plant_sub
mosquitto_pub -h <broker> -t $T -m '{"pump": 0, "seconds": 3}'   # run
mosquitto_pub -h <broker> -t $T -m '{"pump": 0, "seconds": 0}'   # stop
mosquitto_pub -h <broker> -t $T -m '{"stop": true}'              # stop all
```
State: `sensors/esp32_plant_pump`, for example `{"pump": 0, "state": "off", "reason": "done", "ran_ms": 3004}`.

## Safety
- A pump stops at the time limit, at a high water level, when the level sensor fails, on a stop command and when the program ends.
- Retained commands are ignored, otherwise every reconnect would water the plants again.
- The time limit runs in software. If the ESP32 hangs, a pump stays on: use a small tank, or a hardware timer on the pump supply.
- Slow sensor drivers (SPS30) in the same program delay the time limit.
- Pins 0, 2, 5, 12 and 15 change during boot, a pump there can start for a moment. Prefer 25, 26, 27, 32, 33.

```shell
# UDP monitor
while true; do nc -ul 9998; done
```
