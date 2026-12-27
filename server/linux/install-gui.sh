#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Primary server GUI is now Qt 6 / PySide6; pass --gtk to install the legacy
# GTK4/PyGObject window instead.
if [ "${1:-}" = "--gtk" ]; then
    shift
    exec "$HERE/sdrscan_server_gtk/install.sh" "$@"
fi
if [ -x "$HERE/sdrscan_server_qt/install.sh" ]; then
    exec "$HERE/sdrscan_server_qt/install.sh" "$@"
fi
exec "$HERE/sdrscan_server_gtk/install.sh" "$@"
