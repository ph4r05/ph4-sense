from ph4_sense.mods.sensor import SensorModule


class Sensor(SensorModule):
    name = "zh03b"

    def __init__(self, app):
        super().__init__(app)
        self.zh03b = None
        self.zh03b_data = None

    def connect(self):
        self.print("\n - Connecting ZH03b")
        if self.app.zh03b_uart:
            from ph4_sense.sensors.zh03b_uart_base import Zh03bUartBase

            self.zh03b = Zh03bUartBase(
                None, uart_builder=self.get_uart_builder(self.app.zh03b_uart), sensor_helper=self.get_sensor_helper()
            )
            self.zh03b.dormant_mode(to_dormant=False)
            self.zh03b.set_qa()
        else:
            self.print("ZH03b uart is required")
        if not self.zh03b:
            self.print("ZH03b not connected")
        self.log_memory()

    def measure(self):
        if not self.zh03b:
            return
        try:
            reading = self.zh03b.qa_read_sample()
            if reading is None:
                return
            self.zh03b_data = reading
            self.mark_ok()
            self.print("ZH03b data {}".format(self.zh03b_data))
        except Exception as e:
            self.mark_error()
            self.print("Err ZH03b: ", e)
            self.logger.error("ZH03b err: {}".format(e))
            self.logger.debug("ZH03b err: {}".format(e), exc_info=e)
            return

    def payloads(self):
        if not self.zh03b or not self.zh03b_data or len(self.zh03b_data) < 3:
            return
        yield (
            f"sensors/zh03b{self.app.mqtt_sensor_suffix}",
            {"pm10": self.zh03b_data[0], "pm25": self.zh03b_data[1], "pm100": self.zh03b_data[2]},
        )
