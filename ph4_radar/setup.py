from setuptools import find_packages, setup

setup(
    name="ph4-radar",
    version="0.1.0",
    description="Digest daemon for the Apollo R_PRO-1 mmWave sensor (ESPHome native API -> frames -> MQTT/Influx)",
    url="https://github.com/ph4r05/ph4-sense",
    license="LicenseRef-ph4-sense-Ask-First-1.0",
    packages=find_packages(),
    python_requires=">=3.11",
    install_requires=["aioesphomeapi>=40", "paho-mqtt>=2", "pyyaml"],
    extras_require={"test": ["pytest"]},
    entry_points={"console_scripts": ["ph4-radar = ph4_radar.cli:main"]},
)
