"""MQTT reconnect behaviour of ph4_metrics; paho and attr are stubbed when missing."""

import dataclasses
import importlib
import os
import re
import subprocess
import sys
import types

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _stub(name, **attrs):
    try:
        importlib.import_module(name)
    except ImportError:
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        sys.modules[name] = mod


_stub("attr", dataclass=dataclasses.dataclass)
_stub("psutil")
_stub("paho")
_stub("paho.mqtt")
_stub(
    "paho.mqtt.client",
    Client=object,
    CallbackAPIVersion=types.SimpleNamespace(VERSION1=1),
    MQTT_ERR_SUCCESS=0,
    error_string=str,
    connack_string=str,
)

sys.path.insert(0, os.path.join(ROOT, "ph4_metrics"))
from ph4_metrics import metrics as metrics_mod  # noqa: E402


class FakeClient:
    def __init__(self):
        self.rc = 0
        self.published = []
        self.subscribed = []

    def publish(self, topic, payload):
        if self.rc == 0:
            self.published.append(topic)
        return types.SimpleNamespace(rc=self.rc)

    def subscribe(self, topic):
        self.subscribed.append(topic)


@pytest.fixture
def collector(monkeypatch):
    monkeypatch.setenv("MQTT_TOPIC", "metrics/test")
    m = metrics_mod.MetricsCollector()
    m.mqtt_client = FakeClient()
    return m


def test_connect_subscribes_and_schedules_discovery(collector):
    c = collector.mqtt_client
    collector.discovery_sent = True
    collector.on_connect(c, None, {}, 0)
    assert set(c.subscribed) == {"metrics/test/sub", "homeassistant/status"}
    assert collector.discovery_sent is False


def test_failed_publish_is_not_logged_as_published(collector, capsys):
    collector.mqtt_client.rc = 4  # MQTT_ERR_NO_CONN
    assert collector.publish() is False
    out = capsys.readouterr().out
    assert "Publish FAILED metrics/test" in out
    assert "Published metrics/test" not in out


def test_main_loop_reconnects_when_loop_reports_lost_connection(collector, monkeypatch):
    class Stop(BaseException):
        pass

    c = collector.mqtt_client
    calls = []
    results = iter([0, 7, 0])  # ok, MQTT_ERR_CONN_LOST, ok

    def loop(timeout):
        try:
            return next(results)
        except StopIteration:
            raise Stop from None

    c.loop = loop
    c.reconnect = lambda: calls.append("reconnect")
    collector.create_mqtt_client = lambda: c
    collector.compute_metrics = lambda: None
    monkeypatch.setattr(metrics_mod.time, "sleep", lambda s: None)
    with pytest.raises(Stop):
        collector.main_loop()
    assert calls == ["reconnect"]


@pytest.fixture
def clock(monkeypatch):
    now = [5000.0]
    monkeypatch.setattr(metrics_mod.time, "monotonic", lambda: now[0])
    return now


def lines(capsys):
    return capsys.readouterr().out.splitlines()


def test_lines_are_timestamped_and_deploy_grep_still_matches(collector, capsys):
    assert collector.publish() is True
    out = lines(capsys)
    assert out and all(re.match(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ", line) for line in out)
    assert any("Published metrics/test: {" in line for line in out), "ph4_metrics/deploy.sh greps for this"


def test_initial_connect_failures_are_throttled_and_recovery_logged(collector, clock, capsys, monkeypatch):
    class Stop(BaseException):
        pass

    def refuse():
        raise ConnectionRefusedError()

    def sleep(seconds):
        clock[0] += seconds
        if clock[0] >= 5000 + 15 * 60:
            raise Stop

    collector.create_mqtt_client = refuse
    monkeypatch.setattr(metrics_mod.time, "sleep", sleep)
    with pytest.raises(Stop):
        collector.main_loop()
    out = lines(capsys)
    assert len(out) == 3, out  # start, first failure, one reminder after 10 minutes
    assert "ConnectionRefusedError()" in out[1] and "attempt 11" in out[2]

    collector.on_connect(collector.mqtt_client, None, {}, 0)
    assert "after 0:15:00 of failures, 15 connect attempts" in lines(capsys)[0]


def test_publish_failure_is_logged_once_then_periodically(collector, clock, capsys):
    collector.mqtt_client.rc = 4
    for _ in range(10):
        collector.publish_msg("metrics/test", "{}")
        clock[0] += 60
    assert len(lines(capsys)) == 1

    collector.mqtt_client.rc = 0
    collector.publish_msg("metrics/test", "{}")
    assert "Publishing works again after 0:10:00, 10 publishes failed" in lines(capsys)[0]


def test_silent_ssd_sensor_is_reported_and_recovery_logged(collector, clock, capsys, monkeypatch):
    outcome = [None]

    def run(cmd, **kwargs):
        if outcome[0] is None:
            raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])
        return types.SimpleNamespace(returncode=0, stdout=outcome[0], stderr="")

    monkeypatch.setattr(metrics_mod.subprocess, "run", run)
    for _ in range(59):
        assert collector.read_ssd_temp() is None
        clock[0] += 60
    out = lines(capsys)
    assert len(out) == 1 and "No value from SSD temperature: nvme did not finish in 10 s" in out[0]

    outcome[0] = '{"temperature": 313.15}'
    assert collector.read_ssd_temp() == pytest.approx(40.0)
    assert "SSD temperature works again after 0:59:00" in lines(capsys)[0]


def test_missing_temperature_file_is_reported(collector, clock, capsys, tmp_path):
    fname = tmp_path / "temp"
    assert collector.read_temp(str(fname)) is None
    assert "no such file" in lines(capsys)[0]
    fname.write_text("42000\n")
    assert collector.read_temp(str(fname)) == 42.0
    assert "works again" in lines(capsys)[0]
