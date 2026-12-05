from ph4_sense.mods.sensor import SensorModule


class Sensor(SensorModule):
    name = "scd4x"

    def __init__(self, app):
        super().__init__(app)
        self.scd4x = None
        self.scd40_co2 = self.scd40_temp = self.scd40_hum = None

    def connect(self):
        self.print("\n - Connecting SCD40")
        from ph4_sense.sensors.scd4x import scd4x_factory

        self.scd4x = scd4x_factory(self.app.i2c, sensor_helper=self.get_sensor_helper())
        if self.scd4x:
            self.scd4x.start_periodic_measurement()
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
        except Exception as e:
            self.print("Err SDC40: ", e)
            self.logger.error("SDC40 err: {}".format(e))
            self.logger.debug("SDC40 err: {}".format(e), exc_info=e)
            return

    def payloads(self):
        if not self.scd4x:
            return
        yield (
            f"sensors/scd40{self.app.mqtt_sensor_suffix}",
            {"eCO2": self.scd40_co2, "temp": self.scd40_temp, "humidity": self.scd40_hum},
        )
