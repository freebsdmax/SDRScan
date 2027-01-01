#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Builds the Markdown body for a GitHub Release.

Structure:
  * title and one-line intro
  * "Що нового" — from docs/releases/v<version>.md (curated), or commits since
    the previous tag as a fallback
  * download table for every staged asset (size + direct link)
  * short installation cheat-sheet
  * SHA-256 checksums of all assets
  * documentation / full changelog links

Usage:
  python tools/release_notes.py --version 0.1.0 --tag v0.1.0 \
      --assets-dir release --output release_body.md
"""
from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
REPO = "freebsdmax/SDRScan"

# Release asset names must be ASCII: GitHub replaces non-ASCII characters in
# uploaded asset names with underscores, which breaks the download links.
ASSETS = [
    ("SDRScan-Server-Setup.exe", "Сервер · Windows 10/11 x64 (інсталятор)"),
    ("SDRScan-Client-Setup.exe", "Клієнт · Windows 10/11 x64 (інсталятор)"),
    ("sdrscan-server-linux.tar.gz", "Сервер · Linux (tar.gz, Python + rtl_tcp)"),
    ("sdrscan-client-linux-qt.tar.gz", "Клієнт · Linux (Qt 6 / PySide6, X11 + Wayland)"),
    ("sdrscan-client-linux.tar.gz", "Клієнт · Linux (GTK4 + GStreamer, запасний)"),
    ("SdrScan-Server.apk", "Сервер · Android 8+ (універсальний APK: arm64-v8a / armeabi-v7a / x86_64; SDRplay RSP автоматично на arm64)"),
    ("SdrScan-Server-no-sdrplay.apk", "Сервер · Android 8+ (запасний APK без SDRplay RSP)"),
    ("SdrScan-Client.apk", "Клієнт · Android 8+ (APK)"),
    ("SDRScan-Setup-Guide.pdf", "Інструкція з налаштування (PDF, українською)"),
    ("SDRScan-Program-Description.pdf", "Опис програми (PDF, українською)"),
    ("SDRScan-Help.chm", "Довідка HTML Help (CHM, Windows, українською)"),
    ("SHA256-distrib.txt", "Контрольні суми SHA-256 файлів дистрибутива"),
]
EXTRA_ASSETS = [
    ("SDRScan-{version}-distrib.zip", "Повний дистрибутив одним архівом (усі платформи + документація)"),
]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def human_size(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} МБ"
    return f"{max(1, round(size / 1024))} КБ"


def run_git(*args: str) -> str:
    try:
        proc = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=30)
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except Exception:
        return ""


def is_beta(version: str) -> bool:
    """Versions ending with a letter (0.2.5a, 0.2.5c, ...) are beta releases."""
    return bool(re.search(r"[A-Za-z]$", version.strip().lstrip("vV")))


def curated_notes(version: str) -> str | None:
    for name in (f"v{version}.md", f"{version}.md"):
        path = ROOT / "docs" / "releases" / name
        if path.exists():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text
    return None


def auto_notes(tag: str) -> str:
    previous = run_git("describe", "--tags", "--abbrev=0", f"{tag}^")
    if previous:
        log = run_git("log", "--no-merges", "--pretty=- %s", f"{previous}..HEAD")
    else:
        log = run_git("log", "--no-merges", "--pretty=- %s", "-n", "40")
    if not log:
        return "Технічне оновлення."
    return log


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True)
    parser.add_argument("--tag")
    parser.add_argument("--assets-dir", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    version = args.version.lstrip("vV")
    tag = args.tag or f"v{version}"
    beta = is_beta(version)
    assets_dir = Path(args.assets_dir)
    notes = curated_notes(version) or auto_notes(tag)

    lines: list[str] = []
    lines.append(f"# SDR Scan {version}{' — бета-реліз' if beta else ''}")
    lines.append("")
    if beta and "бета-реліз" not in notes.lower():
        lines.append(
            f"> **Бета-реліз {version}.** Це тестова версія SDR Scan; можливі помилки та "
            "зміни до стабільного релізу. Повідомляйте про проблеми в GitHub Issues."
        )
        lines.append("")
    lines.append("Система автоматичного сканування радіоефіру на RTL-SDR і SDRplay RSP: сервер із "
                 "приймачами шукає, демодулює й записує сигнали, а нативні клієнти для Windows, Linux і "
                 "Android слухають ефір, керують сервером і зберігають записи.")
    lines.append("")
    lines.append("## Що нового")
    lines.append("")
    lines.append(notes)
    lines.append("")

    # ------------------------------------------------------------- downloads
    lines.append("## Завантаження")
    lines.append("")
    lines.append("| Файл | Призначення | Розмір |")
    lines.append("|---|---|---:|")
    present: list[Path] = []
    planned = [(name, label) for name, label in ASSETS]
    planned += [(name.format(version=version), label) for name, label in EXTRA_ASSETS]
    for name, label in planned:
        path = assets_dir / name
        if not path.exists():
            continue
        present.append(path)
        url = f"https://github.com/{REPO}/releases/download/{tag}/{quote(name)}"
        lines.append(f"| [{name}]({url}) | {label} | {human_size(path.stat().st_size)} |")
    for path in sorted(p for p in assets_dir.iterdir() if p.is_file()):
        if path in present or path.name.startswith("SHA256"):
            continue
        url = f"https://github.com/{REPO}/releases/download/{tag}/{quote(path.name)}"
        lines.append(f"| [{path.name}]({url}) | — | {human_size(path.stat().st_size)} |")
    lines.append("")

    # ------------------------------------------------------------- install
    lines.append("## Як встановити (коротко)")
    lines.append("")
    lines.append("- **Сервер · Windows:** запустіть `SDRScan-Server-Setup.exe` → один раз "
                 "задайте драйвер WinUSB через Zadig для RTL-SDR (Пуск → SDR Scan Server → Zadig, "
                 "`Bulk-In, Interface 0` → WinUSB; для SDRplay RSP Zadig не потрібен — API 3.15 "
                 "ставить інсталятор) → у вікні сервера переконайтеся, що галочка «Демо-режим "
                 "(емулятор)» знята: автоматичне виявлення всіх RTL-SDR + SDRplay працює завжди, "
                 "окремих галочок більше немає, вкладка «Пристрої» показує склад і стан. "
                 "«Зберегти налаштування», вкладка «Сервер» → «Запустити».")
    lines.append("- **Сервер · Linux:** `tar xzf sdrscan-server-linux.tar.gz && "
                 "cd sdrscan-server-linux/linux && ./install.sh && ./run.sh` "
                 "(режим `auto`: усі RTL-SDR через власний `rtl_tcp` + усі SDRplay RSP; потрібні "
                 "`python3-venv` і пакет `rtl-sdr`; для RSP — SDRplay API Linux 3.15). "
                 "Явно один RTL-SDR: `rtl_tcp -a 127.0.0.1 -p 1234 & ./run-rtl.sh`.")
    lines.append("- **Сервер · Android:** встановіть універсальний `SdrScan-Server.apk` "
                 "(arm64-v8a / armeabi-v7a / x86_64; на 32-бітному ARM і x86_64 працює без SDRplay RSP, "
                 "на arm64 SDRplay підключається автоматично); `SdrScan-Server-no-sdrplay.apk` — "
                 "запасна збірка без SDRplay. Підключіть донгл "
                 "через OTG → вкладка «USB / RTL-SDR» → режим **B** → «Запустити USB» → "
                 "вкладка «Сервер» → «Запустити». Для автозапуску після перезавантаження "
                 "увімкніть «Автозапуск при старті системи» та «Автопідтвердження USB».")
    lines.append("- **Клієнти:** встановіть `SDRScan-Client-Setup.exe` (Windows), "
                 "`sdrscan-client-linux-qt.tar.gz` (`./install.sh && ./run.sh`; запасний GTK: "
                 "`sdrscan-client-linux.tar.gz`) або "
                 "`SdrScan-Client.apk` (Android). У клієнті введіть **IP-адресу сервера** і "
                 "**порт 47391** окремими полями (без `http://`) і натисніть «Підключитись» / «On».")
    lines.append("")
    lines.append("> Інсталятори Windows і Zadig не підписані сертифікатом, тому SmartScreen "
                 "може попередити: **«Додаткові відомості» → «Все одно запустити»**. "
                 "APK підписані release-ключем SDR Scan; якщо на телефоні стояла старіша "
                 "debug-збірка, один раз видаліть її перед встановленням.")
    lines.append("")

    # ------------------------------------------------------------- checksums
    if present:
        lines.append("## Контрольні суми SHA-256")
        lines.append("")
        lines.append("```")
        for path in present:
            lines.append(f"{sha256(path)}  {path.name}")
        lines.append("```")
        lines.append("")
        lines.append("Повний перелік файлів дистрибутива — у `SHA256-distrib.txt` / "
                     "`SHA256.txt` усередині архіву.")
        lines.append("")

    # ------------------------------------------------------------- docs
    lines.append("## Документація та посилання")
    lines.append("")
    lines.append(f"- Репозиторій: https://github.com/{REPO}")
    lines.append(f"- Вікі-довідка: https://github.com/{REPO}/wiki")
    lines.append(f"- Онлайн-довідка (HTML): https://freebsdmax.github.io/SDRScan/")
    lines.append("- Інструкція з налаштування та опис програми — у файлах "
                 "`SDRScan-Setup-Guide.pdf`, `SDRScan-Program-Description.pdf` і "
                 "`SDRScan-Help.chm` цього релізу (усередині архіву дистрибутива вони мають "
                 "українські назви), а також у `docs/` репозиторію.")
    previous = run_git("describe", "--tags", "--abbrev=0", f"{tag}^") if tag else ""
    if previous:
        lines.append(f"- Повний список змін: https://github.com/{REPO}/compare/{previous}...{tag}")
    lines.append(f"- Перевірка оновлень у застосунках: кнопка «⟳ Оновлення» (перевіряє "
                 f"`releases/latest`).")
    lines.append("")

    output = Path(args.output)
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"release notes written to {output} ({len(present)} assets listed)")


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    main()
