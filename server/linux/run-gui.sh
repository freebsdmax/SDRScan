#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -d "$HERE/.venv" ]; then
    "$HERE/install.sh"
fi
exec "$HERE/sdrscan_server_gtk/run.sh" "$@"
