"""Exercise actual MQTT wire frames over a fragmented in-memory byte stream."""

import asyncio

import pytest

from ph4_sense.async_mqtt import AsyncMqttClient


class Wire:
    def __init__(self):
        self.reader = asyncio.StreamReader()
        self.sent = []
        self.pending = bytearray()
        self.closed = False

    async def open(self, host, port):
        return self.reader, self

    def write(self, data):
        self.pending.extend(data)

    async def drain(self):
        self.sent.append(bytes(self.pending))
        self.pending.clear()
        await asyncio.sleep(0)

    def reply(self, data):
        # Fragment even the length/header fields to exercise readexactly semantics.
        for byte in data:
            self.reader.feed_data(bytes((byte,)))

    def close(self):
        self.closed = True
        self.reader.feed_eof()

    async def wait_closed(self):
        pass


def test_connect_subscribe_publish_qos1_command_ping_and_close(monkeypatch):
    async def run():
        wire = Wire()
        monkeypatch.setattr(asyncio, "open_connection", wire.open)
        received = []
        client = AsyncMqttClient("broker", 1883, "test", lambda t, p: received.append((t, p)))
        wire.reply(b"\x20\x02\x00\x00\x90\x03\x00\x01\x00")
        await client.connect("cmd")
        assert wire.sent == [
            b"\x10\x10\x00\x04MQTT\x04\x02\x00\x3c\x00\x04test",
            b"\x82\x08\x00\x01\x00\x03cmd\x00",
        ]
        await client.publish("data", '{"x":1}')
        assert wire.sent[-1] == b'\x30\x0d\x00\x04data{"x":1}'
        reader = asyncio.create_task(client.read_loop())
        # QoS1 command, packet identifier 7, with a duplicate delivery flag.
        wire.reply(b"\x3a\x09\x00\x03cmd\x00\x07on")
        for _ in range(6):
            await asyncio.sleep(0)
        assert received == [(b"cmd", b"on")]
        assert wire.sent[-1] == b"\x40\x02\x00\x07"
        client.last_tx -= 31_000
        await client.maintain()
        assert wire.sent[-1] == b"\xc0\x00"
        assert client.ping_sent is not None
        wire.reply(b"\xd0\x00")
        await asyncio.sleep(0)
        assert client.ping_sent is None
        await client.close()
        await reader
        assert wire.closed
        assert not client.connected

    asyncio.run(run())


@pytest.mark.parametrize("reply", [b"\x20\x02\x00\x05", b"\x20\x02\x01\x00"])
def test_rejected_or_invalid_clean_session_connack(monkeypatch, reply):
    async def run():
        wire = Wire()
        monkeypatch.setattr(asyncio, "open_connection", wire.open)
        client = AsyncMqttClient("broker", 1883, "test", None)
        wire.reply(reply)
        with pytest.raises(OSError):
            await client.connect(None)
        await client.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "frame",
    [
        b"\x30\x80\x80\x80\x80",  # malformed remaining length
        b"\x30\x81\x01",  # oversized body: reject before allocating/reading it
        b"\x30\x03\x00\x05x",  # topic extends past packet
        b"\x34\x02\x00\x00",  # unsupported QoS2
    ],
)
def test_bad_packets_stop_reader_without_unbounded_allocation(monkeypatch, frame):
    async def run():
        wire = Wire()
        monkeypatch.setattr(asyncio, "open_connection", wire.open)
        client = AsyncMqttClient("broker", 1883, "test", lambda *a: None, max_packet=64)
        wire.reply(b"\x20\x02\x00\x00")
        await client.connect(None)
        wire.reply(frame)
        await asyncio.wait_for(client.read_loop(), 0.1)
        assert not client.connected
        assert client.error
        await client.close()

    asyncio.run(run())


def test_half_open_broker_times_out_without_blocking_other_tasks(monkeypatch):
    async def run():
        wire = Wire()
        monkeypatch.setattr(asyncio, "open_connection", wire.open)
        client = AsyncMqttClient("broker", 1883, "test", None)
        progressed = []

        async def heartbeat():
            await asyncio.sleep(0)
            progressed.append(True)

        task = asyncio.create_task(heartbeat())
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(client.connect(None), 0.01)
        await task
        await client.close()
        assert progressed and wire.closed

    asyncio.run(run())


def test_ping_timeout(monkeypatch):
    async def run():
        client = AsyncMqttClient("broker", 1883, "test", None, keepalive=2)
        client.ping_sent = 100
        monkeypatch.setattr("ph4_sense.async_mqtt.ticks_ms", lambda: 2100)
        with pytest.raises(OSError, match="ping timed out"):
            await client.maintain()

    asyncio.run(run())


def test_authenticated_connect_and_outgoing_size_limit(monkeypatch):
    async def run():
        wire = Wire()
        monkeypatch.setattr(asyncio, "open_connection", wire.open)
        client = AsyncMqttClient("broker", 1883, "test", None, max_packet=64)
        wire.reply(b"\x20\x02\x00\x00")
        await client.connect(None, "user", "secret")
        assert wire.sent[0] == (b"\x10\x1e\x00\x04MQTT\x04\xc2\x00\x3c" b"\x00\x04test\x00\x04user\x00\x06secret")
        with pytest.raises(ValueError, match="limit"):
            await client.publish("data", "x" * 65)
        await client.close()

    asyncio.run(run())


def test_network_supervisor_reconnects_and_cancellation_closes_streams(monkeypatch):
    from ph4_sense.async_support import sleep_ms as real_sleep
    from ph4_sense.sense import Sensei

    async def run():
        wires = []

        async def open_connection(host, port):
            wire = Wire()
            wire.reply(b"\x20\x02\x00\x00\x90\x03\x00\x01\x00")
            wires.append(wire)
            return wire.reader, wire

        async def fast_sleep(delay):
            await real_sleep(min(delay, 1))

        monkeypatch.setattr(asyncio, "open_connection", open_connection)
        monkeypatch.setattr("ph4_sense.async_support.sleep_ms", fast_sleep)
        app = Sensei(is_esp32=False, has_wifi=False)
        app.print = lambda *args: None
        app.mqtt_broker = "test-broker"
        baseline = set(asyncio.all_tasks())
        task = asyncio.create_task(app.anetwork_loop())

        async def wait_connected(count):
            while len(wires) < count or app.async_mqtt is None:
                await asyncio.sleep(0)

        await asyncio.wait_for(wait_connected(1), 0.2)
        # The broker drops its TCP session, triggering a fresh CONNECT/SUBSCRIBE.
        wires[0].reader.feed_eof()
        await asyncio.wait_for(wait_connected(2), 0.2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert all(w.closed for w in wires)
        assert app.async_mqtt is None
        assert set(asyncio.all_tasks()) == baseline

    asyncio.run(run())


def test_immediate_ping_response_during_drain_is_not_lost(monkeypatch):
    async def run():
        wire = Wire()
        monkeypatch.setattr(asyncio, "open_connection", wire.open)
        client = AsyncMqttClient("broker", 1883, "test", lambda *args: None)
        wire.reply(b"\x20\x02\x00\x00")
        await client.connect(None)
        reader = asyncio.create_task(client.read_loop())
        original_drain = wire.drain

        async def fast_reply():
            wire.reply(b"\xd0\x00")
            await original_drain()

        wire.drain = fast_reply
        client.last_tx -= 31000
        await client.maintain()
        assert client.ping_sent is None
        await client.close()
        await reader

    asyncio.run(run())
