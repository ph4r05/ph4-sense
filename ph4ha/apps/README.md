# AppDaemon HA integration

- https://appdaemon.readthedocs.io/en/latest/APPGUIDE.html

## Deps
- https://github.com/AppDaemon/appdaemon/pull/360/files

## Deploy
```shell
rsync -avz -e ssh ph4ha/apps/blinds.py rock:/home/rock/blinds.py

# server
cp blinds.py ha-py/apps/blinds.py
```

## Blinds: timers and manual control

`blinds.py` runs scenes from `ph4ha/config/blinds_policy.yaml`. A scene comes from Home Assistant (voice, button, UI) or from a timer.
Manual control wins over the timers:

| Timer | Skipped when |
|---|---|
| pre-dusk (opens fully), dusk (down, slats half open) | per blind: a scene or wall switch closed it in the last 4 h, or moved it in another way in the last 1 h |
| pre-dawn (closes) | all blinds: a morning scene ran in the last 4 h. Per blind: opened in the last 1 h |
| morning | a morning scene ran in the last 4 h |

- The two limits are `MANUAL_CLOSED_WINDOW` and `MANUAL_OTHER_WINDOW`. A morning scene clears the record of manual moves.
- Wall switches are read from the Shelly event entities in Home Assistant: `event.<ha_name>_input_0` is up, `_input_1` is down.
  Their state is the time of the last press. Other names go to `INPUT_PREFIX` in `blinds.py`.
- A cover moved directly in Home Assistant or by voice ("open the blind", without a scene) does not count.
- After a restart the record is rebuilt from the `scene.blinds_*` and event entities, their state is the time of the last activation.
- Failed commands are retried 3 times. Position is checked once, 4 s after a move, because a blind that is still moving can drop a command.
- Tests: `pytest tests/blinds_policy_tests`

## Blinds: dusk from the light sensor

Optional, `lux_dusk:` in `apps.yaml` (see `apps.example.yaml`). Logic is in `lux_dusk.py`.

- The dusk scene runs when the study lux (Apollo R_PRO-1) stays below `threshold` (2 lx) for `hold_min` (5 min),
  not before `earliest` (13:00) and not before the pre-dusk full open + 10 min, so the study blinds are up.
- Counts only while the Study blind lets daylight in: at least `min_position` (90 %) up, or down with about flat slats (`flat_tilt` 30-70 % HA tilt; vented is about 60, privacy about 46). Closed slats or an unknown position: ignored, the hold restarts.
- One dusk per day: after the light sensor fired, the dusk timer skips; after the timer ran, the light sensor does nothing.
- With a lamp on, the reading stays around 7 lx and never drops below 2 lx, so the timer closes the blinds as before.
- Measured in December: below 2 lx between 15:20 and 16:05, the timer (civil dusk) was at about 16:45.
- An AppDaemon restart after the light sensor fired forgets it; the timer then runs the dusk scene again (manual moves are kept).
- Deploy: `ha-sync/push_apps.sh` (dry run), then `--apply`. It pushes `lux_dusk.py` first, then `blinds.py` and `apps.yaml`.
