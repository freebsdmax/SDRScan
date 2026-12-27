#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Runs the Rust port of the server (bundled in official release tarballs as
# sdrscan-server-rust next to this linux/ directory).  The Python server stays
# available through ./run.sh; both speak the same REST/WS protocol.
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

echo "SDR Scan (Rust) is starting - the listen address is printed below"
exec "$BIN" "$@"
