"""Small lifecycle objects; no hardware imports or per-sensor tasks."""

from ph4_sense.adapters import ticks_add, ticks_diff, ticks_ms


class SensorModule:
    name = None
    # Without a good reading for this long nothing is published, instead of the last value forever
    STALE_READING_MS = 300_000

    def __init__(self, app):
        self.app = app
        self.ready = False
        # Preserve the old 30s startup grace plus the publication interval.
        self.last_publish_ms = ticks_add(ticks_ms(), 30_000)
        # Health, all since the start of the program
        self.reads = self.errors = self.connects = 0
        self.silent_ms = 0  # since the last good reading; summed up, because ticks wrap around on ESP32
        self.silence_tick_ms = ticks_ms()

    def mark_ok(self):
        self.reads += 1
        self.silent_ms = 0
        self.silence_tick_ms = ticks_ms()

    def mark_error(self):
        self.errors += 1

    @property
    def stale(self):
        now = ticks_ms()
        self.silent_ms += ticks_diff(now, self.silence_tick_ms)
        self.silence_tick_ms = now
        return self.silent_ms >= self.STALE_READING_MS

    def health(self):
        ok = self.ready and not self.stale
        return {
            "ok": 1 if ok else 0,
            "reads": self.reads,
            "errors": self.errors,
            "connects": self.connects,
            "silent_s": self.silent_ms // 1000,
        }

    @property
    def logger(self):
        return self.app.logger

    def get_sensor_helper(self):
        return self.app.get_sensor_helper()

    def print(self, *args):
        self.app.print(*args)

    def log_memory(self):
        self.app.log_memory()

    def get_uart_builder(self, desc):
        return self.app.get_uart_builder(desc)

    def try_measure(self, fnc):
        # The async coordinator retries on the next cycle, without blocking sleeps.
        return fnc()

    def calibrate(self, temp, humd):
        pass

    def payloads(self):
        # A generator streams one payload at a time; no combined reading dictionary.
        if False:
            yield None
