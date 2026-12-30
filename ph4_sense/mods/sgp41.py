from ph4_sense.mods.sensor import SensorModule


class Sensor(SensorModule):
    name = "sgp41"

    def __init__(self, app):
        super().__init__(app)
        self.sgp41 = None
        self.sgp41_filter_voc = self.sgp41_filter_nox = None
        self.sgp41_sraw_voc = self.sgp41_sraw_nox = None

    def connect(self):
        self.print(" - Connecting SGP41")
        from ph4_sense.sensirion import NoxGasIndexAlgorithm, VocGasIndexAlgorithm
        from ph4_sense.sensors.sgp41 import sgp41_factory

        self.sgp41 = sgp41_factory(
            self.app.i2c, measure_test=True, iaq_init=True, sensor_helper=self.get_sensor_helper()
        )
        if self.sgp41:
            self.sgp41_filter_voc = VocGasIndexAlgorithm(sampling_interval=self.app.measure_loop_ms / 1000.0)
            self.sgp41_filter_nox = NoxGasIndexAlgorithm(sampling_interval=self.app.measure_loop_ms / 1000.0)
        else:
            self.print("SGP41 not connected")
        self.log_memory()

    def measure(self):
        if not self.sgp41:
            return
        try:
            self.sgp41_sraw_voc, self.sgp41_sraw_nox = self.sgp41.measure_raw(*self.app.get_humd_temp())
            self.sgp41_filter_voc.process(self.sgp41_sraw_voc)
            self.sgp41_filter_nox.process(self.sgp41_sraw_nox)
            self.mark_ok()
        except Exception as e:
            self.mark_error()
            self.print("SGP41 err:", e)
            self.logger.error("SGP41 err: {}".format(e))
            self.logger.debug("SGP41 err: {}".format(e), exc_info=e)
            return

    def payloads(self):
        if not self.sgp41:
            return
        yield (
            f"sensors/sgp41{self.app.mqtt_sensor_suffix}",
            {
                "NOX": self.sgp41_filter_nox.get_gas_index(),
                "TVOC": self.sgp41_filter_voc.get_gas_index(),
                "sraw_voc": self.sgp41_sraw_voc,
                "sraw_nox": self.sgp41_sraw_nox,
                "temp": self.app.temp,
                "humidity": self.app.humd,
            },
        )
