#!/data/data/com.termux/files/usr/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

# Experimental Termux Fobos SDR backend (libusb + termux-usb inherited fd).
# Run under termux-usb, for example:
#   termux-usb -r -e ./run-fobos.sh /dev/bus/usb/001/002
export SDRSCAN_BACKEND=fobos
export SDRSCAN_FOBOS_SERIAL="${SDRSCAN_FOBOS_SERIAL:-}"
export SDRSCAN_FOBOS_SAMPLE_RATE="${SDRSCAN_FOBOS_SAMPLE_RATE:-8000000}"
exec "$(cd "$(dirname "$0")" && pwd)/run.sh" "$@"
