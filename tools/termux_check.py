# SPDX-License-Identifier: GPL-3.0-or-later
import urllib.request
from pathlib import Path

base = "https://packages.termux.dev/apt/termux-main/"
text = urllib.request.urlopen(base + "dists/stable/main/binary-x86_64/Packages", timeout=120)
data = text.read().decode("utf-8", "ignore")
names = [line[9:].strip() for line in data.splitlines() if line.startswith("Package: ")]
print("rtl/tlsdr packages:")
for name in names:
    low = name.lower()
    if "rtl" in low or "tlsdr" in low or "sdr" in low:
        print("  ", name)

blob = Path(r"D:\sdrscan\android-usb\libusb\data\data\com.termux\files\usr\lib\libusb-1.0.so").read_bytes()
print("\nUSB patch strings in Termux libusb:")
for needle in [b"TERMUX", b"USB_FD", b"termux", b"wrap_sys_device"]:
    print("  ", needle, blob.count(needle))
