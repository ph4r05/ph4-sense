"""Water pump that always switches itself off. No hardware imports, the pins come in as functions."""

from ph4_sense.adapters import ticks_diff, ticks_ms
from ph4_sense.async_support import asyncio, sleep_ms

POLL_MS = 100


class Pump:
    """Runs for a limited time. It stops at the deadline, when the water level is high, when the level cannot be read,
    on stop() and when its task is cancelled.

    The deadline needs a running event loop: a blocking driver call in the same program delays it.
    """

    def __init__(self, set_output, max_ms=10_000, pause_ms=60_000, level_high=None, on_stop=None):
        self.set_output = set_output  # set_output(True) = pump on
        self.max_ms = max_ms
        self.pause_ms = pause_ms  # shortest time between two runs, a repeated command does not flood the plant
        self.level_high = level_high  # level_high() -> True when there is enough water, None = no sensor
        self.on_stop = on_stop  # on_stop(reason, ran_ms)
        self.task = None
        self.stopped_ms = None
        self._stop = False
        self.set_output(False)

    @property
    def running(self):
        return self.task is not None

    def start(self, duration_ms):
        """Returns None if started, else the reason why not. Longer runs than max_ms are cut to max_ms."""
        if not duration_ms > 0:
            return "bad duration"
        if self.running:
            return "already running"
        if self.stopped_ms is not None and ticks_diff(ticks_ms(), self.stopped_ms) < self.pause_ms:
            return "pause"
        reason = self._level_reason()
        if reason:
            return reason
        self._stop = False
        self.task = asyncio.create_task(self._run(min(duration_ms, self.max_ms)))
        return None

    def stop(self):
        """Off at once, not at the next poll."""
        self._stop = True
        self.set_output(False)

    def _level_reason(self):
        if self.level_high is None:
            return None
        try:
            return "level high" if self.level_high() else None
        except Exception:
            return "level sensor failed"

    async def _run(self, duration_ms):
        started = ticks_ms()
        reason = "cancelled"
        try:
            if not self._stop:
                self.set_output(True)
            while True:
                left = duration_ms - ticks_diff(ticks_ms(), started)
                reason = "stopped" if self._stop else "done" if left <= 0 else self._level_reason()
                if reason:
                    break
                reason = "cancelled"
                await sleep_ms(min(POLL_MS, left))
        finally:
            self.set_output(False)
            self.stopped_ms = ticks_ms()
            self.task = None
            if self.on_stop:
                self.on_stop(reason, ticks_diff(self.stopped_ms, started))
