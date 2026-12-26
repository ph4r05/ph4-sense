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
