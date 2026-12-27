#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -d "$HERE/.venv" ]; then
    "$HERE/install.sh"
fi

# Qt 6 / PySide6 window is the default; set SDRSCAN_SERVER_GUI=gtk to use the
# legacy GTK4 window (if the Qt directory is missing it falls back anyway).
if [ "${SDRSCAN_SERVER_GUI:-qt}" = "gtk" ]; then
    exec "$HERE/sdrscan_server_gtk/run.sh" "$@"
fi
if [ -x "$HERE/sdrscan_server_qt/run.sh" ]; then
    exec "$HERE/sdrscan_server_qt/run.sh" "$@"
fi
exec "$HERE/sdrscan_server_gtk/run.sh" "$@"
