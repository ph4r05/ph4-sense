"""ph4_radar API encryption: key check, key passed to aioesphomeapi, errors classified, key never logged."""

import asyncio
import base64
import logging
import sys
import types

import pytest

from ph4_radar import collector
from ph4_radar.collector import (
    KeyFormatError,
    check_noise_psk,
    classify_error,
    run_collector,
)

KEY = base64.b64encode(bytes(range(32))).decode()


def test_check_noise_psk():
    assert check_noise_psk(None) is None and check_noise_psk("  ") is None
    assert check_noise_psk(f" {KEY}\n") == KEY
    with pytest.raises(KeyFormatError) as e:
        check_noise_psk("not base64!!")
    assert "not base64" not in str(e.value)  # the value is not echoed
    short = base64.b64encode(b"x" * 16).decode()
    with pytest.raises(KeyFormatError, match="16 bytes") as e:
        check_noise_psk(short)
    assert short not in str(e.value)


def errors():
    names = [
        "RequiresEncryptionAPIError",
        "InvalidEncryptionKeyAPIError",
        "EncryptionPlaintextAPIError",
        "BadNameAPIError",
    ]
    return {n: type(n, (Exception,), {}) for n in names}


@pytest.mark.parametrize("name", list(errors()))
def test_config_errors_are_classified(name):
    msg, config = classify_error(errors()[name]("boom"), encrypted=True)
    assert config and name in msg
    msg, config = classify_error(TimeoutError("t"), encrypted=True)
    assert not config


def fake_aioesphomeapi(monkeypatch, exc):
    created = []

    class APIClient:
        def __init__(self, host, port, password, noise_psk=None, expected_name=None, client_info=None):
            created.append({"noise_psk": noise_psk, "expected_name": expected_name, "password": password})

        async def connect(self, on_stop=None, login=True):
            raise exc

        async def disconnect(self):
            pass

    monkeypatch.setitem(sys.modules, "aioesphomeapi", types.SimpleNamespace(APIClient=APIClient))
    return created


def test_key_and_name_reach_the_client_and_wrong_key_backs_off(monkeypatch, caplog):
    exc = errors()["InvalidEncryptionKeyAPIError"]("Invalid encryption key")
    created = fake_aioesphomeapi(monkeypatch, exc)
    waits = []

    async def fake_wait_for(aw, timeout):
        waits.append(timeout)
        aw.close()
        if len(waits) >= 2:
            stop.set()
        raise asyncio.TimeoutError

    monkeypatch.setattr(collector.asyncio, "wait_for", fake_wait_for)
    stop = asyncio.Event()
    with caplog.at_level(logging.INFO, logger="ph4_radar.collector"):
        asyncio.run(run_collector("192.0.2.20", lambda *a: None, noise_psk=KEY, stop=stop, expected_name="dev1"))
    assert created[0] == {"noise_psk": KEY, "expected_name": "dev1", "password": None}
    assert waits == [collector.CONFIG_ERROR_BACKOFF, collector.CONFIG_ERROR_BACKOFF]
    assert "rejected ESPHOME_API_KEY" in caplog.text
    assert KEY not in caplog.text


def test_no_key_means_plaintext(monkeypatch):
    created = fake_aioesphomeapi(monkeypatch, OSError("unreachable"))
    stop = asyncio.Event()

    async def fake_wait_for(aw, timeout):
        aw.close()
        stop.set()
        raise asyncio.TimeoutError

    monkeypatch.setattr(collector.asyncio, "wait_for", fake_wait_for)
    asyncio.run(run_collector("192.0.2.20", lambda *a: None, noise_psk="", stop=stop))
    assert created[0]["noise_psk"] is None and created[0]["expected_name"] is None
