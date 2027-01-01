#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Sets the project version in VERSION and all places that cannot read it.

Usage: python tools/set_version.py 0.2.0
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def sub_once(path: Path, pattern: str, replacement: str) -> bool:
    return sub_count(path, pattern, replacement, 1)


def sub_all(path: Path, pattern: str, replacement: str) -> bool:
    return sub_count(path, pattern, replacement, 0)


def sub_count(path: Path, pattern: str, replacement: str, count: int) -> bool:
    if not path.exists():
        print(f"  WARNING: file not found: {path.relative_to(ROOT)}")
        return False
    text = path.read_text(encoding="utf-8")
    new, replaced = re.subn(pattern, replacement, text, count=count, flags=re.M)
    if replaced == 0:
        print(f"  WARNING: pattern not found in {path.relative_to(ROOT)}")
        return False
    path.write_text(new, encoding="utf-8", newline="\n")
    return True


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: set_version.py <version>")
    version = sys.argv[1].strip().lstrip("vV")
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[A-Za-z][0-9A-Za-z.-]*)?", version):
        raise SystemExit(
            f"version must look like 0.1.0 or 0.1.0a, got {version!r}"
        )
    nuget_match = re.fullmatch(r"(\d+\.\d+\.\d+)([A-Za-z].*)", version)
    nuget_version = (
        f"{nuget_match.group(1)}-{nuget_match.group(2)}" if nuget_match else version
    )

    (ROOT / "VERSION").write_text(version + "\n", encoding="utf-8", newline="\n")

    sub_once(ROOT / "server/core/app/__init__.py",
             r'__version__\s*=\s*"[^"]*"', f'__version__ = "{version}"')
    sub_once(ROOT / "server/android-app/app/src/main/python/app/__init__.py",
             r'__version__\s*=\s*"[^"]*"', f'__version__ = "{version}"')
    for csproj in (
        ROOT / "client/windows/SdrScan.Wpf/SdrScan.Wpf.csproj",
        ROOT / "server/windows-gui/SdrScan.ServerGui/SdrScan.ServerGui.csproj",
    ):
        text = csproj.read_text(encoding="utf-8")
        text = re.sub(r"<Version>[^<]*</Version>", f"<Version>{nuget_version}</Version>", text, count=1)
        if "<InformationalVersion>" in text:
            text = re.sub(
                r"<InformationalVersion>[^<]*</InformationalVersion>",
                f"<InformationalVersion>{version}</InformationalVersion>",
                text,
                count=1,
            )
        else:
            text = re.sub(
                r"(<Version>[^<]*</Version>)",
                rf"\1\n    <InformationalVersion>{version}</InformationalVersion>",
                text,
                count=1,
            )
        csproj.write_text(text, encoding="utf-8", newline="\n")
    sub_once(ROOT / "client/linux/sdrscan_gtk/app.py",
             r'^APP_VERSION\s*=\s*"[^"]*"', f'APP_VERSION = "{version}"')
    sub_once(ROOT / "client/linux/sdrscan_qt/qt_backend.py",
             r'^APP_VERSION\s*=\s*"[^"]*"', f'APP_VERSION = "{version}"')
    sub_once(ROOT / "server/linux/sdrscan_server_qt/main.py",
             r'^    return "\d+\.\d+\.\d+[0-9A-Za-z.-]*"$',
             f'    return "{version}"')
    sub_once(ROOT / "rust-server/src/main.rs",
             r'^const VERSION: &str = "[^"]*";',
             f'const VERSION: &str = "{version}";')
    sub_once(ROOT / "rust-server/Cargo.toml",
             r'^version = "[^"]*"', f'version = "{nuget_version}"')
    sub_once(ROOT / "rust-server/Cargo.lock",
             r'(name = "sdrscan-server"\nversion = ")[^"]*(")',
             rf'\g<1>{nuget_version}\g<2>')
    for iss in ("installer/windows/server.iss", "installer/windows/client.iss"):
        sub_once(ROOT / iss, r'#define MyAppVersion "[^"]*"', f'#define MyAppVersion "{version}"')
    for ps1 in ("installer/windows/server/install.ps1", "installer/windows/client/install.ps1"):
        sub_once(ROOT / ps1, r'DisplayVersion "[^"]*"', f'DisplayVersion "{version}"')
    for gradle in ("client/android/app/build.gradle.kts", "server/android-app/app/build.gradle.kts"):
        sub_once(ROOT / gradle, r'ifEmpty \{ "[^"]*" \}', f'ifEmpty {{ "{version}" }}')
    sub_once(ROOT / "README.md", r"Версія: `[^`]*`", f"Версія: `{version}`")
    sub_once(ROOT / "README.md", r"set_version\.py [0-9A-Za-z.-]+", f"set_version.py {version}")
    sub_once(ROOT / "docs/help/src/description.html",
             r"<b>SDR Scan [^<]*</b>", f"<b>SDR Scan {version}</b>")
    sub_once(ROOT / "docs/help/src/description.html",
             r"Обмеження версії [0-9A-Za-z.-]+", f"Обмеження версії {version}")
    sub_once(ROOT / "docs/help/src/description.html",
             r"Запущена версія [0-9A-Za-z.-]+", f"Запущена версія {version}")
    sub_once(ROOT / "docs/help/src/description.html",
             r"тегами виду <code>v[0-9A-Za-z.-]+</code>", f"тегами виду <code>v{version}</code>")
    sub_once(ROOT / "docs/wiki/Home.md",
             r"\*\*SDR Scan [^*]+\*\*", f"**SDR Scan {version}**")
    sub_once(ROOT / "docs/wiki/Home.md",
             r"## Ключові можливості [0-9A-Za-z.-]+", f"## Ключові можливості {version}")
    sub_once(ROOT / "docs/help/src/description.html",
             r"<h2>Кілька SDR \([^)]*\)</h2>", f"<h2>Кілька SDR ({version})</h2>")
    sub_all(ROOT / "docs/PROTOCOL.md", r'"version": "\d+\.\d+\.\d+[0-9A-Za-z.-]*"', f'"version": "{version}"')

    print(f"version set to {version}")


if __name__ == "__main__":
    main()
