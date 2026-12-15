#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
export SDRSCAN_BACKEND=mock
exec "$(cd "$(dirname "$0")" && pwd)/run.sh" "$@"
