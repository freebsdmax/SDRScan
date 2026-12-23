#!/data/data/com.termux/files/usr/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

echo "== SDR Scan server: Termux install =="
pkg update -y
pkg install -y python python-numpy rtl-sdr termux-api libusb

python -m pip install --upgrade pip
# numpy comes from the Termux package to avoid a long source build
python -m pip install fastapi uvicorn pydantic

echo
echo "Done. Next:"
echo "  1) termux-wake-lock"
echo "  2) ./run-mock.sh    (demo, no dongle)"
echo "  3) see README.md for the USB dongle setup"
