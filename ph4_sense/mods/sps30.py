from ph4_sense.mods.sensor import SensorModule


class Sensor(SensorModule):
    name = "sps30"

    def __init__(self, app):
        super().__init__(app)
        self.sps30 = None
        self.sps30_data = None

    def connect(self):
        self.print("\n - Connecting SPS30")
        if self.app.sps30_uart:
            if self.app.is_esp32:
                raise ValueError("SPS30 serial-port backend requires Python; use I2C on ESP32")
            from ph4_sense_py.sensors.sps30_uart_ada import SPS30AdaUart

            self.sps30 = SPS30AdaUart(self.app.sps30_uart, sensor_helper=self.get_sensor_helper())
            self.sps30.start()
        else:
            from ph4_sense.sensors.sps30 import sps30_factory

            self.sps30 = sps30_factory(self.app.i2c, sensor_helper=self.get_sensor_helper())
        if not self.sps30:
            self.print("SPS30 not connected")
        self.log_memory()

    def measure(self):
        if not self.sps30:
            return

        def sps30_measure_body():
            if self.sps30.data_available:
                self.sps30_data = self.sps30.read()
                self.mark_ok()

        try:
            self.try_measure(sps30_measure_body)
        except Exception as e:
            self.mark_error()
            self.print("Err SPS30: ", e)
            self.logger.error("SPS30 err: {}".format(e))
            self.logger.debug("SPS30 err: {}".format(e), exc_info=e)
            return

    def payloads(self):
        if not self.sps30 or not self.sps30_data:
            return
        yield (f"sensors/sps30{self.app.mqtt_sensor_suffix}", self.sps30_data)
