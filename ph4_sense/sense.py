"""Shared sensor coordinator for Raspberry Pi and ESP32.

Drivers remain synchronous and serialized. Network waits and retry delays are
cooperative; no sensor owns a task, queue, or private SensorHelper buffer.
"""

from ph4_sense.adapters import (
    getLogger,
    json,
    mem_stats,
    ticks_add,
    ticks_diff,
    ticks_ms,
)
from ph4_sense.support.sensor_helper import SensorHelper
from ph4_sense.udplogger import UdpLogger


class Sensei:
    def __init__(
        self,
        is_esp32=True,
        has_wifi=True,
        has_aht=True,
        has_sgp30=True,
        has_ccs811=True,
        has_scd4x=True,
        has_sps30=False,
        has_hdc1080=False,
        has_zh03b=False,
        has_sgp41=False,
        scl_pin=22,
        sda_pin=21,
    ):
        self.is_esp32 = is_esp32
        self.has_wifi = has_wifi
        self.has_aht = has_aht
        self.has_sgp30 = has_sgp30
        self.has_ccs811 = has_ccs811
        self.has_scd4x = has_scd4x
        self.has_sps30 = has_sps30
        self.has_hdc1080 = has_hdc1080
        self.has_zh03b = has_zh03b
        self.has_sgp41 = has_sgp41
        self.scl_pin, self.sda_pin = scl_pin, sda_pin
        self.sps30_uart = self.zh03b_uart = None
        self.wifi_ssid = self.wifi_passphrase = None
        self.has_mqtt = False
        self.mqtt_broker = None
        self.mqtt_port = 1883
        self.mqtt_username = self.mqtt_password = None
        self.mqtt_keepalive = 60
        self.network_timeout = 10
        self.network_retry_ms = 5000
        self.mqtt_max_packet = 2048
        self.mqtt_accept_retained = True
        self.set_sensor_id("bed")
        self.temp = self.humd = None
        self.modules = []
        self.reconnect_attempts = 40
        self.reconnect_timeout = 500
        self.sensor_retry_ms = 10000
        self.sensor_retry_attempts = 3
        self.last_sensor_retry_ms = ticks_ms()
        self.measure_attempts = 5
        self.measure_timeout = 150
        self.measure_loop_ms = 2000
        self.temp_sync_timeout = 180
        self.readings_publish_timeout = 60
        self.health_publish_timeout = 300
        self.last_health_ms = ticks_ms()
        self.last_tsync_ms = ticks_add(ticks_ms(), -180_000)
        self.i2c = self.sta_if = self.mqtt_client = self.async_mqtt = None
        self.udp_logger = self.logger = self.sensor_helper = None

    def set_sensor_id(self, sensor_id):
        self.mqtt_sensor_id = sensor_id or ""
        self.mqtt_sensor_suffix = "_" + self.mqtt_sensor_id if self.mqtt_sensor_id else ""
        self.mqtt_topic_sub = "sensors/esp32_" + self.mqtt_sensor_id + "_sub"
        self.mqtt_topic = "sensors/esp32_" + self.mqtt_sensor_id + "_gas"

    def get_sensor_helper(self):
        if self.sensor_helper is None:
            self.sensor_helper = SensorHelper(logger=self.logger)
        return self.sensor_helper

    def load_config_data(self):
        with open("config.json") as fh:
            return json.load(fh)

    def load_config(self):
        js = self.load_config_data()
        if "wifi" in js:
            self.wifi_ssid = js["wifi"]["ssid"]
            self.wifi_passphrase = js["wifi"]["passphrase"]
            self.has_wifi = True
        if "mqtt" in js:
            cfg = js["mqtt"]
            self.mqtt_broker = cfg["host"]
            self.mqtt_port = cfg.get("port", 1883)
            self.mqtt_username = cfg.get("username")
            self.mqtt_password = cfg.get("password")
            self.mqtt_keepalive = cfg.get("keepalive", 60)
            self.mqtt_max_packet = cfg.get("max_packet", 2048)
            self.has_mqtt = True
        if "udpLogger" in js:
            self.udp_logger = UdpLogger(js["udpLogger"], is_esp32=self.is_esp32)
        if "sensorId" in js:
            self.set_sensor_id(js["sensorId"])
        if "sensors" in js:
            self.load_config_sensors(js["sensors"])
        self.sps30_uart = js.get("sps30_uart", self.sps30_uart)
        self.zh03b_uart = js.get("zh03b_uart", self.zh03b_uart)
        self.measure_loop_ms = js.get("measure_loop_ms", self.measure_loop_ms)
        if self.measure_loop_ms <= 0:
            raise ValueError("measure_loop_ms must be positive")
        if not 2 <= self.mqtt_keepalive <= 65535 or self.mqtt_max_packet < 64:
            raise ValueError("Invalid MQTT keepalive or max_packet")
        return js

    def load_config_sensors(self, sensors):
        self.has_aht = self.has_sgp30 = self.has_ccs811 = self.has_scd4x = False
        self.has_sps30 = self.has_hdc1080 = self.has_zh03b = self.has_sgp41 = False
        for sensor in sensors:
            sensor = sensor.lower()
            if sensor in ("aht", "ahtx0", "aht21"):
                self.has_aht = True
            elif sensor in ("sgp30", "spg30"):
                self.has_sgp30 = True
            elif sensor in ("sgp41", "spg41"):
                self.has_sgp41 = True
            elif sensor in ("ccs811", "ccs"):
                self.has_ccs811 = True
            elif sensor in ("scd4x", "scd41", "scd40"):
                self.has_scd4x = True
            elif sensor == "sps30":
                self.has_sps30 = True
            elif sensor == "hdc1080":
                self.has_hdc1080 = True
            elif sensor == "zh03b":
                self.has_zh03b = True
            else:
                raise ValueError("Unknown sensor: " + sensor)

    def build_modules(self):
        # Imports and filter allocations happen only for selected sensors.
        self.modules = []
        if self.has_aht:
            from ph4_sense.mods.aht21 import Sensor

            self.modules.append(Sensor(self))
        if self.has_hdc1080:
            from ph4_sense.mods.hdc1080 import Sensor

            self.modules.append(Sensor(self))
        if self.has_scd4x:
            from ph4_sense.mods.scd4x import Sensor

            self.modules.append(Sensor(self))
        if self.has_sgp30:
            from ph4_sense.mods.sgp30 import Sensor

            self.modules.append(Sensor(self))
        if self.has_sgp41:
            from ph4_sense.mods.sgp41 import Sensor

            self.modules.append(Sensor(self))
        if self.has_ccs811:
            from ph4_sense.mods.ccs811 import Sensor

            self.modules.append(Sensor(self))
        if self.has_sps30:
            from ph4_sense.mods.sps30 import Sensor

            self.modules.append(Sensor(self))
        if self.has_zh03b:
            from ph4_sense.mods.zh03b import Sensor

            self.modules.append(Sensor(self))

    def get_sensor(self, name):
        for sensor in self.modules:
            if sensor.name == name:
                return sensor
        return None

    def print(self, msg, *args):
        self.print_cli(msg, *args)
        if self.udp_logger:
            self.udp_logger.log_msg(msg, *args)

    def print_cli(self, msg, *args):
        print(msg, *args)

    def mqtt_callback(self, topic=None, msg=None):
        self.print("Received MQTT message:", topic, msg)

    def start_bus(self):
        raise NotImplementedError

    def get_uart_builder(self, desc):
        raise NotImplementedError

    async def aconnect_wifi(self):
        # Raspberry Pi networking is managed by the OS; ESP32 overrides this.
        if self.has_wifi:
            raise NotImplementedError

    def wifi_connected(self):
        return not self.has_wifi

    def _connect_sensor(self, sensor):
        try:
            sensor.connect()
            sensor.ready = getattr(sensor, sensor.name) is not None
            if not sensor.ready:
                raise OSError(sensor.name + " not connected")
        except Exception:
            sensor.mark_error()
            raise
        sensor.connects += 1

    async def aconnect_sensors(self):
        from ph4_sense.async_support import sleep_ms as asleep_ms

        for sensor in self.modules:
            for attempt in range(self.reconnect_attempts):
                try:
                    self._connect_sensor(sensor)
                    break
                except Exception as exc:
                    self.print("Sensor connection failed:", sensor.name, exc)
                    if attempt + 1 < self.reconnect_attempts:
                        await asleep_ms(self.reconnect_timeout)
            # One absent sensor must not prevent the others from starting.
            await asleep_ms(0)
        self.last_sensor_retry_ms = ticks_ms()

    async def aretry_sensors(self):
        """Sensors that failed at startup get a few more connection attempts every sensor_retry_ms."""
        from ph4_sense.async_support import sleep_ms as asleep_ms

        if ticks_diff(ticks_ms(), self.last_sensor_retry_ms) < self.sensor_retry_ms:
            return
        for sensor in self.modules:
            if sensor.ready:
                continue
            error = None
            for _ in range(self.sensor_retry_attempts):
                try:
                    self._connect_sensor(sensor)
                    self.print("Sensor connected on retry:", sensor.name)
                    break
                except Exception as exc:
                    error = exc
                await asleep_ms(100)
            else:
                self.print("Sensor connection failed:", sensor.name, error)
        self.last_sensor_retry_ms = ticks_ms()

    def get_temp_humd(self):
        scd = self.get_sensor("scd4x")
        other = self.temp is not None and self.humd is not None
        if scd and scd.scd40_temp is not None and scd.scd40_hum is not None and (scd.warm or not other):
            return scd.scd40_temp, scd.scd40_hum
        return self.temp, self.humd

    def get_humd_temp(self):
        temp, humd = self.get_temp_humd()
        return (50 if humd is None else humd, 25 if temp is None else temp)

    def calibrate_temps(self):
        now = ticks_ms()
        if ticks_diff(now, self.last_tsync_ms) < self.temp_sync_timeout * 1000:
            return
        temp, humd = self.get_temp_humd()
        if temp is None or humd is None:
            return
        for sensor in self.modules:
            if sensor.ready:
                try:
                    sensor.calibrate(temp, humd)
                except Exception as exc:
                    self.print("Temperature compensation failed:", sensor.name, exc)
        self.last_tsync_ms = now

    def _measure_sensor(self, sensor):
        if not sensor.ready:
            return
        if sensor.name == "hdc1080":
            aht = self.get_sensor("aht21")
            if aht and aht.ready:
                return
        try:
            sensor.measure()
        except Exception as exc:
            sensor.mark_error()
            self.print("Sensor measurement failed:", sensor.name, exc)
        if sensor.name in ("aht21", "hdc1080") and sensor.stale:
            self.temp = self.humd = None  # an old value must not compensate the other sensors

    async def ameasure_once(self):
        from ph4_sense.async_support import sleep_ms as asleep_ms

        await self.aretry_sensors()
        for sensor in self.modules:
            self._measure_sensor(sensor)
            await asleep_ms(0)
        self.calibrate_temps()
        self.update_metrics()

    def update_metrics(self):
        pass

    def _publish_due(self, sensor):
        if not sensor.ready or sensor.stale:
            return False
        if sensor.name == "scd4x" and (not sensor.scd40_co2 or not sensor.warm):
            return False
        return ticks_diff(ticks_ms(), sensor.last_publish_ms) >= self.readings_publish_timeout * 1000

    async def apublish(self):
        from ph4_sense.async_support import asyncio
        from ph4_sense.async_support import sleep_ms as asleep_ms

        client = self.async_mqtt
        if client is None or not client.connected:
            return
        for sensor in self.modules:
            if not self._publish_due(sensor):
                continue
            try:
                for topic, payload in sensor.payloads():
                    # Serialize immediately: some drivers reuse the reading dictionary.
                    await asyncio.wait_for(client.publish(topic, json.dumps(payload)), self.network_timeout)
                sensor.last_publish_ms = ticks_ms()
            except Exception as exc:
                self.print("MQTT publish failed:", exc)
                client.connected = False
                return
            await asleep_ms(0)
        await self.apublish_health(client)

    async def apublish_health(self, client):
        """Readings, errors and silence of each sensor, also of those that never connected."""
        from ph4_sense.async_support import asyncio

        if ticks_diff(ticks_ms(), self.last_health_ms) < self.health_publish_timeout * 1000:
            return
        try:
            for sensor in self.modules:
                topic = "sensors/health{}/{}".format(self.mqtt_sensor_suffix, sensor.name)
                await asyncio.wait_for(client.publish(topic, json.dumps(sensor.health())), self.network_timeout)
            self.last_health_ms = ticks_ms()
        except Exception as exc:
            self.print("MQTT publish failed:", exc)
            client.connected = False

    async def apublish_loop(self):
        from ph4_sense.async_support import sleep_ms as asleep_ms

        while True:
            await self.apublish()
            await asleep_ms(500)

    async def anetwork_loop(self):
        from ph4_sense.async_mqtt import AsyncMqttClient
        from ph4_sense.async_support import asyncio
        from ph4_sense.async_support import sleep_ms as asleep_ms

        while True:
            client = reader_task = None
            try:
                await asyncio.wait_for(self.aconnect_wifi(), self.network_timeout)
                client = AsyncMqttClient(
                    self.mqtt_broker,
                    self.mqtt_port,
                    "esp32_client/" + self.mqtt_sensor_id,
                    self.mqtt_callback,
                    keepalive=self.mqtt_keepalive,
                    max_packet=self.mqtt_max_packet,
                    accept_retained=self.mqtt_accept_retained,
                )
                await asyncio.wait_for(
                    client.connect(self.mqtt_topic_sub, self.mqtt_username, self.mqtt_password), self.network_timeout
                )
                await asyncio.wait_for(
                    client.publish("sensors/esp32" + self.mqtt_sensor_suffix, '{"booted": true}'), self.network_timeout
                )
                self.async_mqtt = client
                reader_task = asyncio.create_task(client.read_loop())
                while client.connected and self.wifi_connected():
                    await asleep_ms(1000)
                    await asyncio.wait_for(client.maintain(), self.network_timeout)
                if client.error:
                    self.print("MQTT reader stopped:", client.error)
            except Exception as exc:
                self.print("Network unavailable:", repr(exc))
            finally:
                self.async_mqtt = None
                if reader_task is not None:
                    reader_task.cancel()
                    try:
                        await reader_task
                    except asyncio.CancelledError:
                        pass
                if client is not None:
                    try:
                        await asyncio.wait_for(client.close(), self.network_timeout)
                    except Exception:
                        pass
            await asleep_ms(self.network_retry_ms)

    def log_memory(self):
        stats = mem_stats()
        self.print("Memory alloc {}, free {}".format(stats[0], stats[1]))

    def base_init(self):
        self.logger = getLogger(__name__)

    def prepare(self):
        self.base_init()
        self.load_config()
        self.start_bus()
        self.build_modules()
        self.print("Starting, id:", self.mqtt_sensor_id, "sensors:", " ".join(m.name for m in self.modules))
        self.log_memory()

    async def amain(self):
        """Embed with await sensei.amain(); cancel to stop all owned tasks."""
        from ph4_sense.async_support import asyncio
        from ph4_sense.async_support import sleep_ms as asleep_ms

        self.prepare()
        network_task = publish_task = None
        try:
            if self.has_mqtt:
                network_task = asyncio.create_task(self.anetwork_loop())
                publish_task = asyncio.create_task(self.apublish_loop())
            await self.aconnect_sensors()
            self.log_memory()
            while True:
                started = ticks_ms()
                await self.ameasure_once()
                await asleep_ms(self.measure_loop_ms - ticks_diff(ticks_ms(), started))
        finally:
            # Stop the producer before closing its transport.
            for task in (publish_task, network_task):
                if task is not None:
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass

    def main(self):
        from ph4_sense.async_support import asyncio

        asyncio.run(self.amain())


def main():
    Sensei().main()


if __name__ == "__main__":
    main()
