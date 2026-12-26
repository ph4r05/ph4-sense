import json
import os
import socket
import subprocess
import time
from datetime import timedelta
from typing import Optional

import paho.mqtt.client as mqtt  # paho-mqtt
import psutil
from attr import dataclass


@dataclass
class Metrics:
    temp_zone0: Optional[float] = None
    temp_zone1: Optional[float] = None
    temp_ssd: Optional[float] = None
    load_avg_1: Optional[float] = None
    mem_percent: Optional[float] = None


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


class MetricsCollector:
    BIRTH_TOPIC = "homeassistant/status"

    def __init__(self):
        self.mqtt_client = None
        self.mqtt_broker = os.getenv("MQTT_BROKER", "localhost")
        self.mqtt_port = 1883
        self.mqtt_topic_recv = self.build_mqtt_topic()
        self.mqtt_topic_sub = self.mqtt_topic_recv + "/sub"
        self.mqtt_outage = Outage()
        self.connect_attempts = 0  # during the current outage
        self.publish_outage = Outage()
        self.publish_failures = 0
        self.source_outages: dict = {}
        self.discovery_sent = False
        self.metrics = Metrics()

    @classmethod
    def build_mqtt_topic(cls) -> str:
        return os.getenv("MQTT_TOPIC", f"metrics/{get_hostname()}")

    @classmethod
    def topic_normalize(cls, topic: str) -> str:
        return topic.replace("/", "_").replace("-", "_").replace(".", "_")

    def create_mqtt_client(self):
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, self.mqtt_topic_recv)
        client.on_message = self.mqtt_callback
        client.on_connect = self.on_connect
        client.on_disconnect = self.on_disconnect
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
        self.discovery_sent = False

    def on_disconnect(self, client, userdata, rc):
        msg = f"MQTT disconnected: {mqtt.error_string(rc)} (rc={int(rc)})"
        if rc == 0:
            log(msg)
        else:
            self.mqtt_outage.fail("disconnected", msg)

    def reconnect(self, reason):
        self.connect_attempts += 1
        attempt = f"attempt {self.connect_attempts}"
        self.mqtt_outage.fail("lost", f"MQTT connection lost ({reason}), reconnecting, {attempt}")
        try:
            self.mqtt_client.reconnect()  # on_connect re-subscribes
        except Exception as e:
            self.mqtt_outage.fail(f"reconnect {type(e).__name__}", f"MQTT reconnect failed: {e!r}, {attempt}")
            time.sleep(5)

    def mqtt_callback(self, client, userdata, message, *args, **kwargs):
        topic = message.topic
        payload = message.payload.decode()
        log(f"Received MQTT message: {client=}, {userdata=}, {message=}, {topic=}, {payload=}")
        if topic == self.BIRTH_TOPIC and payload == "online":
            self.discovery_sent = False

    def publish_msg(self, topic: str, message: str) -> bool:
        # paho reports a dead connection only through the return code, it does not raise.
        info = self.mqtt_client.publish(topic, message)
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
        self.send_auto_discovery(topic, payload)
        return self.publish_msg(topic, json.dumps(payload))

    def send_auto_discovery(self, topic: str, payload: dict):
        if self.discovery_sent:
            return

        for key in payload:
            unique_id = f"{self.topic_normalize(topic)}_{self.topic_normalize(key)}"
            discovery_topic = f"homeassistant/sensor/{unique_id}/config"
            unit = ""
            if key.startswith("temp_"):
                unit = "°C"
            elif key.startswith("mem"):
                unit = "%"

            discovery_payload = {
                "name": f"{key} {get_hostname()}",
                "state_topic": topic,
                "unit_of_measurement": unit,
                "value_template": "{{ value_json.%s }}" % key,
                "json_attributes_topic": topic,
                "unique_id": unique_id,
                "device": {
                    "identifiers": [get_hostname()],
                    "name": get_hostname(),
                    "manufacturer": "PH4",
                    "model": "Metrics Collector",
                },
            }
            if self.publish_msg(discovery_topic, json.dumps(discovery_payload)):
                log(f"Published auto-discovery to {discovery_topic}: {discovery_payload}")

        self.discovery_sent = True

    def publish(self) -> bool:
        return self.publish_payload(
            self.mqtt_topic_recv,
            {
                "temp_zone0": self.metrics.temp_zone0,
                "temp_zone1": self.metrics.temp_zone1,
                "temp_ssd": self.metrics.temp_ssd,
                "load_avg1": self.metrics.load_avg_1,
                "mem_percent": self.metrics.mem_percent,
            },
        )

    def report_source(self, name: str, error: Optional[str] = None):
        """Logs when a data source stops giving values and when it is back."""
        outage = self.source_outages.setdefault(name, Outage(repeat=3600))
        if error:
            outage.fail("error", f"No value from {name}: {error}")
            return
        lasted = outage.end()
        if lasted:
            log(f"{name} works again after {lasted}")

    def read_temp(self, fname):
        if not os.path.exists(fname):
            self.report_source(fname, "no such file")
            return None
        with open(fname, "r") as f:
            dt = f.read()
            value = float(dt.strip()) / 1000.0
        self.report_source(fname)
        return value

    def read_ssd_temp(self):
        try:
            result = subprocess.run(
                ["sudo", "/usr/sbin/nvme", "smart-log", "/dev/nvme0", "-o", "json"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if result.returncode != 0:
                raise ValueError(f"Command failed with return code {result.returncode}: {result.stderr}")

            stdout = result.stdout
            js = json.loads(stdout.strip())
            value = float(js["temperature"]) - 273.15 if "temperature" in js else None
            self.report_source("SSD temperature", None if value is not None else "no temperature in the nvme output")
            return value
        except subprocess.TimeoutExpired as e:
            self.report_source("SSD temperature", f"nvme did not finish in {e.timeout} s")
        except Exception as e:
            self.report_source("SSD temperature", repr(e))
        return None

    def compute_metrics(self):
        try:
            self.metrics.temp_zone0 = self.read_temp("/sys/class/thermal/thermal_zone0/temp")
            self.metrics.temp_zone1 = self.read_temp("/sys/class/thermal/thermal_zone1/temp")
            self.metrics.temp_ssd = self.read_ssd_temp()

            load_avg = psutil.getloadavg()
            self.metrics.load_avg_1 = load_avg[0]

            memory = psutil.virtual_memory()
            self.metrics.mem_percent = memory.percent
            self.report_source("metrics collection")

        except Exception as e:
            self.report_source("metrics collection", f"{e!r}, unread values keep their last reading")

    def main_loop(self):
        log(
            f"Starting Metrics Collector, {self.mqtt_broker=}, {self.mqtt_port=}, {self.mqtt_topic_recv=}"
            f", {self.mqtt_topic_sub=}, client_id={self.mqtt_topic_recv}, pid={os.getpid()}"
        )
        while True:
            try:
                self.mqtt_client = self.create_mqtt_client()
                break
            except Exception as e:
                self.connect_attempts += 1
                msg = f"MQTT connect to {self.mqtt_broker}:{self.mqtt_port} failed: {e!r}"
                self.mqtt_outage.fail(type(e).__name__, f"{msg}, attempt {self.connect_attempts}, retrying every 60 s")
                time.sleep(60)

        while True:
            self.compute_metrics()
            if self.publish():
                log(f"Published metrics to {self.mqtt_broker}:{self.mqtt_port}: {self.metrics}")
            tstart = time.time()
            while time.time() - tstart < 60:
                try:
                    # loop() reports a lost connection only through its return code
                    rc = self.mqtt_client.loop(timeout=1.0)
                    if rc != mqtt.MQTT_ERR_SUCCESS:
                        self.reconnect(mqtt.error_string(rc))
                except Exception as e:
                    self.mqtt_outage.fail(f"loop {type(e).__name__}", f"Error in MQTT loop: {e!r}")
                    self.reconnect(repr(e))
                time.sleep(0.0001)  # Yield to allow other tasks to run

            # self.mqtt_client.loop(timeout=60.0)  # Process network events
            # time.sleep(60)


if __name__ == "__main__":
    worker = MetricsCollector()
    try:
        worker.main_loop()
    except Exception as e:
        log(f"Metrics Collector crashed: {e!r}")
        raise
