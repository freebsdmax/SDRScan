#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER="$(dirname "$HERE")"
VENV="$HERE/.venv"

if [ ! -d "$VENV" ]; then
    echo "Creating virtual environment in $VENV"
    python3 -m venv "$VENV"
fi

"$VENV/bin/python" -m pip install --upgrade pip
"$VENV/bin/python" -m pip install -r "$SERVER/requirements.txt"
echo "Done. Start with ./run.sh or ./run-mock.sh"
