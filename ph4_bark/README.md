## Bark

- RMS loudness
- Zero-crossing rate
- Frequency bands energy
- Mel frequency bands energy
- MFCCs

## MQTT / Home Assistant

- State: `$MQTT_TOPIC` (default `bark/<hostname>`), JSON with the aggregated metrics, every ~60 s.
- Availability: `$MQTT_TOPIC/status` = `online` / `offline` (retained; `offline` is the MQTT last will).
- Discovery: `homeassistant/sensor/<id>/config`, **retained**, with `availability_topic`.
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
