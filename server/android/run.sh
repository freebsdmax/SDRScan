#!/data/data/com.termux/files/usr/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SERVER="$(dirname "$HERE")"

export PYTHONPATH="$SERVER/core"

cd "$SERVER/core"
echo "Settings: $SERVER/config.json"
echo "SDR Scan (Android) is starting - the listen address is printed below"
exec python -m app.main
