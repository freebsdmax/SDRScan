#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "Installing Qt runtime dependencies (needs sudo)..."
sudo apt update
sudo apt install -y python3 python3-venv python3-pip \
    libegl1 libgl1 libxkbcommon0 libxkbcommon-x11-0 \
    libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 \
    libxcb-randr0 libxcb-render-util0 libxcb-shape0 libxcb-xfixes0 \
    libxcb-xinerama0 libxcb-xkb1 libdbus-1-3 libfontconfig1 libfreetype6 \
    libwayland-client0 libwayland-cursor0 libwayland-egl1 \
    libx11-xcb1 libxi6 libxtst6

if [ ! -d "$HERE/.venv" ]; then
    python3 -m venv "$HERE/.venv"
fi

"$HERE/.venv/bin/pip" install --upgrade pip
"$HERE/.venv/bin/pip" install PySide6 websockets numpy

for ICON_SIZE in 256x256 512x512; do
    ICON_DIR="$HOME/.local/share/icons/hicolor/$ICON_SIZE/apps"
    mkdir -p "$ICON_DIR"
    cp "$HERE/sdrscan.png" "$ICON_DIR/sdrscan.png"
done
cp "$HERE/sdrscan.png" "$HOME/.local/share/icons/sdrscan.png" 2>/dev/null || true

APPS_DIR="$HOME/.local/share/applications"
mkdir -p "$APPS_DIR"
sed "s|^Exec=.*|Exec=$HERE/run.sh|" "$HERE/sdrscan-qt.desktop" > "$APPS_DIR/sdrscan-qt.desktop"

echo "Done. Run ./run.sh (or find «SDR Scan (Qt)» in the application menu)."
