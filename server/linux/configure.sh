#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER="$(dirname "$HERE")"
PY="$HERE/.venv/bin/python"

if [ ! -x "$PY" ]; then
    PY=python3
fi

exec "$PY" "$SERVER/core/tools/configure.py"
