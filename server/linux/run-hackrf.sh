#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

# Native HackRF One backend (requires libhackrf0; USB 1d50:6089). The
# receiver is opened through libhackrf/libusb, so no rtl_tcp or SDRplay API
# is needed for it.
export SDRSCAN_BACKEND=hackrf
export SDRSCAN_HACKRF_SERIAL="${SDRSCAN_HACKRF_SERIAL:-}"
export SDRSCAN_HACKRF_SAMPLE_RATE="${SDRSCAN_HACKRF_SAMPLE_RATE:-8000000}"

exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/run.sh" "$@"
