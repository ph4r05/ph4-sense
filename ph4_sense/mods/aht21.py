from ph4_sense.mods.sensor import SensorModule


class Sensor(SensorModule):
    name = "aht21"

    def __init__(self, app):
        super().__init__(app)
        self.aht21 = None

    def connect(self):
        self.print("\n - Connecting AHT21")
        from ph4_sense.sensors.athx0 import ahtx0_factory

        self.aht21 = ahtx0_factory(self.app.i2c, sensor_helper=self.get_sensor_helper())
        if not self.aht21:
            self.print("AHT21 not connected")
        self.log_memory()

    def measure(self):
        self.app.temp, self.app.humd = self.aht21.read_temperature_humidity()
        self.mark_ok()
