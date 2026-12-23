#!/data/data/com.termux/files/usr/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail
export SDRSCAN_BACKEND=mock
exec "$(cd "$(dirname "$0")" && pwd)/run.sh" "$@"
