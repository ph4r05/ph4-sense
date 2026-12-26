"""Bounded MQTT 3.1.1 stream transport for CPython and MicroPython.

QoS 0 telemetry, QoS 0/1 inbound commands, clean sessions. There is no offline
queue and no automatic retry inside a publish; the application owns reconnects.
"""

from ph4_sense.adapters import ticks_diff, ticks_ms
from ph4_sense.async_support import asyncio


def _string(value):
    data = value.encode() if isinstance(value, str) else value
    if len(data) > 65535:
        raise ValueError("MQTT string too long")
    return bytes((len(data) >> 8, len(data) & 255)) + data


class AsyncMqttClient:
    def __init__(self, host, port, client_id, callback, keepalive=60, max_packet=2048, accept_retained=True):
        self.host = host
        self.port = port
        self.client_id = client_id
        self.callback = callback
        self.keepalive = keepalive
        self.max_packet = max_packet
        self.accept_retained = accept_retained
        self.reader = self.writer = None
        self.connected = False
        self.error = None
        self.lock = asyncio.Lock()
        self.last_tx = ticks_ms()
        self.ping_sent = None

    async def _send(self, kind, body=b""):
        size = len(body)
        if size > self.max_packet:
            raise ValueError("MQTT packet exceeds configured limit")
        header = bytearray((kind,))
        while True:
            digit = size & 127
            size >>= 7
            header.append(digit | (128 if size else 0))
            if not size:
                break
        async with self.lock:
            self.writer.write(header)
            self.writer.write(body)
            await self.writer.drain()
            self.last_tx = ticks_ms()

    async def _packet(self):
        kind = (await self.reader.readexactly(1))[0]
        size = 0
        shift = 0
        for _ in range(4):
            digit = (await self.reader.readexactly(1))[0]
            size |= (digit & 127) << shift
            if size > self.max_packet:
                raise ValueError("MQTT packet exceeds configured limit")
            if not digit & 128:
                return kind, await self.reader.readexactly(size)
            shift += 7
        raise ValueError("Invalid MQTT remaining length")

    async def connect(self, topic, username=None, password=None):
        self.reader, self.writer = await asyncio.open_connection(self.host, self.port)
        flags = 2  # clean session
        payload = _string(self.client_id)
        if username is not None:
            flags |= 128
            payload += _string(username)
        if password is not None:
            if username is None:
                raise ValueError("MQTT password requires username")
            flags |= 64
            payload += _string(password)
        await self._send(
            0x10, b"\x00\x04MQTT\x04" + bytes((flags, self.keepalive >> 8, self.keepalive & 255)) + payload
        )
        kind, body = await self._packet()
        if kind != 0x20 or body != b"\x00\x00":
            raise OSError("MQTT connection refused")
        if topic:
            await self._send(0x82, b"\x00\x01" + _string(topic) + b"\x00")
            kind, body = await self._packet()
            if kind != 0x90 or body != b"\x00\x01\x00":
                raise OSError("MQTT subscription refused")
        self.connected = True

    async def publish(self, topic, payload):
        if not self.connected:
            raise OSError("MQTT disconnected")
        if isinstance(payload, str):
            payload = payload.encode()
        await self._send(0x30, _string(topic) + payload)

    async def read_loop(self):
        try:
            while self.connected:
                kind, body = await self._packet()
                if kind == 0xD0 and not body:
                    self.ping_sent = None
                elif kind >> 4 == 3:
                    qos = (kind >> 1) & 3
                    if qos > 1 or len(body) < 2:
                        raise ValueError("Unsupported MQTT publish")
                    end = 2 + ((body[0] << 8) | body[1])
                    if end == 2 or end + (2 if qos else 0) > len(body):
                        raise ValueError("Invalid MQTT topic")
                    topic = body[2:end]
                    packet_id = body[end : end + 2] if qos else None
                    payload = body[end + 2 :] if qos else body[end:]
                    try:
                        if self.accept_retained or not kind & 1:
                            self.callback(topic, payload)
                    except Exception:
                        # Application callbacks must not kill the reader or leak payloads.
                        pass
                    if qos:
                        await self._send(0x40, packet_id)
                else:
                    raise ValueError("Unexpected MQTT packet")
        except Exception as exc:
            self.error = str(exc)
            self.connected = False

    async def maintain(self):
        now = ticks_ms()
        if self.ping_sent is not None:
            if ticks_diff(now, self.ping_sent) >= self.keepalive * 1000:
                raise OSError("MQTT ping timed out")
        elif ticks_diff(now, self.last_tx) >= self.keepalive * 500:
            self.ping_sent = now
            # drain() yields: a fast broker may answer before _send returns.
            await self._send(0xC0)

    async def close(self):
        self.connected = False
        if self.writer is not None:
            self.writer.close()
            try:
                await self.writer.wait_closed()
            except OSError:
                pass
        self.reader = self.writer = None
