"""Run on an ESP32 REPL (or on the Pi) after copying the current package.

Importing this module does not start hardware or networking. The probe uses the
normal config.json/config.yaml loader; credentials never belong in this script.
"""

import gc


def report(label):
    gc.collect()
    if hasattr(gc, "mem_free"):
        print(label, "allocated:", gc.mem_alloc(), "free:", gc.mem_free())
    else:
        print(label, "(gc.mem_free unavailable; use tracemalloc on CPython)")


def probe(sensei, connect=False):
    """Separate module/filter heap from driver heap; do not start MQTT."""
    from ph4_sense.async_support import asyncio

    report("before prepare")
    sensei.prepare()
    report("after configured modules")
    if connect:
        asyncio.run(sensei.aconnect_sensors())
        report("after connected drivers")
        asyncio.run(sensei.ameasure_once())
        report("after first measurement")
    return sensei
