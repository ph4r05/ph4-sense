from ph4_sense.filters import SensorFilter
from ph4_sense.mods.sensor import SensorModule


class Sensor(SensorModule):
    name = "sgp30"

    def __init__(self, app):
        super().__init__(app)
        self.sgp30 = None
        self.sgp30_co2eq = self.sgp30_tvoc = self.eth = self.h2 = 0
        self.last_sgp30_co2 = self.last_sgp30_tvoc = 0
        self.eavg_sgp30_co2 = SensorFilter(median_window=5, alpha=0.2)
        self.eavg_sgp30_tvoc = SensorFilter(median_window=5, alpha=0.2)

    def connect(self):
        self.print(" - Connecting SGP30")
        from ph4_sense.sensors.sgp30 import sgp30_factory

        self.sgp30 = sgp30_factory(
            self.app.i2c, measure_test=True, iaq_init=False, sensor_helper=self.get_sensor_helper()
        )
        if self.sgp30:
            self.sgp30.set_iaq_relative_humidity(26, 45)
            self.sgp30.iaq_init()
        else:
            self.print("SGP30 not connected")
        self.log_memory()

    def measure(self):
        if not self.sgp30:
            return
        try:
            self.sgp30_co2eq, self.sgp30_tvoc = self.sgp30.co2eq_tvoc()
            self.h2, self.eth = self.sgp30.raw_h2_ethanol()
            if self.sgp30_co2eq:
                self.last_sgp30_co2 = self.sgp30_co2eq
                self.eavg_sgp30_co2.update(self.sgp30_co2eq)
            if self.sgp30_tvoc is not None:
                self.last_sgp30_tvoc = self.sgp30_tvoc
                self.eavg_sgp30_tvoc.update(self.sgp30_tvoc)
                self.mark_ok()
        except Exception as e:
            self.mark_error()
            self.print("SGP30 err:", e)
            self.logger.error("SGP30 err: {}".format(e))
            self.logger.debug("SGP30 err: {}".format(e), exc_info=e)
            return

    def payloads(self):
        if not self.sgp30:
            return
        yield (
            f"sensors/sgp30{self.app.mqtt_sensor_suffix}",
            {
                "eCO2": self.eavg_sgp30_co2.cur,
                "TVOC": self.eavg_sgp30_tvoc.cur,
                "Eth": self.eth,
                "H2": self.h2,
                "temp": self.app.temp,
                "humidity": self.app.humd,
            },
        )
        yield (
            f"sensors/sgp30_raw{self.app.mqtt_sensor_suffix}",
            {"eCO2": self.last_sgp30_co2, "TVOC": self.last_sgp30_tvoc},
        )
        yield (
            f"sensors/sgp30_filt{self.app.mqtt_sensor_suffix}",
            {"eCO2": self.eavg_sgp30_co2.cur, "TVOC": self.eavg_sgp30_tvoc.cur},
        )

    def calibrate(self, temp, humd):
        self.sgp30.set_iaq_relative_humidity(temp, humd)
