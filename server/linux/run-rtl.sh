#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

export SDRSCAN_BACKEND=rtltcp
export SDRSCAN_RTL_TCP_HOST="${SDRSCAN_RTL_TCP_HOST:-127.0.0.1}"
export SDRSCAN_RTL_TCP_PORT="${SDRSCAN_RTL_TCP_PORT:-1234}"

exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/run.sh" "$@"
