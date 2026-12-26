"""Minimal Home Assistant API client for the Tuya->HA migration tooling.

Settings, from the environment:
  HA_URL            for example http://homeassistant.local:8123
  HA_TOKEN          long-lived access token; if not set, the line HA=... in ~/.claude.env is used
  HA_LOCAL_BIND_IP  optional, source address of the connection. Needed when the machine has two
                    interfaces in the same subnet and one is dead: Python may pick the wrong one
                    (EHOSTUNREACH) although curl works.
The token is never logged, printed or written to a generated file.
"""

import asyncio
import json
import os
from pathlib import Path

import requests
import websockets

HA_URL = os.environ.get("HA_URL", "http://homeassistant.local:8123").rstrip("/")
LOCAL_BIND_IP = os.environ.get("HA_LOCAL_BIND_IP")


class _SourceAddressAdapter(requests.adapters.HTTPAdapter):
    def __init__(self, source_address, **kwargs):
        self.source_address = source_address
        super().__init__(**kwargs)

    def init_poolmanager(self, *args, **kwargs):
        kwargs["source_address"] = self.source_address
        return super().init_poolmanager(*args, **kwargs)


def _session():
    s = requests.Session()
    if not LOCAL_BIND_IP:
        return s
    adapter = _SourceAddressAdapter((LOCAL_BIND_IP, 0))
    s.mount("http://", adapter)
    s.mount("https://", adapter)
    return s


def _load_token():
    if os.environ.get("HA_TOKEN"):
        return os.environ["HA_TOKEN"]
    env_path = Path.home() / ".claude.env"
    for line in env_path.read_text().splitlines():
        if line.startswith("HA="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError(f"No HA= line found in {env_path}")


def get_states():
    """REST: all entity states (entity_id, state, attributes)."""
    tok = _load_token()
    r = _session().get(f"{HA_URL}/api/states", headers={"Authorization": f"Bearer {tok}"}, timeout=10)
    r.raise_for_status()
    return r.json()


async def _ws_fetch(commands):
    """Send a list of websocket commands after authenticating, return
    {command_id: result} for each."""
    tok = _load_token()
    ws_url = HA_URL.replace("http://", "ws://").replace("https://", "wss://") + "/api/websocket"
    results = {}
    bind = {"local_addr": (LOCAL_BIND_IP, 0)} if LOCAL_BIND_IP else {}
    async with websockets.connect(ws_url, max_size=None, **bind) as ws:
        hello = json.loads(await ws.recv())
        assert hello["type"] == "auth_required", hello
        await ws.send(json.dumps({"type": "auth", "access_token": tok}))
        auth_resp = json.loads(await ws.recv())
        if auth_resp["type"] != "auth_ok":
            raise RuntimeError(f"HA websocket auth failed: {auth_resp}")

        for i, cmd in enumerate(commands, start=1):
            msg = {"id": i, **cmd}
            await ws.send(json.dumps(msg))

        received = 0
        while received < len(commands):
            resp = json.loads(await ws.recv())
            if resp.get("type") == "result":
                results[resp["id"]] = resp.get("result")
                received += 1
    return results


def get_registries():
    """WebSocket: entity_registry, device_registry, config_entries lists.
    This is what the HA frontend itself uses to know which integration
    (platform/config_entry) owns each entity -- not available via REST."""
    commands = [
        {"type": "config/entity_registry/list"},
        {"type": "config/device_registry/list"},
        {"type": "config_entries/get"},
    ]
    results = asyncio.run(_ws_fetch(commands))
    return {
        "entities": results[1],
        "devices": results[2],
        "config_entries": results[3],
    }


if __name__ == "__main__":
    # Smoke test: connectivity only, no token ever printed.
    states = get_states()
    print(f"REST OK: {len(states)} entities")
    reg = get_registries()
    print(
        f"WS OK: {len(reg['entities'])} registry entries, "
        f"{len(reg['devices'])} devices, {len(reg['config_entries'])} config entries"
    )
