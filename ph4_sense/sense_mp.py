"""ESP32 entry point. Only this layer imports MicroPython hardware APIs."""

import machine
import network

from ph4_sense.adapters import ticks_diff, ticks_ms, updateLogger
from ph4_sense.async_support import sleep_ms
from ph4_sense.logger_mp import MpLogger
from ph4_sense.sense import Sensei
from ph4_sense.support.uart_mp import UartMp


class SenseiMp(Sensei):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        updateLogger(MpLogger(self.log_fnc))

    def log_fnc(self, level, msg, *args, **kwargs):
        if level >= 20:
            self.print("log[{}]: {}".format(level, msg % args if args else msg))

    def start_bus(self):
        self.i2c = machine.SoftI2C(scl=machine.Pin(self.scl_pin), sda=machine.Pin(self.sda_pin))
        self.i2c.start()

    def get_uart_builder(self, desc):
        if desc["type"] != "uart":
            raise ValueError("Only uart type is supported")

        def builder(**kwargs):
            return UartMp(machine.UART(desc["port"], **kwargs))

        return builder

    def wifi_connected(self):
        return not self.has_wifi or (self.sta_if is not None and self.sta_if.isconnected())

    async def aconnect_wifi(self):
        if not self.has_wifi:
            return
        if self.sta_if is None:
            self.sta_if = network.WLAN(network.STA_IF)
        self.sta_if.active(True)
        if self.sta_if.isconnected():
            return
        if not self.wifi_ssid:
            raise ValueError("WiFi is not configured")
        self.sta_if.disconnect()
        self.sta_if.connect(self.wifi_ssid, self.wifi_passphrase)
        started = ticks_ms()
        while not self.sta_if.isconnected():
            if self.sta_if.status() < 0 or ticks_diff(ticks_ms(), started) >= self.network_timeout * 1000:
                raise OSError("WiFi connection failed")
            await sleep_ms(200)
        self.print("WiFi connected:", self.sta_if.ifconfig())


def main(**kwargs):
    SenseiMp(**kwargs).main()


if __name__ == "__main__":
    main()
