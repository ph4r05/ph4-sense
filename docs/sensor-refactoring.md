# Sensor modules and cooperative runtime

`tech3` starts from `tech` at `62a94f4`. It reimplements the useful sensor separation
from the unfinished `dev2` experiment without moving the existing packages or
adding irrigation. Vendored sensor drivers are unchanged. The bundled gas-index
algorithm has a small reproducible MicroPython compatibility patch described below.

## Status

**Runs on both Pis since 2026-12-26** (`host2`, `host1`), on branch `tech3`, not merged into `tech`. The ESP32 checks are
still open. See [Remaining work](#remaining-work).

A final review pass against the pre-refactor code (`tech`) found the logic at
parity, with deliberate improvements (zero TVOC accepted as a valid reading, SGP41
gets default humidity/temperature when none is measured). It fixed:

- A Pi regression: `SenseiPy` did not override `aconnect_wifi()`/`wifi_connected()`,
  so a Pi config containing a `wifi` section (it sets `has_wifi`) made MQTT retry
  forever without connecting. The old code ignored that section; `SenseiPy` now
  does too (regression test `test_raspberry_pi_ignores_wifi_config_section`).
- An unused import that blocked the repo's flake8 pre-commit hook, and a dead
  branch in `mods/zh03b.py`.
- Missing deploy notes: `isense_esp32_bed/README.md` and the top-level README now
  say to copy `ph4_sense/` recursively, including `mods/`.

## Architecture

`ph4_sense/sense.py` coordinates configuration, the shared I2C bus, temperature
compensation, scheduling and publication. `ph4_sense/mods/` contains one lifecycle
module per supported sensor: AHT21, HDC1080, SCD4x, SGP30, SGP41, CCS811, SPS30 and
ZH03B. A module owns its driver reference, readings and filters. It implements
`connect()`, `measure()`, optional `calibrate(temp, humidity)`, and a `payloads()`
generator yielding one `(topic, dictionary)` pair at a time.

The platform entry points are unchanged:

- ESP32: `from ph4_sense.sense_mp import main; main()`.
- Raspberry Pi: `SenseiPy(...).main()` or `ph4-sensei -c config.yaml`.
- Embedded in an existing event loop: `await sensei.amain()`.

`amain()` performs initialization. Cancel it to stop its owned background tasks
and close the MQTT connection. Call it once per device instance. It does not own
or stop an event loop supplied by the caller.

There is one sampling loop for all sensors. With MQTT enabled, it starts a network
supervisor and a publisher; the supervisor owns one receiver while connected.
The number of long-lived tasks is therefore at most four, independent of sensor
count. Timeout operations may create short-lived asyncio tasks. Sensor access is
serialized and no background task touches the SensorHelper scratch buffer.
Publication serializes each payload before awaiting network I/O, including SPS30
readings whose dictionary the driver reuses.

The next sample is scheduled relative to the previous cycle's start using
wrap-safe monotonic ticks. Overruns yield and resume without a catch-up burst.
Sensor failures do not stop other sensors. Connection retries yield between
attempts; sensors that exhaust the startup attempts remain disabled until restart.
Measurement failures are retried at the next cycle rather than sleeping through
several attempts inside the cycle. SGP41 gets the configured sampling interval.
Temperature compensation prefers available SCD4x readings, falling back to
AHT21/HDC1080; zero values are accepted.

## Memory choices

- Only configured sensor modules are imported and instantiated. Gas filters and
  Sensirion algorithms are allocated only when their sensors are enabled.
- There is one shared 64-byte SensorHelper scratch allocation. Driver-specific
  protocol buffers remain owned by the drivers.
- No per-sensor tasks, reading history, aggregate payload dictionary or offline
  MQTT queue. Publication streams one temporary payload at a time. A disconnected
  broker drops telemetry; it does not build a backlog.
- MQTT application packets are capped at 2048 bytes by default, checked before
  receiving their bodies. Payload decoding and stream buffering also allocate
  temporary memory; this cap is not a bound on total process/socket memory.
- No platform imports in the shared coordinator. `machine` and `network` stay in
  the ESP32 entry point; Blinka, serial and Python config loading stay on the Pi.
  Both platforms use the same small MQTT stream client, without importing paho or
  umqtt in the normal runtime. No executor threads are allocated.

A CPython tracemalloc spot check of the empty configured coordinator retained
2281 bytes versus 8489 bytes on `tech`, excluding module imports, drivers and
network tasks. These figures do **not** estimate an ESP32's total heap usage.

For an actual ESP32 measurement, copy `tools/sensor_heap_probe.py` to the board as
`sensor_heap_probe.py`, along with the package and the normal local configuration:

```python
from ph4_sense.sense_mp import SenseiMp
from sensor_heap_probe import probe
s = probe(SenseiMp(), connect=True)
```

Compare free heap after configured modules, connected drivers and the first
measurement, with only SCD41 enabled and then with the intended full sensor set.
Run a reconnect soak test on hardware before deployment. Copy the whole
`ph4_sense/` directory, including `mods/`, when updating ESP32 devices.

## Compatibility and limits

Existing sensor aliases, `sensorId`, WiFi settings, UART settings, MQTT topics and
payload field names are retained. The startup grace remains 30 seconds plus the
60-second default publication interval. MQTT startup notification is now sent on
each successful connection, including reconnects. Unknown sensor names now fail
configuration instead of silently disabling a misspelled sensor.

The internal monolithic `connect_sgp30()`, `measure_sqp30()`, `publish_sgp30()` and
similar methods/reading attributes have moved into modules. Custom callers should
use `sensei.get_sensor('sgp30')`, `await sensei.ameasure_once()` and
`await sensei.apublish()`. Synchronous platform MQTT methods and the old infinite
synchronous loop are replaced by the async runtime. `update_metrics()` and
`mqtt_callback(topic, payload)` remain hooks; callbacks must return promptly.
The old combined reading log line is replaced by lifecycle/error logs and MQTT
telemetry.

The new stream transport implements MQTT 3.1.1 clean sessions, QoS 0 telemetry,
QoS 0 subscriptions, received QoS 0/1 commands, subscription acknowledgements,
pings and reconnects. It supports optional `mqtt.port`, `mqtt.username`,
`mqtt.password`, `mqtt.keepalive` and `mqtt.max_packet`. Keep credentials in the
existing private config file or load them through the config loader. Transport
remains plain TCP as before: TLS, QoS 1 outbound delivery, retained telemetry,
persistent sessions and offline delivery are outside this refactor.

Async network socket waits, publication and retry delays yield. **Sensor drivers
are still synchronous**: command conversion sleeps, I2C transfers and UART reads
can pause all tasks during an individual driver call. SPS30 initialization has
multi-second waits; its existing Python serial backend can wait indefinitely for
a missing/incomplete frame. This refactor does not claim hard timing guarantees
or fully asynchronous sensor I/O. SPS30 UART remains a Python serial-port backend;
use I2C on ESP32. ZH03B retains its existing UART backend.

MicroPython's `open_connection()` performs synchronous DNS resolution, which a
coroutine timeout cannot interrupt. Prefer the broker's numeric IP on ESP32 when
DNS outages must not stall sampling. The runtime uses the portable stream/lock/
wait_for API documented in [MicroPython asyncio](https://docs.micropython.org/en/v1.24.0/library/asyncio.html).

## Bundled Sensirion compatibility patch

Full cross-compilation exposed pre-existing errors in `ph4_sense/sensirion.py`,
the bundled Python port of Sensirion gas-index-algorithm 3.2.0 from
[ph4-sensirion-gas-index-algorithm-py](https://github.com/ph4r05/ph4-sensirion-gas-index-algorithm-py).
`mpy-cross` v1.24.1 rejects arithmetic inside `const()` and negative float
arguments. Seven literal arithmetic products are folded to their exact Python
values; three negative floats are plain assignments instead of `const()` calls.
No algorithm logic or tuning values change.

After replacing the bundled upstream file, reapply with:

```sh
python3 tools/patch_sensirion_constants.py
```

The script is idempotent and keeps surrounding source intact. An equivalence
check against `tech` processed 1000 samples each through VOC and NOx and produced
identical outputs. The host suite verifies patch reproducibility and idempotence.

## Validation

Host tests exercise all eight sensor wrappers with driver doubles, the existing
nine MQTT payload shapes, failure isolation, compensation, scheduling while
publication stalls, startup grace, cleanup, platform entry points and fragmented
MQTT wire frames. They cover rejected connections, bounded packet parsing,
commands, acknowledgements, ping timeouts, reconnect and cancellation. The shared
runtime, all bundled drivers, the patched algorithm and ESP32 entry point are
also checked with `mpy-cross` v1.24.1: 49 files including the heap probe.

These are host and compilation checks, not a Raspberry Pi/ESP32 hardware or
broker deployment test. The heap probe and reconnect soak remain hardware checks.

## Sensor recovery

- A sensor that fails to connect at startup gets 3 more attempts every `sensor_retry_ms` (10 s).
- The SCD4x sometimes acknowledges the start command but never measures, or drops to idle later. It reports
  "no data" without an error. A reading is due every 5 s, so after 15 s without one the module discards the cached
  values (stale data is not published) and re-initializes the sensor, and repeats this every 15 s until readings return.

## Reading the log

On the Pi the service writes to `/var/log/ph4sense.log`; every line has a timestamp and is flushed at once.
```shell
ssh <host> "sudo tail -f /var/log/ph4sense.log | grep -E --line-buffered 'SCD40|hdc1080'"
```
The SCD4x state is logged at start, before and after a restart (the first five, then every 20th):

- `serial ... (idle)` before a restart: it never started or lost its state; check power first.
- `serial no answer`, but data-ready works (`0x8000`/`0x0000`): it is probably measuring but delivers nothing.
- errors for both: it is off the bus; check wiring and power.
- `measured for N s since its start`: 0 means it never started, a short time means it drops out.

Log rotation has to use `copytruncate`: systemd keeps the file open, so with `create` all lines after a rotation go to a
file that logrotate later deletes. `tools/deploy_sense.sh` installs the rule; for bark and metrics `install.sh` does.

The ESP32 has no log file. It sends its lines over UDP (`udpLogger` in `config.json`), and they are lost unless something
listens there.

## Remaining work

Before deploying (blocking):

1. **ESP32 heap probe.** Run `tools/sensor_heap_probe.py` as described above, once
   with only SCD41 enabled and once with the full intended sensor set, and confirm
   enough free heap remains after the first measurement and MQTT connect.
2. **ESP32 reconnect soak.** Leave a board running for hours while restarting the
   broker and dropping WiFi; confirm it reconnects, resumes publishing, and heap
   does not drift downward.
3. **Pi/Rock run on real sensors** (`isense_py`, `isense_rock`, `isense_rock5`).
   Reinstall the library on each (`pip3.13 install -U .`, then restart
   `ph4sense.service`): the runtime changed and paho is no longer used. Confirm
   MQTT topics and payloads arrive unchanged in Home Assistant.
   `tools/deploy_sense.sh <ssh-host>` does this with a config check, backup and a before/after topic check.
   It updates the library and the logrotate rule only, not the config, launcher or unit from `isense_*/install.sh`.
   - `host2` (office): done 2026-12-26, all 8 topics are back.
   - `host1` (living room): deployed 2026-12-26, all topics seen on MQTT at 14:57, the SCD40 too (silent since 12-13).
4. **Redeploy ESP32 boards with `mods/`.** Copy the whole `ph4_sense/` directory;
   a board with the old flat files will not start. Only `isense_esp32_bed` has
   written install steps; `isense_esp32_test` uses the same layout.

To investigate:

- **`bed` drops out or gets stuck.** Seen on the old firmware, 2026-12-12 to 12-26: hundreds of gaps of about
  3 minutes and several of 1-12 hours, while the Pi in the office had almost none. It did recover from the broker
  restart on 12-25 within a minute, so WiFi or a hang is more likely than MQTT itself. Suspects in the old code:
  `connect_wifi` waits forever for `isconnected()`, umqtt sockets have no timeout, and reconnects are limited to one
  per 3 minutes. The new code retries both WiFi and MQTT with timeouts, but nothing restarts a hung board.
  Observed 2026-12-26: silent 12:44-13:18 and 13:18-13:42, then gaps of 3-7 minutes, silent again since 14:07. The CCS811
  TVOC came back at the same level (about 3500) after the gaps, a restart would reset it to near 0. So the board most
  likely kept running and lost its connection; it neither hung nor rebooted. Not checked yet: signal and disconnect
  reasons on the access point (`/interface wifi registration-table print detail`, `/log print where topics~"wireless|wifi|caps"`).
  1. Flash the new version (`isense_esp32_bed/deploy.sh`), then compare the gaps over a few days.
  2. Publish diagnostics: uptime, `machine.reset_cause()`, WiFi RSSI and status, free heap, reconnect counts.
     They tell a reboot, a weak signal, a hang and a heap leak apart.
  3. Test on the desk: turn the access point off and on, change its channel, block the board on the access point (access list).
  4. If it still hangs: hardware watchdog (`machine.WDT`, longer than the slowest driver call) and
     `machine.reset()` after about 10 minutes without a connection. Also check the power supply (ZH03B fan).
- **SCD4x drops to idle: most likely its power supply.** Office stopped on 2026-12-15, living room on 12-13 (only
  8 readings since the end of November).
  - Evidence (office, 2026-12-26): it starts fine, measures for 16-25 s, then is idle again with its serial number
    readable, after every restart. HDC1080 on the same bus fails with `[Errno 121]` about 7x per minute, always 2-4 s into
    the SCD4x's 5 s measuring cycle and never while the SCD4x was idle. So each measurement (175-205 mA peak at 3.3 V)
    seems to pull the shared supply down. A small sample: strong evidence, not proof.
  - Confirm: disconnect the SCD4x (Pi off) and watch the log for 2-3 minutes. The HDC1080 errors should stop. If not,
    suspect the HDC1080 or the I2C wiring.
  - Fix, in this order: reseat or replace the 3.3 V and ground wires; run separate supply wires from the Pi to the SCD4x;
    100-470 uF capacitor right at the sensor; separate 3.3 V regulator (300 mA or more) with a common ground. If nothing
    helps, unplug the SPS30 for 10 minutes to rule out its fan, then replace the sensor.
  - Fixed when: no HDC1080 errors, and the log says `SCD40 is stable again after ... restarts`.
  - Until then the software only restarts it, and CO2 jumps by 100+ ppm right after a restart: do not automate on it.
  - Living room (`host1`): publishes again since the deploy on 2026-12-26. Watch if it stays, then check it the same way.
- **TVOC/eCO2 baseline is lost on every restart** (SGP30, CCS811), so readings start near 0/400 and need hours to
  settle. Saving and restoring the baselines would avoid it. It is not a scaling error: the raw Eth/H2 signals did not change.
- **Keep the `bed` log.** Run a small UDP receiver on `host1` (port 9998) as a service that writes to a file. Without it
  a hang of the board leaves no trace.
- **Old retained MQTT topics.** A wrong bark deploy left 25 `homeassistant/sensor/bark_host1_*/config` topics and
  `bark/host1/status` on the broker. Delete them.

Branch housekeeping:

5. Push `tech3` and merge it into `tech` once the checks above pass.

Out of scope here (known limits, possible follow-ups):

- `isense_esp32_plant` still uses the older flat layout (`from sense import main`
  from the `dev2` irrigation experiment) and was not migrated.
- Sensor drivers stay synchronous, so a slow driver call (SPS30 start-up waits, a
  stalled UART read) pauses all tasks. Fully async drivers would fix this.
- MicroPython DNS lookup is synchronous; use the broker's numeric IP on ESP32.
- MQTT: no TLS, outbound QoS 1, retained telemetry, persistent sessions or offline
  queue.
