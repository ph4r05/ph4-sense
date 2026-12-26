# Local instance

Checks it is the right board, backs up its files to `isense_esp32_bed/build/` (git-ignored), copies `ph4_sense/`, `main.py`, `boot.py`:
```shell
isense_esp32_bed/deploy.sh               # update the code, keep the config.json of the board
isense_esp32_bed/deploy.sh --config      # also write config.json, for example after a new WiFi password
isense_esp32_bed/deploy.sh --install     # first install of an empty board
```
Add a serial device (`/dev/cu.usbserial-XXXX`) if several boards are connected. The backup contains the WiFi password, delete old ones.

`config.json` is made right before the copy from `private/isense_esp32_bed/config.json` and `.env`, see "Device configs" in the
[main README](../README.md#device-configs). Without a private template: create `isense_esp32_bed/config.json` from `config-example.json`.

```shell
# UDP monitor
while true; do nc -ul 9998; done
```
