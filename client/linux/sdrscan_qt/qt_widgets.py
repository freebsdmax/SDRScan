# SPDX-License-Identifier: GPL-3.0-or-later
"""Reusable Qt widgets and helpers for the SDR Scan Qt client."""
from __future__ import annotations

import math
from collections import deque

from PySide6.QtCore import Qt, Signal, QPointF, QRectF, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QFrame, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QHBoxLayout, QWidget,
)

import qt_theme as T


def make_label(text: str = "", *, muted: bool = False, hint: bool = False,
               accent: bool = False, big: bool = False, section: bool = False,
               pill: bool = False, wrap: bool = False, align_left: bool = False) -> QLabel:
    lab = QLabel(text)
    if muted:
        lab.setProperty("muted", True)
    if hint:
        lab.setProperty("hint", True)
    if accent:
        lab.setProperty("accent", True)
    if big:
        lab.setProperty("big", True)
    if section:
        lab.setProperty("section", True)
    if pill:
        lab.setProperty("pill", True)
    if wrap:
        lab.setWordWrap(True)
    if align_left:
        lab.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    return lab


def make_button(text: str, *, primary: bool = False, danger: bool = False,
                flat: bool = False, tooltip: str = "", checkable: bool = False) -> QPushButton:
    btn = QPushButton(text)
    if primary:
        btn.setProperty("primary", True)
    if danger:
        btn.setProperty("danger", True)
    if flat:
        btn.setProperty("flat", True)
    if checkable:
        btn.setCheckable(True)
        btn.setProperty("tab", True)
    if tooltip:
        btn.setToolTip(tooltip)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    return btn


def make_card() -> QFrame:
    frame = QFrame()
    frame.setProperty("card", True)
    return frame


def make_hline() -> QFrame:
    line = QFrame()
    line.setProperty("line", True)
    line.setFixedHeight(1)
    return line


def set_text_color(label: QLabel, property_name: str | None = None, color: str | None = None) -> None:
    """Small helper for status labels that change semantic colour."""
    if color is not None:
        label.setStyleSheet(f"color: {color};")


class SpectrumWidget(QWidget):
    """Painted spectrum + waterfall with Windows-like mouse interactions."""

    tuneRequested = Signal(float)          # absolute target VFO frequency in Hz
    offsetCommitRequested = Signal()
    bandwidthRequested = Signal(float, bool)  # kHz, commit
    squelchRequested = Signal(float, bool)    # dB, commit
    splitterChanged = Signal(float, bool)     # ratio, commit
    zoomRequested = Signal(float)

    SPLIT_GAP = 8
    SCALE_H = 22

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumSize(420, 320)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self.spec: dict | None = None
        self.wf_rows: deque[QImage] = deque(maxlen=160)
        self.zoom = 1.0
        self.contrast = 2.3428571428571434
        self.offset = 0.2857142857142859
        self.squelch = 8.5
        self.bw_khz = 200.0
        self.mode = "wfm"
        self.split = 0.28
        self.slices: list[dict] = []
        self.slice_driver = ""
        self.scan_tile: dict | None = None
        self.active_channels: list[dict] = []
        self.signal_text = ""
        self.rssi = -100.0
        self.hover: tuple[float, float] | None = None
        self._drag_mode: str | None = None
        self._drag_start: tuple[float, float] | None = None
        self._drag_origin = None
        self._last_lut_key = None
        self._lut: list[int] = self._build_lut()

    # ------------------------------------------------------------------ API
    def set_display(self, zoom: float | None = None, contrast: float | None = None,
                    offset: float | None = None) -> None:
        if zoom is not None:
            self.zoom = max(1.0, min(8.0, float(zoom)))
        if contrast is not None:
            self.contrast = max(0.5, min(4.0, float(contrast)))
        if offset is not None:
            self.offset = max(-0.5, min(0.9, float(offset)))
        self._lut = self._build_lut()
        self.update()

    def set_squelch(self, value: float) -> None:
        self.squelch = max(0.0, min(60.0, float(value)))
        self.update()

    def set_bandwidth(self, khz: float) -> None:
        self.bw_khz = max(0.5, min(250.0, float(khz)))
        self.update()

    def set_split(self, ratio: float) -> None:
        self.split = max(0.12, min(0.72, float(ratio)))
        self.update()

    def set_live_state(self, *, signal_text: str = "", rssi: float = -100.0,
                       scan_tile: dict | None = None, active_channels: list | None = None) -> None:
        self.signal_text = signal_text
        self.rssi = float(rssi)
        self.scan_tile = dict(scan_tile) if isinstance(scan_tile, dict) else None
        self.active_channels = [dict(x) for x in (active_channels or []) if isinstance(x, dict)]
        self.update()

    def set_slices(self, slices: list[dict], driver: str = "") -> None:
        self.slices = [dict(x) for x in slices if isinstance(x, dict)]
        self.slice_driver = str(driver or "").lower()
        self.update()

    def clear_waterfall(self) -> None:
        self.wf_rows.clear()
        self.update()

    def _build_lut(self) -> list[int]:
        try:
            import analysis
            return analysis.build_lut(self.contrast, self.offset)
        except Exception:
            out = []
            for i in range(256):
                v = max(0.0, min(1.0, (i / 255.0 - self.offset) * self.contrast))
                out.append(int(round(v * 255.0)))
            return out

    @staticmethod
    def _row_from_bytes(data: bytes, lut: list[int], palette) -> QImage:
        w = 240
        n = len(data)
        if n == 0:
            return QImage(w, 1, QImage.Format.Format_RGB32)
        row = bytearray(w * 4)
        for x in range(w):
            pos = x / (w - 1) * (n - 1) if w > 1 and n > 1 else 0.0
            i0 = min(n - 1, max(0, int(pos)))
            i1 = min(n - 1, i0 + 1)
            f = pos - i0
            raw = min(255, max(0, int(round(data[i0] * (1 - f) + data[i1] * f))))
            r, g, b = palette[lut[raw]]
            row[x * 4 + 0] = b
            row[x * 4 + 1] = g
            row[x * 4 + 2] = r
            row[x * 4 + 3] = 255
        img = QImage(bytes(row), w, 1, w * 4, QImage.Format.Format_RGB32).copy()
        return img

    def _make_row_current(self, data: bytes) -> QImage:
        try:
            from analysis import PALETTE
        except Exception:
            PALETTE = [(i, i, i) for i in range(256)]
        return self._row_from_bytes(data, self._lut, PALETTE)

    # ------------------------------------------------------------- geometry
    def _geometry(self) -> tuple[int, int, int, int]:
        w = max(1, self.width())
        h = max(1, self.height())
        gap = self.SPLIT_GAP
        usable = max(120, h - gap)
        spec_h = int(round(usable * self.split))
        spec_h = max(60, min(usable - 40, spec_h))
        return w, h, spec_h, spec_h + gap

    def _time_geometry(self):
        spec = self.spec
        if not spec or not spec.get("data"):
            return None
        sr = float(spec.get("sr") or 240000.0)
        visible = sr / max(0.1, self.zoom)
        if visible <= 0:
            return None
        return float(spec.get("freq") or 0.0), visible, float(spec.get("offset") or 0.0)

    def _plot_height(self, spec_h: int) -> int:
        """Height of the spectrum plot (above the frequency scale band)."""
        return spec_h - self.SCALE_H if spec_h > self.SCALE_H + 42 else spec_h

    def _threshold_y(self, spec_h: int) -> float | None:
        spec = self.spec
        if not spec:
            return None
        lo = float(spec.get("lo", -10.0))
        hi = float(spec.get("hi", 30.0))
        if hi <= lo:
            hi = lo + 40.0
        raw_frac = max(0.0, min(1.0, (self.squelch - lo) / (hi - lo)))
        idx = min(255, max(0, int(round(raw_frac * 255.0))))
        return self._plot_height(spec_h) * (1.0 - self._lut[idx] / 255.0)

    def _hit_test(self, x: float, y: float) -> str | None:
        w, h, spec_h, wf_top = self._geometry()
        if spec_h - 5 <= y <= wf_top + 5:
            return "split"
        geo = self._time_geometry()
        if not geo:
            return None
        _freq, visible, offset = geo
        half_bw = self.bw_khz * 500.0
        candidates: list[tuple[float, str]] = []
        plot_h = self._plot_height(spec_h)
        if y <= spec_h:
            ty = self._threshold_y(spec_h)
            if ty is not None:
                d = abs(y - ty)
                if d <= 7.0:
                    candidates.append((d, "threshold"))
        for name, delta in (("vfo", 0.0), ("bw_left", -half_bw), ("bw_right", half_bw)):
            lx = (0.5 + (offset + delta) / visible) * w
            d = abs(x - lx)
            if d <= 7.0:
                candidates.append((d, name))
        return min(candidates, key=lambda z: z[0])[1] if candidates else None

    def _target_freq(self, x: float) -> float | None:
        geo = self._time_geometry()
        if not geo:
            return None
        w, _h, _spec_h, _wf_top = self._geometry()
        freq, visible, _offset = geo
        frac = max(0.0, min(1.0, x / max(1.0, float(w))))
        offset = (frac - 0.5) * visible
        limit = visible * 0.47
        offset = max(-limit, min(limit, offset))
        return max(100_000.0, round((freq + offset) / 100.0) * 100.0)

    def _set_squelch_from_y(self, y: float, spec_h: int, commit: bool) -> None:
        spec = self.spec
        if not spec or spec_h <= 1:
            return
        plot_h = self._plot_height(spec_h)
        lo = float(spec.get("lo", -10.0))
        hi = float(spec.get("hi", 30.0))
        if hi <= lo:
            hi = lo + 40.0
        display_frac = max(0.0, min(1.0, 1.0 - float(y) / float(max(1, plot_h))))
        raw_frac = self.offset + display_frac / max(0.01, self.contrast)
        raw_frac = max(0.0, min(1.0, raw_frac))
        value = min(60.0, max(0.0, round((lo + raw_frac * (hi - lo)) * 2.0) / 2.0))
        self.squelch = value
        self.squelchRequested.emit(value, commit)
        self.update()

    # --------------------------------------------------------------- events
    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        x, y = event.position().x(), event.position().y()
        w, h, spec_h, _wf_top = self._geometry()
        mode = self._hit_test(x, y) or "vfo"
        self._drag_mode = mode
        self._drag_start = (x, y)
        geo = self._time_geometry()
        if mode == "split":
            self._drag_origin = (float(self.split), float(max(120, h - self.SPLIT_GAP)), float(y))
        elif mode == "threshold":
            self._set_squelch_from_y(y, spec_h, False)
        elif mode in ("bw_left", "bw_right") and geo:
            _f, visible, offset = geo
            self._drag_origin = (float(offset), float(self.bw_khz * 500.0), float(visible), float(x))
        else:
            self._drag_mode = "vfo"
            target = self._target_freq(x)
            if target is not None:
                self.tuneRequested.emit(target)
        event.accept()

    def mouseMoveEvent(self, event):
        x, y = event.position().x(), event.position().y()
        self.hover = (x, y)
        if not (event.buttons() & Qt.MouseButton.LeftButton) or not self._drag_mode or not self._drag_start:
            hit = self._hit_test(x, y)
            if hit in ("split", "threshold"):
                self.setCursor(Qt.CursorShape.SizeVerCursor)
            elif hit in ("vfo", "bw_left", "bw_right"):
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            else:
                self.setCursor(Qt.CursorShape.CrossCursor)
            self.update()
            return
        sx, sy = self._drag_start
        w, h, spec_h, _wf_top = self._geometry()
        mode = self._drag_mode
        if mode == "split" and self._drag_origin is not None:
            base_ratio, usable, base_y = self._drag_origin[0], self._drag_origin[1], self._drag_origin[2]
            ratio = max(0.12, min(0.72, base_ratio + (y - base_y) / max(1.0, usable)))
            self.split = ratio
            self.splitterChanged.emit(ratio, False)
            self.update()
        elif mode == "threshold":
            self._set_squelch_from_y(y, spec_h, False)
        elif mode in ("bw_left", "bw_right") and self._drag_origin is not None:
            _off, half0, visible, start_x = self._drag_origin[0], self._drag_origin[1], self._drag_origin[2], self._drag_origin[3]
            dx_hz = ((x - start_x) / max(1.0, float(w))) * visible
            new_half = half0 + dx_hz if mode == "bw_right" else half0 - dx_hz
            khz = max(0.5, min(250.0, 2.0 * new_half / 1000.0))
            self.bw_khz = khz
            self.bandwidthRequested.emit(khz, False)
            self.update()
        elif mode == "vfo":
            target = self._target_freq(x)
            if target is not None:
                self.tuneRequested.emit(target)
        event.accept()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mouseReleaseEvent(event)
        mode = self._drag_mode
        if mode == "split":
            self.splitterChanged.emit(self.split, True)
        elif mode == "threshold":
            self.squelchRequested.emit(self.squelch, True)
        elif mode in ("bw_left", "bw_right"):
            self.bandwidthRequested.emit(self.bw_khz, True)
        elif mode == "vfo":
            self.offsetCommitRequested.emit()
        self._drag_mode = None
        self._drag_start = None
        self._drag_origin = None
        event.accept()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            x, y = event.position().x(), event.position().y()
            if self._hit_test(x, y) == "split":
                self.split = 0.28
                self.splitterChanged.emit(self.split, True)
                self.update()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta == 0:
            return
        x, y = event.position().x(), event.position().y()
        _w, _h, spec_h, wf_top = self._geometry()
        if y <= spec_h:
            step = 0.5 if delta > 0 else -0.5
            value = min(60.0, max(0.0, round((self.squelch + step) * 2.0) / 2.0))
            self.squelch = value
            self.squelchRequested.emit(value, False)
            self.update()
        else:
            step = 0.25 if delta > 0 else -0.25
            zoom = max(1.0, min(8.0, round((self.zoom + step) * 100.0) / 100.0))
            self.zoom = zoom
            self.zoomRequested.emit(zoom)
            self.update()
        event.accept()

    def leaveEvent(self, event):
        self.hover = None
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.update()
        super().leaveEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update()

    # ---------------------------------------------------------------- paint
    @staticmethod
    def _text(p: QPainter, x: float, y: float, text: str, color: QColor,
              size: int = 10, align: str = "left", bold: bool = False) -> None:
        try:
            font = QFont(p.font())
            font.setPixelSize(max(7, int(size)))
            font.setBold(bold)
            p.setFont(font)
            p.setPen(QPen(color))
            fm = QFontMetrics(font)
            tw = fm.horizontalAdvance(text)
            if align == "center":
                x -= tw / 2.0
            elif align == "right":
                x -= tw
            p.drawText(QPointF(x, y), text)
        except Exception:
            pass

    def _append_waterfall_current(self, data: bytes) -> None:
        self.wf_rows.appendleft(self._make_row_current(data))

    def set_spectrum(self, data: bytes, *, freq: float, sr: float, mode: str,
                     offset: float, lo: float, hi: float, append_waterfall: bool = True) -> None:
        self.spec = {
            "data": bytes(data), "freq": float(freq), "sr": float(sr),
            "mode": str(mode).lower(), "offset": float(offset),
            "lo": float(lo), "hi": float(hi),
        }
        self.mode = str(mode).lower()
        if append_waterfall and data:
            self._append_waterfall_current(data)
        self.update()

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            self._paint(p)
        finally:
            p.end()

    def _paint(self, p: QPainter) -> None:
        p.fillRect(self.rect(), T.PLOT_BG)
        w, h, spec_h, wf_top = self._geometry()
        if w <= 2 or h <= 2:
            return
        spec = self.spec
        if not spec or not spec.get("data"):
            self._text(p, w / 2.0, h / 2.0, "Очікування даних спектра…",
                       QColor(140, 153, 168), 12, "center")
            p.setPen(QPen(QColor(61, 82, 107), 1))
            p.drawRect(QRectF(0.5, 0.5, w - 1, h - 1))
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        data = spec["data"]
        n = len(data)
        lo = float(spec.get("lo", -10.0))
        hi = float(spec.get("hi", 30.0))
        if hi <= lo:
            hi = lo + 40.0
        lut = self._lut
        zoom = max(0.1, self.zoom)
        sr = float(spec.get("sr") or 240000.0)
        visible = sr / zoom
        lo_freq = float(spec.get("freq") or 0.0)
        offset_hz = float(spec.get("offset") or 0.0)
        mode = str(spec.get("mode") or self.mode or "nfm").lower()
        wf_h = max(0, h - wf_top)
        plot_h = self._plot_height(spec_h)

        # grid
        p.setPen(QPen(T.PLOT_GRID, 1))
        for i in range(1, 4):
            x = w * i / 4.0
            p.drawLine(QPointF(x, 0), QPointF(x, plot_h))
        for i in range(1, 4):
            y = plot_h * i / 4.0
            p.drawLine(QPointF(0, y), QPointF(w, y))
        # centre marker
        dash = QPen(QColor(188, 198, 210), 1)
        dash.setStyle(Qt.PenStyle.DashLine)
        dash.setDashPattern([3, 5])
        p.setPen(dash)
        p.drawLine(QPointF(w / 2.0, 0), QPointF(w / 2.0, plot_h))

        # panorama slices
        if self.slices and self.slice_driver == "multi" and lo_freq > 0 and visible > 0:
            view_lo = lo_freq - visible / 2.0
            view_hi = lo_freq + visible / 2.0
            for idx, item in enumerate(self.slices):
                try:
                    slo = float(item.get("lo_hz") or 0.0)
                    shi = float(item.get("hi_hz") or 0.0)
                except (TypeError, ValueError):
                    continue
                x1 = (max(slo, view_lo) - view_lo) / visible * w
                x2 = (min(shi, view_hi) - view_lo) / visible * w
                if x2 <= x1:
                    continue
                r, g, b = T.SPECTRUM_SLICE_COLORS[idx % len(T.SPECTRUM_SLICE_COLORS)] if hasattr(T, "SPECTRUM_SLICE_COLORS") else (0.2, 0.8, 0.5)
                p.fillRect(QRectF(x1, 0, x2 - x1, plot_h), QColor(int(r * 255), int(g * 255), int(b * 255), 20))
                p.setPen(QPen(QColor(int(r * 255), int(g * 255), int(b * 255), 170), 1))
                p.drawRect(QRectF(x1 + 0.5, 0.5, max(0.5, x2 - x1 - 1), plot_h - 1))
                p.fillRect(QRectF(x1, 0, max(1.0, x2 - x1), 3), QColor(int(r * 255), int(g * 255), int(b * 255), 230))

        # scan tile highlight
        tile = self.scan_tile
        if isinstance(tile, dict) and lo_freq > 0 and visible > 0:
            try:
                tlo = float(tile.get("low_hz") or 0.0)
                thi = float(tile.get("high_hz") or 0.0)
            except (TypeError, ValueError):
                tlo = thi = 0.0
            if thi > tlo > 0:
                view_lo = lo_freq - visible / 2.0
                x1 = max(0.0, min(w, (tlo - view_lo) / visible * w))
                x2 = max(0.0, min(w, (thi - view_lo) / visible * w))
                p.fillRect(QRectF(x1, 0, max(1.0, x2 - x1), plot_h), QColor(97, 191, 255, 25))
                p.setPen(QPen(QColor(158, 220, 255, 190), 1))
                for bx in (x1, x2):
                    p.drawLine(QPointF(bx, 0), QPointF(bx, plot_h))
                    p.drawLine(QPointF(bx, wf_top), QPointF(bx, h))
                p.fillRect(QRectF(x1, 0, max(1.0, x2 - x1), 2.5), QColor(97, 191, 255, 215))

        # spectrum trace
        pts: list[QPointF] = []
        for x in range(max(1, w)):
            frac = 0.5 + (x / max(1, w - 1) - 0.5) / zoom
            if frac < 0.0 or frac > 1.0:
                continue
            pos = frac * (n - 1)
            i0 = min(n - 1, max(0, int(pos)))
            i1 = min(n - 1, i0 + 1)
            f = pos - i0
            raw = min(255, max(0, int(round(data[i0] * (1 - f) + data[i1] * f))))
            y = plot_h * (1.0 - lut[raw] / 255.0)
            y = max(1.0, min(plot_h - 1.0, y))
            pts.append(QPointF(x + 0.5, y))
        if pts:
            path = QPainterPath()
            path.moveTo(pts[0].x(), plot_h)
            for pt in pts:
                path.lineTo(pt)
            path.lineTo(pts[-1].x(), plot_h)
            path.closeSubpath()
            p.fillPath(path, QColor(16, 62, 48, 220))
            p.setPen(QPen(QColor(57, 217, 138), 2))
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            for i in range(1, len(pts)):
                p.drawLine(pts[i - 1], pts[i])

        # active channels
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        labels_drawn: list[float] = []
        for item in self.active_channels:
            try:
                freq = float(item.get("freq") or 0.0)
            except (TypeError, ValueError):
                continue
            if freq <= 0 or lo_freq <= 0 or visible <= 0:
                continue
            frac = 0.5 + (freq - lo_freq) / visible
            if not (-0.01 <= frac <= 1.01):
                continue
            x = max(0.0, min(float(w), frac * w))
            rec = str(item.get("state") or "").lower() == "recording"
            color = QColor(255, 158, 158) if rec else QColor(255, 217, 138)
            pen = QPen(color, 1.3 if rec else 1.0)
            if not rec:
                pen.setStyle(Qt.PenStyle.DashLine)
                pen.setDashPattern([4, 3])
            p.setPen(pen)
            p.drawLine(QPointF(x, 0), QPointF(x, plot_h))
            p.drawLine(QPointF(x, wf_top), QPointF(x, h))
            if len(labels_drawn) < 8 and all(abs(x - lx) > 70 for lx in labels_drawn):
                name = str(item.get("name") or "").strip()
                snr_val = item.get("spectral_snr")
                if snr_val is None:
                    snr_val = item.get("snr")
                label = name or f"{freq / 1e6:.3f}"
                if snr_val is not None:
                    try:
                        label += f" {float(snr_val):.1f} дБ"
                    except (TypeError, ValueError):
                        pass
                lx = max(4.0, min(w - 110.0, x + 4.0))
                self._text(p, lx, 56, label[:24], color, 9)
                labels_drawn.append(x)

        # threshold line
        raw_frac = max(0.0, min(1.0, (self.squelch - lo) / (hi - lo)))
        idx = min(255, max(0, int(round(raw_frac * 255.0))))
        ty = plot_h * (1.0 - lut[idx] / 255.0)
        pen = QPen(T.PLOT_YELLOW, 1.5)
        pen.setStyle(Qt.PenStyle.DashLine)
        pen.setDashPattern([8, 6])
        p.setPen(pen)
        p.drawLine(QPointF(0, ty), QPointF(w, ty))
        label_y = max(38.0, min(float(plot_h) - 8.0, ty - 4))
        self._text(p, 8, label_y, f"Поріг SNR {self.squelch:.1f} дБ", T.PLOT_YELLOW, 10)

        # waterfall
        if wf_h > 2 and self.wf_rows:
            p.save()
            p.setClipRect(QRectF(0, wf_top, w, wf_h))
            row_h = wf_h / 160.0
            src_span = 240.0 / zoom
            src_left = (240.0 - src_span) / 2.0
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            for i, img in enumerate(self.wf_rows):
                if i * row_h >= wf_h:
                    break
                p.drawImage(
                    QRectF(0, wf_top + i * row_h, w, row_h + 0.5), img,
                    QRectF(src_left, 0, src_span, 1),
                )
            p.restore()

        # VFO and pass-band lines
        half_bw = self.bw_khz * 500.0
        for delta, color, lw in (
            (-half_bw, T.PLOT_ORANGE, 1.2),
            (half_bw, T.PLOT_ORANGE, 1.2),
            (0.0, T.PLOT_VFO, 1.5),
        ):
            frac = 0.5 + (offset_hz + delta) / visible if visible > 0 else -1.0
            if 0.0 <= frac <= 1.0:
                x = frac * w
                pen = QPen(color, lw)
                if delta != 0.0:
                    pen.setStyle(Qt.PenStyle.DashLine)
                    pen.setDashPattern([4, 3])
                p.setPen(pen)
                p.drawLine(QPointF(x, 0), QPointF(x, plot_h))
                p.drawLine(QPointF(x, wf_top), QPointF(x, h))

        # splitter handle
        p.fillRect(QRectF(0, spec_h, w, self.SPLIT_GAP), QColor(8, 12, 18, 245))
        p.fillRect(QRectF(0, wf_top - 2, w, 2), QColor(36, 51, 69))
        p.fillRect(QRectF((w - 46) / 2.0, spec_h + self.SPLIT_GAP / 2.0 - 1, 46, 2), QColor(61, 82, 107))

        # dB labels and signal overlay
        self._text(p, 8, 13, "+30 дБ", T.PLOT_TEXT, 9)
        self._text(p, 8, 26, "−10…+30 дБ над шумом", T.PLOT_TEXT, 9)
        if self.signal_text:
            self._text(p, w - 8, 14, self.signal_text, T.PLOT_ACCENT, 10, "right", True)
            bar_w = min(170.0, max(80.0, w * 0.16))
            bx = w - 8 - bar_w
            p.fillRect(QRectF(bx, 19, bar_w, 5), QColor(28, 40, 54))
            rssi_val = max(-120.0, min(0.0, self.rssi))
            p.fillRect(QRectF(bx, 19, bar_w * (rssi_val + 120.0) / 120.0, 5), T.PLOT_ACCENT)
        if lo_freq > 0:
            center_text = f"центр (LO) {lo_freq / 1e6:.4f} МГц"
            font = QFont(p.font())
            font.setPixelSize(10)
            tw = QFontMetrics(font).horizontalAdvance(center_text)
            p.fillRect(QRectF(w / 2.0 - tw / 2.0 - 4.0, 2.0, tw + 8.0, 13.0),
                       QColor(11, 16, 22, 185))
            self._text(p, w / 2.0, 13, center_text, T.PLOT_TEXT, 10, "center")
        if wf_h > 8 and visible > 0:
            self._text(p, 8, wf_top + 14, f"-{visible / 2000.0:.1f} кГц ... +{visible / 2000.0:.1f} кГц", T.PLOT_TEXT, 10)
            self._text(p, 8, 40, f"Панорама · {mode.upper()} · BW {self.bw_khz:g} кГц", T.PLOT_MUTED, 9)
        # hover readout
        if self.hover is not None:
            hx, hy = self.hover
            frac = max(0.0, min(1.0, hx / max(1.0, float(w))))
            if lo_freq > 0:
                text = f"{(lo_freq + (frac - 0.5) * visible) / 1e6:.4f} МГц"
            else:
                text = f"{(frac - 0.5) * visible / 1000.0:+.1f} кГц"
            self._text(p, w - 8, wf_top + 14, text, T.PLOT_ACCENT, 10, "right", True)
            p.setPen(QPen(QColor(168, 184, 199, 90), 1))
            p.drawLine(QPointF(hx, 0), QPointF(hx, h))

        # frequency scale at the bottom of the spectrum pane (between panes)
        if plot_h < spec_h and visible > 0:
            sy = plot_h
            p.fillRect(QRectF(0, sy, w, self.SCALE_H), QColor(8, 12, 18, 255))
            p.setPen(QPen(QColor(36, 51, 69), 1))
            p.drawLine(QPointF(0, sy + 0.5), QPointF(w, sy + 0.5))
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            ticks = 8
            decimals = 3 if visible >= 1_000_000 else 4
            for i in range(ticks + 1):
                frac = i / float(ticks)
                x = frac * w
                p.setPen(QPen(QColor(92, 107, 125), 1))
                p.drawLine(QPointF(x, sy + 3), QPointF(x, sy + 8))
                offset = (frac - 0.5) * visible
                text = (f"{(lo_freq + offset) / 1e6:.{decimals}f}" if lo_freq > 0
                        else f"{offset / 1000.0:+.1f} кГц")
                if i == 0:
                    self._text(p, 4, spec_h - 5, text, QColor(168, 184, 199), 9, "left")
                elif i == ticks:
                    self._text(p, w - 4, spec_h - 5, text, QColor(168, 184, 199), 9, "right")
                else:
                    self._text(p, x, spec_h - 5, text, QColor(168, 184, 199), 9, "center")

        p.setPen(QPen(QColor(61, 82, 107), 1))
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.drawRect(QRectF(0.5, 0.5, w - 1, h - 1))
