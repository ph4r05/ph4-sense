"""The small asyncio subset available on both runtimes."""

try:
    import uasyncio as asyncio
except ImportError:
    import asyncio


async def sleep_ms(delay):
    if hasattr(asyncio, "sleep_ms"):
        await asyncio.sleep_ms(max(0, delay))
    else:
        await asyncio.sleep(max(0, delay) / 1000)
