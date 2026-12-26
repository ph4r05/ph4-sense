## Metrics

- CPU temp


## Dependencies

```shell
```

## MQTT
- State: `$MQTT_TOPIC` (default `metrics/<hostname>`), every ~60 s.
- Broker restarts: the main loop reconnects and re-subscribes. paho's `loop()` and `publish()` report a dead
  connection only via their return codes, so both are checked; failures are logged as `Publish FAILED ...`.
- Log: `/var/log/ph4metrics.log`, every line has a timestamp. A lasting failure is logged at once, then every 10 minutes (sensors: hourly),
  and its end with the duration. The logrotate rule needs `copytruncate`, because systemd keeps the file open.
- Tests: `pytest tests/ph4_metrics_tests`.

## System install
On the host: `sudo ./install.sh <instance>`, then `sudo systemctl restart ph4metrics`. Instances are in `4instances/`
and set the MQTT broker and topic. Copy an example, `deploy.sh` also finds yours in `private/ph4_metrics/4instances/`. From a workstation, `deploy.sh` does this over ssh, with a backup of the installed
files in `/var/backups/` and a check that the state gets published:
```shell
ph4_metrics/deploy.sh <ssh-host> <instance>
```
