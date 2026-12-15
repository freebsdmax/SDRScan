#!/usr/bin/env bash
set -euo pipefail
export SDRSCAN_BACKEND=mock
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/run.sh" "$@"
