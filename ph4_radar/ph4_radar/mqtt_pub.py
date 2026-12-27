"""MQTT output with Home Assistant discovery, same pattern as ph4_bark.

Topics (room = config `room`):
  ph4radar/<room>/state   retained, on change and every `state_every_s`: occupied, people_count, zone_<z>, nearest_mm
  ph4radar/<room>/digest  every digest window (60 s): see digest.py
  ph4radar/<room>/status  online / offline. Last will = offline; also offline while the sensor sends nothing at all.
Discovery is retained, sent on every (re)connect and again 3 s after HA's birth message on homeassistant/status.
paho runs its network loop in a thread and reconnects by itself.
"""

import json
import logging
import threading
import time
from typing import Dict, List, Optional

import paho.mqtt.client as mqtt

log = logging.getLogger("ph4_radar.mqtt")

DIGEST_SENSORS = [  # key, name, unit, device_class, state_class
    ("count_max", "People max", None, None, "measurement"),
    ("count_mean", "People mean", None, None, "measurement"),
    ("occupied_s", "Occupied time", "s", "duration", "measurement"),
    ("moving_s", "Moving time", "s", "duration", "measurement"),
    ("nearest_mm_min", "Nearest min", "mm", "distance", "measurement"),
    ("nearest_mm_mean", "Nearest mean", "mm", "distance", "measurement"),
    ("speed_mean", "Speed mean", "mm/s", "speed", "measurement"),
    ("speed_max", "Speed max", "mm/s", "speed", "measurement"),
    ("path_m", "Path", "m", "distance", "measurement"),
    ("ld2412_agree", "LD2412 agreement", None, None, "measurement"),
    ("outside_s", "Outside activity", "s", "duration", "measurement"),
]


class Publisher:
    REDISCOVERY_DELAY = 3.0

    def __init__(self, broker: str, room: str, zones: List[str], port: int = 1883, user=None, password=None):
        self.broker, self.port, self.room, self.zones = broker, port, room, zones
        self.base = f"ph4radar/{room}"
        self.t_state, self.t_digest, self.t_status = f"{self.base}/state", f"{self.base}/digest", f"{self.base}/status"
        self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"ph4radar-{room}")
        if user:
            self.client.username_pw_set(user, password)
        self.client.will_set(self.t_status, "offline", retain=True)
        self.client.reconnect_delay_set(1, 60)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.connected = False
        self.available = True  # sensor alive; the daemon sets it
        self.discovery_due: Optional[float] = None
        self.last_state: Optional[dict] = None
        self.lock = threading.Lock()

    # --- paho callbacks (network thread) ---
    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code.is_failure:
            log.warning("MQTT broker refused the connection: %s", reason_code)
            return
        self.connected = True
        log.info("MQTT connected to %s:%s", self.broker, self.port)
        client.subscribe("homeassistant/status")
        client.publish(self.t_status, "online" if self.available else "offline", retain=True)
        self.discovery_due = time.time()

    def _on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        self.connected = False
        log.warning("MQTT disconnected: %s, paho reconnects", reason_code)

    def _on_message(self, client, userdata, msg):
        if msg.topic == "homeassistant/status" and msg.payload.decode(errors="replace").strip() == "online":
            log.info("HA came online, re-sending discovery in %.0f s", self.REDISCOVERY_DELAY)
            self.discovery_due = time.time() + self.REDISCOVERY_DELAY

    # --- called from the daemon ---
    def start(self) -> None:
        self.client.connect_async(self.broker, self.port, keepalive=60)
        self.client.loop_start()

    def stop(self) -> None:
        try:
            if self.connected:
                self.client.publish(self.t_status, "offline", retain=True).wait_for_publish(2)
        finally:
            self.client.loop_stop()
            self.client.disconnect()

    def pump(self) -> None:
        """Send discovery when due (call regularly)."""
        if self.discovery_due is not None and time.time() >= self.discovery_due and self.connected:
            self.discovery_due = None
            self.send_discovery()
            if self.last_state is not None:
                self._pub(self.t_state, self.last_state, retain=True)

    def set_available(self, available: bool) -> None:
        if available != self.available:
            self.available = available
            log.warning("sensor %s", "back, online" if available else "silent, publishing offline")
            self.client.publish(self.t_status, "online" if available else "offline", retain=True)

    def publish_state(self, state: dict) -> None:
        self.last_state = state
        self._pub(self.t_state, state, retain=True)

    def publish_digest(self, digest: dict) -> None:
        self._pub(self.t_digest, digest)

    def _pub(self, topic: str, payload: dict, retain: bool = False) -> None:
        info = self.client.publish(topic, json.dumps(payload), retain=retain)
        if info.rc != mqtt.MQTT_ERR_SUCCESS and self.connected:
            log.warning("publish to %s failed: %s", topic, mqtt.error_string(info.rc))

    # --- discovery ---
    def discovery_payloads(self) -> Dict[str, dict]:
        dev = {
            "identifiers": [f"ph4radar_{self.room}"],
            "name": f"Radar {self.room}",
            "manufacturer": "PH4",
            "model": "ph4_radar",
        }
        common = {"availability_topic": self.t_status, "device": dev}
        out = {}

        def add(component, key, payload):
            uid = f"ph4radar_{self.room}_{key}"
            out[f"homeassistant/{component}/{uid}/config"] = {"unique_id": uid, **common, **payload}

        add(
            "binary_sensor",
            "occupied",
            {
                "name": "Occupied",
                "device_class": "occupancy",
                "state_topic": self.t_state,
                "value_template": "{{ 'ON' if value_json.occupied else 'OFF' }}",
            },
        )
        add(
            "sensor",
            "people_count",
            {
                "name": "People",
                "state_topic": self.t_state,
                "state_class": "measurement",
                "value_template": "{{ value_json.people_count }}",
            },
        )
        for z in self.zones:
            add(
                "binary_sensor",
                f"zone_{z}",
                {
                    "name": f"Zone {z}",
                    "device_class": "occupancy",
                    "state_topic": self.t_state,
                    "value_template": "{{ 'ON' if value_json.zone_%s else 'OFF' }}" % z,
                },
            )
        sensors = DIGEST_SENSORS + [
            (f"zone_{z}_dwell_s", f"Zone {z} dwell", "s", "duration", "measurement") for z in self.zones
        ]
        for key, name, unit, dclass, sclass in sensors:
            p = {
                "name": name,
                "state_topic": self.t_digest,
                "value_template": "{{ value_json.%s }}" % key,
                "state_class": sclass,
                # every digest is a new measurement even if equal to the last one (60 s occupied twice in a row):
                # without this HA drops the repeat and InfluxDB sums per hour come out too low
                "force_update": True,
            }
            if unit:
                p["unit_of_measurement"] = unit
            if dclass:
                p["device_class"] = dclass
            add("sensor", f"digest_{key}", p)
        return out

    def send_discovery(self) -> None:
        payloads = self.discovery_payloads()
        for topic, payload in payloads.items():
            self.client.publish(topic, json.dumps(payload), retain=True)
        log.info("discovery sent (%d entities)", len(payloads))
