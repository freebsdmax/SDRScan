#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Explicit Python server launcher. Rust is the default engine; use this script
# (or SDRSCAN_SERVER_ENGINE=python ./run.sh) to run the Python core instead.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export SDRSCAN_SERVER_ENGINE=python
exec "$HERE/run.sh" "$@"
