#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER="$(dirname "$HERE")"
CORE="$SERVER/core"
PY="$HERE/.venv/bin/python"
ENGINE="${SDRSCAN_SERVER_ENGINE:-rust}"

export SDRSCAN_CONFIG="${SDRSCAN_CONFIG:-$SERVER/config.json}"
export SDRSCAN_HOME="${SDRSCAN_HOME:-$SERVER}"

if [ "$ENGINE" != "python" ] && [ -x "$SERVER/sdrscan-server-rust" ]; then
    echo "Settings: $SDRSCAN_CONFIG"
    echo "SDR Scan (Rust) is starting - the listen address is printed below"
    exec "$SERVER/sdrscan-server-rust" "$@"
fi

if [ "$ENGINE" != "python" ]; then
    echo "sdrscan-server-rust not found in $SERVER - falling back to Python." >&2
fi

if [ ! -x "$PY" ]; then
    "$HERE/install.sh"
fi

export PYTHONPATH="$CORE"

cd "$CORE"
echo "Settings: $SDRSCAN_CONFIG"
echo "SDR Scan is starting - the listen address is printed below"
exec "$PY" -m app.main
