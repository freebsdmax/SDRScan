#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Draws numbered callout badges on the raw documentation screenshots.

Reads raw screenshots from ``docs/screenshots/raw/`` and writes annotated PNGs
to ``docs/screenshots/`` and ``docs/help/src/img/``.  Requires PySide6.
Run via ``python tools/ui_docs/build_ui_docs.py`` (it calls ``annotate_all``).
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RAW_DIR = ROOT / "docs" / "screenshots" / "raw"
SHOTS_DIR = ROOT / "docs" / "screenshots"
HELP_IMG_DIR = ROOT / "docs" / "help" / "src" / "img"


def _badge_geometry(width: int, height: int) -> tuple[float, float, int, float]:
    """Returns (radius, offset, font_px, line_width) scaled to the image size."""
    if width >= 1800:
        return 12.5, 16.5, 15, 2.2
    if width >= 1200:
        return 11.5, 15.0, 14, 2.2
    if width >= 900:
        return 10.5, 14.0, 13, 2.0
    return 10.0, 13.0, 12.5, 2.0


def annotate_all(verbose: bool = True) -> int:
    try:
        from PySide6.QtCore import QRectF, Qt
        from PySide6.QtGui import QBrush, QColor, QFont, QGuiApplication, QImage, QPainter, QPen
    except Exception as exc:  # noqa: BLE001
        raise SystemExit(
            "PySide6 is required to annotate screenshots (pip install PySide6): " + str(exc)
        ) from exc

    if str(Path(__file__).resolve().parent) not in sys.path:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ui_docs_data as data

    app = QGuiApplication.instance() or QGuiApplication([])
    SHOTS_DIR.mkdir(parents=True, exist_ok=True)
    HELP_IMG_DIR.mkdir(parents=True, exist_ok=True)

    annotated = 0
    for screen in data.SCREENS:
        src = RAW_DIR / screen["raw"]
        if not src.exists():
            raise SystemExit(f"missing raw screenshot: {src}")
        img = QImage(str(src))
        if img.isNull():
            raise SystemExit(f"failed to load screenshot: {src}")
        w, h = img.width(), img.height()
        radius, off, font_px, line_w = _badge_geometry(w, h)

        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        font = QFont("Segoe UI")
        font.setPixelSize(font_px)
        font.setBold(True)
        painter.setFont(font)

        for num, _key, x, y in screen["points"]:
            ax = max(radius + 3, min(w - radius - 3, float(x)))
            ay = max(radius + 3, min(h - radius - 3, float(y)))
            # The badge sits just outside the control's top-left corner with a
            # short leader line to the anchor, so numbers never hide label text.
            cx = max(radius + 3, min(w - radius - 3, ax - off))
            cy = max(radius + 3, min(h - radius - 3, ay - off))
            painter.setPen(QPen(QColor(57, 217, 138, 190), line_w))
            painter.drawLine(cx, cy, ax, ay)
            painter.setPen(QPen(QColor(0, 0, 0, 185), line_w + 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(cx - radius - 1, cy - radius - 1, 2 * radius + 2, 2 * radius + 2))
            painter.setPen(QPen(QColor("#39d98a"), line_w + 0.5))
            painter.setBrush(QBrush(QColor("#0b1016")))
            painter.drawEllipse(QRectF(cx - radius, cy - radius, 2 * radius, 2 * radius))
            painter.setPen(QPen(QColor("#f2f6fa")))
            painter.drawText(
                QRectF(cx - radius, cy - radius, 2 * radius, 2 * radius),
                Qt.AlignmentFlag.AlignCenter,
                str(num),
            )
        painter.end()

        out = SHOTS_DIR / screen["out"]
        if not img.save(str(out), "PNG"):
            raise SystemExit(f"failed to save annotated screenshot: {out}")
        shutil.copy2(out, HELP_IMG_DIR / screen["out"])
        annotated += 1
        if verbose:
            print(f"  annotated {screen['id']}: {out.name} {w}x{h} badges={len(screen['points'])}")
    if verbose:
        print(f"annotated {annotated} screenshots -> {SHOTS_DIR.relative_to(ROOT)}")
    return annotated


if __name__ == "__main__":
    annotate_all()
