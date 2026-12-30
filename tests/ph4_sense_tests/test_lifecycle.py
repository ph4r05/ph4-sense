"""Driver contract and async lifecycle tests without attached hardware."""

import asyncio
import json
import logging
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import pytest

from ph4_sense.adapters import ticks_add, ticks_ms
from ph4_sense.mods.sensor import SensorModule
from ph4_sense.sense import Sensei


def app_with(sensors):
    app = Sensei(is_esp32=False, has_wifi=False)
    app.logger = logging.getLogger("test")
    app.print = lambda *args: None
    app.log_memory = lambda: None
    app.load_config_sensors(sensors)
    app.build_modules()
    return app


@pytest.fixture
def drivers(monkeypatch):
    created = []
    shared_helpers = []
    buses = []
    drivers = {
        "aht21": SimpleNamespace(read_temperature_humidity=lambda: (21, 42)),
        "hdc1080": SimpleNamespace(measurements=(22, 43)),
        "sgp30": SimpleNamespace(
            set_iaq_relative_humidity=lambda *a: None,
            iaq_init=lambda: None,
            co2eq_tvoc=lambda: (450, 12),
            raw_h2_ethanol=lambda: (100, 200),
        ),
        "sgp41": SimpleNamespace(measure_raw=lambda *a: (30000, 20000)),
        "ccs811": SimpleNamespace(get_fw_mode=lambda: 1, read_data=lambda: (500, 7), r_overflow=False, r_error=False),
        "scd4x": SimpleNamespace(
            start_periodic_measurement=lambda: None, data_ready=True, CO2=700, temperature=23, relative_humidity=48
        ),
        "sps30": SimpleNamespace(data_available=True, read=lambda: {"pm25": 8, "pm100": 10}),
        "zh03b": SimpleNamespace(dormant_mode=lambda **kw: None, set_qa=lambda: None, qa_read_sample=lambda: (3, 4, 5)),
    }
    for name, path, factory_name in (
        ("aht21", "athx0", "ahtx0_factory"),
        ("hdc1080", "hdc1080", "hdc1080_factory"),
        ("sgp30", "sgp30", "sgp30_factory"),
        ("sgp41", "sgp41", "sgp41_factory"),
        ("ccs811", "ccs811", "css811_factory"),
        ("scd4x", "scd4x", "scd4x_factory"),
        ("sps30", "sps30", "sps30_factory"),
        ("zh03b", "zh03b_uart_base", "Zh03bUartBase"),
    ):

        def factory(bus, _name=name, **kwargs):
            created.append(_name)
            buses.append(bus)
            shared_helpers.append(kwargs.get("sensor_helper"))
            return drivers[_name]

        module = ModuleType("ph4_sense.sensors." + path)
        setattr(module, factory_name, factory)
        monkeypatch.setitem(sys.modules, module.__name__, module)

    class GasIndex:
        def __init__(self, sampling_interval):
            self.interval = sampling_interval

        def process(self, value):
            pass

        def get_gas_index(self):
            return 42

    gas = ModuleType("ph4_sense.sensirion")
    gas.NoxGasIndexAlgorithm = gas.VocGasIndexAlgorithm = GasIndex
    monkeypatch.setitem(sys.modules, gas.__name__, gas)
    return SimpleNamespace(drivers=drivers, created=created, helpers=shared_helpers, buses=buses)


def test_modules_do_not_import_unused_drivers_or_allocate_gas_filters():
    code = """
import sys
from ph4_sense.sense import Sensei
s = Sensei()
s.load_config_sensors(['scd41'])
s.build_modules()
assert [m.name for m in s.modules] == ['scd4x']
assert 'ph4_sense.filters' not in sys.modules
assert not any(k.startswith('ph4_sense.sensors.') for k in sys.modules)
assert 'machine' not in sys.modules and 'busio' not in sys.modules
assert not hasattr(s, 'eavg_css811_co2')
"""
    subprocess.run([sys.executable, "-c", code], check=True)


def test_all_sensor_connections_share_bus_and_helper(drivers):
    app = app_with(list(drivers.drivers))
    app.i2c = object()
    app.zh03b_uart = {"type": "uart", "port": 1}
    app.get_uart_builder = lambda desc: None
    asyncio.run(app.aconnect_sensors())
    assert all(m.ready for m in app.modules)
    assert len(drivers.created) == 8
    assert all(h is app.sensor_helper for h in drivers.helpers)
    assert all(b is app.i2c for b in drivers.buses[:-1])
    assert app.get_sensor("sgp41").sgp41_filter_voc.interval == 2
    assert len(app.sensor_helper.buffer.buffer) == 64


def test_payloads_match_tech_for_all_sensors(drivers):
    app = app_with(list(drivers.drivers))
    app.zh03b_uart = {"type": "uart", "port": 1}
    app.get_uart_builder = lambda desc: None
    asyncio.run(app.aconnect_sensors())
    for _ in range(12):
        asyncio.run(app.ameasure_once())
    actual = dict(pair for sensor in app.modules for pair in sensor.payloads())
    # Golden MQTT contract from tech at 62a94f4 after 12 samples. The smoothed values are
    # exact since the median ignores the empty part of its window.
    expected = {
        "sensors/sgp30_bed": {
            "eCO2": 450,
            "TVOC": 12,
            "Eth": 200,
            "H2": 100,
            "temp": 21,
            "humidity": 42,
        },
        "sensors/sgp30_raw_bed": {"eCO2": 450, "TVOC": 12},
        "sensors/sgp30_filt_bed": {
            "eCO2": 450,
            "TVOC": 12,
        },
        "sensors/sgp41_bed": {"NOX": 42, "TVOC": 42, "sraw_voc": 30000, "sraw_nox": 20000, "temp": 21, "humidity": 42},
        "sensors/ccs811_raw_bed": {"eCO2": 500, "TVOC": 7},
        "sensors/ccs811_filt_bed": {"eCO2": 500, "TVOC": 7},
        "sensors/scd40_bed": {"eCO2": 700, "temp": 23, "humidity": 48},
        "sensors/sps30_bed": {"pm25": 8, "pm100": 10},
        "sensors/zh03b_bed": {"pm10": 3, "pm25": 4, "pm100": 5},
    }
    assert actual == expected
    assert len(actual) == 9


def test_zero_temperature_humidity_and_tvoc_are_valid(drivers):
    app = app_with(["aht21", "sgp30"])
    drivers.drivers["aht21"].read_temperature_humidity = lambda: (0, 0)
    drivers.drivers["sgp30"].co2eq_tvoc = lambda: (400, 0)
    compensated = []
    drivers.drivers["sgp30"].set_iaq_relative_humidity = lambda t, h: compensated.append((t, h))
    asyncio.run(app.aconnect_sensors())
    asyncio.run(app.ameasure_once())
    assert compensated[-1] == (0, 0)
    assert app.get_sensor("sgp30").last_sgp30_tvoc == 0
    assert app.get_humd_temp() == (0, 0)


def test_scd4x_supplies_compensation_without_aht(drivers):
    app = app_with(["scd41", "sgp41"])
    seen = []
    drivers.drivers["sgp41"].measure_raw = lambda h, t: (seen.append((h, t)) or (1, 2))
    asyncio.run(app.aconnect_sensors())
    asyncio.run(app.ameasure_once())
    assert seen == [(48, 23)]


def test_failure_isolation_and_async_retries(drivers):
    app = app_with(["aht21", "scd4x"])
    app.reconnect_attempts = 2
    app.reconnect_timeout = 1
    sys.modules["ph4_sense.sensors.athx0"].ahtx0_factory = lambda *a, **kw: None

    async def run():
        progressed = []

        async def other_work():
            await asyncio.sleep(0)
            progressed.append(True)

        task = asyncio.create_task(other_work())
        await app.aconnect_sensors()
        await task
        assert progressed
        assert not app.get_sensor("aht21").ready
        assert app.get_sensor("scd4x").ready
        await app.ameasure_once()
        assert app.get_sensor("scd4x").scd40_co2 == 700

    asyncio.run(run())


def test_failed_sensor_is_connected_later(drivers):
    app = app_with(["scd4x"])
    app.reconnect_attempts = 1
    module = sys.modules["ph4_sense.sensors.scd4x"]
    factory = module.scd4x_factory
    module.scd4x_factory = lambda *a, **kw: None
    asyncio.run(app.aconnect_sensors())
    asyncio.run(app.ameasure_once())
    assert not app.modules[0].ready
    results = [None, None, factory(None)]  # connects on the third attempt of a round
    module.scd4x_factory = lambda *a, **kw: results.pop(0)
    asyncio.run(app.ameasure_once())
    assert not app.modules[0].ready, "must wait sensor_retry_ms"
    app.last_sensor_retry_ms = ticks_add(ticks_ms(), -app.sensor_retry_ms)
    asyncio.run(app.ameasure_once())
    assert app.modules[0].ready and app.modules[0].scd40_co2 == 700


def test_silent_scd4x_is_restarted_and_stale_reading_dropped(drivers):
    app = app_with(["scd4x"])
    driver = drivers.drivers["scd4x"]
    calls = []
    driver.reinit = lambda: calls.append("reinit")
    driver.start_periodic_measurement = lambda: calls.append("start")
    asyncio.run(app.aconnect_sensors())
    asyncio.run(app.ameasure_once())
    sensor = app.modules[0]
    assert sensor.scd40_co2 == 700 and calls == ["start"]

    driver.data_ready = False  # idle sensor: no data and no error
    asyncio.run(app.ameasure_once())
    assert sensor.scd40_co2 == 700 and calls == ["start"], "a short pause is normal"

    sensor.last_data_ms = ticks_add(ticks_ms(), -sensor.STALE_MS)
    asyncio.run(app.ameasure_once())
    assert calls == ["start", "reinit", "start"]
    assert sensor.scd40_co2 is None
    sensor.last_publish_ms = ticks_add(ticks_ms(), -61_000)
    assert not app._publish_due(sensor)
    asyncio.run(app.ameasure_once())
    assert calls == ["start", "reinit", "start"], "one restart per STALE_MS"

    driver.data_ready = True
    asyncio.run(app.ameasure_once())
    assert sensor.scd40_co2 == 700 and not app._publish_due(sensor), "wrong values right after a start"
    sensor.started_ms = ticks_add(ticks_ms(), -sensor.WARM_UP_MS)
    asyncio.run(app.ameasure_once())
    assert app._publish_due(sensor)


def test_scd4x_logs_its_state_and_recovery(drivers):
    app = app_with(["scd4x"])
    lines = []
    app.print = lambda *args: lines.append(" ".join(map(str, args)))
    driver = drivers.drivers["scd4x"]
    driver.data_ready = False
    driver._buffer = b"\x80\x00\x00"
    driver.serial_number = (1, 2, 3, 4, 5, 255)
    driver.reinit = lambda: None
    asyncio.run(app.aconnect_sensors())
    assert "SCD40 before start: data-ready 0x8000, serial 0102030405ff (idle)" in lines

    sensor = app.modules[0]
    for _ in range(45):
        sensor.last_data_ms = ticks_add(ticks_ms(), -sensor.STALE_MS)
        sensor.measure()
    restarts = [line for line in lines if "SCD40 no data" in line]
    assert len(restarts) == 7, "the first five, then every 20th"
    assert "restart 40: data-ready 0x8000, serial 0102030405ff (idle)" in restarts[-1]

    driver.data_ready = True
    sensor.measure()
    sensor.measure()
    recovered = [line for line in lines if "SCD40 is measuring" in line]
    assert not recovered, "restart 45 was not logged, so its recovery is not either"

    sensor.started_ms = ticks_add(ticks_ms(), -sensor.STABLE_MS)
    sensor.measure()
    assert "SCD40 is stable again after 45 restarts" in lines
    assert sensor.restarts == 0


def test_flapping_scd4x_does_not_flood_the_log(drivers):
    app = app_with(["scd4x"])
    lines = []
    app.print = lambda *args: lines.append(" ".join(map(str, args)))
    driver = drivers.drivers["scd4x"]
    driver.reinit = lambda: None
    asyncio.run(app.aconnect_sensors())
    sensor = app.modules[0]
    for _ in range(40):  # measures for 16 s after every start, then falls back to idle
        driver.data_ready = True
        sensor.started_ms = ticks_add(ticks_ms(), -31_000)
        sensor.measure()
        driver.data_ready = False
        sensor.last_data_ms = ticks_add(ticks_ms(), -sensor.STALE_MS)
        sensor.measure()
    restarts = [line for line in lines if "SCD40 no data" in line]
    assert len(restarts) == 7
    assert "measured for 16 s since its start, restart 40:" in restarts[-1]
    assert len([line for line in lines if "is measuring" in line]) <= 7


def test_measurement_exception_does_not_skip_other_sensors(drivers):
    app = app_with(["aht21", "scd4x"])
    asyncio.run(app.aconnect_sensors())

    def broken():
        raise OSError("missing device")

    drivers.drivers["aht21"].read_temperature_humidity = broken
    asyncio.run(app.ameasure_once())
    assert app.get_sensor("scd4x").scd40_co2 == 700


def test_publish_cadence_and_disconnected_drop(drivers):
    app = app_with(["scd4x"])
    asyncio.run(app.aconnect_sensors())
    app.modules[0].started_ms = ticks_add(ticks_ms(), -app.modules[0].WARM_UP_MS)
    asyncio.run(app.ameasure_once())
    sent = []

    class Client:
        connected = True

        async def publish(self, topic, payload):
            sent.append((topic, json.loads(payload)))

    module = app.modules[0]
    module.last_publish_ms = ticks_add(ticks_ms(), -61_000)
    # No retained offline queue or timestamp advancement when disconnected.
    before = module.last_publish_ms
    asyncio.run(app.apublish())
    assert module.last_publish_ms == before
    app.async_mqtt = Client()
    asyncio.run(app.apublish())
    asyncio.run(app.apublish())
    assert sent == [("sensors/scd40_bed", {"eCO2": 700, "temp": 23, "humidity": 48})]


def test_sampling_continues_when_publish_stalls_and_cancel_cleans_tasks():
    async def run():
        app = app_with([])
        app.has_mqtt = True
        app.measure_loop_ms = 5
        measured = []
        publishing = asyncio.Event()

        class Module(SensorModule):
            name = "test"

            def measure(self):
                measured.append(True)

            def payloads(self):
                yield "sensors/test", {"value": 1}

        sensor = Module(app)
        sensor.ready = True
        sensor.last_publish_ms = ticks_add(ticks_ms(), -61_000)
        app.modules = [sensor]

        class Client:
            connected = True

            async def publish(self, *args):
                publishing.set()
                await asyncio.Event().wait()

        client = Client()
        app.prepare = lambda: None

        async def connect():
            pass

        async def network():
            app.async_mqtt = client
            try:
                await asyncio.Event().wait()
            finally:
                app.async_mqtt = None

        app.aconnect_sensors = connect
        app.anetwork_loop = network
        baseline = set(asyncio.all_tasks())
        task = asyncio.create_task(app.amain())
        await asyncio.wait_for(publishing.wait(), 1)
        await asyncio.sleep(0.03)
        assert len(measured) >= 3
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert app.async_mqtt is None
        assert set(asyncio.all_tasks()) == baseline

    asyncio.run(run())


def test_raspberry_pi_entry_point_without_micropython_dependencies(monkeypatch):
    from ph4_sense_py.sense_py import SenseiPy

    bus = object()
    busio = ModuleType("busio")
    busio.I2C = lambda scl, sda: bus
    monkeypatch.setitem(sys.modules, "busio", busio)
    app = SenseiPy(config_file="custom.yaml")
    app.load_config_data = lambda: {"sensorId": "pi", "sensors": [], "measure_loop_ms": 25}
    app.prepare()
    assert app.i2c is bus
    assert app.modules == [] and app.measure_loop_ms == 25
    assert not app.has_wifi
    asyncio.run(app.aconnect_wifi())
    assert app.wifi_connected()


def test_raspberry_pi_ignores_wifi_config_section():
    from ph4_sense_py.sense_py import SenseiPy

    app = SenseiPy(config_file="custom.yaml")
    app.has_wifi = True  # as load_config sets it when the config has a `wifi` key
    asyncio.run(app.aconnect_wifi())
    assert app.wifi_connected()


def test_esp32_wifi_yields_and_recovers_after_failed_attempt(monkeypatch):
    import importlib

    machine = ModuleType("machine")
    machine.UART = object
    machine.SoftI2C = lambda **kwargs: SimpleNamespace(start=lambda: None)
    machine.Pin = lambda pin: pin
    network = ModuleType("network")
    network.STA_IF = 0

    class Wifi:
        connected = False
        fail = True
        attempts = 0

        def active(self, value):
            pass

        def isconnected(self):
            return self.connected

        def disconnect(self):
            self.connected = False

        def connect(self, *args):
            self.attempts += 1

        def status(self):
            return -1 if self.fail else 1

        def ifconfig(self):
            return ("192.0.2.1",)

    wifi = Wifi()
    network.WLAN = lambda interface: wifi
    monkeypatch.setitem(sys.modules, "machine", machine)
    monkeypatch.setitem(sys.modules, "network", network)
    sys.modules.pop("ph4_sense.sense_mp", None)
    module = importlib.import_module("ph4_sense.sense_mp")
    app = module.SenseiMp()
    app.print = lambda *args: None
    app.wifi_ssid = "test-network"
    app.wifi_passphrase = ""

    async def run():
        with pytest.raises(OSError):
            await app.aconnect_wifi()
        assert not app.wifi_connected()
        wifi.fail = False
        progressed = []

        async def yielding_sleep(delay):
            await asyncio.sleep(0)
            progressed.append(True)
            wifi.connected = True

        monkeypatch.setattr(module, "sleep_ms", yielding_sleep)
        await app.aconnect_wifi()
        assert progressed and app.wifi_connected() and wifi.attempts == 2
        app.start_bus()
        assert app.i2c is not None

    try:
        asyncio.run(run())
    finally:
        sys.modules.pop("ph4_sense.sense_mp", None)


def test_startup_grace_is_30_seconds_plus_publication_interval(drivers, monkeypatch):
    monkeypatch.setattr("ph4_sense.mods.sensor.ticks_ms", lambda: 0)
    app = app_with(["sgp30"])
    asyncio.run(app.aconnect_sensors())
    asyncio.run(app.ameasure_once())
    sensor = app.modules[0]
    monkeypatch.setattr("ph4_sense.sense.ticks_ms", lambda: 89999)
    assert not app._publish_due(sensor)
    monkeypatch.setattr("ph4_sense.sense.ticks_ms", lambda: 90000)
    assert app._publish_due(sensor)


def test_sensirion_patch_is_reproducible_and_idempotent():
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("sensor_const_patch", root / "tools/patch_sensirion_constants.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # Cases rejected by mpy-cross in the bundled upstream source.
    source = "A = const(3600.0 * 0.75)\nB = const(-0.0065)\nC = const(20)\n"
    patched, count = module.patch(source)
    assert patched == "A = const(2700.0)\nB = -0.0065\nC = const(20)\n"
    assert count == 2
    assert module.patch(patched) == (patched, 0)
    bundled = (root / "ph4_sense/sensirion.py").read_text()
    assert module.patch(bundled) == (bundled, 0)


def test_raspberry_pi_log_lines_are_flushed_and_timestamped(monkeypatch):
    import re

    from ph4_sense_py.sense_py import SenseiPy

    class Out:
        text = pending = ""

        def write(self, data):
            self.pending += data

        def flush(self):
            self.text, self.pending = self.text + self.pending, ""

    out = Out()
    monkeypatch.setattr(sys, "stdout", out)
    SenseiPy(config_file="unused").print("\n - Connecting", "SCD40")
    monkeypatch.undo()
    assert re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d  - Connecting SCD40\n$", out.text)


def test_filter_reaches_a_constant_input():
    from ph4_sense.filters import SensorFilter

    flt = SensorFilter(median_window=5, alpha=0.2)
    for value in [120] * 10 + [0] * 60:
        flt.update(value)
    assert flt.cur == 0  # was 1e-4 and then ever smaller, down to 1e-143 on a real chart
    for _ in range(60):
        flt.update(33)
    assert flt.cur == 33


def test_failing_sensor_is_counted_and_its_last_value_is_not_published_forever(drivers, monkeypatch):
    clock = [0]
    for module in ("ph4_sense.sense", "ph4_sense.mods.sensor"):
        monkeypatch.setattr(module + ".ticks_ms", lambda: clock[0])
    app = app_with(["sgp30", "hdc1080"])
    asyncio.run(app.aconnect_sensors())
    asyncio.run(app.ameasure_once())
    sgp, hdc = app.get_sensor("sgp30"), app.get_sensor("hdc1080")
    clock[0] = 200_000
    assert app._publish_due(sgp)

    def fail():
        raise OSError("I2C")

    drivers.drivers["sgp30"].co2eq_tvoc = fail
    drivers.drivers["hdc1080"] = None
    hdc.hdc1080 = SimpleNamespace()  # no measurements
    for step in range(1, 4):
        clock[0] = 200_000 + step * 50_000
        asyncio.run(app.ameasure_once())
    assert not app._publish_due(sgp)
    assert (app.temp, app.humd) == (None, None)
    assert sgp.health() == {"ok": 0, "reads": 1, "errors": 3, "connects": 1, "silent_s": 350}

    drivers.drivers["sgp30"].co2eq_tvoc = lambda: (450, 0)  # zero is a valid reading
    asyncio.run(app.ameasure_once())
    assert app._publish_due(sgp) and sgp.health()["ok"] == 1


def test_health_is_published_also_for_a_missing_sensor(drivers, monkeypatch):
    sent = []

    class Client:
        connected = True

        async def publish(self, topic, payload):
            sent.append((topic, json.loads(payload)))

    app = app_with(["sgp30", "sgp41"])
    drivers.drivers["sgp41"] = None
    app.reconnect_attempts = 2
    app.reconnect_timeout = 0
    asyncio.run(app.aconnect_sensors())
    app.async_mqtt = Client()
    asyncio.run(app.apublish())
    assert not sent
    app.last_health_ms = ticks_add(ticks_ms(), -300_000)
    asyncio.run(app.apublish())
    health = dict(sent)
    assert set(health) == {"sensors/health_bed/sgp30", "sensors/health_bed/sgp41"}
    assert health["sensors/health_bed/sgp41"]["ok"] == 0
    assert health["sensors/health_bed/sgp41"]["errors"] == 2


def test_hdc1080_bad_readings_are_dropped(drivers):
    app = app_with(["hdc1080"])
    asyncio.run(app.aconnect_sensors())
    hdc = app.modules[0]
    # Seen on real sensors: all zeros = -40 C, all ones = 100 %, a flipped bit = 42.5 C
    for reading in [(27, 40)] * 3 + [(-40, 40), (27.1, 99.998), (42.5, 40), (-40, 99.998), (27, 40.1)]:
        hdc.hdc1080 = SimpleNamespace(measurements=reading)
        asyncio.run(app.ameasure_once())
        assert (app.temp, round(app.humd)) == (27, 40)
    assert (hdc.reads, hdc.errors) == (5, 3)


def test_scd4x_does_not_compensate_while_it_warms_up(drivers):
    app = app_with(["hdc1080", "scd4x"])
    asyncio.run(app.aconnect_sensors())
    asyncio.run(app.ameasure_once())
    assert app.get_temp_humd() == (22, 43)
    scd = app.get_sensor("scd4x")
    scd.started_ms = ticks_add(ticks_ms(), -scd.WARM_UP_MS)
    asyncio.run(app.ameasure_once())
    assert app.get_temp_humd() == (23, 48)
