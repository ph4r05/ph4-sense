#!/usr/bin/env bash
# Update the `bed` board over USB. Options (--config, --install, serial device): see tools/deploy_esp32.sh
exec "$(dirname "${BASH_SOURCE[0]}")/../tools/deploy_esp32.sh" isense_esp32_bed "$@"
