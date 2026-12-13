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
- Tests: `pytest tests/ph4_bark_tests` (audio deps and paho are stubbed when missing).

## Dependencies

```shell
sudo apt install portaudio19-dev alsa-utils
arecord -l
pip3.13 install pyaudio librosa scipy sounddevice 'numpy<2' paho-mqtt
```

## System install
```shell
```
