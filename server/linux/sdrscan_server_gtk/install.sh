#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "Installing GTK4 / PyGObject for the server window (needs sudo)..."
if command -v apt-get >/dev/null 2>&1; then
    sudo apt-get update
    sudo apt-get install -y python3-gi gir1.2-gtk-4.0
elif command -v dnf >/dev/null 2>&1; then
    sudo dnf install -y python3-gobject gtk4
elif command -v pacman >/dev/null 2>&1; then
    sudo pacman -S --needed --noconfirm python-gobject gtk4
else
    echo "Unknown package manager. Install PyGObject and GTK4 (python3-gi, gir1.2-gtk-4.0) manually." >&2
fi

chmod +x "$HERE/run.sh" "$HERE/install.sh" 2>/dev/null || true

ICON_DIR="$HOME/.local/share/icons/hicolor/256x256/apps"
mkdir -p "$ICON_DIR"
cp "$HERE/sdrscan-server.png" "$ICON_DIR/sdrscan-server.png"

APPS_DIR="$HOME/.local/share/applications"
mkdir -p "$APPS_DIR"
sed "s|^Exec=.*|Exec=$HERE/run.sh|" "$HERE/sdrscan-server-gui.desktop" > "$APPS_DIR/sdrscan-server-gui.desktop"

echo "Done. Start the server window with ./run.sh (or from the applications menu)."
