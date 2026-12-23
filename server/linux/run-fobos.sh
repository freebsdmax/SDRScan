#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

# Native RigExpert Fobos SDR backend (requires libusb-1.0 and the agile
# firmware; hw rev 2.x/3.x/4.x). The receiver is opened through libusb, so no
# rtl_tcp or SDRplay API is needed for it.
export SDRSCAN_BACKEND=fobos
export SDRSCAN_FOBOS_SERIAL="${SDRSCAN_FOBOS_SERIAL:-}"
export SDRSCAN_FOBOS_SAMPLE_RATE="${SDRSCAN_FOBOS_SAMPLE_RATE:-8000000}"

exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/run.sh" "$@"
