# SPDX-License-Identifier: GPL-3.0-or-later
"""Generate SDR Scan icons for Windows, Android and Linux."""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(r"D:\sdrscan")
S = 1024
SS = 4
BG = (13, 20, 28, 255)
BORDER = (36, 56, 74, 255)
GREEN = (57, 217, 138, 255)
DIM = (42, 167, 107, 255)
WHITE = (230, 237, 243, 255)


def canvas() -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGBA", (S * SS, S * SS), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    m = 44 * SS
    d.rounded_rectangle(
        [m, m, S * SS - m, S * SS - m],
        radius=210 * SS,
        fill=BG,
        outline=BORDER,
        width=7 * SS,
    )
    return img, d


def save(img: Image.Image, name: str, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    img.resize((S, S), Image.LANCZOS).save(folder / f"{name}.png")
    img.resize((S, S), Image.LANCZOS).save(
        folder / f"{name}.ico",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )


def server_icon() -> Image.Image:
    img, d = canvas()
    cx, cy = 512 * SS, 372 * SS

    # radiating waves
    for radius, colour in ((322, DIM), (236, GREEN), (150, GREEN)):
        r = radius * SS
        box = [cx - r, cy - r, cx + r, cy + r]
        d.arc(box, 112, 248, fill=colour, width=38 * SS)
        d.arc(box, -68, 68, fill=colour, width=38 * SS)

    # mast + base
    d.rounded_rectangle([490 * SS, 392 * SS, 534 * SS, 780 * SS],
                        radius=20 * SS, fill=GREEN)
    d.rounded_rectangle([382 * SS, 776 * SS, 642 * SS, 830 * SS],
                        radius=24 * SS, fill=GREEN)
    d.ellipse([482 * SS, 342 * SS, 542 * SS, 402 * SS], fill=WHITE)
    return img


def client_icon() -> Image.Image:
    img, d = canvas()

    # headband
    d.arc([278 * SS, 292 * SS, 746 * SS, 760 * SS], 180, 360,
          fill=GREEN, width=58 * SS)

    # earcups
    for x0 in (214, 698):
        d.rounded_rectangle([x0 * SS, 478 * SS, (x0 + 112) * SS, 736 * SS],
                            radius=48 * SS, fill=GREEN)
        d.rounded_rectangle([(x0 + 28) * SS, 508 * SS, (x0 + 84) * SS, 706 * SS],
                            radius=28 * SS, fill=BG)

    # small equalizer inside
    for x, top in ((472, 452), (512, 408), (552, 470)):
        d.rounded_rectangle([x * SS, top * SS, (x + 26) * SS, 574 * SS],
                            radius=13 * SS, fill=WHITE)
    return img


def write_png(img: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.resize((S, S), Image.LANCZOS).save(path)


def main() -> None:
    server = server_icon()
    client = client_icon()

    # Windows projects + installer
    save(server, "app", ROOT / "server" / "windows-gui" / "SdrScan.ServerGui")
    save(client, "app", ROOT / "client" / "windows" / "SdrScan.Wpf")
    save(server, "server", ROOT / "installer" / "windows")
    save(client, "client", ROOT / "installer" / "windows")

    # Linux client
    write_png(client, ROOT / "client" / "linux" / "sdrscan_gtk" / "sdrscan.png")

    # Android mipmaps (legacy launcher icons)
    android = {
        ROOT / "server" / "android-app" / "app" / "src" / "main" / "res":
            (server, "ic_launcher"),
        ROOT / "client" / "android" / "app" / "src" / "main" / "res":
            (client, "ic_launcher"),
    }
    density = {
        "mipmap-mdpi": 48,
        "mipmap-hdpi": 72,
        "mipmap-xhdpi": 96,
        "mipmap-xxhdpi": 144,
        "mipmap-xxxhdpi": 192,
    }
    for res, (image, name) in android.items():
        for folder, size in density.items():
            target = res / folder / f"{name}.png"
            target.parent.mkdir(parents=True, exist_ok=True)
            image.resize((size, size), Image.LANCZOS).save(target)

    # previews
    write_png(server, ROOT / "dist" / "icon-server.png")
    write_png(client, ROOT / "dist" / "icon-client.png")
    print("icons written")


if __name__ == "__main__":
    main()
