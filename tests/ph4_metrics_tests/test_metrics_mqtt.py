"""MQTT reconnect behaviour of ph4_metrics; paho and attr are stubbed when missing."""

import dataclasses
import importlib
import os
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
