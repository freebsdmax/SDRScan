#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Explicit Rust server launcher (the default engine; ./run.sh also prefers the
# bundled Rust binary when it is present). The Python server stays available
# through ./run-python.sh or SDRSCAN_SERVER_ENGINE=python ./run.sh; both speak
# the same REST/WS protocol.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER="$(dirname "$HERE")"
BIN="$SERVER/sdrscan-server-rust"

if [ ! -x "$BIN" ]; then
    echo "sdrscan-server-rust not found in $SERVER." >&2
    echo "Build it with: cargo build --release --manifest-path rust-server/Cargo.toml" >&2
    echo "and copy target/release/sdrscan-server to $BIN" >&2
    exit 1
fi

export SDRSCAN_CONFIG="${SDRSCAN_CONFIG:-$SERVER/config.json}"
export SDRSCAN_HOME="${SDRSCAN_HOME:-$SERVER}"
echo "Settings: $SDRSCAN_CONFIG"
echo "SDR Scan (Rust) is starting - the listen address is printed below"
exec "$BIN" "$@"
