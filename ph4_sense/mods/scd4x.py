from ph4_sense.adapters import sleep_ms, ticks_diff, ticks_ms
from ph4_sense.mods.sensor import SensorModule


class Sensor(SensorModule):
    name = "scd4x"
    # A new reading comes every ~5 s. The sensor sometimes acknowledges the start command but never
    # measures, or falls back to idle later (e.g. after a supply glitch). It then answers "no data"
    # without any error, so silence is the only symptom. Restart after 3 missed readings.
    STALE_MS = 15000

    def __init__(self, app):
        super().__init__(app)
        self.scd4x = None
        self.scd40_co2 = self.scd40_temp = self.scd40_hum = None
        self.last_data_ms = ticks_ms()

    def connect(self):
        self.print("\n - Connecting SCD40")
        from ph4_sense.sensors.scd4x import scd4x_factory

        self.scd4x = scd4x_factory(self.app.i2c, sensor_helper=self.get_sensor_helper())
        if self.scd4x:
            self.scd4x.start_periodic_measurement()
            self.last_data_ms = ticks_ms()
        else:
            self.print("SCD4x not connected")
        self.log_memory()

    def measure(self):
        if not self.scd4x:
            return
        try:
            if self.scd4x.data_ready:
                self.scd40_co2 = self.scd4x.CO2
                self.scd40_temp = self.scd4x.temperature
                self.scd40_hum = self.scd4x.relative_humidity
                if self.scd40_co2:
                    self.last_data_ms = ticks_ms()
        except Exception as e:
            self.print("Err SDC40: ", e)
            self.logger.error("SDC40 err: {}".format(e))
            self.logger.debug("SDC40 err: {}".format(e), exc_info=e)
        if ticks_diff(ticks_ms(), self.last_data_ms) >= self.STALE_MS:
            self.restart()

    def restart(self):
        self.print("SCD40 no data for {} s, restarting it".format(self.STALE_MS // 1000))
        # Do not keep publishing the last reading, nor use it to compensate other sensors.
        self.scd40_co2 = self.scd40_temp = self.scd40_hum = None
        self.last_data_ms = ticks_ms()  # next attempt after another STALE_MS
        try:
            self.scd4x.reinit()
            sleep_ms(30)
            self.scd4x.start_periodic_measurement()
        except Exception as e:
            self.print("SCD40 restart failed:", e)

    def payloads(self):
        if not self.scd4x:
            return
        yield (
            f"sensors/scd40{self.app.mqtt_sensor_suffix}",
            {"eCO2": self.scd40_co2, "temp": self.scd40_temp, "humidity": self.scd40_hum},
        )
