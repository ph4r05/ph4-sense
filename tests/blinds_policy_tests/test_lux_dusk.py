"""Tests for ph4ha/apps/lux_dusk.py and the lux dusk wiring in blinds.py."""

import datetime
import sys
import types

import pytest
from lux_dusk import LuxDuskDetector

TZ = datetime.timezone(datetime.timedelta(hours=1))
DAY = datetime.datetime(2026, 12, 26, tzinfo=TZ)
START, END = DAY.replace(hour=13), DAY + datetime.timedelta(days=1)


def at(h, m):
    return DAY.replace(hour=h, minute=m)


def feed(det, readings):
    """readings: [(h, m, lux)] -> list of times when it fired."""
    return [(h, m) for h, m, lux in readings if det.update(lux, at(h, m), START, END)]


def test_parse():
    assert LuxDuskDetector.parse("1.5") == 1.5
    assert LuxDuskDetector.parse("unavailable") is None
    assert LuxDuskDetector.parse(None) is None
    assert LuxDuskDetector.parse("nan") is None


def test_fires_after_hold_once():
    det = LuxDuskDetector(threshold=2.0, hold=datetime.timedelta(minutes=5))
    # 2026-12-19 curve, one reading a minute around the crossing
    readings = [(15, 10, 2.7), (15, 20, 2.1)] + [(15, 30 + i, 1.8 - i * 0.05) for i in range(10)]
    assert feed(det, readings) == [(15, 35)]


def test_lamp_floor_never_fires():
    det = LuxDuskDetector()
    assert feed(det, [(16, m, 6.9) for m in range(0, 60)]) == []


def test_bright_reading_restarts_hold_small_bump_does_not():
    det = LuxDuskDetector(threshold=2.0, hold=datetime.timedelta(minutes=5))
    # 2.5 is below threshold * 1.5, keeps the hold; 4.0 restarts it
    assert feed(det, [(15, 30, 1.5), (15, 32, 2.5), (15, 35, 1.4)]) == [(15, 35)]
    det = LuxDuskDetector(threshold=2.0, hold=datetime.timedelta(minutes=5))
    assert feed(det, [(15, 30, 1.5), (15, 32, 4.0), (15, 35, 1.4), (15, 37, 1.3), (15, 40, 1.2)]) == [(15, 40)]


def test_outside_window_and_mark_done():
    det = LuxDuskDetector(hold=datetime.timedelta(minutes=5))
    assert feed(det, [(11, 0, 0.5), (11, 10, 0.5)]) == []  # dark morning, before 13:00
    det.mark_done(DAY.date())
    assert feed(det, [(16, 0, 0.1), (16, 10, 0.1)]) == []


@pytest.fixture
def app(monkeypatch):
    class FakeHass:
        def __init__(self, *a, **k):
            self.logs, self.listens = [], []

        def log(self, msg, **k):
            self.logs.append(msg)

        def listen_state(self, cb, entity, **k):
            self.listens.append(entity)

        def get_state(self, entity, attribute=None, **k):
            assert entity == "cover.shellyplus2pm_x"
            return {"current_position": self.position, "current_tilt_position": self.tilt}[attribute]

    for name in ("appdaemon", "appdaemon.plugins", "appdaemon.plugins.hass"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    hassapi = types.ModuleType("appdaemon.plugins.hass.hassapi")
    hassapi.Hass = FakeHass
    monkeypatch.setitem(sys.modules, "appdaemon.plugins.hass.hassapi", hassapi)
    sys.modules["appdaemon.plugins.hass"].hassapi = hassapi
    monkeypatch.delitem(sys.modules, "blinds", raising=False)
    import blinds

    a = blinds.Blinds()
    a.args = {
        "lux_dusk": {
            "sensor": "sensor.lux",
            "blind": "Study",
            "min_position": 90,
            "threshold": 2,
            "hold_min": 5,
            "earliest": "13:00",
        }
    }
    a.blinds = {"Study": {"name": "Study", "ha_name": "shellyplus2pm-x"}}
    a.position, a.tilt = 100, 100
    a.automation_enabled = a.dusk_automation_enabled = True
    a.full_open_automation_enabled = True
    a.pre_dusk_adjusted_time = datetime.datetime(2026, 12, 26, 13, 23, tzinfo=datetime.timezone.utc)
    a.scenes = []
    a.apply_scene = lambda name, keep=None: a.scenes.append(name)
    now = {"t": at(15, 0)}
    monkeypatch.setattr(blinds.Blinds, "local_now", staticmethod(lambda: now["t"]))
    a.setup_lux_dusk()
    yield a, now
    sys.modules.pop("blinds", None)


def test_window_starts_after_pre_dusk(app):
    a, now = app
    start, end = a.lux_dusk_window(at(15, 0))
    assert start == at(14, 33)  # 13:23 UTC = 14:23 local, + 10 min
    assert end == DAY + datetime.timedelta(days=1)


def test_lux_runs_dusk_and_timer_skips(app):
    a, now = app
    assert a.listens == ["sensor.lux"]
    for m in range(30, 37):
        now["t"] = at(15, m)
        a.on_lux("sensor.lux", "state", None, "1.2")
    assert a.scenes == ["blinds_dusk"]
    now["t"] = at(16, 44)
    a.blinds_on_dusk_event()
    assert a.scenes == ["blinds_dusk"]  # timer skipped
    now["t"] = at(16, 44) + datetime.timedelta(days=1)
    a.blinds_on_dusk_event()
    assert a.scenes == ["blinds_dusk", "blinds_dusk"]  # next day the timer works again


def test_disabled_dusk_does_nothing(app):
    a, now = app
    a.dusk_automation_enabled = False
    for m in range(30, 40):
        now["t"] = at(15, m)
        a.on_lux("sensor.lux", "state", None, "0.5")
    assert a.scenes == []


def test_blind_down_ignores_lux(app):
    a, now = app
    a.position, a.tilt = 0, 0  # down, slats closed: dark because of the blind
    for m in range(30, 45):
        now["t"] = at(15, m)
        a.on_lux("sensor.lux", "state", None, "0.5")
    assert a.scenes == []
    a.position = "unavailable"
    now["t"] = at(15, 50)
    a.on_lux("sensor.lux", "state", None, "0.5")
    assert a.scenes == []
    # up again: the hold starts from scratch
    a.position = 100
    for m in range(51, 57):
        now["t"] = at(15, m)
        a.on_lux("sensor.lux", "state", None, "0.5")
    assert a.scenes == ["blinds_dusk"]
    assert any("closed, ignoring" in m for m in a.logs)


@pytest.mark.parametrize("tilt, fires", [(46, True), (60, True), (20, False), (90, False)])
def test_down_with_flat_slats_uses_lux(app, tilt, fires):
    a, now = app
    a.position, a.tilt = 0, tilt  # privacy (46) and vented (60) let daylight in
    for m in range(30, 37):
        now["t"] = at(15, m)
        a.on_lux("sensor.lux", "state", None, "1.0")
    assert a.scenes == (["blinds_dusk"] if fires else [])
