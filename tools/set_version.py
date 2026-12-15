#!/usr/bin/env python3
"""Sets the project version in VERSION and all places that cannot read it.

Usage: python tools/set_version.py 0.2.0
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def sub_once(path: Path, pattern: str, replacement: str) -> bool:
    text = path.read_text(encoding="utf-8")
    new, count = re.subn(pattern, replacement, text, count=1, flags=re.M)
    if count == 0:
        print(f"  WARNING: pattern not found in {path.relative_to(ROOT)}")
        return False
    path.write_text(new, encoding="utf-8", newline="\n")
    return True


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: set_version.py <version>")
    version = sys.argv[1].strip().lstrip("vV")
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise SystemExit(f"version must look like 0.1.0, got {version!r}")

    (ROOT / "VERSION").write_text(version + "\n", encoding="utf-8", newline="\n")

    sub_once(ROOT / "server/core/app/__init__.py",
             r'__version__\s*=\s*"[^"]*"', f'__version__ = "{version}"')
    sub_once(ROOT / "server/android-app/app/src/main/python/app/__init__.py",
             r'__version__\s*=\s*"[^"]*"', f'__version__ = "{version}"')
    sub_once(ROOT / "client/windows/SdrScan.Wpf/SdrScan.Wpf.csproj",
             r"<Version>[^<]*</Version>", f"<Version>{version}</Version>")
    sub_once(ROOT / "server/windows-gui/SdrScan.ServerGui/SdrScan.ServerGui.csproj",
             r"<Version>[^<]*</Version>", f"<Version>{version}</Version>")
    sub_once(ROOT / "client/linux/sdrscan_gtk/app.py",
             r'^APP_VERSION\s*=\s*"[^"]*"', f'APP_VERSION = "{version}"')
    for iss in ("installer/windows/server.iss", "installer/windows/client.iss"):
        sub_once(ROOT / iss, r'#define MyAppVersion "[^"]*"', f'#define MyAppVersion "{version}"')

    print(f"version set to {version}")


if __name__ == "__main__":
    main()
