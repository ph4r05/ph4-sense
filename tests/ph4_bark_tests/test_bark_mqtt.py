"""MQTT discovery/availability behaviour of ph4_bark, without audio or broker.

Heavy audio deps (librosa, sounddevice, scipy, numpy) and paho are stubbed when missing,
so this runs anywhere; the MQTT client is a recording fake.
"""

import importlib
import json
import os
import re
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
_stub("scipy.signal", stft=None, find_peaks=None)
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


@pytest.fixture
def clock(monkeypatch):
    now = [5000.0]
    monkeypatch.setattr(bark_mod.time, "monotonic", lambda: now[0])
    return now


def lines(capsys):
    return capsys.readouterr().out.splitlines()


STAMP = r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d "


def test_lines_are_timestamped_and_deploy_grep_still_matches(env, capsys):
    b, c, _ = env
    b.on_connect(c, None, {}, 0)
    b.publish_payload("bark/test", {"rms": 1})
    out = lines(capsys)
    assert out and all(re.match(STAMP, line) for line in out)
    assert any("Published bark/test: {" in line for line in out), "ph4_bark/deploy.sh greps for this"


def test_broker_outage_is_throttled_and_recovery_logged(env, clock, capsys, monkeypatch):
    b, c, _ = env

    def refuse():
        raise ConnectionRefusedError()

    c.reconnect = refuse
    monkeypatch.setattr(bark_mod.time, "sleep", lambda s: None)
    b.on_disconnect(c, None, 7)
    for _ in range(100):  # 500 s
        b.reconnect("lost")
        clock[0] += 5
    out = lines(capsys)
    assert len(out) == 3, out
    assert "MQTT disconnected" in out[0] and "ConnectionRefusedError()" in out[2]

    clock[0] += 100
    b.reconnect("lost")
    out = lines(capsys)
    assert len(out) == 2 and "attempt 101" in out[0] and "failing for 0:10:00" in out[0]

    b.on_connect(c, None, {}, 0)
    out = lines(capsys)
    assert "MQTT connected to localhost:1883 after 0:10:00 of failures, 101 connect attempts" in out[0]
    b.on_connect(c, None, {}, 0)
    assert "failures" not in lines(capsys)[0]


def test_publish_failure_is_logged_once_then_periodically(env, clock, capsys):
    b, c, _ = env
    c.rc = 4
    for _ in range(10):
        b.publish_msg("bark/test", "{}")
        clock[0] += 60
    assert len(lines(capsys)) == 1
    b.publish_msg("bark/test", "{}")
    assert "(11 failed publishes), failing for 0:10:00" in lines(capsys)[0]

    c.rc = 0
    b.publish_msg("bark/test", "{}")
    assert "Publishing works again after 0:10:00, 11 publishes failed" in lines(capsys)[0]


class AliveThread:
    alive = True

    def is_alive(self):
        return self.alive


def test_silent_or_stalled_audio_is_reported(env, clock, capsys):
    b, _, _ = env
    capture, processing = AliveThread(), AliveThread()
    b.last_chunk_at = b.last_metrics_at = clock[0]
    b.check_audio(capture, processing)
    assert not lines(capsys)

    b.silent_chunks = 11
    b.check_audio(capture, processing)
    assert not lines(capsys), "a short digital silence is not a fault"
    b.silent_chunks = 12
    b.check_audio(capture, processing)
    b.check_audio(capture, processing)
    out = lines(capsys)
    assert len(out) == 1 and "all zeros" in out[0]

    b.silent_chunks = 0
    clock[0] += 200
    b.check_audio(capture, processing)
    out = lines(capsys)
    assert "No audio captured for 200 s" in out[0] and "No audio metrics computed" in out[1]

    b.last_chunk_at = b.last_metrics_at = clock[0]
    b.check_audio(capture, processing)
    out = lines(capsys)
    assert "Audio capture works again" in out[0] and "computed again" in out[1]


@pytest.mark.parametrize("dead", ["capture", "processing"])
def test_dead_thread_ends_the_service_but_not_in_the_first_minute(env, clock, capsys, dead):
    b, _, _ = env
    threads = {"capture": AliveThread(), "processing": AliveThread()}
    threads[dead].alive = False
    b.started_at = b.last_chunk_at = b.last_metrics_at = clock[0]
    b.check_audio(*threads.values())
    clock[0] += 59
    b.check_audio(*threads.values())
    out = lines(capsys)
    assert len(out) == 1 and f"Audio {dead} thread is dead" in out[0]
    clock[0] += 1
    with pytest.raises(RuntimeError):
        b.check_audio(*threads.values())


def test_queue_hovering_at_its_limit_does_not_flood_the_log(env, clock, capsys, monkeypatch):
    b, _, _ = env

    class Stop(BaseException):
        pass

    class Audio:
        def flatten(self):
            return self

        def any(self):
            return True

    sizes = [300, 299, 300, 299, 300, 100]

    class FakeQueue:
        def qsize(self):
            return sizes[0]

        def put(self, item):
            pass

    chunks = iter(range(len(sizes)))

    def wait():
        if next(chunks, None) is None:
            raise Stop
        if clock[0] > 5000:
            sizes.pop(0)
        clock[0] += 5

    monkeypatch.setattr(bark_mod.sd, "rec", lambda *a, **kw: Audio(), raising=False)
    monkeypatch.setattr(bark_mod.sd, "wait", wait, raising=False)
    monkeypatch.setattr(bark_mod.time, "sleep", lambda s: None)
    with pytest.raises(Stop):
        b.audio_capture_thread(FakeQueue(), 5, 44100)
    out = lines(capsys)
    assert len(out) == 2 and "Audio queue full" in out[0] and "has drained after 0:00:25" in out[1], out


def test_thread_death_is_logged_with_cause(env, capsys):
    b, _, _ = env

    def boom():
        raise OSError("device unplugged")

    b.run_thread("capture", boom)
    out = lines(capsys)
    assert "Thread capture died: OSError('device unplugged')" in out[0]
    assert all(re.match(STAMP, line) for line in out) and any("Traceback" in line for line in out)
