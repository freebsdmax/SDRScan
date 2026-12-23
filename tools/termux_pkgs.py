# SPDX-License-Identifier: GPL-3.0-or-later
import io
import lzma
import re
import tarfile
import urllib.request
from pathlib import Path

BASE = "https://packages.termux.dev/apt/termux-main/"
OUT = Path(r"D:\sdrscan\android-usb")
OUT.mkdir(parents=True, exist_ok=True)

index_url = BASE + "dists/stable/main/binary-x86_64/Packages"
text = urllib.request.urlopen(index_url, timeout=120).read().decode("utf-8", "ignore")

stanzas = {}
current = {}
for line in text.splitlines():
    if not line.strip():
        if current:
            stanzas[current.get("Package", "")] = current
            current = {}
        continue
    if line.startswith(" ") or ":" not in line:
        continue
    key, _, value = line.partition(":")
    current[key.strip()] = value.strip()

wanted = ["rtl-sdr", "librtlsdr", "libusb", "libc++"]
for name in wanted:
    pkg = stanzas.get(name)
    if not pkg:
        print(name, "NOT FOUND")
        continue
    print(name, "version", pkg.get("Version"), "depends", pkg.get("Depends"))
    print("  ", pkg.get("Filename"))


def ar_members(data: bytes):
    if not data.startswith(b"!<arch>\n"):
        raise ValueError("not an ar archive")
    pos = 8
    while pos + 60 <= len(data):
        header = data[pos:pos + 60]
        name = header[:16].decode("ascii", "ignore").strip().rstrip("/")
        size = int(header[48:58].decode("ascii").strip())
        start = pos + 60
        yield name, data[start:start + size]
        pos = start + size + (size % 2)


def extract_deb(name: str) -> None:
    pkg = stanzas.get(name)
    if not pkg:
        return
    url = BASE + pkg["Filename"]
    target = OUT / Path(url).name
    if not target.exists():
        print("downloading", url)
        target.write_bytes(urllib.request.urlopen(url, timeout=180).read())
    data = target.read_bytes()
    pkg_dir = OUT / name
    pkg_dir.mkdir(exist_ok=True)
    for member, payload in ar_members(data):
        if not member.startswith("data.tar"):
            continue
        raw = lzma.decompress(payload) if member.endswith(".xz") else payload
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
            tar.extractall(pkg_dir, filter="data")
        print("extracted", name, "->", pkg_dir)


for name in ["libusb", "librtlsdr", "rtl-sdr"]:
    extract_deb(name)

print("\nfiles of interest:")
for path in OUT.rglob("*"):
    if path.is_file() and (path.suffix == ".so" or "rtl_tcp" in path.name):
        print("  ", path)
