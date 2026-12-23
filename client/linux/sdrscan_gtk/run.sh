#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ ! -x "$HERE/.venv/bin/python" ]; then
    "$HERE/install.sh"
fi

exec "$HERE/.venv/bin/python" "$HERE/app.py" "$@"
