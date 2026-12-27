"""Bark detection and alerts of ph4_bark on synthetic audio."""

import asyncio
import types

import pytest

np = pytest.importorskip("numpy")
signal = pytest.importorskip("scipy.signal")

from .test_bark_mqtt import bark_mod  # noqa: E402

SR = 44100
HOP = 512 / SR


def noise(seconds=5.0, level=1e-3):
    return np.random.default_rng(1).normal(0, level, int(seconds * SR))


def tone(audio, at, duration=0.12, base=800, amplitude=0.9):
    """Adds a bark-like sound: harmonics with a fast attack and a decay"""
    t = np.arange(int(duration * 2 * SR)) / SR
    wave = sum(np.sin(2 * np.pi * base * k * t) / k**2 for k in (1, 2, 3))
    envelope = np.minimum(t / 0.01, 1) * np.exp(-np.maximum(t - duration * 0.6, 0) / 0.03)
    start = int(at * SR)
    audio[start : start + len(t)] += amplitude * wave * envelope
    return audio


def run(audio, detector=None):
    detector = detector or bark_mod.BarkDetector()
    frequencies, _, spectrum = signal.stft(audio, fs=SR, nperseg=1024)
    return detector.process(frequencies, np.abs(spectrum) ** 2, HOP)


def test_counts_single_barks():
    audio = noise()
    for at in (0.5, 1.0, 2.5, 4.0):
        tone(audio, at)
    events = run(audio)
    assert [round(e.time, 1) for e in events] == pytest.approx([0.5, 1.0, 2.5, 4.0], abs=0.15)
    assert all(e.above > 30 for e in events)


@pytest.mark.parametrize(
    "audio",
    [
        noise(),
        np.zeros(5 * SR),
        tone(noise(), 1, base=150),  # low thump
        tone(noise(), 1, base=5000),  # squeak
        tone(noise(), 1, duration=1.5),  # long tone
        tone(noise(), 1, amplitude=0.001),  # too quiet
        tone(noise(), 1, amplitude=0.4),  # shape of a bark, level of the loudest false alarm at home
    ],
    ids=["noise", "digital silence", "low", "high", "long", "quiet", "indoor"],
)
def test_ignores_other_sounds(audio):
    assert run(audio) == []


def barks(*times):
    return [bark_mod.BarkEvent(t, -20.0, 40.0) for t in times]


def test_episode_sends_one_start_and_one_summary():
    alert = bark_mod.BarkAlert(count=3, window=30, quiet=120)
    assert alert.update(barks(1, 2), 5) == []
    start = alert.update(barks(6), 10)
    assert len(start) == 1 and start[0].log.startswith("Dog is barking: 3 barks in 0:00:05, loudest -20 dB")
    assert "<b>The dog is barking!</b>" in start[0].html and "3 barks in 5 s" in start[0].html
    assert alert.update(barks(20, 40, 41), 45) == []
    assert alert.update([], 160) == []
    end = alert.update([], 165)
    assert len(end) == 1 and "Barking stopped: 6 barks in 0:00:40" in end[0].log
    assert "<b>Quiet again</b>" in end[0].html and "<b>6 barks</b> in 40 s" in end[0].html
    assert "\n" not in start[0].log + end[0].log, "one line in the service log"
    assert len(alert.finished) == 1
    assert alert.update([], 300) == []


def test_rare_barks_do_not_alert():
    alert = bark_mod.BarkAlert(count=3, window=30)
    for t in range(0, 600, 20):
        assert alert.update(barks(t), t + 5) == []


def howl(audio, at, duration, base=600, glide=0.15, amplitude=0.3):
    """Adds a tone with harmonics, whose pitch goes up and down once"""
    t = np.arange(int(duration * SR)) / SR
    phase = 2 * np.pi * np.cumsum(base * (1 + glide * np.sin(np.pi * t / duration))) / SR
    start = int(at * SR)
    audio[start : start + len(t)] += amplitude * sum(np.sin(k * phase) / k**2 for k in (1, 2, 3))
    return audio


def run_howl(audio):
    """In 5 s chunks without their first 0.05 s, as the service does it"""
    detector, events = bark_mod.HowlDetector(), []
    for start in range(0, len(audio), 5 * SR):
        frequencies, _, spectrum = signal.stft(audio[start + int(0.05 * SR) : start + 5 * SR], fs=SR, nperseg=1024)
        events += detector.process(frequencies, np.abs(spectrum) ** 2, HOP, start / SR)
    return events


def test_howl_inside_a_chunk():
    (event,) = run_howl(howl(noise(), 1, 2))
    assert event.time == pytest.approx(1, abs=0.1) and event.duration == pytest.approx(2, abs=0.1)
    assert event.pitch == pytest.approx(660, abs=40)


def test_howl_over_two_chunks_is_one_howl():
    (event,) = run_howl(howl(noise(15), 3, 4))
    assert event.time == pytest.approx(3, abs=0.1) and event.duration == pytest.approx(4, abs=0.15)


@pytest.mark.parametrize(
    "audio",
    [
        noise(),
        np.zeros(5 * SR),
        howl(noise(), 1, 3, glide=0),  # beep, motor
        howl(noise(), 1, 0.6),  # word
        howl(noise(), 1, 3, amplitude=0.003),  # far away
        tone(tone(noise(), 1), 2),  # barks
    ],
    ids=["noise", "digital silence", "steady", "short", "quiet", "barks"],
)
def test_other_sounds_are_not_howls(audio):
    assert run_howl(audio) == []


def test_howl_is_not_a_bark():
    assert run(howl(noise(), 1, 2, amplitude=0.9)) == []


class FakeBot:
    def __init__(self):
        self.sent = []

    def notify(self, text):
        self.sent.append(text)


def test_chunk_is_detected_and_sent(monkeypatch):
    monkeypatch.setenv("MQTT_TOPIC", "bark/test")
    b = bark_mod.Bark()
    b.bot = FakeBot()
    audio = noise()
    for at in (0.5, 1.5, 2.5):
        tone(audio, at)
    frequencies, times, spectrum = signal.stft(audio, fs=SR, nperseg=1024)
    metrics = {"frequencies": frequencies, "power": np.abs(spectrum) ** 2, "times": times}
    assert len(b.detect_barks(metrics)) == 3
    assert b.howl_seconds == 0
    assert set(metrics) == {"times"}, "the spectrum must not be kept for a minute"
    assert len(b.bot.sent) == 1
    assert "Barking now" in b.status_text() and "500-2000 Hz" in b.status_text() and "3 barks in 2 s" in b.status_text()
    assert "No barking" in b.log_text()
    b.alert.update([], 500)
    assert "3 barks in 2 s" in b.log_text() and "Quiet" in b.status_text()


def test_howl_is_recorded_without_an_alert(monkeypatch):
    monkeypatch.setenv("MQTT_TOPIC", "bark/test")
    b = bark_mod.Bark()
    b.bot = FakeBot()
    frequencies, times, spectrum = signal.stft(howl(noise(), 1, 2), fs=SR, nperseg=1024)
    assert b.detect_barks({"frequencies": frequencies, "power": np.abs(spectrum) ** 2, "times": times}) == []
    assert b.howl_seconds == pytest.approx(2, abs=0.1)
    assert b.bot.sent == [] and "Last howls" in b.status_text()


def test_barking_state_is_published_on_change(monkeypatch):
    monkeypatch.setenv("MQTT_TOPIC", "bark/test")
    b, sent = bark_mod.Bark(), []
    ok = True
    b.publish_msg = lambda topic, message, retain=False: sent.append((topic, message, retain)) or ok
    b.maybe_publish_barking()
    b.maybe_publish_barking()
    b.alert.update(barks(1, 2, 3), 5)
    ok = False  # not delivered, has to be sent again
    b.maybe_publish_barking()
    ok = True
    b.maybe_publish_barking()
    b.maybe_publish_barking()
    b.alert.update([], 200)
    b.maybe_publish_barking()
    assert sent == [("bark/test/barking", state, True) for state in ("OFF", "ON", "ON", "OFF")]


@pytest.mark.parametrize(
    "seconds, text", [(0.4, "0 s"), (59.6, "1 min"), (130, "2 min 10 s"), (3600, "1 h"), (3900, "1 h 5 min")]
)
def test_nice_duration(seconds, text):
    assert bark_mod.nice_duration(seconds) == text


def test_episode_times():
    start = bark_mod.time.mktime((2026, 12, 27, 14, 2, 0, 0, 0, -1))
    episode = bark_mod.Episode(start, start + 310, 23, -3.0, 45.0)
    assert episode.when() == "14:02 – 14:07" and episode.when(date=True) == "27.12. 14:02 – 14:07"
    assert episode._replace(end=start + 5).when() == "14:02"


def test_bot_is_optional(monkeypatch):
    monkeypatch.delenv("BOT_APIKEY", raising=False)
    assert bark_mod.BarkBot.create(str, str) is None


def test_bot_sends_unless_muted(monkeypatch):
    tbot = pytest.importorskip("ph4monitlib.tbot")
    if not hasattr(tbot.TelegramBot, "start_with_retry"):
        pytest.skip("ph4_bark needs a newer ph4monitlib (TelegramBot.start_with_retry)")
    monkeypatch.setenv("BOT_APIKEY", "1:test")
    monkeypatch.setenv("BOT_USER_IDS", "11, 12")
    monkeypatch.setenv("BOT_CHAT_IDS", "11")
    bot = bark_mod.BarkBot(lambda: "status", lambda: "log")
    assert bot.telegram.allowed_userids == [11, 12]
    sent = []

    async def send_message(chat_id, text, **kwargs):
        sent.append((chat_id, text, kwargs.get("parse_mode")))

    # No network: the bot is ready, only its sending is replaced
    async def ready():
        bot.telegram.bot_app = types.SimpleNamespace(bot=types.SimpleNamespace(send_message=send_message))

    bot.start = ready
    from threading import Thread

    Thread(target=bot.run, daemon=True).start()
    bot.notify("one")
    bot.mute.mute("10m")
    bot.notify("two")
    asyncio.run_coroutine_threadsafe(asyncio.sleep(0.1), bot.loop).result(5)
    bot.loop.call_soon_threadsafe(bot.loop.stop)
    assert sent == [(11, "one", "HTML")]
