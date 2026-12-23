#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER="$(dirname "$HERE")"
CORE="$SERVER/core"
PY="$HERE/.venv/bin/python"

if [ ! -x "$PY" ]; then
    "$HERE/install.sh"
fi

export PYTHONPATH="$CORE"

cd "$CORE"
echo "Settings: ${SDRSCAN_CONFIG:-$SERVER/config.json}"
echo "SDR Scan is starting - the listen address is printed below"
exec "$PY" -m app.main
