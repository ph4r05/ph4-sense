# Third-party material

These parts are not covered by the [Ask First License](LICENSE). They stay under their own licenses, also where we changed them.

| File | From | Copyright | License |
|---|---|---|---|
| `haaska/haaska/haaska.py` | [mike-grant/haaska](https://github.com/mike-grant/haaska), changes in `haaska/UPSTREAM.md` | 2015 Michael Auchter, 2018 Phil Frost (bitglue), 2018 Mike Grant and contributors | [MIT](haaska/haaska/LICENSE) |
| `ph4_sense/sensirion.py` | Port of [Sensirion/gas-index-algorithm](https://github.com/Sensirion/gas-index-algorithm) | 2021 Sensirion AG; Python port Dusan Klinec (port: MIT) | [BSD-3-Clause](LICENSES/BSD-3-Clause-Sensirion.txt) |
| `ph4_sense/sensors/athx0_mp.py` | Adafruit CircuitPython AHTx0 | 2020 Kattni Rembor for Adafruit Industries | [MIT](LICENSES/MIT.txt) |
| `ph4_sense/sensors/ccs811_mp_base.py` | Adafruit CircuitPython CCS811 | 2017 Dean Miller for Adafruit Industries | [MIT](LICENSES/MIT.txt) |
| `ph4_sense/sensors/hdc1080_mp.py`, `ph4_sense_py/sensors/hdc1080_ada.py` | [jposada202020/MicroPython_HDC1080](https://github.com/jposada202020/MicroPython_HDC1080) | 2023 Jose D. Montoya | [MIT](LICENSES/MIT.txt) |
| `ph4_sense/sensors/scd4x_mp.py` | Adafruit CircuitPython SCD4X, [peter-l5/MicroPython_SCD4X](https://github.com/peter-l5/MicroPython_SCD4X) | 2017 Scott Shawcroft, 2021 ladyada for Adafruit Industries, 2022-2023 peter-l5 | [MIT](LICENSES/MIT.txt) |
| `ph4_sense/sensors/sgp30_mp.py` | Adafruit SGP30, fantasticdonkey/uSGP30 | 2017 ladyada for Adafruit Industries; Alexandre Marquet | [MIT](LICENSES/MIT.txt) |
| `ph4_sense/sensors/sps30_base.py`, `sps30_mp.py`, `ph4_sense_py/sensors/sps30_ada.py` | Adafruit CircuitPython SPS30 | 2021 Kevin J. Walters | [MIT](LICENSES/MIT.txt) |
| `ph4_sense_py/sensors/sps30_uart_ada.py` | SPS30 UART driver | 2018 Szymon Jakubiak | MIT, text in the file |
| Register classes in `ph4_sense/support/i2c_base.py` | [Adafruit CircuitPython Register](https://github.com/adafruit/Adafruit_CircuitPython_Register) | 2016 Adafruit Industries | [MIT](LICENSES/MIT.txt) |
| `ph4_tuya_esp32bridge/docs/option-a-posix-sdk/log.h` | [rxi/log.c](https://github.com/rxi/log.c) | 2020 rxi | [MIT](LICENSES/MIT.txt) |
| `ph4_tuya_esp32bridge/**/tuya_cacert.h`, wrappers in `docs/option-a-posix-sdk/` based on the SDK, submodule `tuya-iot-core-sdk` | [tuya/tuya-iot-core-sdk](https://github.com/tuya/tuya-iot-core-sdk) | Tuya | [MIT](LICENSES/MIT.txt) |
| `ph4_tuyaopen_esp32bridge/src/app_main.c` | Changed version of `switch_demo` from [tuya/TuyaOpen](https://github.com/tuya/TuyaOpen) | 2021-2025 Tuya Inc. | [Apache-2.0](LICENSES/Apache-2.0.txt) |

Packages that are only installed as dependencies are not part of this repository and have their own licenses.

Is something of yours missing or wrong here? Please open an issue.
