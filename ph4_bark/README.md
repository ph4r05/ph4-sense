## Bark

- RMS loudness
- Zero-crossing rate
- Frequency bands energy
- Mel frequency bands energy
- MFCCs

- Single barks: count per minute, loudest moment and background level
- Barking now (on/off) and seconds of howling per minute

## Bark detection
The averages above cover a whole minute and a bark lasts about 0.15 s, so they hardly move. `BarkDetector` works on each
12 ms frame instead. A bark is a peak which

- is louder than `BARK_MIN_DB` (-10 dB, 0 dB = full scale) and 15 dB above the background (`BARK_SNR_DB`),
- stays within 10 dB of its maximum for 0.05-0.5 s,
- has 75 % of its energy (`BARK_SHARE`) in `BARK_BAND`, default `500-2000` Hz. That is Fband 2 + Fband 3.

Three barks in 30 s start an episode (`BARK_ALERT_COUNT`, `BARK_ALERT_WINDOW`), 2 minutes of silence end it
(`BARK_ALERT_QUIET`). All of these are optional variables in `ph4bark.env`.

The level does most of the work. Measured with a 6 kg schnauzer in the same room as the microphone: 13 barks at -2 to -9 dB,
0.13-0.44 s long, 79-98 % of the energy in the band. In an evening without barking, other sounds at home reached -13 dB
with the same short shape, so the shape alone cannot reject them. A bark from another room is quieter and can be missed.
The band was chosen on [ESC-50](https://github.com/karolpiczak/ESC-50) (40 clips with dogs of unknown size, 840 clips of other
household sounds), those clips say nothing about the level.

### Howling
A howl is too long to count as a bark, `HowlDetector` looks for it: one tone (350-1800 Hz with harmonics, at least half of
the energy) for 1 s or more (`BARK_HOWL_MIN_S`), whose pitch moves smoothly and by 5 % or more in total, louder than
`BARK_HOWL_MIN_DB` (-30 dB). It is experimental: howls are published, logged and listed in `/status`, but send no alert.

There is no recording of a howl from a real installation yet. Tested on recordings from Wikimedia Commons and ESC-50:

| Recording | Found as howls |
|---|---|
| Wolves, jackals, New Guinea singing dogs (185 s) | 20-24 howls, 55-62 s |
| One pet dog with short, broken howls (6 s) | none |
| 7 minutes at home with barks and voices | none |
| Two songs (464 s) | 3 |
| ESC-50, clips with a howl out of 40 | siren 20, rooster 6, crying baby 6, wind 3, cow 2, vacuum cleaner 1, cat 1, 17 other classes 0 |

So a siren in the street, a crying baby or singing on TV can look like a howl.

### Calibration
`record.py` records what the detector hears: a few real barks (ring the doorbell) and the sounds which cause false alarms.
The service has to be stopped meanwhile, both use the microphone. Copy the script to the host and run there:
```shell
scp ph4_bark/record.py <host>:/tmp/ && ssh -t <host>
bash -c 'trap : INT; sudo systemctl stop ph4bark; sudo -u ph4bark python3.13 /tmp/record.py; sudo systemctl start ph4bark; systemctl is-active ph4bark'
```
Ctrl+C ends the recording and the service starts again. Set `BARK_MIN_DB` between the loudest false alarm (each bark is logged
with its level) and the quietest real bark. Recordings contain voices, do not commit them.

`replay.py` runs the detector on a recording and compares limits. It needs the dependencies of the daemon.
```shell
python3 ph4_bark/replay.py recording.wav --barks 0:43-1:07 --min-db -50 -30 -20 -10 -5
```
`bark_peak` in HA is the loudest moment of each minute. Look at a whole evening, a quiet hour gives a limit which is too low.

## Telegram
Optional, uses the bot from `ph4-monitlib` as upsMonit and connmon do. Commands: `/status`, `/log`, `/mute_tel 2h`,
`/unmute_tel`, `/help`. Without `BOT_APIKEY` the service runs as before.

1. Create a new bot with `@BotFather`. Each running service needs its own bot, two of them on one token break each other.
2. `pip3.13 install 'ph4-monitlib>=0.1.3'` on the host.
3. In `ph4bark.env` of the instance (the ids are not in the public examples):
```shell
BOT_USER_IDS=<your Telegram user id>
BOT_CHAT_IDS=<chat id, the same number for a private chat>
```
   and the token in `~/.claude.env` on the workstation: `BARK_BOT_APIKEY=<token from BotFather>`
   (another key name: `BOT_TOKEN_KEY=<name>` in the instance). `deploy.sh` installs it as
   `BOT_APIKEY` in `/etc/ph4bark.secret.env` (root, 0600), only for an instance with `BOT_USER_IDS`. `install.sh` alone
   does not touch this file.
4. Send `/start` to the bot, it cannot write first. `BOT_CHAT_IDS` keeps the alerts on after a restart.

## MQTT / Home Assistant

- State: `$MQTT_TOPIC` (default `bark/<hostname>`), JSON with the aggregated metrics, every ~60 s.
- Barking now: `$MQTT_TOPIC/barking` = `ON` / `OFF` (retained), at once when an episode starts and ends. In HA a binary sensor
  `Barking`, good for automations. Howling does not switch it on.
- Availability: `$MQTT_TOPIC/status` = `online` / `offline` (retained; `offline` is the MQTT last will).
- Discovery: `homeassistant/sensor/<id>/config` and `homeassistant/binary_sensor/<id>/config`, **retained**, with `availability_topic`.
- Re-discovery: sent on every (re)connect to the broker, and `REDISCOVERY_DELAY` (3 s) after HA's birth
  message (`homeassistant/status` = `online`), followed by the last state so HA doesn't wait for the next window.
- Broker restarts: the main loop reconnects; subscriptions are re-made in `on_connect`.
  paho's `loop()` and `publish()` report a dead connection only via their return codes, so both are checked;
  failures are logged as `Publish FAILED ...`. (Versions before 12fdc6b ignored them: after a broker restart
  they went silent for good while still logging `Published ...`.)
- Audio thread dies (e.g. unplugged microphone): the service exits, at the earliest a minute after its start, and
  systemd restarts it. A capture that only hangs is logged (`No audio captured for ...`), not restarted.
- Log: `/var/log/ph4bark.log`, every line has a timestamp. A lasting failure is logged at once, then every 10 minutes,
  and its end with the duration. The logrotate rule needs `copytruncate`, because systemd keeps the file open.
- Tests: `pytest tests/ph4_bark_tests` (audio deps and paho are stubbed when missing).

## Dependencies

```shell
sudo apt install portaudio19-dev alsa-utils
arecord -l
pip3.13 install pyaudio librosa scipy sounddevice 'numpy<2' paho-mqtt
```

## System install
On the host: `sudo ./install.sh <instance>`, then `sudo systemctl restart ph4bark`. Instances are in `4instances/`
and set the MQTT broker and topic. Copy an example, `deploy.sh` also finds yours in `private/ph4_bark/4instances/`. The service runs installed copies, so a `git pull` alone does not update it.

From a workstation, `deploy.sh` ships this directory over ssh, backs up the installed files to `/var/backups/`,
runs the same `install.sh`, restarts the service and waits for the first published state:
```shell
ph4_bark/deploy.sh <ssh-host> <instance>
```
