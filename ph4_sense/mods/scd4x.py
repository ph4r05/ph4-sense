from ph4_sense.adapters import sleep_ms, ticks_diff, ticks_ms
from ph4_sense.mods.sensor import SensorModule


class Sensor(SensorModule):
    name = "scd4x"
    # A new reading comes every ~5 s. The sensor sometimes acknowledges the start command but never
    # measures, or falls back to idle later (e.g. after a supply glitch). It then answers "no data"
    # without any error, so silence is the only symptom. Restart after 3 missed readings.
    STALE_MS = 15000
    WARM_UP_MS = 180000  # after a start it reads about 3 C too warm, 8 % too dry and up to 200 ppm off, not published
    STABLE_MS = 300000  # measuring this long since its start counts as recovered

    def __init__(self, app):
        super().__init__(app)
        self.scd4x = None
        self.scd40_co2 = self.scd40_temp = self.scd40_hum = None
        self.last_data_ms = ticks_ms()
        self.silent_since_ms = self.last_data_ms  # last good reading or connect; restarts do not move it
        self.waiting = True  # the next reading is worth a log line
        self.restarts = 0  # since it last measured for STABLE_MS
        self.started_ms = self.last_data_ms
        self.last_error = None
        self.warm = False  # kept as a flag, a time difference is wrong after some days on ESP32 (ticks wrap around)

    def connect(self):
        self.print("\n - Connecting SCD40")
        from ph4_sense.sensors.scd4x import scd4x_factory

        self.scd4x = scd4x_factory(self.app.i2c, sensor_helper=self.get_sensor_helper())
        if self.scd4x:
            # The driver has just stopped the sensor, so it must be idle and answer here.
            self.print("SCD40 before start:", self.describe_state())
            self.scd4x.start_periodic_measurement()
            self.last_data_ms = self.silent_since_ms = self.started_ms = ticks_ms()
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
                    self.on_reading()
        except Exception as e:
            err = self.error_text(e)
            if err != self.last_error:  # once per outage, restart() keeps reporting the state
                self.print("SCD40 error:", err)
                self.logger.debug("SCD40 error: {}".format(err), exc_info=e)
            self.last_error = err
        if ticks_diff(ticks_ms(), self.last_data_ms) >= self.STALE_MS:
            self.restart()

    def on_reading(self):
        self.mark_ok()
        now = ticks_ms()
        if ticks_diff(now, self.started_ms) >= self.WARM_UP_MS:
            self.warm = True
        if self.waiting and self.verbose():
            self.print(
                "SCD40 is measuring: {} ppm, {} s after the start or last reading, {} restarts".format(
                    self.scd40_co2, ticks_diff(now, self.silent_since_ms) // 1000, self.restarts
                )
            )
        self.waiting = False
        if self.restarts and ticks_diff(now, self.started_ms) >= self.STABLE_MS:
            self.print("SCD40 is stable again after {} restarts".format(self.restarts))
            self.restarts = 0
        self.last_error = None
        self.last_data_ms = self.silent_since_ms = now

    @staticmethod
    def error_text(e):
        # The driver wraps the I2C error in a general message, the cause has the errno (CPython only).
        return repr(getattr(e, "__cause__", None) or e)

    def describe_state(self):
        """Data-ready word and serial number. While measuring, the sensor rejects the serial number command,
        so an answer means it is idle. No answer to either means it is off the bus."""
        try:
            self.scd4x.data_ready
            buf = self.scd4x._buffer
            status = "0x{:02x}{:02x}".format(buf[0], buf[1])
        except Exception as e:
            status = "error ({})".format(self.error_text(e))
        try:
            serial = "".join("{:02x}".format(x) for x in self.scd4x.serial_number) + " (idle)"
        except Exception as e:
            serial = "no answer ({})".format(self.error_text(e))
        return "data-ready {}, serial {}".format(status, serial)

    def verbose(self):
        # The first five restarts, then every 20th (5-10 minutes), so that a bad sensor does not flood the log.
        return self.restarts <= 5 or self.restarts % 20 == 0

    def restart(self):
        self.mark_error()  # silence is its only symptom, so one error for each restart, not for each failed call
        self.restarts += 1
        verbose = self.verbose()
        if verbose:
            silent_s = ticks_diff(ticks_ms(), self.silent_since_ms) // 1000
            ran_s = 0 if self.waiting else ticks_diff(self.last_data_ms, self.started_ms) // 1000
            self.print(
                "SCD40 no data for {} s, measured for {} s since its start, restart {}:".format(
                    silent_s, ran_s, self.restarts
                ),
                self.describe_state(),
            )
        self.waiting = True
        self.warm = False
        # Do not keep publishing the last reading, nor use it to compensate other sensors.
        self.scd40_co2 = self.scd40_temp = self.scd40_hum = None
        self.last_data_ms = ticks_ms()  # next attempt after another STALE_MS
        try:
            self.scd4x.reinit()
            sleep_ms(30)
            if verbose:
                self.print("SCD40 after stop and reinit:", self.describe_state())
            self.scd4x.start_periodic_measurement()
            self.started_ms = ticks_ms()
        except Exception as e:
            if verbose:
                self.print("SCD40 restart failed:", self.error_text(e))

    def payloads(self):
        if not self.scd4x:
            return
        yield (
            f"sensors/scd40{self.app.mqtt_sensor_suffix}",
            {"eCO2": self.scd40_co2, "temp": self.scd40_temp, "humidity": self.scd40_hum},
        )
