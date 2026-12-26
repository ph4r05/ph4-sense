"""MQTT discovery/availability behaviour of ph4_bark, without audio or broker.

Heavy audio deps (librosa, sounddevice, scipy, numpy) and paho are stubbed when missing,
so this runs anywhere; the MQTT client is a recording fake.
"""

import importlib
import json
import os
import sys
import types

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def _stub(name, **attrs):
    if name in sys.modules:
        return
    try:
        importlib.import_module(name)
        return
    except ImportError:
        pass
    mod = types.ModuleType(name)
    mod.__dict__.update(attrs)
    sys.modules[name] = mod


for _n in ("librosa", "sounddevice", "numpy", "scipy"):
    _stub(_n)
_stub("scipy.signal", stft=None)
_stub("paho")
_stub("paho.mqtt")
_stub(
    "paho.mqtt.client",
    Client=object,
    CallbackAPIVersion=types.SimpleNamespace(VERSION1=1),
    MQTT_ERR_SUCCESS=0,
    error_string=str,
)

sys.path.insert(0, os.path.join(ROOT, "ph4_bark"))
from ph4_bark import bark as bark_mod  # noqa: E402


class FakeClient:
    def __init__(self):
        self.published = []  # (topic, payload, retain)
        self.subscribed = []
        self.rc = 0  # result code returned by publish()

    def publish(self, topic, payload, retain=False):
        if self.rc == 0:
            self.published.append((topic, payload, retain))
        return types.SimpleNamespace(rc=self.rc)

    def subscribe(self, topic):
        self.subscribed.append(topic)

    def topics(self, prefix):
        return [p for p in self.published if p[0].startswith(prefix)]


class Msg:
    def __init__(self, topic, payload):
        self.topic, self.payload = topic, payload.encode()


@pytest.fixture
def env(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(bark_mod.time, "time", lambda: now[0])
    monkeypatch.setenv("MQTT_TOPIC", "bark/test")
    b = bark_mod.Bark()
    b.mqtt_client = FakeClient()
    return b, b.mqtt_client, now


def test_connect_subscribes_announces_and_discovers(env):
    b, c, _ = env
    b.on_connect(c, None, {}, 0)
    assert set(c.subscribed) == {"bark/test/sub", "homeassistant/status"}
    assert ("bark/test/status", "online", True) in c.published

    b.maybe_send_discovery()
    disc = c.topics("homeassistant/sensor/")
    assert disc, "discovery not sent after connect"
    assert all(retain for _, _, retain in disc)
    cfg = json.loads(disc[0][1])
    assert cfg["availability_topic"] == "bark/test/status"
    assert cfg["state_topic"] == "bark/test"


def test_failed_connect_does_nothing(env):
    b, c, _ = env
    b.on_connect(c, None, {}, 5)
    assert not c.subscribed and not c.published


def test_ha_birth_resends_discovery_and_last_state_after_delay(env):
    b, c, now = env
    b.on_connect(c, None, {}, 0)
    b.publish_payload("bark/test", {"rms": -42.0})
    c.published.clear()

    b.mqtt_callback(c, None, Msg("homeassistant/status", "online"))
    b.maybe_send_discovery()
    assert not c.published, "must wait REDISCOVERY_DELAY after HA birth"

    now[0] += b.REDISCOVERY_DELAY
    b.maybe_send_discovery()
    assert c.topics("homeassistant/sensor/")
    assert ("bark/test", json.dumps({"rms": -42.0}), False) in c.published

    c.published.clear()
    b.maybe_send_discovery()
    assert not c.published, "discovery must be sent once per trigger"


def test_ha_offline_is_ignored(env):
    b, c, now = env
    b.mqtt_callback(c, None, Msg("homeassistant/status", "offline"))
    now[0] += 60
    b.maybe_send_discovery()
    assert not c.published


def test_regular_publish_does_not_repeat_discovery(env):
    b, c, _ = env
    b.on_connect(c, None, {}, 0)
    b.publish_payload("bark/test", {"rms": 1})
    n_disc = len(c.topics("homeassistant/sensor/"))
    b.publish_payload("bark/test", {"rms": 2})
    assert len(c.topics("homeassistant/sensor/")) == n_disc


def test_failed_publish_is_reported_and_state_resent_after_reconnect(env, capsys):
    b, c, _ = env
    b.on_connect(c, None, {}, 0)
    b.maybe_send_discovery()
    c.published.clear()
    capsys.readouterr()

    c.rc = 4  # MQTT_ERR_NO_CONN
    assert b.publish_payload("bark/test", {"rms": 7}) is False
    out = capsys.readouterr().out
    assert "Publish FAILED bark/test" in out
    assert "Published bark/test" not in out

    c.rc = 0
    b.on_connect(c, None, {}, 0)
    b.maybe_send_discovery()
    assert ("bark/test", json.dumps({"rms": 7}), False) in c.published


def test_main_loop_reconnects_when_loop_reports_lost_connection(env, monkeypatch):
    b, c, _ = env

    class Stop(BaseException):
        pass

    calls = []
    results = iter([0, 7, 0])  # ok, MQTT_ERR_CONN_LOST, ok

    def loop(timeout):
        try:
            return next(results)
        except StopIteration:
            raise Stop from None

    c.loop = loop
    c.reconnect = lambda: calls.append("reconnect")
    b.create_mqtt_client = lambda: c
    b.audio_capture_thread = b.publisher_thread = lambda *a: None
    monkeypatch.setattr(bark_mod.time, "sleep", lambda s: None)
    with pytest.raises(Stop):
        b.main_loop()
    assert calls == ["reconnect"]
