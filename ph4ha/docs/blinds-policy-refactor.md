# Blinds policy format

What each blind does in each scene is set in `ph4ha/config/blinds_policy.yaml`, evaluated by `ph4ha/apps/blinds_policy.py`.
Timers, manual control and lux dusk: [apps/README.md](../apps/README.md).

- `tilts`: names for slat positions, 0 to 1.
- `blind_groups`: used as `@name`. `*` is every blind in `apps.yaml`.
- `presets`: named `{pos, tilt}`, values may be `$name` variables bound in `Blinds._build_context()`.
- `scenes`: per blind a mapping, `skip`, or a list of `when:` + `action:` rules with an optional `default:`, first match wins.
  A blind that is not listed is left alone.
- Scene keys: `requires:`, `on_apply:`, `inherits:`, `set:`.
- `when:` and `requires:` allow names, constants, `and`, `or`, `not`, comparisons, `in`. An unknown name is an error.

After a change run `pytest tests/blinds_policy_tests`.
