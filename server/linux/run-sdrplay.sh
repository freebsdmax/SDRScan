#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

# Native SDRplay API 3.x backend (requires the SDRplay API Linux package and its
# service/driver, normally installed under /usr/local/lib/libsdrplay_api.so).
export SDRSCAN_BACKEND=sdrplay
export SDRSCAN_SDRPLAY_SERIAL="${SDRSCAN_SDRPLAY_SERIAL:-}"
export SDRSCAN_SDRPLAY_SAMPLE_RATE="${SDRSCAN_SDRPLAY_SAMPLE_RATE:-2400000}"

exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/run.sh" "$@"
