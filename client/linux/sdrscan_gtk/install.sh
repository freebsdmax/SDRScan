#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "Installing system packages (needs sudo)..."
sudo apt update
sudo apt install -y python3-gi python3-gi-cairo python3-cairo python3-numpy python3-venv \
    gir1.2-gtk-4.0 gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 \
    gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-bad \
    libgstreamer1.0-0

if [ ! -d "$HERE/.venv" ]; then
    python3 -m venv --system-site-packages "$HERE/.venv"
fi

"$HERE/.venv/bin/pip" install --upgrade pip
"$HERE/.venv/bin/pip" install websockets

for ICON_SIZE in 256x256 512x512; do
    ICON_DIR="$HOME/.local/share/icons/hicolor/$ICON_SIZE/apps"
    mkdir -p "$ICON_DIR"
    cp "$HERE/sdrscan.png" "$ICON_DIR/sdrscan.png"
done
cp "$HERE/sdrscan.png" "$HOME/.local/share/icons/sdrscan.png" 2>/dev/null || true

APPS_DIR="$HOME/.local/share/applications"
mkdir -p "$APPS_DIR"
sed "s|^Exec=.*|Exec=$HERE/run.sh|" "$HERE/sdrscan.desktop" > "$APPS_DIR/sdrscan.desktop"

echo "Done. Run ./run.sh"
