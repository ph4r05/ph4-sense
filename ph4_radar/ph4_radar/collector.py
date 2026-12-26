"""ESPHome native-API collector with reconnects.

Calls on_state(object_id, value, ts) for every state update of the device. Uses the
encryption key when given (ESPHOME_API_KEY); the R_PRO-1 is plaintext today.
"""

import asyncio
import logging
import time
from typing import Callable, Optional

log = logging.getLogger(__name__)

StateCallback = Callable[[str, object, float], None]


async def run_collector(
    host: str,
    on_state: StateCallback,
    port: int = 6053,
    noise_psk: Optional[str] = None,
    stop: Optional[asyncio.Event] = None,
    max_backoff: float = 60.0,
) -> None:
    import aioesphomeapi  # imported here so frames/tests don't need it

    stop = stop or asyncio.Event()
    backoff = 2.0
    while not stop.is_set():
        client = aioesphomeapi.APIClient(host, port, None, noise_psk=noise_psk or None, client_info="ph4_radar")
        disconnected = asyncio.Event()

        async def on_stop(expected: bool, _ev: asyncio.Event = disconnected) -> None:
            _ev.set()

        try:
            await client.connect(on_stop=on_stop, login=True)
            info = await client.device_info()
            entities, _ = await client.list_entities_services()
            names = {e.key: e.object_id for e in entities}
            log.info(
                "connected to %s (%s, ESPHome %s), %d entities", host, info.name, info.esphome_version, len(entities)
            )
            backoff = 2.0

            def _on_state(s, _names: dict = names) -> None:
                oid = _names.get(s.key)
                if oid is None or not hasattr(s, "state"):  # e.g. UpdateState has no .state
                    return
                value = None if getattr(s, "missing_state", False) else s.state
                on_state(oid, value, time.time())

            r = client.subscribe_states(_on_state)
            if asyncio.iscoroutine(r):
                await r
            stop_task = asyncio.create_task(stop.wait())
            disc_task = asyncio.create_task(disconnected.wait())
            await asyncio.wait({stop_task, disc_task}, return_when=asyncio.FIRST_COMPLETED)
            for t in (stop_task, disc_task):
                t.cancel()
            if not stop.is_set():
                log.warning("connection to %s lost", host)
        except Exception as e:  # network errors, timeouts, auth
            log.warning("connect to %s failed: %s", host, e)
        finally:
            try:
                await client.disconnect()
            except Exception:
                pass
        if not stop.is_set():
            log.info("reconnecting in %.0fs", backoff)
            try:
                await asyncio.wait_for(stop.wait(), timeout=backoff)
            except asyncio.TimeoutError:
                pass
            backoff = min(backoff * 2, max_backoff)
