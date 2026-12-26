"""Pump limits and the plant app, with fake pins."""

import asyncio
import importlib
import json
import pathlib
import sys
from types import ModuleType

import pytest

from ph4_sense.async_mqtt import AsyncMqttClient
from ph4_sense.support.pump import Pump


def run(scenario, **kwargs):
    """Runs scenario(pump, out, stops); out = levels written, stops = (reason, ran_ms)."""
    out, stops = [], []

    async def go():
        pump = Pump(out.append, on_stop=lambda *a: stops.append(a), **{"pause_ms": 0, **kwargs})
        await scenario(pump)
        assert out[-1] is False and not pump.running

    asyncio.run(go())
    return out, stops


async def until_stopped(pump):
    for _ in range(300):
        if not pump.running:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("pump did not stop")


def test_stops_after_the_duration_and_is_off_from_the_start():
    async def scenario(pump):
        assert pump.start(50) is None
        await until_stopped(pump)

    out, stops = run(scenario)
    assert out == [False, True, False]
    assert stops[0][0] == "done" and 50 <= stops[0][1] < 500


def test_duration_is_cut_to_the_maximum():
    async def scenario(pump):
        pump.start(3_600_000)
        await until_stopped(pump)

    _, stops = run(scenario, max_ms=50)
    assert stops[0][0] == "done" and stops[0][1] < 500


@pytest.mark.parametrize("duration", [0, -5, float("nan")])
def test_bad_duration(duration):
    async def scenario(pump):
        assert pump.start(duration) == "bad duration"

    assert run(scenario)[0] == [False]


def test_level_stops_a_running_pump_and_blocks_a_start():
    level = [False]

    async def scenario(pump):
        assert pump.start(5000) is None
        await asyncio.sleep(0.02)
        level[0] = True
        await until_stopped(pump)
        assert pump.start(5000) == "level high"

    assert run(scenario, level_high=lambda: level[0])[1][0][0] == "level high"


def test_failed_level_sensor_means_no_water():
    def broken():
        raise OSError("no sensor")

    async def scenario(pump):
        assert pump.start(5000) == "level sensor failed"

    assert True not in run(scenario, level_high=broken)[0]


def test_stop_is_immediate_even_before_the_task_runs():
    async def scenario(pump):
        pump.start(5000)
        pump.stop()
        await until_stopped(pump)

    out, stops = run(scenario)
    assert True not in out and stops[0][0] == "stopped"


def test_pause_and_double_start():
    async def scenario(pump):
        pump.start(20)
        assert pump.start(20) == "already running"
        await until_stopped(pump)
        assert pump.start(20) == "pause"

    run(scenario, pause_ms=60_000)


def test_cancel_switches_off():
    async def scenario(pump):
        pump.start(5000)
        await asyncio.sleep(0.02)
        task = pump.task
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    out, stops = run(scenario)
    assert out == [False, True, False] and stops[0][0] == "cancelled"


class FakePin:
    OUT, IN = "out", "in"
    pins = {}

    def __init__(self, number, mode, value=None):
        self.mode, self.level, self.history = mode, value or 0, [value]
        FakePin.pins[number] = self

    def value(self, level=None):
        if level is None:
            return self.level
        assert self.mode == FakePin.OUT
        self.level = level
        self.history.append(level)


@pytest.fixture
def plant(monkeypatch):
    FakePin.pins = {}
    machine = ModuleType("machine")
    machine.Pin, machine.UART = FakePin, object
    monkeypatch.setitem(sys.modules, "machine", machine)
    monkeypatch.setitem(sys.modules, "network", ModuleType("network"))
    monkeypatch.syspath_prepend(str(pathlib.Path(__file__).parents[2] / "isense_esp32_plant"))
    for name in ("plant", "ph4_sense.sense_mp", "ph4_sense.support.uart_mp"):
        monkeypatch.delitem(sys.modules, name, raising=False)

    def make(**water):
        app = importlib.import_module("plant").Plant(has_wifi=False)
        app.print = lambda *a: None
        app.reports = []
        app._report = lambda i, payload: app.reports.append((i, payload))
        app.load_config_data = lambda: {"sensorId": "plant", "sensors": [], "water": water}
        app.load_config()
        return app

    yield make
    for name in ("plant", "ph4_sense.sense_mp", "ph4_sense.support.uart_mp"):
        sys.modules.pop(name, None)


def test_plant_command(plant):
    app = plant(wpins=[25, 26], level_pins=[None, 33])
    assert FakePin.pins[33].mode == FakePin.IN

    async def go():
        app.mqtt_callback(b"t", json.dumps({"pump": 1, "seconds": 0.05}).encode())
        await until_stopped(app.pumps[1])

    asyncio.run(go())
    assert FakePin.pins[26].history == [0, 0, 1, 0]
    assert 1 not in FakePin.pins[25].history
    assert app.reports[0] == (1, {"state": "on"}) and app.reports[1][1]["reason"] == "done"


def test_plant_active_low_starts_off(plant):
    app = plant(wpins=[25], active_low=True)

    async def go():
        app.mqtt_callback(b"t", b'{"pump": 0, "seconds": 5}')
        await asyncio.sleep(0.02)
        app.mqtt_callback(b"t", b'{"stop": true}')
        await until_stopped(app.pumps[0])

    asyncio.run(go())
    assert FakePin.pins[25].history[:3] == [1, 1, 0] and FakePin.pins[25].level == 1


@pytest.mark.parametrize(
    "msg",
    [b"", b"[]", b"{}", b'{"pump": 9, "seconds": 1}', b'{"pump": -1, "seconds": 1}', b'{"pump": 0, "seconds": "x"}'],
)
def test_plant_bad_command_does_nothing(plant, msg):
    app = plant(wpins=[25])
    app.mqtt_callback(b"t", msg)
    assert 1 not in FakePin.pins[25].history


def test_plant_config_example(plant):
    path = pathlib.Path(__file__).parents[2] / "isense_esp32_plant" / "config-example.json"
    assert len(plant(**json.loads(path.read_text())["water"]).pumps) == 3


@pytest.mark.parametrize("accept, expected", [(True, 2), (False, 1)])
def test_retained_messages(accept, expected):
    got = []

    async def go():
        client = AsyncMqttClient("h", 1, "id", lambda *a: got.append(a), accept_retained=accept)
        client.reader = asyncio.StreamReader()
        client.reader.feed_data(b"\x31\x04\x00\x01tA" + b"\x30\x04\x00\x01tB")
        client.reader.feed_eof()
        client.connected = True
        await client.read_loop()

    asyncio.run(go())
    assert len(got) == expected
