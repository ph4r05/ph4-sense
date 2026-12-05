# Local instance

Install
```shell
# whole library, recursively (brings the mods/ subdirectory with per-sensor modules)
mpremote cp -r ph4_sense/ :
# instance files; create config.json from config-example.json first
mpremote cp isense_esp32_bed/main.py :
mpremote cp isense_esp32_bed/boot.py :
mpremote cp isense_esp32_bed/config.json :
```

```shell
# UDP monitor
while true; do nc -ul 9998; done
```
