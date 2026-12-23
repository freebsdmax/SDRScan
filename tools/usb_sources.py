# SPDX-License-Identifier: GPL-3.0-or-later
import io
import tarfile
import urllib.request
import zipfile
from pathlib import Path

SRC = Path(r"D:\sdrscan\android-usb\src")
SRC.mkdir(parents=True, exist_ok=True)


def fetch(url: str, target: Path) -> None:
    if target.exists() and target.stat().st_size > 1000:
        print("have", target.name)
        return
    print("downloading", url)
    data = urllib.request.urlopen(url, timeout=300).read()
    target.write_bytes(data)
    print("  ", len(data), "bytes")


fetch(
    "https://github.com/libusb/libusb/releases/download/v1.0.27/libusb-1.0.27.tar.bz2",
    SRC / "libusb-1.0.27.tar.bz2",
)
fetch(
    "https://codeload.github.com/osmocom/rtl-sdr/zip/refs/heads/master",
    SRC / "rtl-sdr-master.zip",
)
fetch(
    "https://raw.githubusercontent.com/termux/termux-packages/master/packages/libusb/termux-usb-support.patch",
    SRC / "termux-usb-support.patch",
)

for archive in list(SRC.iterdir()):
    if archive.name.startswith("libusb-1.0.27") and archive.suffix == ".bz2":
        out = SRC / "libusb-1.0.27"
        if not out.exists():
            with tarfile.open(archive, "r:bz2") as tar:
                tar.extractall(SRC)
            print("extracted libusb")
    if archive.name.startswith("rtl-sdr-master") and archive.suffix == ".zip":
        out = SRC / "rtl-sdr"
        if not out.exists():
            with zipfile.ZipFile(archive) as zf:
                zf.extractall(SRC / "rtl-sdr-tmp")
            (SRC / "rtl-sdr-tmp" / "rtl-sdr-master").rename(out)
            (SRC / "rtl-sdr-tmp").rmdir()
            print("extracted rtl-sdr")

print("done")
