#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "Installing Qt 6 runtime libraries for the server window (needs sudo)..."
if command -v apt-get >/dev/null 2>&1; then
    sudo apt-get update
    sudo apt-get install -y python3 python3-venv python3-pip \
        libegl1 libgl1 libxkbcommon0 libxkbcommon-x11-0 \
        libxcb-cursor0 libxcb-icccm4 libxcb-image0 libxcb-keysyms1 \
        libxcb-randr0 libxcb-render-util0 libxcb-shape0 libxcb-xfixes0 \
        libxcb-xinerama0 libxcb-xkb1 libdbus-1-3 libfontconfig1 libfreetype6 \
        libwayland-client0 libwayland-cursor0 libwayland-egl1 \
        libx11-xcb1 libxi6 libxtst6
elif command -v dnf >/dev/null 2>&1; then
    sudo dnf install -y python3 python3-pip \
        mesa-libEGL mesa-libGL libxkbcommon libxkbcommon-x11 \
        xcb-util-cursor libxcb libX11 libXi libXtst libwayland-client \
        fontconfig freetype dbus-libs
elif command -v pacman >/dev/null 2>&1; then
    sudo pacman -S --needed --noconfirm python python-pip \
        libxkbcommon libxkbcommon-x11 xcb-util-cursor libxcb libxi libxtst \
        libgl libegl wayland fontconfig freetype2 dbus
else
    echo "Unknown package manager. Install the Qt 6 runtime libraries (XCB/Wayland/EGL/GL/fontconfig/dbus) manually." >&2
fi

# The GUI gets its own small venv with PySide6 only. The server core keeps
# using the separate venv created by ../install.sh (server/linux/.venv).
if [ ! -x "$HERE/.venv/bin/python" ]; then
    python3 -m venv "$HERE/.venv"
fi

"$HERE/.venv/bin/python" -m pip install --upgrade pip
"$HERE/.venv/bin/python" -m pip install PySide6

chmod +x "$HERE/run.sh" "$HERE/install.sh" 2>/dev/null || true

ICON_DIR="$HOME/.local/share/icons/hicolor/256x256/apps"
mkdir -p "$ICON_DIR"
cp "$HERE/sdrscan-server.png" "$ICON_DIR/sdrscan-server.png"

APPS_DIR="$HOME/.local/share/applications"
mkdir -p "$APPS_DIR"
sed "s|^Exec=.*|Exec=$HERE/run.sh|" "$HERE/sdrscan-server-gui.desktop" > "$APPS_DIR/sdrscan-server-gui.desktop"

echo "Done. Start the server window with ./run.sh (or find <SDR Scan Server> in the application menu)."
