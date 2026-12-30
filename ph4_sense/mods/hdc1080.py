from ph4_sense.mods.sensor import SensorModule


class Sensor(SensorModule):
    name = "hdc1080"

    def __init__(self, app):
        super().__init__(app)
        self.hdc1080 = None

    def connect(self):
        self.print("\n - Connecting HDC1080")
        from ph4_sense.sensors.hdc1080 import hdc1080_factory

        self.hdc1080 = hdc1080_factory(self.app.i2c, sensor_helper=self.get_sensor_helper())
        if not self.hdc1080:
            self.print("HDC1080 not connected")
        self.log_memory()

    def measure(self):
        self.app.temp, self.app.humd = self.hdc1080.measurements
        self.mark_ok()
