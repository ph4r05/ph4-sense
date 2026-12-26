"""Tests for ph4ha/apps/blinds.py: retries, pre-dawn guard, manual override (AppDaemon and HTTP are faked)."""

import copy
import datetime
import pathlib
import sys
import types

import pytest


class FakeHass:
    def __init__(self, *args, **kwargs):
        self.logs = []
        self.timers = []

    def log(self, msg, **kwargs):
        self.logs.append(msg)

    def run_in(self, callback, delay, **kwargs):
        self.timers.append((callback, delay, kwargs))


@pytest.fixture
def blinds_mod(monkeypatch):
    for name in ("appdaemon", "appdaemon.plugins", "appdaemon.plugins.hass"):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    hassapi = types.ModuleType("appdaemon.plugins.hass.hassapi")
    hassapi.Hass = FakeHass
    monkeypatch.setitem(sys.modules, "appdaemon.plugins.hass.hassapi", hassapi)
    sys.modules["appdaemon.plugins.hass"].hassapi = hassapi
    monkeypatch.delitem(sys.modules, "blinds", raising=False)
    import blinds

    yield blinds
    sys.modules.pop("blinds", None)


class FakeShelly:
    """Replies in order; an Exception is raised, a dict is the JSON body."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.sent = []

    def post(self, url, json=None, timeout=None):
        assert timeout is not None
        self.sent.append(json)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: reply)


OK = {"id": 1, "result": None}


def status(state, pos):
    return {"id": 1, "result": {"state": state, "current_pos": pos}}


@pytest.fixture
def make(blinds_mod, monkeypatch):
    def _make(*replies):
        app = blinds_mod.Blinds()
        app.blinds = {"LivBig": {"name": "LivBig", "ip_address": "192.0.2.1", "tilt": True}}
        shelly = FakeShelly(*replies)
        monkeypatch.setattr(blinds_mod.requests, "post", shelly.post)
        return app, shelly

    return _make


def fire(app):
    callback, delay, kwargs = app.timers.pop(0)
    callback(**copy.deepcopy(kwargs))  # AppDaemon may copy timer arguments
    return delay


def test_moving_blind_is_left_alone(make):
    app, shelly = make(OK, status("closing", 80))
    app.blinds_pos_tilt("LivBig", 0, 0)
    fire(app)
    assert len(shelly.sent) == 2 and not app.timers


def test_dropped_move_is_sent_again(make):
    # 2026-12-26 14:23: the command came while the blind was opening, it stopped at 72 and only tilted
    app, shelly = make(OK, status("stopped", 72), OK, status("closing", 60))
    app.blinds_pos_tilt("LivBig", 0, 0.7)
    fire(app)  # verify
    fire(app)  # retry
    fire(app)  # verify
    assert shelly.sent[0] == shelly.sent[2] and not app.timers


def test_target_reached_within_tolerance(make):
    app, shelly = make(OK, status("stopped", 97))
    app.blinds_pos_tilt("LivBig", 100, 0)
    fire(app)
    assert not app.timers


@pytest.mark.parametrize("failure", [ConnectionError("down"), {"id": 1, "error": {"code": 500, "message": "x"}}])
def test_failure_is_retried_then_given_up(make, failure):
    app, shelly = make(*[failure] * 4)
    app.blinds_pos_tilt("LivBig", 0, 0)
    assert [fire(app) for _ in range(3)] == [2, 5, 15]
    assert len(shelly.sent) == 4 and not app.timers
    assert any("Giving up" in m for m in app.logs)


def test_newer_command_cancels_old_retry(make):
    app, shelly = make(ConnectionError("down"), OK)
    app.blinds_pos_tilt("LivBig", 0, 0)
    app.blinds_pos_tilt("LivBig", 100, 0)
    fire(app)  # retry of the first command
    assert [s["params"]["pos"] for s in shelly.sent] == [0, 100]


def test_tilt_only_is_not_verified(make):
    app, _ = make(OK)
    app.blinds_tilt("LivBig", 0.9)
    assert not app.timers


def test_unknown_blind_does_not_raise(make):
    app, _ = make()
    assert app.blinds_req("Nope", {"params": {}}) is None


@pytest.mark.parametrize(
    "field, hours_ago, closes",
    [
        (None, 0, True),
        ("last_morning_event", 0.75, False),
        ("last_morning_context_event", 0.75, False),
        ("last_morning_event", 22, True),
    ],
)
def test_pre_dawn_close_respects_morning(make, monkeypatch, field, hours_ago, closes):
    app, _ = make()
    if field:
        setattr(app, field, datetime.datetime.now() - datetime.timedelta(hours=hours_ago))
    applied = []
    monkeypatch.setattr(app, "apply_scene", lambda name, **kwargs: applied.append(name))
    app.blinds_on_pre_dawn_event()
    assert applied == (["blinds_pre_dawn"] if closes else [])


@pytest.fixture
def house(blinds_mod, monkeypatch):
    """App with the real policy; app.moved collects the blinds that got a command."""
    app = blinds_mod.Blinds()
    app.blinds = {
        name: {"name": name, "ip_address": "192.0.2.1", "tilt": True, "ha_name": f"shelly-{name.lower()}"}
        for name in app.ALL_BLINDS
    }
    app.blinds["LivDoor"]["input_prefix"] = "custom_name"
    app.wall_inputs = app.find_wall_inputs()
    app.full_open_automation_enabled = True
    policy = pathlib.Path(blinds_mod.__file__).parents[1] / "config" / "blinds_policy.yaml"
    app.policy = blinds_mod.BlindsPolicy.from_yaml_file(str(policy), list(app.blinds))
    app.moved = []
    monkeypatch.setattr(app, "blinds_req", lambda blind, data: app.moved.append(blind))
    return app


def ago(**kwargs):
    return datetime.datetime.now() - datetime.timedelta(**kwargs)


def say(app, scene, **when):
    app.scene_activated("call_service", {"service_data": {"entity_id": scene}}, {})
    app.manual_moves = {b: (ago(**when), c) for b, (_, c) in app.manual_moves.items()}
    app.moved.clear()


DUSK = {"LivBig", "Sklad", "Study"}


@pytest.mark.parametrize(
    "scene, when, moved",
    [
        ("scene.blinds_all_window_down", {"minutes": 10}, set()),  # 2026-12-26: closed 16:33, dusk 16:43
        ("scene.blinds_all_window_down", {"hours": 5}, DUSK),
        ("scene.blinds_living_down_privacy", {"hours": 2}, DUSK - {"LivBig"}),
        ("scene.blinds_close_study", {"hours": 2}, DUSK - {"Study"}),
        ("scene.blinds_all_up", {"minutes": 30}, set()),
        ("scene.blinds_all_up", {"hours": 2}, DUSK),
        ("scene.blinds_morning", {"minutes": 30}, DUSK),
    ],
)
def test_dusk_respects_manual(house, scene, when, moved):
    say(house, scene, **when)
    house.blinds_on_dusk_event()
    assert set(house.moved) == moved


def test_pre_dusk_opens_only_untouched_blinds(house):
    say(house, "scene.blinds_all_window_down", hours=1)
    house.blinds_on_pre_dusk_event()
    assert house.moved == ["LivDoor"]


def test_timer_is_not_a_manual_move(house):
    house.blinds_on_pre_dusk_event()
    house.moved.clear()
    house.blinds_on_dusk_event()
    assert set(house.moved) == DUSK


def test_manual_scene_after_timer_still_works(house):
    say(house, "scene.blinds_all_window_down", minutes=10)
    house.scene_activated("call_service", {"service_data": {"entity_id": "scene.blinds_all_up"}}, {})
    assert set(house.moved) == set(house.ALL_BLINDS)


def test_restore_after_restart(house, monkeypatch):
    def stamp(**kwargs):
        return {"state": (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(**kwargs)).isoformat()}

    scenes = {
        "scene.blinds_living_down_privacy": stamp(hours=3),
        "scene.blinds_morning": stamp(hours=2),
        "scene.blinds_close_study": stamp(minutes=10),
        "scene.blinds_all_down": stamp(hours=17),
        "scene.blinds_unknown": stamp(minutes=1),
        "scene.blinds_vent": {"state": "unavailable"},
        "scene.desk_light": stamp(minutes=1),
    }
    events = {
        "event.shelly_bedroom_input_1": stamp(minutes=20),
        "event.shelly_sklad_input_1": stamp(hours=3),  # before the morning scene
        "event.custom_name_input_0": {"state": "unknown"},
        "event.other_input_0": stamp(minutes=1),
    }
    monkeypatch.setattr(house, "get_state", lambda domain: scenes if domain == "scene" else events, raising=False)
    house.restore_manual_moves()
    assert set(house.manual_moves) == {"Study", "Bedroom"}
    assert house.happened_recently(house.last_morning_event)
    assert not house.moved


def press(app, entity, old="2026-12-01T00:00:00+00:00", **when):
    stamp = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(**when)).isoformat()
    app.on_wall_switch(entity, "state", old, stamp, {})


@pytest.mark.parametrize(
    "entity, when, moved",
    [
        ("event.shelly_study_input_1", {"hours": 2}, DUSK - {"Study"}),
        ("event.shelly_study_input_0", {"minutes": 30}, DUSK - {"Study"}),
        ("event.shelly_study_input_0", {"hours": 2}, DUSK),
    ],
)
def test_dusk_respects_wall_switch(house, entity, when, moved):
    press(house, entity, **when)
    house.blinds_on_dusk_event()
    assert set(house.moved) == moved


def test_wall_switch_of_living_door(house):
    press(house, "event.custom_name_input_1", minutes=5)
    assert house.manual_moves["LivDoor"][1] is True


@pytest.mark.parametrize("old", ["unavailable", "unknown", None])
def test_old_press_after_reconnect_is_ignored(house, old):
    press(house, "event.shelly_study_input_1", old=old, minutes=5)
    assert not house.manual_moves


def test_pre_dawn_keeps_opened_but_closes_vented(house):
    press(house, "event.shelly_bedroom_input_0", minutes=45)
    say(house, "scene.blinds_vent_study", minutes=45)
    house.manual_moves["Bedroom"] = (ago(minutes=45), False)
    house.blinds_on_pre_dawn_event()
    assert set(house.moved) == set(house.ALL_BLINDS) - {"Bedroom"}
