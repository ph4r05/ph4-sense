"""ESPHome native-API collector with reconnects.

Calls on_state(object_id, value, ts) for every state update of the device.

Encryption (ESPHome native API "noise" transport): pass the device's `api: encryption: key:` as noise_psk
(ESPHOME_API_KEY). With a key the connection is encrypted and authenticated both ways; there is no fallback
to plaintext, so a device that answers in plaintext is an error, not a silent downgrade. expected_name
(ESPHOME_EXPECTED_NAME) makes the connection fail if a different device answers on the address.
The key is never logged.
"""

import asyncio
import base64
import logging
import time
from typing import Callable, Optional, Tuple

log = logging.getLogger(__name__)

StateCallback = Callable[[str, object, float], None]

CONFIG_ERROR_BACKOFF = 300.0  # [s] wrong/missing key or wrong device: retrying faster does not help


class KeyFormatError(ValueError):
    pass


def check_noise_psk(key: Optional[str]) -> Optional[str]:
    """None/empty -> None (plaintext). Otherwise it must be base64 of 32 bytes, as `esphome` generates.
    The error message does not contain the key."""
    if key is None or not key.strip():
        return None
    key = key.strip()
    try:
        raw = base64.b64decode(key, validate=True)
    except ValueError:  # binascii.Error is a ValueError
        raise KeyFormatError(
            "ESPHOME_API_KEY is not valid base64 (expected the key from the device's api: encryption: key:)"
        )
    if len(raw) != 32:
        raise KeyFormatError(f"ESPHOME_API_KEY decodes to {len(raw)} bytes, an ESPHome API key has 32")
    return key


def classify_error(e: BaseException, encrypted: bool) -> Tuple[str, bool]:
    """(log message, is a configuration problem). Config problems get a long backoff."""
    name = type(e).__name__
    hints = {
        "RequiresEncryptionAPIError": "the device requires encryption: set ESPHOME_API_KEY",
        "InvalidEncryptionKeyAPIError": "the device rejected ESPHOME_API_KEY (wrong key)",
        "EncryptionPlaintextAPIError": "ESPHOME_API_KEY is set but the device answers in plaintext"
        " (firmware without encryption yet?); not falling back to plaintext",
        "EncryptionHelloAPIError": "encryption handshake failed"
        + (" (device without encryption?)" if encrypted else " (device requires a key? set ESPHOME_API_KEY)"),
        "BadNameAPIError": "a different device answered (name does not match ESPHOME_EXPECTED_NAME)",
        "InvalidAuthAPIError": "the device rejected the login",
    }
    if name in hints:
        return f"{hints[name]} ({name})", True
    return f"{e!r}", False


async def run_collector(
    host: str,
    on_state: StateCallback,
    port: int = 6053,
    noise_psk: Optional[str] = None,
    stop: Optional[asyncio.Event] = None,
    max_backoff: float = 60.0,
    expected_name: Optional[str] = None,
) -> None:
    import aioesphomeapi  # imported here so frames/tests don't need it

    psk = check_noise_psk(noise_psk)
    stop = stop or asyncio.Event()
    backoff = 2.0
    while not stop.is_set():
        client = aioesphomeapi.APIClient(
            host, port, None, noise_psk=psk, expected_name=expected_name or None, client_info="ph4_radar"
        )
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
        except Exception as e:  # network errors, timeouts, encryption / auth
            msg, config_problem = classify_error(e, psk is not None)
            log.warning("connect to %s failed: %s", host, msg)
            if config_problem:
                backoff = max(backoff, CONFIG_ERROR_BACKOFF)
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
            backoff = backoff if backoff >= CONFIG_ERROR_BACKOFF else min(backoff * 2, max_backoff)
