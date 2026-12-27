import asyncio
import json
import logging
import os
import queue
import socket
import time
import traceback
from collections import deque
from datetime import timedelta
from queue import Queue
from threading import Thread
from typing import List, NamedTuple, Optional, Union

import librosa
import numpy as np
import paho.mqtt.client as mqtt  # paho-mqtt
import sounddevice as sd
from scipy.signal import find_peaks, stft


def log(*args):
    # The service log is a plain file, nothing else adds the time.
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *args, flush=True)


class Outage:
    """Log throttle for a lasting failure: each kind is logged at once, then every `repeat` seconds."""

    def __init__(self, repeat: float = 600):
        self.repeat = repeat
        self.since: Optional[float] = None
        self.logged: dict = {}

    def fail(self, kind: str, msg: str):
        now = time.monotonic()
        if self.since is None:
            self.since = now
        if kind not in self.logged or now - self.logged[kind] >= self.repeat:
            self.logged[kind] = now
            lasting = int(now - self.since)
            log(f"{msg}, failing for {timedelta(seconds=lasting)}" if lasting else msg)

    def end(self) -> Optional[str]:
        """Ends the failure, returns how long it lasted, None if there was none."""
        if self.since is None:
            return None
        lasted = str(timedelta(seconds=int(time.monotonic() - self.since)))
        self.since, self.logged = None, {}
        return lasted


def get_hostname():
    return socket.gethostname()


def str2bool(value: Union[None, bool, str]) -> bool:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.lower() in ("yes", "true", "t", "1")
    return False


class BarkEvent(NamedTuple):
    time: float  # audio clock, seconds
    level: float  # dB in the bark band, relative to full scale
    above: float  # dB above the background


class BarkDetector:
    """Finds single barks: short, loud peaks with most of the energy in the bark band.

    The one-minute averages published for HA cannot show this, a 0.15 s bark is only 0.25 % of the averaged time.
    The level is what separates a bark from other sounds, it depends on the microphone. See README, Calibration.
    """

    REFERENCE = (100, 11000)  # Hz, the band energy is compared to this range
    HISTORY = 12  # chunks for the background level, 1 minute
    PROMINENCE = 10  # dB, a dip between two barks
    MIN_DISTANCE = 0.09  # s

    def __init__(self, band=(500, 2000), snr=15.0, min_level=-10.0, share=0.75, min_duration=0.05, max_duration=0.5):
        self.band = band  # Hz
        self.snr = snr  # dB above the background
        self.min_level = min_level  # dB, quieter sounds are ignored
        self.share = share  # part of the energy which has to be in the band
        self.min_duration = min_duration  # s, time within 10 dB of the peak
        self.max_duration = max_duration
        self.history: deque = deque(maxlen=self.HISTORY)
        self.background = 0.0
        self.peak = 0.0  # loudest moment of the last chunk, bark or not

    @classmethod
    def from_env(cls) -> "BarkDetector":
        low, high = os.getenv("BARK_BAND", "500-2000").split("-")
        return cls(
            band=(float(low), float(high)),
            snr=float(os.getenv("BARK_SNR_DB", "15")),
            min_level=float(os.getenv("BARK_MIN_DB", "-10")),
            share=float(os.getenv("BARK_SHARE", "0.75")),
        )

    def process(self, frequencies, power, hop: float, clock: float = 0.0) -> List[BarkEvent]:
        """power: |STFT|^2 of one chunk [frequency, time], hop: seconds between frames, clock: start of the chunk"""

        def energy(low, high):
            return power[(frequencies >= low) & (frequencies < high)].sum(axis=0)

        band, total = energy(*self.band), energy(*self.REFERENCE)
        level = 10 * np.log10(band + 1e-12)
        self.history.append(level)
        self.background = float(np.percentile(np.concatenate(self.history), 20))
        self.peak = float(level.max())
        threshold = max(self.background + self.snr, self.min_level)

        # Padded, so that a peak on the edge of the chunk counts too
        padded = np.concatenate(([-120.0], level, [-120.0]))
        distance = max(1, round(self.MIN_DISTANCE / hop))
        peaks, _ = find_peaks(padded, height=threshold, prominence=self.PROMINENCE, distance=distance)

        events = []
        for peak in peaks - 1:
            start = end = peak
            while start > 0 and level[start - 1] >= level[peak] - 10:
                start -= 1
            while end < len(level) - 1 and level[end + 1] >= level[peak] - 10:
                end += 1
            duration = (end - start + 1) * hop
            share = band[start : end + 1].sum() / (total[start : end + 1].sum() + 1e-15)
            if self.min_duration <= duration <= self.max_duration and share >= self.share:
                peak_level = float(level[peak])
                events.append(BarkEvent(clock + float(peak) * hop, peak_level, peak_level - self.background))
        return events


class HowlEvent(NamedTuple):
    time: float  # audio clock of the start, seconds
    duration: float  # s
    pitch: float  # Hz, median
    level: float  # dB, the loudest moment, relative to full scale


class HowlDetector:
    """Finds howls: one steady tone with harmonics, at least a second long, whose pitch glides.

    BarkDetector rejects them on purpose, they are too long. Here the shape does the work, not the level: speech changes
    its pitch and breaks up sooner, a beep or a humming motor does not move at all. Sirens and long sung notes still pass.
    A howl can be longer than a chunk, so the open one is kept between the calls. See README, Howling.
    """

    REFERENCE = (100, 11000)  # Hz, the energy of the tone is compared to this range
    PITCH = (350, 1800)  # Hz, a small dog
    SHARE = 0.5  # part of the energy in the tone and its 2nd and 3rd harmonic
    MAX_JUMP = 0.12  # relative change of the pitch between two frames
    MAX_GAP = 0.12  # s without the tone inside one howl
    COVERAGE = 0.85  # part of the frames which have the tone
    MIN_GLIDE = 0.05  # relative range of the pitch in the whole howl

    def __init__(self, min_level=-30.0, min_duration=1.0):
        self.min_level = min_level  # dB
        self.min_duration = min_duration  # s
        self.frames: list = []  # (time, log of the pitch, level) of the open tone

    @classmethod
    def from_env(cls) -> "HowlDetector":
        return cls(
            min_level=float(os.getenv("BARK_HOWL_MIN_DB", "-30")),
            min_duration=float(os.getenv("BARK_HOWL_MIN_S", "1")),
        )

    def process(self, frequencies, power, hop: float, clock: float = 0.0) -> List[HowlEvent]:
        """The same arguments as BarkDetector.process(). A howl is returned when it has ended."""
        columns = np.arange(power.shape[1])
        candidates = np.where((frequencies >= self.PITCH[0]) & (frequencies < self.PITCH[1]))[0]
        peak = candidates[0] + power[candidates].argmax(axis=0)
        total = power[(frequencies >= self.REFERENCE[0]) & (frequencies < self.REFERENCE[1])].sum(axis=0) + 1e-15
        tone = sum(
            power[np.minimum(harmonic * peak + i, len(frequencies) - 1), columns]
            for harmonic in (1, 2, 3)
            for i in (-1, 0, 1)
        )
        level = 10 * np.log10(total)

        # The pitch between two frequency bins: top of a parabola through the peak and its neighbors
        below, top, over = (np.log(power[peak + i, columns] + 1e-15) for i in (-1, 0, 1))
        curve = below - 2 * top + over
        shift = np.where(curve < 0, (below - over) / (2 * np.minimum(curve, -1e-12)), 0)
        pitch = np.log((peak + np.clip(shift, -0.5, 0.5)) * frequencies[1])

        events = []
        for i in np.where((tone / total >= self.SHARE) & (level >= self.min_level))[0]:
            at = clock + float(i) * hop
            if self.frames:
                last_at, last_pitch, _ = self.frames[-1]
                steps = max(1.0, (at - last_at) / hop / 2)
                if at - last_at > self.MAX_GAP or abs(pitch[i] - last_pitch) > self.MAX_JUMP * steps:
                    events += self.close(hop)
            self.frames.append((at, float(pitch[i]), float(level[i])))
        if self.frames and clock + len(columns) * hop - self.frames[-1][0] > self.MAX_GAP:
            events += self.close(hop)
        return events

    def close(self, hop: float) -> List[HowlEvent]:
        frames, self.frames = self.frames, []
        duration = frames[-1][0] - frames[0][0] + hop
        if duration < self.min_duration or len(frames) * hop < self.COVERAGE * duration:
            return []
        low, middle, high = np.percentile([f[1] for f in frames], [5, 50, 95])
        if high - low < self.MIN_GLIDE:
            return []
        return [HowlEvent(frames[0][0], duration, float(np.exp(middle)), max(f[2] for f in frames))]


def nice_duration(seconds: float) -> str:
    """5 s, 2 min 10 s, 1 h 5 min"""
    minutes, sec = divmod(max(0, round(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} h {minutes} min" if minutes else f"{hours} h"
    if minutes:
        return f"{minutes} min {sec} s" if sec else f"{minutes} min"
    return f"{sec} s"


def nice_count(barks: int) -> str:
    return "1 bark" if barks == 1 else f"{barks} barks"


class Episode(NamedTuple):
    """Barking without a longer pause. The times are wall clock."""

    start: float
    end: float
    barks: int
    level: float  # dB, the loudest bark
    above: float  # dB, the same bark above the background

    @property
    def lasted(self) -> float:
        return self.end - self.start

    def log_line(self) -> str:
        return (
            f"{self.barks} barks in {timedelta(seconds=round(self.lasted))}, "
            f"loudest {self.level:.0f} dB ({self.above:.0f} dB above the background)"
        )

    def when(self, date: bool = False) -> str:
        start, end = time.localtime(self.start), time.localtime(self.end)
        first, last = time.strftime("%H:%M", start), time.strftime("%H:%M", end)
        day = time.strftime("%d.%m. ", start) if date else ""
        return day + (first if first == last else f"{first} – {last}")


class AlertMessage(NamedTuple):
    log: str  # one plain line for the service log
    html: str  # for Telegram


class BarkAlert:
    """Turns barks into messages: one when barking starts, one with a summary when it ends."""

    def __init__(self, count: int = 3, window: float = 30, quiet: float = 120):
        self.count = count  # barks in the window which start an episode
        self.window = window  # s
        self.quiet = quiet  # s without a bark which end the episode
        self.recent: deque = deque()
        self.episode: List[BarkEvent] = []
        self.wall_offset = 0.0  # wall clock - audio clock
        self.finished: deque = deque(maxlen=20)  # Episode

    @classmethod
    def from_env(cls) -> "BarkAlert":
        return cls(
            count=int(os.getenv("BARK_ALERT_COUNT", "3")),
            window=float(os.getenv("BARK_ALERT_WINDOW", "30")),
            quiet=float(os.getenv("BARK_ALERT_QUIET", "120")),
        )

    def update(self, events: List[BarkEvent], clock: float) -> List[AlertMessage]:
        """clock: end of the processed audio. Audio time, so a backlog in the queue does not look like fast barking."""
        self.wall_offset = time.time() - clock
        messages = []
        for event in events:
            if self.episode:
                self.episode.append(event)
                continue
            self.recent.append(event)
            while event.time - self.recent[0].time > self.window:
                self.recent.popleft()
            if len(self.recent) >= self.count:
                self.episode = list(self.recent)
                self.recent.clear()
                messages.append(self.start_message(self.summary()))
        if self.episode and clock - self.episode[-1].time >= self.quiet:
            summary = self.summary()
            self.finished.append(summary)
            self.episode = []
            messages.append(self.end_message(summary))
        return messages

    def summary(self) -> Episode:
        loudest = max(self.episode, key=lambda e: e.level)
        return Episode(
            start=self.wall_offset + self.episode[0].time,
            end=self.wall_offset + self.episode[-1].time,
            barks=len(self.episode),
            level=loudest.level,
            above=loudest.above,
        )

    @staticmethod
    def start_message(e: Episode) -> AlertMessage:
        html = (
            "🐶 <b>The dog is barking!</b>\n\n"
            f"🐾 {nice_count(e.barks)} in {nice_duration(e.lasted)}\n"
            f"🔊 {e.above:.0f} dB louder than the room\n"
            f"🕐 since {time.strftime('%H:%M:%S', time.localtime(e.start))}"
        )
        return AlertMessage(f"Dog is barking: {e.log_line()}", html)

    @staticmethod
    def end_message(e: Episode) -> AlertMessage:
        html = (
            "😴 <b>Quiet again</b>\n\n"
            f"🐾 <b>{nice_count(e.barks)}</b> in {nice_duration(e.lasted)}\n"
            f"🔊 up to {e.above:.0f} dB louder than the room\n"
            f"🕐 {e.when()}"
        )
        return AlertMessage(f"Barking stopped: {e.log_line()}", html)


class BarkBot:
    """Telegram bot in its own thread. Same library and commands as upsMonit and connmon use."""

    def __init__(self, status_fnc, log_fnc):
        # Imported here, the daemon works also without the bot and its library
        from ph4monitlib.mute import Mute
        from ph4monitlib.tbot import TelegramBot

        def ids(name):
            return [int(x) for x in os.getenv(name, "").replace(",", " ").split()]

        self.status_fnc = status_fnc
        self.log_fnc = log_fnc
        self.mute = Mute()
        self.telegram = TelegramBot(os.getenv("BOT_APIKEY"), timeout=15)
        self.telegram.allowed_userids = ids("BOT_USER_IDS")
        self.telegram.allowed_usernames = os.getenv("BOT_USERNAMES", "").replace(",", " ").split()
        self.telegram.registered_chat_ids_set = set(ids("BOT_CHAT_IDS"))
        self.loop = asyncio.new_event_loop()

    @classmethod
    def create(cls, status_fnc, log_fnc) -> Optional["BarkBot"]:
        """Returns None if the bot is not configured or cannot run, metrics have to work anyway."""
        if not os.getenv("BOT_APIKEY"):
            log("Telegram bot is not configured (BOT_APIKEY), no bark alerts")
            return None
        try:
            bot = cls(status_fnc, log_fnc)
        except Exception as e:
            log(f"Telegram bot cannot start, no bark alerts: {e!r}")
            return None
        # httpx logs each request URL at INFO, and the Telegram URL contains the bot token
        logging.getLogger("httpx").setLevel(logging.WARNING)
        Thread(target=bot.run, daemon=True).start()
        return bot

    def run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.create_task(self.telegram.start_with_retry(self.start))
        self.loop.run_forever()

    async def start(self):
        from telegram.ext import CommandHandler

        self.telegram.init_bot()
        self.telegram.add_help_commands(
            [
                "/status - barks and sound levels now",
                "/log - latest barking",
                "/mute_tel <time> - mute bark alerts, e.g. for 30s, 10m, 2h or 1d",
                "/unmute_tel - unmute bark alerts",
            ]
        )
        for name in ("status", "log", "mute_tel", "unmute_tel"):
            self.telegram.add_handler(CommandHandler(name, getattr(self, f"cmd_{name}")))
        await self.telegram.start_bot_async()
        log("Telegram bot started")

    async def cmd_status(self, update, context):
        async with self.telegram.handler_helper("status", update, context) as hlp:
            if hlp.auth_ok:
                muted = "\n\n🔕 Alerts are muted" if self.mute.is_muted() else ""
                await self.reply_html(update, self.status_fnc() + muted)

    async def cmd_log(self, update, context):
        async with self.telegram.handler_helper("log", update, context) as hlp:
            if hlp.auth_ok:
                await self.reply_html(update, self.log_fnc())

    async def cmd_mute_tel(self, update, context):
        async with self.telegram.handler_helper("mute_tel", update, context) as hlp:
            if hlp.auth_ok:
                await hlp.cmd_mute(self.mute, "bark alerts")

    async def cmd_unmute_tel(self, update, context):
        async with self.telegram.handler_helper("unmute_tel", update, context) as hlp:
            if hlp.auth_ok:
                self.mute.unmute()
                await hlp.reply_msg("OK: unmuted bark alerts")

    async def reply_html(self, update, html: str):
        await self.telegram.send_message(update.effective_chat.id, html, parse_mode="HTML")

    async def send_html(self, html: str):
        for chat_id in list(self.telegram.registered_chat_ids_set):
            await self.telegram.send_message(chat_id, html, parse_mode="HTML")

    def notify(self, html: str):
        """Can be called from any thread, does not wait for the delivery."""
        if self.mute.is_muted():
            return

        def done(future):
            if future.exception():
                log(f"Telegram message was not sent: {future.exception()!r}")

        asyncio.run_coroutine_threadsafe(self.send_html(html), self.loop).add_done_callback(done)


class Bark:
    BIRTH_TOPIC = "homeassistant/status"
    # HA recommends a short delay after its birth message before re-sending discovery/state,
    # so it has finished subscribing to the discovery topics.
    REDISCOVERY_DELAY = 3.0

    def __init__(self):
        self.mqtt_client = None
        self.mqtt_broker = os.getenv("MQTT_BROKER", "localhost")
        self.mqtt_port = 1883
        self.mqtt_topic_recv = self.build_mqtt_topic()
        self.mqtt_topic_sub = self.mqtt_topic_recv + "/sub"
        self.mqtt_topic_avail = self.mqtt_topic_recv + "/status"
        self.mqtt_topic_barking = self.mqtt_topic_recv + "/barking"

        # Parameters
        self.sampling_rate = 44100  # 22050  # Hz
        self.strip_duration = 0.05  # Duration to strip from the beginning in seconds
        self.frame_length = 2048
        self.hop_length = 512
        self.n_mels = 128  # Number of Mel bands
        self.bands = [0, 500, 1000, 2000, 4000, 8000]  # Hz
        mel_bands_spec = [0, 20, 40, 60, 80, 100, 128]
        self.mel_bands = [(mel_bands_spec[i], mel_bands_spec[i + 1]) for i in range(len(mel_bands_spec) - 1)]
        self.aggregation_type = "mean"  # Can be 'mean' or 'max'
        self.chunk_duration = 5  # Duration of each audio chunk in seconds
        self.queue_size = 300  # Maximum number of chunks to store in the queue
        self.discovery_due_at: Optional[float] = None  # when to (re)send discovery; None = not pending
        self.last_payload: Optional[dict] = None  # re-published after HA restart, state topic is not retained
        self.add_host_suffix = str2bool(os.getenv("ADD_HOST_SUFFIX", "0"))
        self.mqtt_outage = Outage()
        self.connect_attempts = 0  # during the current outage
        self.publish_outage = Outage()
        self.publish_failures = 0
        self.audio_outage = Outage()
        self.metrics_outage = Outage()
        self.queue_outage = Outage()
        self.last_chunk_at = 0.0  # monotonic
        self.silent_chunks = 0  # all-zero chunks in a row
        self.last_metrics_at = 0.0  # monotonic
        self.started_at = 0.0  # monotonic, start of the audio threads

        self.detector = BarkDetector.from_env()
        self.howl_detector = HowlDetector.from_env()
        self.alert = BarkAlert.from_env()
        self.bot: Optional[BarkBot] = None
        self.audio_clock = 0.0  # seconds of the processed audio
        self.last_events: deque = deque(maxlen=5)  # (wall time, bark)
        self.last_howls: deque = deque(maxlen=5)  # (wall time, howl)
        self.howl_seconds = 0.0  # howls which ended in the current minute
        self.published_barking: Optional[bool] = None  # None: has to be published

    @classmethod
    def build_mqtt_topic(cls) -> str:
        return os.getenv("MQTT_TOPIC", f"bark/{get_hostname()}")

    @classmethod
    def topic_normalize(cls, topic: str) -> str:
        return topic.replace("/", "_").replace("-", "_").replace(".", "_").replace(" ", "_").lower()

    def create_mqtt_client(self):
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, self.mqtt_topic_recv)
        client.on_message = self.mqtt_callback
        client.on_connect = self.on_connect
        client.on_disconnect = self.on_disconnect
        # Broker marks us offline if the daemon dies; HA shows the entities as unavailable.
        client.will_set(self.mqtt_topic_avail, "offline", retain=True)
        client.connect(self.mqtt_broker, self.mqtt_port, keepalive=60)
        return client

    def on_connect(self, client, userdata, flags, rc):
        if rc != 0:
            self.mqtt_outage.fail("refused", f"MQTT broker refused the connection: {mqtt.connack_string(rc)} ({rc=})")
            return
        lasted = self.mqtt_outage.end()
        after = f" after {lasted} of failures, {self.connect_attempts} connect attempts" if lasted else ""
        log(f"MQTT connected to {self.mqtt_broker}:{self.mqtt_port}{after}")
        self.connect_attempts = 0
        # Subscriptions do not survive a reconnect to a restarted broker, so (re)subscribe here.
        client.subscribe(self.mqtt_topic_sub)
        client.subscribe(self.BIRTH_TOPIC)
        client.publish(self.mqtt_topic_avail, "online", retain=True)
        self.published_barking = None
        self.schedule_discovery(0)

    def on_disconnect(self, client, userdata, rc):
        msg = f"MQTT disconnected: {mqtt.error_string(rc)} (rc={int(rc)})"
        if rc == 0:
            log(msg)
        else:
            self.mqtt_outage.fail("disconnected", msg)

    def mqtt_callback(self, client, userdata, message, *args, **kwargs):
        topic = message.topic
        payload = message.payload.decode()
        log(f"Received MQTT message: {client=}, {userdata=}, {message=}, {topic=}, {payload=}")
        if topic == self.BIRTH_TOPIC and payload.strip() == "online":
            # HA (re)started: re-announce entities and push the last state, so HA does not wait
            # for the next aggregation window (~60 s) to show values.
            self.schedule_discovery(self.REDISCOVERY_DELAY)

    def schedule_discovery(self, delay: float):
        self.discovery_due_at = time.time() + delay

    def maybe_send_discovery(self):
        if self.discovery_due_at is None or time.time() < self.discovery_due_at:
            return
        self.discovery_due_at = None
        self.send_auto_discovery(self.mqtt_topic_recv)
        if self.last_payload is not None:
            self.publish_msg(self.mqtt_topic_recv, json.dumps(self.last_payload))

    def maybe_publish_barking(self):
        """ON from the start of an episode to its end, at once and not with the metrics every minute."""
        barking = bool(self.alert.episode)
        if barking != self.published_barking:
            # Retained: HA gets it after its restart too
            if self.publish_msg(self.mqtt_topic_barking, "ON" if barking else "OFF", retain=True):
                self.published_barking = barking

    def reconnect(self, reason):
        self.connect_attempts += 1
        attempt = f"attempt {self.connect_attempts}"
        self.mqtt_outage.fail("lost", f"MQTT connection lost ({reason}), reconnecting, {attempt}")
        try:
            self.mqtt_client.reconnect()  # on_connect re-subscribes and re-sends discovery
        except Exception as e:
            self.mqtt_outage.fail(f"reconnect {type(e).__name__}", f"MQTT reconnect failed: {e!r}, {attempt}")
            time.sleep(5)

    def publish_msg(self, topic: str, message: str, retain: bool = False) -> bool:
        # paho reports a dead connection only through the return code, it does not raise.
        info = self.mqtt_client.publish(topic, message, retain=retain)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            self.publish_failures += 1
            reason = f"{mqtt.error_string(info.rc)} ({self.publish_failures} failed publishes)"
            # A state topic is logged on its own, not hidden behind a failed discovery message.
            kind = "discovery" if topic.startswith("homeassistant/") else topic
            self.publish_outage.fail(kind, f"Publish FAILED {topic}: {reason}")
            return False
        lasted = self.publish_outage.end()
        if lasted:
            log(f"Publishing works again after {lasted}, {self.publish_failures} publishes failed")
            self.publish_failures = 0
        log(f"Published {topic}:", message)
        return True

    def publish_payload(self, topic: str, payload: dict) -> bool:
        self.maybe_send_discovery()
        self.last_payload = payload
        return self.publish_msg(topic, json.dumps(payload))

    def send_auto_discovery(self, topic: str):
        # Published fields descriptors
        desc = (
            [
                ("RMS", "rms"),
                ("ZC", "zero_crossings"),
                ("Count", "bark_count"),
                ("Peak", "bark_peak"),
                ("Background", "bark_background"),
                ("Howling", "howl_seconds"),
            ]
            + [(f"MFCC {i}", f"mfccs[{i}]") for i in range(0, 13)]
            + [(f"MelB {i}", f"mel_band_energies[{i}]") for i in range(0, 6)]
            + [(f"Fband {i+1}", f"band_energies_timed[{i}]") for i in range(0, 5)]
        )

        suffix = f" {get_hostname()}" if self.add_host_suffix else ""
        device = {
            "identifiers": [get_hostname()],
            "name": get_hostname(),
            "manufacturer": "PH4",
            "model": "Bark",
        }
        for key, value in desc:
            unique_id = f"{self.topic_normalize(topic)}_{self.topic_normalize(key)}"
            discovery_topic = f"homeassistant/sensor/{unique_id}/config"
            unit = {"bark_count": "barks", "howl_seconds": "s"}.get(value, "db")

            discovery_payload = {
                "name": f"Bark {key}{suffix}",
                "state_topic": topic,
                "unit_of_measurement": unit,
                "value_template": "{{ value_json.%s }}" % value,
                "json_attributes_topic": topic,
                "availability_topic": self.mqtt_topic_avail,
                "unique_id": unique_id,
                "device": device,
            }
            # Retained, so HA also picks the entities up after a restart even if the birth message is missed.
            self.publish_msg(discovery_topic, json.dumps(discovery_payload), retain=True)

        unique_id = f"{self.topic_normalize(topic)}_barking"
        barking_payload = {
            "name": f"Barking{suffix}",
            "state_topic": self.mqtt_topic_barking,
            "device_class": "sound",
            "availability_topic": self.mqtt_topic_avail,
            "unique_id": unique_id,
            "device": device,
        }
        self.publish_msg(f"homeassistant/binary_sensor/{unique_id}/config", json.dumps(barking_payload), retain=True)

    def publish(self, metrics):
        # Convert numpy arrays to lists and numpy types to native Python types for JSON serialization
        def convert_metrics(value):
            if isinstance(value, np.ndarray):
                return value.tolist()
            elif isinstance(value, (np.float32, np.float64, np.int32, np.int64)):
                return value.item()
            elif isinstance(value, list):
                return [convert_metrics(item) for item in value]
            elif isinstance(value, dict):
                return {k: convert_metrics(v) for k, v in value.items()}
            else:
                return value

        metrics_serializable = convert_metrics(metrics)
        return self.publish_payload(
            self.mqtt_topic_recv,
            metrics_serializable,
        )

    def compute_metrics(self, audio):
        # Strip the first 0.2 seconds from the recording
        strip_samples = int(self.strip_duration * self.sampling_rate)
        audio = audio[strip_samples:]

        # Compute loudness (RMS energy)
        rms = librosa.feature.rms(y=audio, frame_length=self.frame_length, hop_length=self.hop_length)[0]

        # Compute zero-crossing rate
        zero_crossings = librosa.feature.zero_crossing_rate(
            y=audio, frame_length=self.frame_length, hop_length=self.hop_length
        )[0]

        # Compute MFCCs
        mfccs = librosa.feature.mfcc(y=audio, sr=self.sampling_rate, n_mfcc=13, hop_length=self.hop_length)

        # Compute mel spectrogram
        mel_spectrogram = librosa.feature.melspectrogram(
            y=audio, sr=self.sampling_rate, hop_length=self.hop_length, n_mels=self.n_mels
        )

        # Compute the energy for each mel band as a function of time
        mel_band_energies = []
        for band in self.mel_bands:
            band_energy = np.sum(mel_spectrogram[band[0] : band[1], :], axis=0)
            mel_band_energies.append(band_energy)

        # Compute Short-Time Fourier Transform (STFT)
        frequencies, times, Zxx = stft(audio, fs=self.sampling_rate, nperseg=1024)

        # Compute the energy for each frequency band as a function of time
        band_energies_timed = []
        for i in range(len(self.bands) - 1):
            band_indices = np.where((frequencies >= self.bands[i]) & (frequencies < self.bands[i + 1]))[0]
            band_energy2 = np.sum(np.abs(Zxx[band_indices, :]) ** 2, axis=0)
            band_energies_timed.append(band_energy2)

        return {
            "rms": rms,
            "zero_crossings": zero_crossings,
            "mfccs": mfccs,
            "mel_band_energies": mel_band_energies,
            "band_energies_timed": band_energies_timed,
            "times": times,
            "frequencies": frequencies,
            "power": np.abs(Zxx) ** 2,
        }

    def detect_barks(self, metrics) -> List[BarkEvent]:
        """Removes the spectrum from the metrics of one chunk, looks for barks in it and sends the alerts."""
        frequencies, power, times = metrics.pop("frequencies"), metrics.pop("power"), metrics["times"]
        hop = float(times[1] - times[0])
        events = self.detector.process(frequencies, power, hop, self.audio_clock)
        howls = self.howl_detector.process(frequencies, power, hop, self.audio_clock)
        self.audio_clock += self.chunk_duration
        for event in events:
            log(f"Bark: {event.level:.1f} dB, {event.above:.1f} dB above the background")
            self.last_events.append((time.time(), event))
        for howl in howls:
            log(f"Howl: {howl.duration:.1f} s, {howl.pitch:.0f} Hz, {howl.level:.1f} dB")
            self.last_howls.append((time.time(), howl))
            self.howl_seconds += howl.duration
        for message in self.alert.update(events, self.audio_clock):
            log(message.log)
            if self.bot:
                self.bot.notify(message.html)
        return events

    def status_text(self) -> str:
        """Telegram HTML"""
        d = self.detector
        if self.alert.episode:
            e = self.alert.summary()
            lines = ["🐶 <b>Barking now</b>", f"🐾 {nice_count(e.barks)} in {nice_duration(e.lasted)}"]
        else:
            lines = ["😴 <b>Quiet, no barking</b>"]
        lines += [
            "",
            f"🎚 <b>Sound level</b> ({d.band[0]:g}-{d.band[1]:g} Hz)",
            f"• loudest in the last {self.chunk_duration} s: {d.peak:.0f} dB",
            f"• background: {d.background:.0f} dB",
            f"• counts as a bark from: {max(d.background + d.snr, d.min_level):.0f} dB",
        ]
        if self.last_events:
            lines += ["", "🕐 <b>Last barks</b>"]
            lines += [
                f"• {time.strftime('%d.%m. %H:%M:%S', time.localtime(t))}, {e.level:.0f} dB"
                for t, e in reversed(self.last_events)
            ]
        if self.last_howls:
            lines += ["", "🌙 <b>Last howls</b> (experimental, no alerts)"]
            lines += [
                f"• {time.strftime('%d.%m. %H:%M:%S', time.localtime(t))}, {h.duration:.1f} s, {h.pitch:.0f} Hz"
                for t, h in reversed(self.last_howls)
            ]
        return "\n".join(lines)

    def log_text(self) -> str:
        """Telegram HTML"""
        if not self.alert.finished:
            return "😴 <b>No barking</b> since the service started"
        lines = ["📋 <b>Latest barking</b>, newest first", ""]
        lines += [
            f"• <b>{e.when(date=True)}</b>, {nice_count(e.barks)} in {nice_duration(e.lasted)}"
            for e in reversed(self.alert.finished)
        ]
        return "\n".join(lines)

    def aggregate_metrics(self, metrics_list, aggregation_type):
        aggregated_metrics = {
            "rms": [],
            "zero_crossings": [],
            "mfccs": None,
            "mel_band_energies": [],
            "band_energies_timed": [],
        }

        for metrics in metrics_list:
            for key in aggregated_metrics.keys():
                if key == "mfccs":
                    if aggregated_metrics[key] is None:
                        aggregated_metrics[key] = metrics[key]
                    else:
                        aggregated_metrics[key] = np.hstack((aggregated_metrics[key], metrics[key]))
                else:
                    aggregated_metrics[key].append(metrics[key])

        for key, value in aggregated_metrics.items():
            if key == "mfccs":
                if aggregation_type == "mean":
                    aggregated_metrics[key] = np.mean(aggregated_metrics[key], axis=1)
                else:
                    aggregated_metrics[key] = np.max(aggregated_metrics[key], axis=1)
            else:
                if isinstance(value[0], list):
                    aggregated_metrics[key] = [
                        np.mean(v) if aggregation_type == "mean" else np.max(v) for v in zip(*value)
                    ]
                else:
                    if key == "rms" or key == "zero_crossings":
                        aggregated_metrics[key] = np.mean(value) if aggregation_type == "mean" else np.max(value)
                    else:
                        aggregated_metrics[key] = (
                            np.mean(value, axis=0) if aggregation_type == "mean" else np.max(value, axis=0)
                        )

        return aggregated_metrics

    def audio_capture_thread(self, audio_queue, duration, sampling_rate):
        while True:
            audio = sd.rec(int(duration * sampling_rate), samplerate=sampling_rate, channels=1, dtype="float32")
            sd.wait()
            audio = audio.flatten()
            self.silent_chunks = 0 if audio.any() else self.silent_chunks + 1
            self.last_chunk_at = time.monotonic()
            if audio_queue.qsize() < self.queue_size:
                audio_queue.put(audio)
                # A queue hovering around its limit is still one failure, wait until it really drains.
                lasted = self.queue_outage.end() if audio_queue.qsize() <= self.queue_size // 2 else None
                if lasted:
                    log(f"Audio queue has drained after {lasted}")
            else:
                self.queue_outage.fail("full", f"Audio queue full ({self.queue_size} chunks), dropping audio")
                time.sleep(duration)

    def publisher_thread(self, audio_queue, publish_queue):
        exp_list_size = 60 // self.chunk_duration

        while True:
            metrics_list = []
            bark_count, bark_peak = 0, -120.0

            tstart = time.time()
            tcomp = 0
            while len(metrics_list) < exp_list_size:
                if not audio_queue.empty():
                    audio = audio_queue.get()

                    tmet_stat = time.time()
                    metrics = self.compute_metrics(audio)
                    bark_count += len(self.detect_barks(metrics))
                    bark_peak = max(bark_peak, self.detector.peak)
                    metrics_list.append(metrics)
                    tcomp += time.time() - tmet_stat
                else:
                    time.sleep(0.01)

            time_total = time.time() - tstart
            aggregated_metrics = self.aggregate_metrics(metrics_list, self.aggregation_type)
            aggregated_metrics["bark_count"] = bark_count
            aggregated_metrics["bark_peak"] = bark_peak
            aggregated_metrics["bark_background"] = self.detector.background
            aggregated_metrics["howl_seconds"], self.howl_seconds = round(self.howl_seconds, 1), 0.0
            publish_queue.put(aggregated_metrics)
            self.last_metrics_at = time.monotonic()
            log(f"Audio aggregated, qsize: {audio_queue.qsize()}, est: {time_total}, comp: {tcomp}")

    def run_thread(self, name: str, target, *args):
        try:
            target(*args)
        except Exception as e:
            log(f"Thread {name} died: {e!r}")
            for line in traceback.format_exc().splitlines():
                log(line)

    def check_audio(self, capture_thread: Thread, publish_thread: Thread):
        """Reports an audio pipeline which delivers nothing; the main loop would not notice it otherwise.
        Raises when a thread died, a restart of the service is the only way to get it back."""
        now = time.monotonic()
        chunk_age = now - self.last_chunk_at
        if not capture_thread.is_alive():
            self.audio_outage.fail("dead", "Audio capture thread is dead")
        elif chunk_age > 60:
            self.audio_outage.fail("stalled", f"No audio captured for {int(chunk_age)} s")
        elif self.silent_chunks * self.chunk_duration >= 60:  # some microphones gate short silence to zeros
            self.audio_outage.fail("silent", "Captured audio is all zeros, check the microphone")
        else:
            lasted = self.audio_outage.end()
            if lasted:
                log(f"Audio capture works again after {lasted}")

        metrics_age = now - self.last_metrics_at
        if not publish_thread.is_alive():
            self.metrics_outage.fail("dead", "Audio processing thread is dead")
        elif metrics_age > 180:
            self.metrics_outage.fail("stalled", f"No audio metrics computed for {int(metrics_age)} s")
        else:
            lasted = self.metrics_outage.end()
            if lasted:
                log(f"Audio metrics are computed again after {lasted}")

        # Run for at least a minute, so that an unplugged microphone does not cause a restart every few seconds.
        if not (capture_thread.is_alive() and publish_thread.is_alive()) and now - self.started_at >= 60:
            raise RuntimeError("audio thread is dead, exiting to be restarted by systemd")

    def main_loop(self):
        log(
            f"Starting Ph4bark, {self.mqtt_broker=}, {self.mqtt_port=}, {self.mqtt_topic_recv=}, {self.mqtt_topic_sub=}"
            f", client_id={self.mqtt_topic_recv}, {self.add_host_suffix=}, {self.sampling_rate=}, pid={os.getpid()}"
        )
        try:
            log(f"Audio input device: {sd.query_devices(kind='input')['name']}")
        except Exception as e:
            log(f"Cannot query the audio input device: {e!r}")
        self.bot = BarkBot.create(self.status_text, self.log_text)
        while True:
            try:
                self.mqtt_client = self.create_mqtt_client()
                break
            except Exception as e:
                self.connect_attempts += 1
                msg = f"MQTT connect to {self.mqtt_broker}:{self.mqtt_port} failed: {e!r}"
                self.mqtt_outage.fail(type(e).__name__, f"{msg}, attempt {self.connect_attempts}, retrying every 60 s")
                time.sleep(60)

        audio_queue = Queue(maxsize=self.queue_size)
        publish_queue = Queue(maxsize=10)
        self.started_at = self.last_chunk_at = self.last_metrics_at = time.monotonic()
        capture_thread = Thread(
            target=self.run_thread,
            args=("capture", self.audio_capture_thread, audio_queue, self.chunk_duration, self.sampling_rate),
        )
        capture_thread.daemon = True
        capture_thread.start()

        publish_thread = Thread(
            target=self.run_thread, args=("processing", self.publisher_thread, audio_queue, publish_queue)
        )
        publish_thread.daemon = True
        publish_thread.start()

        while True:
            tstart = time.time()
            while time.time() - tstart < 60:
                try:
                    rc = self.mqtt_client.loop(timeout=1.0)  # Process network events
                    if rc != mqtt.MQTT_ERR_SUCCESS:
                        self.reconnect(mqtt.error_string(rc))
                except Exception as e:
                    self.mqtt_outage.fail(f"loop {type(e).__name__}", f"Error in MQTT loop: {e!r}")
                    self.reconnect(repr(e))

                self.maybe_send_discovery()
                self.maybe_publish_barking()
                self.check_audio(capture_thread, publish_thread)

                while not publish_queue.empty():
                    try:
                        metrics = publish_queue.get(block=False)
                        if self.publish(metrics):
                            log(f"Publish message sent, queue size: {publish_queue.qsize()}")
                    except queue.Empty:
                        continue
                    except Exception as e:
                        self.publish_outage.fail(type(e).__name__, f"Error while publishing message: {e!r}")
                time.sleep(0.0001)  # Yield to allow other tasks to run


if __name__ == "__main__":
    bark = Bark()
    try:
        bark.main_loop()
    except Exception as e:
        log(f"Ph4bark crashed: {e!r}")
        traceback.print_exc()
        os._exit(1)  # skips the PortAudio cleanup, which could hang on a broken audio device
