"""Small lifecycle objects; no hardware imports or per-sensor tasks."""

from ph4_sense.adapters import ticks_add, ticks_ms


class SensorModule:
    name = None

    def __init__(self, app):
        self.app = app
        self.ready = False
        # Preserve the old 30s startup grace plus the publication interval.
        self.last_publish_ms = ticks_add(ticks_ms(), 30_000)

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
