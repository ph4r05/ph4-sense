"""Plant watering on an ESP32: pumps controlled over MQTT, on top of the regular sensor app."""

from machine import Pin

from ph4_sense.adapters import json
from ph4_sense.async_support import asyncio
from ph4_sense.sense_mp import SenseiMp
from ph4_sense.support.pump import Pump


class Plant(SenseiMp):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.pumps = []
        # The broker sends a retained command again after every reconnect, that would water the plants each time.
        self.mqtt_accept_retained = False

    def load_config(self):
        js = super().load_config()
        water = js.get("water") or {}
        level_pins = water.get("level_pins") or []
        for i, pin in enumerate(water.get("wpins") or []):
            level_pin = level_pins[i] if i < len(level_pins) else None
            self.pumps.append(self._pump(i, pin, level_pin, water))
        self.print("Pumps:", len(self.pumps))
        return js

    def _pump(self, i, pin, level_pin, cfg):
        off = 1 if cfg.get("active_low") else 0
        out = Pin(pin, Pin.OUT, value=off)
        level_high = None if level_pin is None else self._level(level_pin, cfg.get("level_high", 1))

        return Pump(
            lambda on: out.value(1 - off if on else off),
            max_ms=int(cfg.get("max_seconds", 10) * 1000),
            pause_ms=int(cfg.get("pause_seconds", 60) * 1000),
            level_high=level_high,
            on_stop=lambda reason, ran_ms: self._report(i, {"state": "off", "reason": reason, "ran_ms": ran_ms}),
        )

    def _level(self, pin, high):
        level_in = Pin(pin, Pin.IN)
        return lambda: level_in.value() == high

    def mqtt_callback(self, topic=None, msg=None):
        """{"pump": 0, "seconds": 3} starts a pump, {"pump": 0, "seconds": 0} stops it, {"stop": true} stops all."""
        try:
            cmd = json.loads(msg)
            if cmd.get("stop"):
                self.all_off()
                return
            i = cmd["pump"]
            if not 0 <= i < len(self.pumps):
                raise ValueError("no such pump")
            duration_ms = int(cmd["seconds"] * 1000)
        except Exception as exc:
            self.print("Bad pump command:", repr(exc))
            return
        if duration_ms == 0:
            self.pumps[i].stop()
            return
        refused = self.pumps[i].start(duration_ms)
        self._report(i, {"state": "off", "reason": refused} if refused else {"state": "on"})

    def all_off(self):
        for pump in self.pumps:
            pump.stop()

    def _report(self, i, payload):
        payload["pump"] = i
        self.print("Pump", payload)
        asyncio.create_task(self._publish(payload))

    async def _publish(self, payload):
        client = self.async_mqtt
        if client is None or not client.connected:
            return
        try:
            topic = "sensors/esp32" + self.mqtt_sensor_suffix + "_pump"
            await asyncio.wait_for(client.publish(topic, json.dumps(payload)), self.network_timeout)
        except Exception as exc:
            self.print("Pump report failed:", repr(exc))

    async def amain(self):
        try:
            await super().amain()
        finally:
            self.all_off()


def main():
    Plant().main()
