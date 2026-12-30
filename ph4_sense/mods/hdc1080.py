from ph4_sense.filters import FloatingMedian
from ph4_sense.mods.sensor import SensorModule


class Sensor(SensorModule):
    name = "hdc1080"

    def __init__(self, app):
        super().__init__(app)
        self.hdc1080 = None
        self.temp_median = FloatingMedian(5)
        self.humd_median = FloatingMedian(5)

    def connect(self):
        self.print("\n - Connecting HDC1080")
        from ph4_sense.sensors.hdc1080 import hdc1080_factory

        self.hdc1080 = hdc1080_factory(self.app.i2c, sensor_helper=self.get_sensor_helper())
        if not self.hdc1080:
            self.print("HDC1080 not connected")
        self.log_memory()

    def measure(self):
        temp, humd = self.hdc1080.measurements
        # A disturbed transfer gives all zeros or all ones: -40 C or 100 %. The driver has no checksum to notice it.
        if temp <= -39 or temp >= 100 or humd <= 0 or humd >= 99.9:
            raise ValueError("bad reading {} C, {} %".format(temp, humd))
        # The median removes the rest, for example a single 42.5 C between readings of 27 C
        self.app.temp = self.temp_median.update(temp)
        self.app.humd = self.humd_median.update(humd)
        self.mark_ok()
