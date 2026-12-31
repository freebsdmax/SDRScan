#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Explicit USRP B200mini mode (in-process sdrscan-uhd.so + system libuhd).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export SDRSCAN_BACKEND=b200
exec "$HERE/run.sh" "$@"
