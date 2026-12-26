# Local instance

Update a board that is already configured (USB). Checks it is the `bed` board, backs up its files to
`isense_esp32_bed/build/` (git-ignored), copies `ph4_sense/`, `main.py`, `boot.py`, and keeps the board's `config.json`:
```shell
isense_esp32_bed/deploy.sh                      # or: deploy.sh /dev/cu.usbserial-XXXX
```

First install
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
