#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Packs the Linux distribution tarballs into the given output directory.

Usage: python tools/make_linux_packages.py [output-dir]
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_distrib  # noqa: E402


def main() -> None:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else make_distrib.ROOT / "dist" / "linux"
    out.mkdir(parents=True, exist_ok=True)

    server_tar = out / "sdrscan-server-linux.tar.gz"
    client_tar = out / "sdrscan-client-linux.tar.gz"
    qt_client_tar = out / "sdrscan-client-linux-qt.tar.gz"
    make_distrib.fresh_linux_server_tarball(server_tar)
    make_distrib.fresh_linux_client_tarball(client_tar)
    make_distrib.fresh_linux_qt_client_tarball(qt_client_tar)

    for path in (server_tar, client_tar, qt_client_tar):
        print(f"{path.name}: {path.stat().st_size} bytes")


if __name__ == "__main__":
    main()
