# SPDX-License-Identifier: GPL-3.0-or-later
"""Analysis tab for the SDR Scan Qt (PySide6) Linux client.

Ported from the finished GTK4 analysis tab (``sdrscan_gtk/analysis_tab.py``):

* local WAV files: waveform + spectrogram, zoom/contrast/offset, click/seek,
  drag selection, playback (play/stop/loop/seek), audio filter chain
  (bypass, presets, HP/LP, mains notches, de-click, narrow notch, STFT
  denoise, noise profile capture, AGC, normalize, 10-band EQ), before/after
  filter spectrum strip, export of a processed copy;
* server-backed (or local NumPy) IQ files/recordings: panorama + waterfall,
  VFO/passband overlays, demodulation settings, playback, seeking, scanning,
  recording manager (multi-delete) and server recordings folder.

Toolkit-independent DSP/network helpers are imported from the GTK directory
(no GTK/PyGObject imports); audio playback uses :mod:`qt_players`
(QtMultimedia).  Every background job runs in a worker thread and delivers its
result back to the GUI thread through a Qt signal.
"""
from __future__ import annotations

import base64
import functools
import os
import sys
import tempfile
import threading
import time
import wave
from array import array
from pathlib import Path

from PySide6.QtCore import (
    QEvent, QLineF, QObject, QPointF, QRectF, Qt, QTimer, Signal, Slot,
)
from PySide6.QtGui import (
    QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPen,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QFrame,
    QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSlider, QVBoxLayout,
    QWidget,
)

try:  # optional acceleration (same optional dependency as analysis.py)
    import numpy as _np
except Exception:  # noqa: BLE001
    _np = None

_QT_DIR = Path(__file__).resolve().parent
if str(_QT_DIR) not in sys.path:
    sys.path.insert(0, str(_QT_DIR))
_GTK_DIR = Path(__file__).resolve().parents[1] / "sdrscan_gtk"
if str(_GTK_DIR) not in sys.path:
    sys.path.insert(0, str(_GTK_DIR))

import analysis  # noqa: E402
import audio_filter as af  # noqa: E402
import iq_api  # noqa: E402
from iq_api import IqApi  # noqa: E402

try:  # NumPy is required by local_iq; without it IQ files need the server.
    import local_iq  # noqa: E402
except Exception:  # noqa: BLE001
    local_iq = None

import qt_backend as B  # noqa: E402
import qt_theme as T  # noqa: E402
from qt_players import FilePlayer, StreamPlayer  # noqa: E402

IQ_FORMATS = ["auto", "cu8", "cs16", "cf32", "wav"]
IQ_MODES = ["am", "nfm", "wfm", "usb", "lsb", "p25", "dmr", "nxdn", "nxdn96"]
DEFAULT_IQ_BW_KHZ = {
    "am": 9.0, "nfm": 12.5, "wfm": 200.0, "usb": 3.0, "lsb": 3.0,
    "p25": 12.5, "dmr": 12.5, "nxdn": 8.0, "nxdn96": 12.5,
}
ANALYSIS_FFTS = [256, 512, 1024, 2048]
IQ_AVG_OPTIONS = [1, 2, 3, 4, 6, 8, 10, 12]
DEFAULT_ANALYSIS_CONTRAST = 3.218840579710143
DEFAULT_ANALYSIS_OFFSET = 0.4707246376811602
LIVE_CONTRAST = 2.3428571428571434
LIVE_OFFSET = 0.2857142857142859
SPEC_VIEW_W = 1000
SPEC_VIEW_H = 220
WF_ROWS = 192
FILTER_SPEC_POINTS = 320
SPLITTER_GAP = 6
WAVE_MIN_H = 70
SPEC_MIN_H = 100
WAVE_DEFAULT_H = 120
WAVE_MAX_H = 2000
FILTER_PANEL_W = 268
DISPLAY_PANEL_W = 118

# Colours for QPainter painting (shared palette with qt_theme / GTK / WPF).
C_BG_DARK = QColor(10, 15, 23)
C_SPEC_BG = QColor(10, 15, 23)
C_PANEL_BG = QColor(14, 21, 29)
C_WAVE_BG = QColor(13, 20, 28)
C_WAVE_MID = QColor(32, 45, 60)
C_GRID = QColor(59, 77, 97)
C_FRAME = QColor(36, 48, 66)
C_TEXT_MUTED = QColor(168, 184, 199)
C_OVERLAY_TEXT = QColor(184, 199, 214)
C_BEFORE = QColor(139, 152, 165)
C_ACCENT = QColor(T.ACCENT)
C_YELLOW = QColor(T.PLOT_YELLOW)
C_ORANGE = QColor(T.PLOT_ORANGE)
C_SPLITTER = QColor(43, 59, 77)
C_TRACE_FILL = QColor(22, 74, 46)
C_FILTER_SPEC_GRID = QColor(26, 36, 48)


def _build_analysis_qss() -> str:
    """Compact dark styles for the two side cards (scoped to their objectNames)."""
    accent = T.ACCENT
    muted = T.MUTED
    text = T.TEXT
    return f"""
QFrame#analysisDisplayCard, QFrame#analysisFilterCard {{
    background-color: #111a24;
    border: 1px solid #1f2d3d;
    border-radius: 12px;
}}
QFrame#analysisDisplayCard QScrollArea, QFrame#analysisFilterCard QScrollArea {{
    background: transparent;
    border: none;
}}
QWidget#analysisDisplayBody, QWidget#analysisFilterBody {{
    background: transparent;
}}
QFrame#analysisDisplayCard QLabel, QFrame#analysisFilterCard QLabel {{
    background: transparent;
}}
QFrame#analysisDisplayCard QLabel[section="true"],
QFrame#analysisFilterCard QLabel[section="true"] {{
    color: #9fb0c2;
    font-size: 11px;
    font-weight: 700;
}}
QFrame#analysisDisplayCard QLabel[hint="true"],
QFrame#analysisFilterCard QLabel[hint="true"] {{
    color: {muted};
    font-size: 10px;
}}
QFrame#analysisDisplayCard QLabel[accent="true"],
QFrame#analysisFilterCard QLabel[accent="true"] {{
    color: {accent};
    font-size: 10px;
    font-weight: 600;
}}
QFrame#analysisFilterCard QLabel[analysisNote="true"] {{
    color: {muted};
    font-size: 10px;
}}
QFrame#analysisFilterCard QLabel[clipState="warn"] {{ color: #ffb020; }}
QFrame#analysisFilterCard QLabel[clipState="ok"] {{ color: {muted}; }}
QFrame#analysisFilterCard QLabel[clipState="err"] {{ color: #ff5d5d; }}
QFrame#analysisDisplayCard QPushButton, QFrame#analysisFilterCard QPushButton {{
    min-height: 20px;
    max-height: 22px;
    padding: 1px 6px;
    font-size: 11px;
    border-radius: 6px;
}}
QFrame#analysisDisplayCard QComboBox, QFrame#analysisFilterCard QComboBox {{
    min-height: 22px;
    max-height: 24px;
    padding: 0 4px;
    padding-right: 20px;
    font-size: 11px;
    border-radius: 6px;
}}
QFrame#analysisFilterCard QLineEdit {{
    min-height: 22px;
    max-height: 24px;
    padding: 0 4px;
    font-size: 11px;
    border-radius: 6px;
}}
QFrame#analysisDisplayCard QCheckBox, QFrame#analysisFilterCard QCheckBox {{
    font-size: 11px;
    spacing: 5px;
    background: transparent;
}}
QFrame#analysisFilterCard QSlider {{
    min-height: 16px;
    max-height: 16px;
}}
QFrame#analysisDisplayCard QComboBox QAbstractItemView,
QFrame#analysisFilterCard QComboBox QAbstractItemView {{
    font-size: 11px;
}}
"""


# ---------------------------------------------------------------------------
# Small formatting helpers (same rules as the GTK tab)
# ---------------------------------------------------------------------------
def _parse_filter_number(text: str, fallback: float) -> float:
    try:
        value = float(str(text).strip().replace(",", "."))
    except (TypeError, ValueError):
        return fallback
    if value != value or abs(value) == float("inf"):
        return fallback
    return value


def _format_filter_number(value: float) -> str:
    return f"{float(value):.3f}".rstrip("0").rstrip(".") or "0"


def _format_zoom_value(value: float) -> str:
    text = f"{float(value):.2f}".rstrip("0").rstrip(".")
    return "×" + (text or "0")


def _format_offset_value(value: float) -> str:
    text = f"{float(value):+.2f}"
    return "0.00" if text in ("+0.00", "-0.00") else text


def _format_eq_value(value: float) -> str:
    v = int(round(float(value)))
    return f"{v:+d}" if v else "0"


def _denoise_strength_label(value: float) -> str:
    if value < 0.34:
        level = "м’яко"
    elif value < 0.67:
        level = "середньо"
    else:
        level = "сильно"
    return f"сила: {level} ({int(round(value * 100))}%)"


def _write_wav_pcm16(path: str, sample_rate: int, samples) -> None:
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(int(sample_rate))
        writer.writeframes(samples.tobytes())


def _is_legacy_default_filter(raw: dict) -> bool:
    """Matches the first defaults (wide 20 Hz, no gate, no normalize)."""
    try:
        eq = raw.get("eq")
        if not isinstance(eq, list) or len(eq) != 10 or any(abs(float(v)) > 0.01 for v in eq):
            return False
        return (
            not raw.get("bypass", False)
            and str(raw.get("preset", "")) == "wide"
            and abs(float(raw.get("highpass_hz", 20.0)) - 20.0) <= 0.01
            and abs(float(raw.get("lowpass_hz", 0.0))) <= 0.01
            and not raw.get("notch50", False)
            and not raw.get("notch60", False)
            and not raw.get("tone_notch", False)
            and not raw.get("denoise", False)
            and abs(float(raw.get("denoise_strength", 0.6)) - 0.6) <= 0.01
            and not raw.get("agc", False)
            and not raw.get("normalize", False)
            and not raw.get("declick", False)
        )
    except (TypeError, ValueError):
        return False


def _load_audio_filter_settings() -> dict:
    try:
        data = B.load_client_settings()
        if isinstance(data, dict):
            raw = data.get("audio_filter")
            if isinstance(raw, dict) and _is_legacy_default_filter(raw):
                # one-time migration from the first defaults to the speech-cleanup preset
                return af.default_settings()
            return af.normalize_settings(raw)
    except Exception:  # noqa: BLE001
        pass
    return af.default_settings()


def _save_audio_filter_settings(settings: dict, win=None) -> None:
    normalized = af.normalize_settings(settings)
    # Prefer the main window's saver when available so its in-memory settings
    # copy stays in sync with client.json (it writes the whole dict back).
    win_fn = getattr(win, "save_client_setting", None) if win is not None else None
    if callable(win_fn):
        try:
            win_fn(audio_filter=normalized)
            return
        except Exception:  # noqa: BLE001
            pass
    try:
        data = B.load_client_settings()
        if not isinstance(data, dict):
            data = {}
        data["audio_filter"] = normalized
        B.save_client_settings(data)
    except Exception:  # noqa: BLE001
        pass


def _repolish(widget: QWidget) -> None:
    try:
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)
        widget.update()
    except Exception:  # noqa: BLE001
        pass


def _label(text: str = "", *, muted: bool = False, hint: bool = False,
           accent: bool = False, section: bool = False, note: bool = False,
           wrap: bool = False) -> QLabel:
    lab = QLabel(text)
    if muted:
        lab.setProperty("muted", True)
    if hint:
        lab.setProperty("hint", True)
    if accent:
        lab.setProperty("accent", True)
    if section:
        lab.setProperty("section", True)
    if note:
        lab.setProperty("analysisNote", True)
    if wrap:
        lab.setWordWrap(True)
    return lab


def _button(text: str, *, primary: bool = False, danger: bool = False,
            tooltip: str = "") -> QPushButton:
    btn = QPushButton(text)
    if primary:
        btn.setProperty("primary", True)
    if danger:
        btn.setProperty("danger", True)
    if tooltip:
        btn.setToolTip(tooltip)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    return btn


def _hline() -> QFrame:
    line = QFrame()
    line.setProperty("line", True)
    line.setFixedHeight(1)
    return line


class _Bridge(QObject):
    """Delivers worker-thread results to the GUI thread (queued signal)."""

    done = Signal(object, object, object)  # callback, payload, is_error


# ---------------------------------------------------------------------------
# Canvas widgets
# ---------------------------------------------------------------------------
class _PlotCanvas(QWidget):
    """Waveform/spectrogram or IQ panorama/waterfall canvas."""

    def __init__(self, panel: "AnalysisPanel") -> None:
        super().__init__()
        self.panel = panel
        self.setMinimumHeight(300)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        painter = QPainter(self)
        try:
            self.panel._paint_main(painter, self.width(), self.height())
        finally:
            painter.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            self.panel._plot_press(float(pos.x()), float(pos.y()))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        pos = event.position()
        held = bool(event.buttons() & Qt.MouseButton.LeftButton)
        self.panel._plot_move(float(pos.x()), float(pos.y()), held)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            self.panel._plot_release(float(pos.x()), float(pos.y()))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.panel._plot_leave()
        super().leaveEvent(event)


class _FilterSpecCanvas(QWidget):
    """Before/after filter spectrum strip."""

    def __init__(self, panel: "AnalysisPanel") -> None:
        super().__init__()
        self.panel = panel
        self.setFixedHeight(94)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        try:
            self.panel._paint_filter_spectrum(painter, self.width(), self.height())
        finally:
            painter.end()


# ---------------------------------------------------------------------------
# IQ recordings manager dialog
# ---------------------------------------------------------------------------
class IqManageDialog(QDialog):
    """Unified server/client IQ manager: sync and delete from either side."""

    bg = Signal(object, object, bool)  # callback, payload, is_error

    def __init__(self, parent, api: IqApi | None, rows: list[dict],
                 client_dir: str, server_dir: str = "",
                 on_changed=None, on_delete_requested=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Керування IQ-записами")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.resize(920, 560)
        self.setMinimumSize(760, 420)
        self.api = api
        self.rows = [dict(row) for row in (rows or []) if isinstance(row, dict)]
        self.client_dir = str(client_dir or "")
        self.server_dir = str(server_dir or "")
        self.on_changed = on_changed
        self.on_delete_requested = on_delete_requested
        self._pending: set[str] = set()
        self._rendering = False
        self._busy = False
        self.bg.connect(self._on_bg)
        check_url = (T.ASSETS / "check.png").as_posix()
        self.setStyleSheet(
            "QListWidget { background-color: #111a24; border: 1px solid #1f2d3d; border-radius: 8px; padding: 4px; }"
            "QListWidget::item { padding: 6px 6px; border-radius: 6px; }"
            "QListWidget::item:hover { background-color: #182434; }"
            "QListWidget::indicator { width: 14px; height: 14px; border: 1px solid #2c3d50;"
            " border-radius: 3px; background-color: #1b2532; }"
            "QListWidget::indicator:hover { border-color: #3a5068; }"
            f"QListWidget::indicator:checked {{ background-color: {T.ACCENT}; border-color: {T.ACCENT};"
            f" image: url({check_url}); }}"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        header = QLabel(
            "Позначте IQ-записи (у дужках — де зараз лежить файл):\n"
            f"Сервер: {self.server_dir or '—'}\n"
            f"Клієнт: {self.client_dir or '—'}"
        )
        header.setWordWrap(True)
        root.addWidget(header)

        self.list_widget = QListWidget()
        self.list_widget.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.list_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list_widget.setAlternatingRowColors(False)
        self.list_widget.itemChanged.connect(self._on_item_changed)
        root.addWidget(self.list_widget, 1)

        self._status_label = _label("", muted=True, wrap=True)
        root.addWidget(self._status_label)

        selection = QHBoxLayout()
        selection.setSpacing(8)
        self.select_all = QCheckBox("Вибрати все")
        self.select_all.toggled.connect(self._on_select_all)
        selection.addWidget(self.select_all)
        clear_btn = _button("Зняти вибір")
        clear_btn.clicked.connect(self._clear_selection)
        selection.addWidget(clear_btn)
        self.refresh_btn = _button("Оновити")
        self.refresh_btn.clicked.connect(self._refresh_from_server)
        selection.addWidget(self.refresh_btn)
        selection.addStretch(1)
        root.addLayout(selection)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch(1)
        self.sync_btn = _button("Синхронізувати вибрані")
        self.sync_btn.setToolTip(
            "Двостороння синхронізація: відсутні на клієнті завантажуються з сервера, "
            "відсутні на сервері — завантажуються на сервер"
        )
        self.sync_btn.setEnabled(False)
        self.sync_btn.clicked.connect(self._sync_selected)
        actions.addWidget(self.sync_btn)
        self.delete_server_btn = _button("Видалити із сервера", danger=True)
        self.delete_server_btn.setToolTip(
            "Видалити вибрані записи лише з сервера (локальні копії залишаться)"
        )
        self.delete_server_btn.setEnabled(False)
        self.delete_server_btn.clicked.connect(lambda: self._request_delete("server"))
        actions.addWidget(self.delete_server_btn)
        self.delete_client_btn = _button("Видалити з клієнта", danger=True)
        self.delete_client_btn.setToolTip(
            "Видалити вибрані локальні копії на цьому комп'ютері (серверні записи залишаться)"
        )
        self.delete_client_btn.setEnabled(False)
        self.delete_client_btn.clicked.connect(lambda: self._request_delete("client"))
        actions.addWidget(self.delete_client_btn)
        close = _button("Закрити")
        close.clicked.connect(self.close)
        actions.addWidget(close)
        root.addLayout(actions)

        self._render_rows()

    # -- rendering -------------------------------------------------------
    def _render_rows(self) -> None:
        self._rendering = True
        self.list_widget.blockSignals(True)
        try:
            self.list_widget.clear()
            valid = {str(row.get("id") or "") for row in self.rows}
            self._pending &= valid
            if not self.rows:
                item = QListWidgetItem("Збережених IQ-записів немає.")
                item.setFlags(Qt.ItemFlag.NoItemFlags)
                self.list_widget.addItem(item)
            for rec in self.rows:
                rec_id = str(rec.get("id") or "")
                item = QListWidgetItem(iq_api.format_iq_row(rec))
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.CheckState.Checked if rec_id in self._pending else Qt.CheckState.Unchecked
                )
                item.setData(Qt.ItemDataRole.UserRole, rec_id)
                locations = []
                if rec.get("on_server"):
                    locations.append("сервер")
                if rec.get("on_client"):
                    locations.append("клієнт: " + str(rec.get("local_path") or ""))
                if locations:
                    item.setToolTip(" · ".join(locations))
                self.list_widget.addItem(item)
            self.select_all.blockSignals(True)
            self.select_all.setChecked(False)
            self.select_all.blockSignals(False)
            self.select_all.setEnabled(bool(self.rows))
        finally:
            self.list_widget.blockSignals(False)
            self._rendering = False
        self._update_buttons()

    def _checkable_items(self) -> list[QListWidgetItem]:
        out: list[QListWidgetItem] = []
        for row in range(self.list_widget.count()):
            item = self.list_widget.item(row)
            if item is not None and bool(item.flags() & Qt.ItemFlag.ItemIsUserCheckable):
                out.append(item)
        return out

    def _checked_ids(self) -> list[str]:
        ids: list[str] = []
        for item in self._checkable_items():
            if item.checkState() == Qt.CheckState.Checked:
                rec_id = str(item.data(Qt.ItemDataRole.UserRole) or "")
                if rec_id and rec_id not in ids:
                    ids.append(rec_id)
        return ids

    def _checked_rows(self) -> list[dict]:
        by_id = {str(row.get("id") or ""): row for row in self.rows}
        return [dict(by_id[rec_id]) for rec_id in self._checked_ids() if rec_id in by_id]

    def _on_item_changed(self, _item) -> None:
        self._pending = set(self._checked_ids())
        self._update_buttons()

    def _on_select_all(self, checked: bool) -> None:
        if self._rendering:
            return
        self.list_widget.blockSignals(True)
        try:
            state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            for item in self._checkable_items():
                item.setCheckState(state)
        finally:
            self.list_widget.blockSignals(False)
        self._pending = set(self._checked_ids())
        self._update_buttons()

    def _clear_selection(self) -> None:
        if self._rendering:
            return
        self.list_widget.blockSignals(True)
        try:
            for item in self._checkable_items():
                item.setCheckState(Qt.CheckState.Unchecked)
        finally:
            self.list_widget.blockSignals(False)
        self.select_all.blockSignals(True)
        self.select_all.setChecked(False)
        self.select_all.blockSignals(False)
        self._pending.clear()
        self._update_buttons()

    def _update_buttons(self) -> None:
        rows = self._checked_rows()
        count = len(rows)
        server_count = sum(1 for row in rows if row.get("on_server"))
        client_count = sum(1 for row in rows if row.get("on_client"))
        self.sync_btn.setEnabled(not self._busy and self.api is not None and count > 0)
        self.delete_server_btn.setEnabled(
            not self._busy and self.api is not None and server_count > 0
        )
        self.delete_client_btn.setEnabled(not self._busy and client_count > 0)
        self.refresh_btn.setEnabled(not self._busy)
        self.sync_btn.setText(
            f"Синхронізувати вибрані ({count})" if count else "Синхронізувати вибрані"
        )
        self.delete_server_btn.setText(
            f"Видалити із сервера ({server_count})" if server_count else "Видалити із сервера"
        )
        self.delete_client_btn.setText(
            f"Видалити з клієнта ({client_count})" if client_count else "Видалити з клієнта"
        )

    # -- background helper ----------------------------------------------
    @Slot(object, object, bool)
    def _on_bg(self, callback, payload, is_error: bool) -> None:
        try:
            if callback is not None:
                callback(payload)
            elif is_error:
                self._status_label.setText(f"Помилка: {payload}")
        except Exception as exc:  # noqa: BLE001
            self._status_label.setText(f"Помилка: {exc}")

    def _run_bg(self, work, on_ok, on_error=None) -> None:
        def worker() -> None:
            try:
                result = work()
            except Exception as exc:  # noqa: BLE001
                try:
                    self.bg.emit(on_error, exc, True)
                except RuntimeError:
                    pass
            else:
                try:
                    self.bg.emit(on_ok, result, False)
                except RuntimeError:
                    pass

        threading.Thread(target=worker, daemon=True).start()

    # -- actions ---------------------------------------------------------
    def _refresh_from_server(self) -> None:
        if self._busy:
            return
        api = self.api
        self._status_label.setText("Оновлення…")

        def work():
            items = api.list_recordings() if api is not None else []
            return iq_api.build_iq_rows(items, self.client_dir)

        def done(rows) -> None:
            self.rows = [dict(row) for row in (rows or []) if isinstance(row, dict)]
            valid = {str(row.get("id") or "") for row in self.rows}
            self._pending &= valid
            self._render_rows()
            self._status_label.setText(f"Записів: {len(self.rows)}")
            if self.on_changed:
                self.on_changed()

        def failed(exc) -> None:
            self._status_label.setText(f"Помилка: {exc}")

        self._run_bg(work, done, failed)

    def _sync_selected(self) -> None:
        if self._busy:
            return
        if self.api is None:
            self._status_label.setText("Потрібне підключення до сервера")
            return
        ids = self._checked_ids()
        if not ids:
            return
        rows = [dict(row) for row in self.rows]
        api = self.api
        self._busy = True
        self._update_buttons()
        self._status_label.setText("Синхронізація…")

        def progress(message: str) -> None:
            try:
                self.bg.emit(lambda text: self._status_label.setText(text), message, False)
            except RuntimeError:
                pass

        def work():
            return iq_api.sync_iq_rows_with_refresh(
                api, rows, ids, self.client_dir, progress=progress
            )

        def done(result) -> None:
            new_rows, info = result
            self.rows = [dict(row) for row in (new_rows or []) if isinstance(row, dict)]
            valid = {str(row.get("id") or "") for row in self.rows}
            self._pending &= valid
            self._busy = False
            self._render_rows()
            text = (
                f"Синхронізовано: з сервера {info['downloaded']}, "
                f"на сервер {info['uploaded']}, пропущено {info['skipped']} → {info['dir']}"
            )
            if info.get("failed"):
                text += f"; помилок: {info['failed']}"
                if info.get("last_error"):
                    text += f" ({info['last_error']})"
            self._status_label.setText(text)
            if self.on_changed:
                self.on_changed()

        def failed(exc) -> None:
            self._busy = False
            self._update_buttons()
            self._status_label.setText(f"Помилка синхронізації: {exc}")

        self._run_bg(work, done, failed)

    def _request_delete(self, kind: str) -> None:
        if self._busy:
            return
        field = "on_server" if kind == "server" else "on_client"
        affected = [row for row in self._checked_rows()
                    if row.get(field) and row.get("id")]
        if not affected:
            return
        if kind == "server" and self.api is None:
            self._status_label.setText("Потрібне підключення до сервера")
            return
        count = len(affected)
        if kind == "server":
            title = f"Видалення файлів із СЕРВЕРА ({count})"
            message = (
                f"Ви видаляєте {count} IQ-запис(ів) із сервера.\n"
                "Файли буде стерто з диска сервера без можливості відновлення.\n"
                "Ви точно впевнені, що це потрібно?"
            )
            window_title = "Видалення IQ-записів із сервера"
        else:
            title = f"Видалення файлів з клієнта ({count})"
            message = (
                f"Ви видаляєте {count} локальних IQ-запис(ів) з цього комп'ютера.\n"
                "Локальні файли буде стерто без можливості відновлення.\n"
                "Ви точно впевнені, що це потрібно?"
            )
            window_title = "Видалення IQ-записів з клієнта"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(window_title)
        box.setText(title)
        box.setInformativeText(message)
        yes = box.addButton("Так, видалити", QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton("Скасувати", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        if box.clickedButton() is yes:
            callback = self.on_delete_requested
            selected = [dict(row) for row in affected]
            self.close()
            if callback:
                callback(kind, selected)



# ---------------------------------------------------------------------------
# Analysis panel
# ---------------------------------------------------------------------------
class AnalysisPanel(QWidget):
    """Offline analysis tab (local WAV + server/local IQ recordings)."""

    _VSCALE_RANGES = {
        "zoom": (1.0, 8.0),
        "contrast": (0.5, 4.0),
        "offset": (-0.5, 0.9),
        "volume": (0.0, 1.0),
    }

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("AnalysisPanel")
        self.win = parent
        self._init_state()
        self._build_ui()
        self._sync_filter_controls_to_state()
        self._sync_controls_to_state()
        self._update_info()
        self._tick_timer.start(100)

    # ------------------------------------------------------------------ state
    def _init_state(self) -> None:
        self.setStyleSheet(_build_analysis_qss())
        self._syncing = False
        self._combo_busy = False
        self._filter_syncing = False
        self._hover: tuple[float, float] | None = None
        self._drag_start: tuple[float, float] | None = None
        self._local_items: list[dict] = []
        self._manage_dialog: IqManageDialog | None = None
        self._filter_entries: dict[QLineEdit, bool] = {}
        self._iq_param_entries: set[QLineEdit] = set()

        # client settings (same keys as the GTK/WPF clients)
        self.wav_loop = bool(self._load_client_setting("analysis_loop", False))
        try:
            self.wave_height = float(self._load_client_setting("analysis_wave_height", WAVE_DEFAULT_H))
        except (TypeError, ValueError):
            self.wave_height = float(WAVE_DEFAULT_H)
        if self.wave_height != self.wave_height:  # NaN
            self.wave_height = float(WAVE_DEFAULT_H)
        self.wave_height = max(float(WAVE_MIN_H), min(float(WAVE_MAX_H), self.wave_height))
        self._splitter_active = False
        self._splitter_start_h = self.wave_height
        self._splitter_hover = False

        # WAV state
        self.wav_data: analysis.WavSamples | None = None
        self.wav_path: str | None = None
        self.wav_name = ""
        self.wav_wave: list[tuple[float, float]] = []
        self.wav_spec: bytes = b""
        self.wav_spec_version = 0
        self.wav_pos = 0.0
        self.wav_view_start = 0.0
        self.wav_playing = False
        self.wav_generation = 0
        self.wav_render_gen = 0
        self._wav_render_pending = False
        self.wav_player = FilePlayer()
        self._wav_spec_key = None
        self._wav_spec_image = None

        # WAV playback filters (never modify the source file; preview is temp WAV)
        self.filter_settings = _load_audio_filter_settings()
        self.filter_noise_profile: list[float] | None = None
        self.filter_noise_label = "авто (тихі кадри)"
        self.wav_filtered = None
        self.filter_metrics: dict | None = None
        self.filter_spec_before: list[float] | None = None
        self.filter_spec_after: list[float] | None = None
        self.filter_generation = 0
        self.filter_preview_path: str | None = None
        self._wav_selection_anchor = 0.0
        self._wav_selection_drag = False
        self.wav_sel: tuple[float, float] | None = None

        # IQ state
        self.iq_info: dict | None = None
        self.iq_source_id: str | None = None
        self._iq_pending_id: str | None = None
        self.iq_local = None
        self.iq_spec_raw: bytes = b""
        self.iq_spec_fft = 0
        self.iq_peak_db: float | None = None
        self.iq_wf_data: bytes = b""
        self.iq_wf_rows = 0
        self.iq_wf_cols = 0
        self.iq_pos = 0.0
        self.iq_vfo = 0.0
        self.iq_view_center = 0.0
        self.iq_mode = "nfm"
        self.iq_bw_khz = 12.5
        self.iq_playing = False
        self.iq_generation = 0
        self.iq_spectrum_busy = False
        self.iq_spectrum_pending: float | None = None
        self.iq_wf_request_gen = 0
        self.iq_audio_generation = 0
        self.iq_audio_event: threading.Event | None = None
        self.iq_play_start_pos = 0.0
        self.iq_play_wall = 0.0
        self.iq_last_poll = 0.0
        self.iq_scan_signals: list[dict] = []
        self.iq_recording_items: list[dict] = []
        self.stream_player = StreamPlayer()
        self._wf_cache_key = None
        self._wf_cache_image = None
        self._wf_cache_buf = None

        # shared display state
        self.zoom = 1.0
        self.contrast = DEFAULT_ANALYSIS_CONTRAST
        self.offset = DEFAULT_ANALYSIS_OFFSET
        self.volume = 1.0
        self.analysis_fft = 512
        self.iq_avg = 8
        self.iq_flatten = False

        # timers
        self._tick_timer = QTimer(self)
        self._tick_timer.setInterval(100)
        self._tick_timer.timeout.connect(self._playback_tick)

        self._filter_rebuild_timer = QTimer(self)
        self._filter_rebuild_timer.setSingleShot(True)
        self._filter_rebuild_timer.setInterval(140)
        self._filter_rebuild_timer.timeout.connect(self._filter_rebuild_cb)

        self._filter_save_timer = QTimer(self)
        self._filter_save_timer.setSingleShot(True)
        self._filter_save_timer.setInterval(500)
        self._filter_save_timer.timeout.connect(self._save_filter_settings_cb)

        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(120)
        self._render_timer.timeout.connect(self._start_wav_render)

        self._iq_spectrum_timer = QTimer(self)
        self._iq_spectrum_timer.setSingleShot(True)
        self._iq_spectrum_timer.setInterval(90)
        self._iq_spectrum_timer.timeout.connect(self._debounced_iq_spectrum)

        self._bridge = _Bridge(self)
        self._bridge.done.connect(self._on_bg_done)

    # ------------------------------------------------------- parent helpers
    def _status(self, text: str) -> None:
        win = self.win
        if win is None:
            return
        for name in ("status", "_status", "set_status"):
            fn = getattr(win, name, None)
            if callable(fn):
                try:
                    fn(text)
                except Exception:  # noqa: BLE001
                    pass
                return

    def _connected(self) -> bool:
        backend = getattr(self.win, "backend", None)
        return bool(getattr(self.win, "connected", False) and getattr(backend, "url", ""))

    def _api(self) -> IqApi | None:
        if not self._connected():
            return None
        return IqApi(self.win.backend.url)

    def _load_client_setting(self, key: str, default=None):
        win = self.win
        fn = getattr(win, "load_client_setting", None)
        if callable(fn):
            try:
                return fn(key, default)
            except Exception:  # noqa: BLE001
                pass
        fn = getattr(win, "load_client_settings", None)
        if callable(fn):
            try:
                data = fn()
                if isinstance(data, dict):
                    return data.get(key, default)
            except Exception:  # noqa: BLE001
                pass
        try:
            data = B.load_client_settings()
            if isinstance(data, dict):
                return data.get(key, default)
        except Exception:  # noqa: BLE001
            pass
        return default

    def _set_client_setting(self, key: str, value) -> None:
        win = self.win
        fn = getattr(win, "save_client_setting", None)
        if callable(fn):
            try:
                fn(**{key: value})
                return
            except TypeError:
                try:
                    fn(key, value)
                    return
                except Exception:  # noqa: BLE001
                    pass
            except Exception:  # noqa: BLE001
                pass
        try:
            data = B.load_client_settings()
            if not isinstance(data, dict):
                data = {}
            data[key] = value
            B.save_client_settings(data)
        except Exception:  # noqa: BLE001
            pass

    # -------------------------------------------------------- UI construction
    def _build_ui(self) -> None:
        outer = QHBoxLayout(self)
        outer.setContentsMargins(10, 8, 10, 6)
        outer.setSpacing(6)

        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(6)

        # Row 1: open WAV / recent local recording (same order as Windows).
        row0 = QHBoxLayout()
        row0.setSpacing(6)
        self.open_wav_btn = _button("📂 Відкрити WAV…", tooltip="Вибрати WAV-файл для аналізу")
        self.open_wav_btn.clicked.connect(self._wav_open_clicked)
        row0.addWidget(self.open_wav_btn)
        row0.addWidget(_label("або локальний запис", muted=True))
        self.wav_combo = QComboBox()
        self.wav_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.wav_combo.setMinimumContentsLength(12)
        self.wav_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.wav_combo.setToolTip("Локальні записи зі списку клієнта")
        self.wav_combo.addItem("—")
        self.wav_combo.currentIndexChanged.connect(self._wav_combo_changed)
        row0.addWidget(self.wav_combo, 1)
        left.addLayout(row0)

        # Row 2: open IQ / saved IQ recordings / manager / server folder.
        row1 = QHBoxLayout()
        row1.setSpacing(6)
        self.iq_open_btn = _button("📂 Відкрити IQ…", tooltip="Відкрити IQ-файл (cu8/cs16/cf32/wav)")
        self.iq_open_btn.clicked.connect(self._iq_open_clicked)
        row1.addWidget(self.iq_open_btn)
        row1.addWidget(_label("або IQ-запис", muted=True))
        self.iq_combo = QComboBox()
        self.iq_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.iq_combo.setMinimumContentsLength(12)
        self.iq_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.iq_combo.setToolTip("IQ-записи на сервері та в локальній теці клієнта")
        self.iq_combo.addItem("—")
        self.iq_combo.currentIndexChanged.connect(self._iq_combo_changed)
        # "activated" also fires when the user re-picks the already-current entry
        # (e.g. the only saved recording is shown selected right after refresh).
        self.iq_combo.activated.connect(self._iq_combo_changed)
        row1.addWidget(self.iq_combo, 1)
        self.manage_iq_btn = _button(
            "Керувати…",
            tooltip="Керування IQ-записами: сервер і клієнт, синхронізація та видалення",
        )
        self.manage_iq_btn.setEnabled(True)
        self.manage_iq_btn.clicked.connect(self._manage_iq_clicked)
        row1.addWidget(self.manage_iq_btn)
        self.iq_client_dir_btn = _button(
            "📁 Тека клієнта…",
            tooltip="Локальна тека IQ-записів клієнта (синхронізація та локальний аналіз)",
        )
        self.iq_client_dir_btn.clicked.connect(self._iq_client_dir_clicked)
        row1.addWidget(self.iq_client_dir_btn)
        self.iq_dir_btn = _button("📁 Тека сервера…", tooltip="Тека, куди сервер зберігає IQ-записи")
        self.iq_dir_btn.setEnabled(False)
        self.iq_dir_btn.clicked.connect(self._iq_dir_clicked)
        row1.addWidget(self.iq_dir_btn)
        left.addLayout(row1)

        # Row 3: IQ file parameters / scan.
        row2 = QHBoxLayout()
        row2.setSpacing(6)
        row2.addWidget(_label("Формат"))
        self.iq_format_dd = QComboBox()
        self.iq_format_dd.addItems(IQ_FORMATS)
        self.iq_format_dd.setFixedWidth(82)
        self.iq_format_dd.setToolTip("Формат IQ-файлу (auto — визначити за розширенням/вмістом)")
        row2.addWidget(self.iq_format_dd)
        row2.addWidget(_label("Fs, МГц"))
        self.iq_rate_entry = QLineEdit("2.4")
        self.iq_rate_entry.setFixedWidth(56)
        self.iq_rate_entry.setToolTip("Частота дискретизації IQ-файлу, МГц (0.008…100)")
        row2.addWidget(self.iq_rate_entry)
        row2.addWidget(_label("Центр, МГц"))
        self.iq_center_entry = QLineEdit("0")
        self.iq_center_entry.setFixedWidth(72)
        self.iq_center_entry.setToolTip("Центральна частота IQ-файлу, МГц (0 — не задано)")
        row2.addWidget(self.iq_center_entry)
        self.iq_scan_btn = _button("🔍 Сканувати файл", tooltip="Знайти сигнали в IQ-файлі/записі")
        self.iq_scan_btn.setEnabled(False)
        self.iq_scan_btn.clicked.connect(self._iq_scan_clicked)
        row2.addWidget(self.iq_scan_btn)
        self.iq_scan_combo = QComboBox()
        self.iq_scan_combo.addItem("—")
        self.iq_scan_combo.setFixedWidth(286)
        self.iq_scan_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.iq_scan_combo.setMinimumContentsLength(14)
        self.iq_scan_combo.setToolTip("Знайдені сигнали: виберіть, щоб налаштувати VFO")
        self.iq_scan_combo.currentIndexChanged.connect(self._iq_scan_selected)
        self.iq_scan_combo.setVisible(False)
        row2.addWidget(self.iq_scan_combo)
        row2.addStretch(1)
        left.addLayout(row2)

        # Row 3b: demodulation (shown only while an IQ session is open).
        row2b = QHBoxLayout()
        row2b.setContentsMargins(0, 0, 0, 0)
        row2b.setSpacing(6)
        row2b.addWidget(_label("Демодуляція"))
        self.iq_mode_dd = QComboBox()
        self.iq_mode_dd.addItems(IQ_MODES)
        self.iq_mode_dd.setCurrentIndex(1)
        self.iq_mode_dd.setFixedWidth(76)
        self.iq_mode_dd.currentIndexChanged.connect(self._iq_mode_changed)
        row2b.addWidget(self.iq_mode_dd)
        row2b.addWidget(_label("Смуга, кГц"))
        self.iq_bw_entry = QLineEdit("12.5")
        self.iq_bw_entry.setFixedWidth(56)
        self.iq_bw_entry.setToolTip("Смуга демодуляції, кГц (0.1…250)")
        self.iq_bw_entry.returnPressed.connect(self._apply_iq_params)
        row2b.addWidget(self.iq_bw_entry)
        row2b.addWidget(_label("VFO"))
        self.iq_vfo_entry = QLineEdit("0.0")
        self.iq_vfo_entry.setFixedWidth(92)
        self.iq_vfo_entry.setToolTip("Частота VFO (МГц, якщо задано центр) або зсув від центру (кГц)")
        self.iq_vfo_entry.returnPressed.connect(self._apply_iq_params)
        row2b.addWidget(self.iq_vfo_entry)
        self.iq_vfo_unit = _label("кГц від центру", muted=True)
        row2b.addWidget(self.iq_vfo_unit)
        row2b.addStretch(1)
        self.iq_demod_row = QWidget()
        self.iq_demod_row.setLayout(row2b)
        self.iq_demod_row.setVisible(False)
        left.addWidget(self.iq_demod_row)

        for entry in (self.iq_bw_entry, self.iq_vfo_entry):
            self._iq_param_entries.add(entry)
            entry.installEventFilter(self)

        self.info_label = _label("", muted=True, wrap=True)
        self.info_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.info_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        left.addWidget(self.info_label)

        self.plot = _PlotCanvas(self)
        left.addWidget(self.plot, 1)

        self.filter_spec = _FilterSpecCanvas(self)
        left.addWidget(self.filter_spec)

        # playback / seek row
        row3 = QHBoxLayout()
        row3.setSpacing(8)
        self.play_btn = _button("▶ Відтворити", tooltip="Відтворити WAV або IQ-запис")
        self.play_btn.setMinimumWidth(112)
        self.play_btn.clicked.connect(self._play_toggle)
        row3.addWidget(self.play_btn)
        self.stop_btn = _button("■ Стоп", tooltip="Зупинити відтворення")
        self.stop_btn.clicked.connect(self._stop_clicked)
        row3.addWidget(self.stop_btn)
        self.loop_btn = _button("🔁 По колу", tooltip="Повторювати запис по колу")
        self.loop_btn.clicked.connect(self._loop_toggled)
        if self.wav_loop:
            self.loop_btn.setText("🔁 По колу ✓")
        row3.addWidget(self.loop_btn)
        self.time_label = _label("0:00.0 / 0:00.0", muted=True)
        self.time_label.setMinimumWidth(104)
        row3.addWidget(self.time_label)
        row3.addWidget(_label("FFT", muted=True))
        self.fft_dd = QComboBox()
        self.fft_dd.addItems([str(v) for v in ANALYSIS_FFTS])
        self.fft_dd.setCurrentIndex(ANALYSIS_FFTS.index(512))
        self.fft_dd.setFixedWidth(76)
        self.fft_dd.setToolTip("Розмір FFT для спектрограми/панорами")
        self.fft_dd.currentIndexChanged.connect(self._fft_changed)
        row3.addWidget(self.fft_dd)
        self.seek_scale = QSlider(Qt.Orientation.Horizontal)
        self.seek_scale.setRange(0, 1000)
        self.seek_scale.setSingleStep(5)
        self.seek_scale.setPageStep(25)
        self.seek_scale.setTracking(True)
        self.seek_scale.setEnabled(False)
        self.seek_scale.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.seek_scale.setMinimumWidth(120)
        self.seek_scale.setToolTip("Позиція відтворення")
        self.seek_scale.valueChanged.connect(self._seek_changed)
        self.seek_scale.sliderReleased.connect(self._seek_released)
        row3.addWidget(self.seek_scale, 1)
        left.addLayout(row3)

        # Text values kept for drawing overlays; not visible widgets.
        self.range_label = QLabel("")
        self.peak_label = QLabel("")

        outer.addLayout(left, 1)
        self.display_card = self._build_display_card()
        outer.addWidget(self.display_card)
        self.filter_card = self._build_filter_panel()
        outer.addWidget(self.filter_card)
        self._set_iq_controls_enabled(False)

    def _make_vscale(self, panel: QVBoxLayout, name: str, caption: str,
                     lo: float, hi: float, value: float) -> None:
        """Vertical slider block for the "ВИГЛЯД" card (24x80, max at the top)."""
        val = _label("", accent=True)
        val.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        slider = QSlider(Qt.Orientation.Vertical)
        slider.setRange(0, 1000)
        slider.setSingleStep(5)
        slider.setPageStep(50)
        slider.setFixedSize(24, 80)
        slider.setValue(self._v_to_slider(name, value))
        slider.setToolTip(f"{caption}: максимум — вгорі")
        slider.valueChanged.connect(self._display_slider_changed)
        cap = _label(caption, hint=True)
        cap.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        block = QVBoxLayout()
        block.setContentsMargins(0, 4, 0, 0)
        block.setSpacing(2)
        block.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        block.addWidget(val, 0, Qt.AlignmentFlag.AlignHCenter)
        block.addWidget(slider, 0, Qt.AlignmentFlag.AlignHCenter)
        block.addWidget(cap, 0, Qt.AlignmentFlag.AlignHCenter)
        panel.addLayout(block)
        setattr(self, name + "_scale", slider)
        setattr(self, name + "_value", val)

    def _card_scroll(self, body_name: str, margins: tuple[int, int, int, int],
                     spacing: int, card_width: int) -> tuple[QFrame, QScrollArea, QVBoxLayout]:
        card = QFrame()
        card.setFixedWidth(card_width)
        card.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; } "
            "QScrollArea > QWidget > QWidget { background: transparent; }"
        )
        scroll.viewport().setAutoFillBackground(False)
        body = QWidget()
        body.setObjectName(body_name)
        body.setAutoFillBackground(False)
        body.setStyleSheet(f"QWidget#{body_name} {{ background: transparent; }}")
        lay = QVBoxLayout(body)
        lay.setContentsMargins(*margins)
        lay.setSpacing(spacing)
        lay.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(body)
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(1, 4, 1, 4)
        card_lay.setSpacing(0)
        card_lay.addWidget(scroll)
        return card, scroll, lay

    def _build_display_card(self) -> QFrame:
        card, scroll, panel = self._card_scroll("analysisDisplayBody", (2, 2, 2, 4), 2, DISPLAY_PANEL_W)
        card.setObjectName("analysisDisplayCard")

        title = _label("ВИГЛЯД", section=True)
        title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        panel.addWidget(title)
        self._make_vscale(panel, "zoom", "Зум", 1.0, 8.0, 1.0)
        self._make_vscale(panel, "contrast", "Контраст", 0.5, 4.0, 1.0)
        self._make_vscale(panel, "offset", "Зсув", -0.5, 0.9, 0.0)
        self._make_vscale(panel, "volume", "Гучність", 0.0, 1.0, 1.0)

        panel.addSpacing(2)
        panel.addWidget(_hline())
        panel.addSpacing(2)

        self.avg_combo = QComboBox()
        self.avg_combo.addItems([str(v) for v in IQ_AVG_OPTIONS])
        self.avg_combo.setCurrentIndex(IQ_AVG_OPTIONS.index(8))
        self.avg_combo.setFixedWidth(62)
        self.avg_combo.setToolTip("Усереднення кадрів IQ-водоспаду (1…12): більше — чистіша картинка")
        self.avg_combo.currentIndexChanged.connect(self._iq_wf_opt_changed)
        panel.addWidget(self.avg_combo, 0, Qt.AlignmentFlag.AlignHCenter)

        self.flatten_check = QCheckBox("Рівний шум")
        self.flatten_check.setChecked(False)
        self.flatten_check.setToolTip("Вирівнювати шумову доріжку IQ-водоспаду по кожному біну")
        self.flatten_check.toggled.connect(self._iq_wf_opt_changed)
        panel.addWidget(self.flatten_check, 0, Qt.AlignmentFlag.AlignHCenter)

        btns = QHBoxLayout()
        btns.setContentsMargins(0, 2, 0, 0)
        btns.setSpacing(3)
        btns.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.auto_btn = _button("Авто", tooltip="Автоматично підібрати контраст і зсув під поточний спектр")
        self.auto_btn.clicked.connect(self._auto_display)
        btns.addWidget(self.auto_btn)
        reset_btn = _button("Скинути", tooltip="Скинути зум, контраст, зсув і гучність до типових значень")
        reset_btn.clicked.connect(self._reset_display)
        btns.addWidget(reset_btn)
        panel.addLayout(btns)

        hint = _label(
            "Зум — час; контраст, зсув, усередн. і шум — IQ-водоспад; гучність — звук.",
            hint=True, wrap=True,
        )
        hint.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        hint.setContentsMargins(2, 4, 2, 0)
        panel.addWidget(hint)
        panel.addStretch(1)
        self._display_scroll = scroll
        return card

    def _build_filter_panel(self) -> QFrame:
        card, scroll, panel = self._card_scroll("analysisFilterBody", (6, 2, 6, 6), 2, FILTER_PANEL_W)
        card.setObjectName("analysisFilterCard")

        title = _label("ФІЛЬТРИ ЗВУКУ", section=True)
        title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        panel.addWidget(title)

        self.bypass_check = QCheckBox("Обхід (без фільтрів)")
        self.bypass_check.setToolTip("A/B: вимкнути всі фільтри й почути оригінал (файл не змінюється)")
        self.bypass_check.toggled.connect(self._filter_control_changed)
        panel.addWidget(self.bypass_check)

        # preset row
        preset_row = QHBoxLayout()
        preset_row.setSpacing(4)
        cap = _label("Пресет", hint=True)
        cap.setFixedWidth(42)
        preset_row.addWidget(cap)
        self.preset_dd = QComboBox()
        self.preset_dd.addItems([p[1] for p in af.PRESETS])
        self.preset_dd.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.preset_dd.setMinimumContentsLength(8)
        self.preset_dd.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.preset_dd.setToolTip("Готові смуги для мови, авіації та FM-мовлення")
        self.preset_dd.currentIndexChanged.connect(self._preset_changed)
        preset_row.addWidget(self.preset_dd, 1)
        panel.addLayout(preset_row)

        # HP / LP row
        band_row = QHBoxLayout()
        band_row.setSpacing(4)
        cap = _label("HP, Гц", hint=True)
        cap.setFixedWidth(42)
        band_row.addWidget(cap)
        self.hp_entry = QLineEdit()
        self.hp_entry.setFixedWidth(50)
        self.hp_entry.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.hp_entry.setToolTip("Зріз знизу (high-pass), Гц; 0 — вимкнути")
        band_row.addWidget(self.hp_entry)
        cap = _label("LP, Гц", hint=True)
        cap.setFixedWidth(38)
        cap.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        band_row.addWidget(cap)
        self.lp_entry = QLineEdit()
        self.lp_entry.setFixedWidth(50)
        self.lp_entry.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.lp_entry.setToolTip("Зріз зверху (low-pass), Гц; 0 — вимкнути")
        band_row.addWidget(self.lp_entry)
        band_row.addStretch(1)
        panel.addLayout(band_row)

        self.notch50_check = QCheckBox("Notch 50 Гц + гармоніки")
        self.notch50_check.setToolTip("Придушити наведення 50/100/150/200 Гц")
        self.notch50_check.toggled.connect(self._filter_control_changed)
        panel.addWidget(self.notch50_check)
        self.notch60_check = QCheckBox("Notch 60 Гц + гармоніки")
        self.notch60_check.setToolTip("Придушити наведення 60/120/180/240 Гц")
        self.notch60_check.toggled.connect(self._filter_control_changed)
        panel.addWidget(self.notch60_check)
        self.declick_check = QCheckBox("Видалення тріскоту (de-click)")
        self.declick_check.setToolTip("Прибрати поодинокі імпульсні клацання лінійною інтерполяцією")
        self.declick_check.toggled.connect(self._filter_control_changed)
        panel.addWidget(self.declick_check)

        # narrow notch row
        tone_row = QHBoxLayout()
        tone_row.setSpacing(4)
        self.tone_check = QCheckBox("Вузький notch")
        self.tone_check.setToolTip("Режекторний фільтр для постійного тону / писку")
        self.tone_check.toggled.connect(self._filter_control_changed)
        tone_row.addWidget(self.tone_check)
        self.tone_hz_entry = QLineEdit()
        self.tone_hz_entry.setFixedWidth(50)
        self.tone_hz_entry.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.tone_hz_entry.setToolTip("Частота тону, Гц")
        tone_row.addWidget(self.tone_hz_entry)
        tone_row.addWidget(_label("Гц  Q", hint=True))
        self.tone_q_entry = QLineEdit()
        self.tone_q_entry.setFixedWidth(40)
        self.tone_q_entry.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.tone_q_entry.setToolTip("Добротність notch (10…60; більше — вужче)")
        tone_row.addWidget(self.tone_q_entry)
        tone_row.addStretch(1)
        panel.addLayout(tone_row)

        panel.addSpacing(2)
        panel.addWidget(_hline())
        panel.addSpacing(2)

        # STFT denoise
        self.denoise_check = QCheckBox("Шумозаглушення (STFT-гейт)")
        self.denoise_check.setToolTip("Спектральний гейт за профілем шуму")
        self.denoise_check.toggled.connect(self._filter_control_changed)
        panel.addWidget(self.denoise_check)
        self.denoise_value_label = _label("сила: середньо (60%)", accent=True)
        panel.addWidget(self.denoise_value_label)
        self.denoise_scale = QSlider(Qt.Orientation.Horizontal)
        self.denoise_scale.setRange(0, 100)
        self.denoise_scale.setSingleStep(5)
        self.denoise_scale.setPageStep(10)
        self.denoise_scale.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.denoise_scale.setToolTip("Сила шумозаглушення: м’яко → середньо → сильно")
        self.denoise_scale.valueChanged.connect(self._filter_slider_changed)
        panel.addWidget(self.denoise_scale)
        caps = QHBoxLayout()
        caps.setSpacing(0)
        for text in ("м’яко", "середньо", "сильно"):
            lab = _label(text, hint=True)
            if text == "м’яко":
                lab.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            elif text == "сильно":
                lab.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            else:
                lab.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
            caps.addWidget(lab, 1)
        panel.addLayout(caps)

        noise_buttons = QHBoxLayout()
        noise_buttons.setSpacing(4)
        self.noise_capture_btn = _button(
            "Запам’ятати шум",
            tooltip="Зняти профіль шуму з виділеного фрагмента (або поточного вікна; "
                    "без виділення — з найтемніших кадрів)",
        )
        self.noise_capture_btn.clicked.connect(self._noise_capture_clicked)
        noise_buttons.addWidget(self.noise_capture_btn, 1)
        noise_auto_btn = _button("Авто", tooltip="Автоматичний профіль шуму з найтемніших ділянок")
        noise_auto_btn.clicked.connect(self._noise_auto_clicked)
        noise_buttons.addWidget(noise_auto_btn)
        panel.addLayout(noise_buttons)
        self.noise_profile_label = _label("профіль шуму: авто (тихі кадри)", note=True, wrap=True)
        panel.addWidget(self.noise_profile_label)
        self.selection_label = _label("Виділіть мишею фрагмент шуму на графіку", note=True, wrap=True)
        panel.addWidget(self.selection_label)

        panel.addSpacing(2)
        panel.addWidget(_hline())
        panel.addSpacing(2)

        # AGC / normalize
        self.agc_check = QCheckBox("AGC / нормалізатор гучності")
        self.agc_check.setToolTip("Вирівнює гучність тихих і гучних ділянок; піки обмежуються м’яким лімітером")
        self.agc_check.toggled.connect(self._filter_control_changed)
        panel.addWidget(self.agc_check)
        agc_row = QHBoxLayout()
        agc_row.setSpacing(4)
        cap = _label("Ціль, dBFS", hint=True)
        cap.setFixedWidth(74)
        agc_row.addWidget(cap)
        self.agc_target_entry = QLineEdit()
        self.agc_target_entry.setFixedWidth(50)
        self.agc_target_entry.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.agc_target_entry.setToolTip("Цільовий RMS, −40…−3 dBFS")
        agc_row.addWidget(self.agc_target_entry)
        agc_row.addStretch(1)
        panel.addLayout(agc_row)
        self.normalize_check = QCheckBox("Пік до −1 dBFS")
        self.normalize_check.setToolTip("Нормалізувати пік обробленого сигналу до −1 dBFS")
        self.normalize_check.toggled.connect(self._filter_control_changed)
        panel.addWidget(self.normalize_check)

        for entry, is_band in ((self.hp_entry, True), (self.lp_entry, True),
                               (self.tone_hz_entry, False), (self.tone_q_entry, False),
                               (self.agc_target_entry, False)):
            self._filter_entries[entry] = is_band
            entry.returnPressed.connect(lambda e=entry: self._filter_entry_committed(e))
            entry.installEventFilter(self)

        panel.addSpacing(2)
        panel.addWidget(_hline())
        panel.addSpacing(2)

        # 10-band EQ
        panel.addWidget(_label("Еквалайзер, ±12 дБ", hint=True))
        self._eq_scales: list[QSlider] = []
        self._eq_value_labels: list[QLabel] = []
        for label_text in af.EQ_LABELS:
            row = QHBoxLayout()
            row.setSpacing(3)
            lab = _label(label_text, hint=True)
            lab.setFixedWidth(28)
            row.addWidget(lab)
            scale = QSlider(Qt.Orientation.Horizontal)
            scale.setRange(-12, 12)
            scale.setSingleStep(1)
            scale.setPageStep(2)
            scale.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            scale.setToolTip(f"EQ {label_text} Гц, ±12 дБ")
            scale.valueChanged.connect(self._eq_scale_changed)
            row.addWidget(scale, 1)
            val = _label("0", accent=True)
            val.setFixedWidth(28)
            val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            row.addWidget(val)
            self._eq_scales.append(scale)
            self._eq_value_labels.append(val)
            panel.addLayout(row)
        eq_reset = _button("Рівний EQ", tooltip="Скинути всі смуги еквалайзера до 0 дБ")
        eq_reset.clicked.connect(self._eq_reset_clicked)
        panel.addWidget(eq_reset, 0, Qt.AlignmentFlag.AlignLeft)

        panel.addSpacing(2)
        panel.addWidget(_hline())
        panel.addSpacing(2)

        buttons = QHBoxLayout()
        buttons.setSpacing(4)
        self.export_btn = _button(
            "💾 Експорт копії…",
            tooltip="Зберегти оброблену копію в новий WAV; оригінал не змінюється",
        )
        self.export_btn.setEnabled(False)
        self.export_btn.clicked.connect(self._export_clicked)
        buttons.addWidget(self.export_btn, 1)
        reset_btn = _button("Скинути фільтри", tooltip="Скинути всі фільтри до типових значень")
        reset_btn.clicked.connect(self._reset_filters_clicked)
        buttons.addWidget(reset_btn, 1)
        panel.addLayout(buttons)

        self.clip_label = _label("", note=True, wrap=True)
        self.clip_label.setProperty("clipState", "")
        self.clip_label.setContentsMargins(0, 2, 0, 0)
        panel.addWidget(self.clip_label)
        self.filter_info_label = _label("Фільтри: відкрийте WAV-файл", note=True, wrap=True)
        panel.addWidget(self.filter_info_label)
        panel.addStretch(1)
        self._filter_scroll = scroll
        return card

    # ---------------------------------------------------- background helpers
    @Slot(object, object, object)
    def _on_bg_done(self, callback, payload, is_error) -> None:
        try:
            if callback is not None:
                callback(payload)
            elif is_error:
                self._status(f"Помилка: {payload}")
        except Exception as exc:  # noqa: BLE001
            self._status(f"Помилка: {exc}")

    def _run_bg(self, work, on_ok, on_error=None) -> None:
        bridge = self._bridge

        def worker() -> None:
            try:
                result = work()
            except Exception as exc:  # noqa: BLE001
                try:
                    bridge.done.emit(on_error, exc, True)
                except RuntimeError:
                    pass
            else:
                try:
                    bridge.done.emit(on_ok, result, False)
                except RuntimeError:
                    pass

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------- connection / lifecycle
    def showEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        super().showEvent(event)
        # Keep the local recordings list (and server IQ list, when connected)
        # fresh every time the tab is opened; the main window does not have to
        # call refresh_local_combo() for recordings made while we were hidden.
        try:
            self.refresh_local_combo()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.iq_refresh_recordings()
        except Exception:  # noqa: BLE001
            pass

    def on_connected(self) -> None:
        self.manage_iq_btn.setEnabled(True)
        self.iq_dir_btn.setEnabled(True)
        self.refresh_local_combo()
        self.iq_refresh_recordings()

    def on_disconnected(self) -> None:
        self.manage_iq_btn.setEnabled(True)
        self.iq_dir_btn.setEnabled(False)
        self.iq_refresh_recordings()

    def cleanup(self) -> None:
        for timer in (self._filter_rebuild_timer, self._filter_save_timer,
                      self._render_timer, self._iq_spectrum_timer, self._tick_timer):
            try:
                timer.stop()
            except Exception:  # noqa: BLE001
                pass
        # Invalidate in-flight WAV/filter/render results so late callbacks are ignored.
        self.wav_generation += 1
        self.wav_render_gen += 1
        self.filter_generation += 1
        if hasattr(self, "filter_settings"):
            _save_audio_filter_settings(self.filter_settings, self.win)
        self._save_stop_wav()
        if self.filter_preview_path:
            try:
                Path(self.filter_preview_path).unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
            self.filter_preview_path = None
        self._stop_iq_audio(keep_position=False)
        self._close_iq_session(delete_remote=True)
        self._close_manage_dialog()
        try:
            self.stream_player.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.wav_player.stop()
        except Exception:  # noqa: BLE001
            pass

    def _close_manage_dialog(self) -> None:
        if self._manage_dialog is not None:
            dialog = self._manage_dialog
            self._manage_dialog = None
            try:
                dialog.close()
                dialog.deleteLater()
            except Exception:  # noqa: BLE001
                pass

    # -------------------------------------------------- local recordings combo
    def refresh_local_combo(self) -> None:
        store = getattr(self.win, "store", None)
        try:
            items = store.all() if store is not None else []
        except Exception:  # noqa: BLE001
            items = []
        self._local_items = [
            dict(item) for item in (items or [])
            if isinstance(item, dict) and item.get("path") and Path(str(item["path"])).exists()
        ]
        labels = ["—"] + [self._local_label(item) for item in self._local_items]
        current = self.wav_combo.currentIndex()
        self._combo_busy = True
        try:
            self.wav_combo.clear()
            self.wav_combo.addItems(labels)
            target = 0
            if self.wav_path:
                for idx, item in enumerate(self._local_items):
                    if str(item.get("path")) == self.wav_path:
                        target = idx + 1
                        break
            elif 1 <= current <= len(self._local_items):
                target = current
            self.wav_combo.setCurrentIndex(target)
            try:
                self.wav_combo.view().setMinimumWidth(560)
            except Exception:  # noqa: BLE001
                pass
        finally:
            self._combo_busy = False

    @staticmethod
    def _local_label(item: dict) -> str:
        try:
            started = str(item.get("started_at") or "")
            when = started[11:16] + " " if len(started) >= 16 else ""
            freq = int(item.get("freq") or 0) / 1e6
            dur = float(item.get("duration_ms") or 0) / 1000.0
            name = item.get("name") or f"{freq:.4f} МГц"
            return f"{when}{name} ({dur:.1f} с) [{item.get('source', '')}]"
        except Exception:  # noqa: BLE001
            return str(item.get("name") or item.get("id") or "запис")

    def _wav_combo_changed(self, index: int) -> None:
        if self._combo_busy:
            return
        if index <= 0 or index - 1 >= len(self._local_items):
            return
        path = str(self._local_items[index - 1].get("path") or "")
        if not path or not Path(path).exists():
            self._status("Файл запису не знайдено: " + path)
            return
        self.load_wav(path)

    # ---------------------------------------------------- WAV audio filters UI
    def _update_filter_labels(self) -> None:
        if not hasattr(self, "filter_info_label"):
            return
        self.noise_profile_label.setText("профіль шуму: " + self.filter_noise_label)

        def set_clip(text: str, state: str = "") -> None:
            self.clip_label.setText(text)
            if self.clip_label.property("clipState") != state:
                self.clip_label.setProperty("clipState", state)
                _repolish(self.clip_label)
            else:
                _repolish(self.clip_label)

        wav = self.wav_data
        if wav is None or self.iq_info is not None:
            self.filter_info_label.setText("Фільтри: відкрийте WAV-файл")
            set_clip("", "")
            if self.export_btn is not None:
                self.export_btn.setEnabled(False)
            return
        if self.export_btn is not None:
            self.export_btn.setEnabled(True)
        metrics = self.filter_metrics
        if metrics is None:
            self.filter_info_label.setText("Фільтри: обробка…")
            set_clip("обробка фільтрів…", "")
            return
        if self.filter_settings.get("bypass") or not metrics.get("active"):
            info = (
                f"Обхід: звук без обробки · пік {metrics.get('peak_in_db', 0.0):.1f} dBFS · "
                f"RMS {metrics.get('rms_in_db', 0.0):.1f} dBFS · кліп входу: {metrics.get('clip_in', 0)}"
            )
        else:
            info = (
                f"Фільтри увімкнено · пік {metrics.get('peak_out_db', 0.0):.1f} dBFS · "
                f"RMS {metrics.get('rms_out_db', 0.0):.1f} dBFS · тріскоту: {metrics.get('clicks', 0)} · "
                f"лімітер: {metrics.get('limited', 0)}"
            )
        self.filter_info_label.setText(info)
        warnings = []
        if metrics.get("clip_in", 0) > 0:
            warnings.append(f"⚠ Кліпінг входу: {metrics['clip_in']} семп.")
        if metrics.get("limited", 0) > 0:
            warnings.append(f"⚠ Лімітер: {metrics['limited']} семп.")
        if metrics.get("clipped_out", 0) > 0:
            warnings.append(f"⚠ Кліпінг виходу: {metrics['clipped_out']} семп.")
        if warnings:
            set_clip("\n".join(warnings), "err" if metrics.get("clipped_out", 0) > 0 else "warn")
        else:
            set_clip("✓ Перевантаження немає", "ok")

    def _update_selection_label(self) -> None:
        if not hasattr(self, "selection_label"):
            return
        if self.wav_sel and self.wav_sel[1] - self.wav_sel[0] >= 0.01:
            self.selection_label.setText(
                f"Виділено {self.wav_sel[0]:.2f}–{self.wav_sel[1]:.2f} с — можна «Запам’ятати шум»"
            )
        else:
            self.selection_label.setText("Виділіть мишею фрагмент шуму на графіку")

    def _sync_filter_controls_to_state(self) -> None:
        if not hasattr(self, "bypass_check"):
            return
        s = af.normalize_settings(self.filter_settings)
        self.filter_settings = s
        self._filter_syncing = True
        try:
            self.bypass_check.setChecked(bool(s["bypass"]))
            preset_index = af.PRESET_KEYS.index(s["preset"]) if s["preset"] in af.PRESET_KEYS else 0
            self.preset_dd.setCurrentIndex(preset_index)
            self.hp_entry.setText(_format_filter_number(s["highpass_hz"]))
            self.lp_entry.setText(_format_filter_number(s["lowpass_hz"]))
            self.notch50_check.setChecked(bool(s["notch50"]))
            self.notch60_check.setChecked(bool(s["notch60"]))
            self.declick_check.setChecked(bool(s["declick"]))
            self.tone_check.setChecked(bool(s["tone_notch"]))
            self.tone_hz_entry.setText(_format_filter_number(s["tone_notch_hz"]))
            self.tone_q_entry.setText(_format_filter_number(s["tone_notch_q"]))
            self.denoise_check.setChecked(bool(s["denoise"]))
            self.denoise_scale.setValue(int(round(float(s["denoise_strength"]) * 100.0)))
            self.agc_check.setChecked(bool(s["agc"]))
            self.agc_target_entry.setText(_format_filter_number(s["agc_target_db"]))
            self.normalize_check.setChecked(bool(s["normalize"]))
            for i, scale in enumerate(self._eq_scales):
                value = float(s["eq"][i]) if i < len(s["eq"]) else 0.0
                scale.setValue(int(round(value)))
                self._eq_value_labels[i].setText(_format_eq_value(value))
        finally:
            self._filter_syncing = False
        self.denoise_value_label.setText(_denoise_strength_label(float(s["denoise_strength"])))
        self._update_filter_labels()

    def _read_filter_controls(self, preset_key: str | None = None,
                              band_edited: bool = False) -> None:
        cur = self.filter_settings
        index = self.preset_dd.currentIndex()
        key = preset_key or (af.PRESET_KEYS[index] if 0 <= index < len(af.PRESET_KEYS) else "wide")
        hp = _parse_filter_number(self.hp_entry.text(), float(cur["highpass_hz"]))
        lp = _parse_filter_number(self.lp_entry.text(), float(cur["lowpass_hz"]))
        if preset_key is None and band_edited and key != "custom":
            band = af.preset_band(key)
            if band is not None and (abs(hp - band[0]) > 0.01 or abs(lp - band[1]) > 0.01):
                key = "custom"
        eq_values = [float(scale.value()) for scale in self._eq_scales]
        new_settings = af.normalize_settings({
            "bypass": self.bypass_check.isChecked(),
            "preset": key,
            "highpass_hz": hp,
            "lowpass_hz": lp,
            "notch50": self.notch50_check.isChecked(),
            "notch60": self.notch60_check.isChecked(),
            "declick": self.declick_check.isChecked(),
            "tone_notch": self.tone_check.isChecked(),
            "tone_notch_hz": _parse_filter_number(self.tone_hz_entry.text(), float(cur["tone_notch_hz"])),
            "tone_notch_q": _parse_filter_number(self.tone_q_entry.text(), float(cur["tone_notch_q"])),
            "denoise": self.denoise_check.isChecked(),
            "denoise_strength": float(self.denoise_scale.value()) / 100.0,
            "agc": self.agc_check.isChecked(),
            "agc_target_db": _parse_filter_number(self.agc_target_entry.text(), float(cur["agc_target_db"])),
            "normalize": self.normalize_check.isChecked(),
            "eq": eq_values,
        })
        self.filter_settings = new_settings
        self._filter_syncing = True
        try:
            preset_index = af.PRESET_KEYS.index(new_settings["preset"])
            self.preset_dd.setCurrentIndex(preset_index)
            self.hp_entry.setText(_format_filter_number(new_settings["highpass_hz"]))
            self.lp_entry.setText(_format_filter_number(new_settings["lowpass_hz"]))
            self.tone_hz_entry.setText(_format_filter_number(new_settings["tone_notch_hz"]))
            self.tone_q_entry.setText(_format_filter_number(new_settings["tone_notch_q"]))
            self.agc_target_entry.setText(_format_filter_number(new_settings["agc_target_db"]))
        finally:
            self._filter_syncing = False
        self.denoise_value_label.setText(_denoise_strength_label(new_settings["denoise_strength"]))
        self._update_filter_labels()

    def _filter_control_changed(self, *_args) -> None:
        if self._filter_syncing:
            return
        self._read_filter_controls()
        self._schedule_filter_rebuild()
        self._schedule_filter_save()

    def _preset_changed(self, index: int) -> None:
        if self._filter_syncing:
            return
        key = af.PRESET_KEYS[index] if 0 <= index < len(af.PRESET_KEYS) else "wide"
        band = af.preset_band(key)
        if band is not None:
            self._filter_syncing = True
            try:
                self.hp_entry.setText(_format_filter_number(band[0]))
                self.lp_entry.setText(_format_filter_number(band[1]))
            finally:
                self._filter_syncing = False
        self._read_filter_controls(preset_key=key)
        self._schedule_filter_rebuild()
        self._schedule_filter_save()

    def _filter_entry_committed(self, entry: QLineEdit) -> None:
        if self._filter_syncing:
            return
        band_edited = bool(self._filter_entries.get(entry, False))
        self._read_filter_controls(band_edited=band_edited)
        self._schedule_filter_rebuild()
        self._schedule_filter_save()

    def _filter_slider_changed(self, value: int) -> None:
        if self._filter_syncing:
            return
        strength = max(0.0, min(1.0, float(value) / 100.0))
        self.filter_settings["denoise_strength"] = strength
        self.denoise_value_label.setText(_denoise_strength_label(strength))
        self._schedule_filter_rebuild()
        self._schedule_filter_save()

    def _eq_scale_changed(self, value: int) -> None:
        scale = self.sender()
        try:
            idx = self._eq_scales.index(scale)
        except ValueError:
            return
        self._eq_value_labels[idx].setText(_format_eq_value(value))
        if self._filter_syncing:
            return
        eq = self.filter_settings.get("eq")
        if isinstance(eq, list) and idx < len(eq):
            eq[idx] = float(value)
        self._schedule_filter_rebuild()
        self._schedule_filter_save()

    def _schedule_filter_save(self) -> None:
        self._filter_save_timer.stop()
        self._filter_save_timer.start(500)

    def _save_filter_settings_cb(self) -> None:
        _save_audio_filter_settings(self.filter_settings, self.win)

    def _schedule_filter_rebuild(self) -> None:
        self._filter_rebuild_timer.stop()
        self._filter_rebuild_timer.start(140)

    def _filter_rebuild_cb(self) -> None:
        if self.wav_data is None or self.iq_info is not None:
            return
        was_playing = self.wav_playing
        pos = self.wav_pos
        if was_playing:
            current = self.wav_player.position()
            if current is not None:
                pos = current
            self._save_stop_wav()
        self._start_filter_rebuild(restart_playback=was_playing, restart_pos=pos)

    def _display_samples(self):
        wav = self.wav_data
        if wav is None:
            return None
        if (not self.filter_settings.get("bypass")
                and self.wav_filtered is not None
                and len(self.wav_filtered) == len(wav.samples)):
            return self.wav_filtered
        return wav.samples

    def _start_filter_rebuild(self, restart_playback: bool = False,
                              restart_pos: float = 0.0) -> None:
        wav = self.wav_data
        if wav is None or self.iq_info is not None:
            return
        self.filter_generation += 1
        generation = self.filter_generation
        load_generation = self.wav_generation
        settings = dict(self.filter_settings)
        profile = self.filter_noise_profile
        sr = wav.sample_rate
        samples = wav.samples
        cached_before = self.filter_spec_before
        preview_path = str(
            Path(tempfile.gettempdir()) / f"sdrscan_analysis_preview_{os.getpid()}_{generation}.wav"
        )
        self._update_filter_labels()

        def work():
            pcm, metrics = af.process_pcm16(samples, sr, settings, profile)
            before = cached_before
            if before is None:
                before = af.compute_average_spectrum_pcm16(samples, sr, FILTER_SPEC_POINTS)
            after = before if settings.get("bypass") else af.compute_average_spectrum_pcm16(
                pcm, sr, FILTER_SPEC_POINTS
            )
            _write_wav_pcm16(preview_path, sr, pcm)
            return pcm, metrics, before, after, preview_path

        def done(result) -> None:
            if (generation != self.filter_generation or load_generation != self.wav_generation
                    or self.wav_data is not wav):
                try:
                    Path(result[4]).unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
                return
            pcm, metrics, before, after, path = result
            old_path = self.filter_preview_path
            self.wav_filtered = pcm
            self.filter_metrics = metrics
            self.filter_spec_before = before
            self.filter_spec_after = after
            self.filter_preview_path = path
            want_play = self.wav_playing or restart_playback
            pos = float(restart_pos)
            if self.wav_playing:
                current = self.wav_player.position()
                pos = current if current is not None else self.wav_pos
                self._save_stop_wav()
            if old_path and old_path != path:
                try:
                    Path(old_path).unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
            self._update_filter_labels()
            self._update_info()
            self.filter_spec.update()
            self.schedule_wav_render()
            if self.wav_data is wav and want_play and not self.wav_playing:
                self.wav_pos = max(0.0, min(wav.duration_s, pos))
                self._start_wav_playback()

        def failed(exc: Exception) -> None:
            try:
                Path(preview_path).unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
            if generation == self.filter_generation and load_generation == self.wav_generation:
                self._update_filter_labels()
                self._status(f"Фільтри: {exc}")

        self._run_bg(work, done, failed)

    def _noise_capture_clicked(self) -> None:
        wav = self.wav_data
        if wav is None:
            self._status("Спочатку відкрийте WAV-файл")
            return
        start = end = None
        if self.wav_sel and self.wav_sel[1] - self.wav_sel[0] >= 0.01:
            start, end = self.wav_sel
        elif self.zoom > 1.001:
            start = self.wav_view_start
            end = min(wav.duration_s, self.wav_view_start + self._wav_view_duration())
        generation = self.wav_generation
        self.noise_capture_btn.setEnabled(False)

        def work():
            return af.capture_noise_profile_pcm16(wav.samples, wav.sample_rate, start, end)

        def done(profile) -> None:
            self.noise_capture_btn.setEnabled(True)
            if generation != self.wav_generation or self.wav_data is not wav:
                return
            self.filter_noise_profile = list(profile)
            self.filter_noise_label = (
                f"знято {start:.2f}–{end:.2f} с" if start is not None else "тихі кадри (авто)"
            )
            self._update_filter_labels()
            if self.filter_settings.get("denoise"):
                self._schedule_filter_rebuild()
            self._status(
                "Профіль шуму знято з виділеного фрагмента" if start is not None
                else "Профіль шуму знято з найтемніших кадрів (виділіть фрагмент для точнішого результату)"
            )

        def failed(exc: Exception) -> None:
            self.noise_capture_btn.setEnabled(True)
            self._status(f"Профіль шуму: {exc}")

        self._run_bg(work, done, failed)

    def _noise_auto_clicked(self) -> None:
        self.filter_noise_profile = None
        self.filter_noise_label = "авто (тихі кадри)"
        self._update_filter_labels()
        if self.filter_settings.get("denoise"):
            self._schedule_filter_rebuild()

    def _reset_filters_clicked(self) -> None:
        self.filter_settings = af.default_settings()
        self.filter_noise_profile = None
        self.filter_noise_label = "авто (тихі кадри)"
        self._sync_filter_controls_to_state()
        self._schedule_filter_rebuild()
        self._schedule_filter_save()

    def _eq_reset_clicked(self) -> None:
        self._filter_syncing = True
        try:
            for i, scale in enumerate(self._eq_scales):
                scale.setValue(0)
                self._eq_value_labels[i].setText("0")
        finally:
            self._filter_syncing = False
        self.filter_settings["eq"] = [0.0] * len(af.EQ_FREQS)
        self._schedule_filter_rebuild()
        self._schedule_filter_save()

    def _export_clicked(self) -> None:
        wav = self.wav_data
        if wav is None or not self.wav_path:
            self._status("Спочатку відкрийте WAV-файл")
            return
        stem = Path(self.wav_path).stem
        parent = Path(self.wav_path).parent
        start = str(parent / f"{stem}_filtered.wav") if parent.is_dir() else f"{stem}_filtered.wav"
        target, _flt = QFileDialog.getSaveFileName(
            self, "Експорт обробленої копії", start, "WAV-файли (*.wav)"
        )
        if not target:
            return
        try:
            target_path = Path(target).resolve()
            local = Path(self.wav_path or "").resolve()
            if target_path == local:
                target_path = target_path.with_name(target_path.stem + "_filtered.wav")
                self._status(f"Оригінал не змінюємо — збережено як: {target_path}")
        except Exception:  # noqa: BLE001
            target_path = Path(target)
        if not target_path.name.lower().endswith(".wav"):
            target_path = target_path.with_name(target_path.name + ".wav")
        samples = self._display_samples()
        if samples is None:
            return
        pcm = array("h", samples)
        sr = self.wav_data.sample_rate if self.wav_data is not None else 8000
        export_path = str(target_path)

        def done(_result) -> None:
            self._status(f"Експортовано оброблену копію: {export_path}")

        def failed(exc: Exception) -> None:
            self._status(f"Експорт: {exc}")

        self._run_bg(lambda: _write_wav_pcm16(export_path, sr, pcm), done, failed)

    # ------------------------------------------------- WAV opening / analysis
    def _wav_open_clicked(self) -> None:
        start_dir = ""
        if self.wav_path and Path(self.wav_path).parent.is_dir():
            start_dir = str(Path(self.wav_path).parent)
        path, _flt = QFileDialog.getOpenFileName(
            self, "Відкрити файл WAV", start_dir, "WAV-файли (*.wav *.WAV);;Усі файли (*)"
        )
        if path:
            self.load_wav(path)

    def load_wav(self, path: str) -> None:
        self._save_stop_wav()
        self._stop_iq_audio(keep_position=False)
        self._close_iq_session(delete_remote=True)
        self.wav_generation += 1
        self.wav_render_gen += 1
        self.filter_generation += 1
        self._render_timer.stop()
        self._filter_rebuild_timer.stop()
        generation = self.wav_generation
        self.wav_data = None
        self.wav_filtered = None
        self.filter_metrics = None
        self.filter_spec_before = None
        self.filter_spec_after = None
        self.wav_sel = None
        self._wav_selection_drag = False
        if self.filter_preview_path:
            try:
                Path(self.filter_preview_path).unlink(missing_ok=True)
            except Exception:  # noqa: BLE001
                pass
            self.filter_preview_path = None
        self.wav_wave = []
        self.wav_spec = b""
        self.wav_spec_version += 1
        self._wav_spec_key = None
        self._wav_spec_image = None
        self.wav_path = path
        self.wav_name = Path(path).name
        self.wav_pos = 0.0
        self.wav_view_start = 0.0
        self._wav_render_pending = False
        self.seek_scale.setEnabled(False)
        self._update_selection_label()
        self._update_filter_labels()
        self.filter_spec.update()
        self.plot.update()
        self._status("Читання WAV: " + self.wav_name)

        def work():
            return analysis.read_wav_pcm16(path)

        def done(wav: analysis.WavSamples) -> None:
            if generation != self.wav_generation:
                return
            self.wav_data = wav
            self.wav_path = path
            self.wav_pos = 0.0
            self.wav_view_start = 0.0
            self.seek_scale.setEnabled(True)
            self._update_time_ui()
            self._update_info()
            self._sync_controls_to_state()
            if not self.iq_info:
                self.zoom = 1.0
                self.contrast = DEFAULT_ANALYSIS_CONTRAST
                self.offset = DEFAULT_ANALYSIS_OFFSET
                self._sync_controls_to_state()
            self._update_selection_label()
            self._update_filter_labels()
            self._status(f"Відкрито: {self.wav_name}")
            self._start_filter_rebuild()

        def failed(exc: Exception) -> None:
            if generation != self.wav_generation:
                return
            self.wav_path = None
            self._status(f"WAV: {exc}")
            self._update_info()

        self._run_bg(work, done, failed)

    def schedule_wav_render(self) -> None:
        if self.wav_data is None or self.iq_info is not None:
            return
        if self._wav_render_pending:
            return
        self._wav_render_pending = True
        self._render_timer.start(120)

    def _start_wav_render(self) -> None:
        self._wav_render_pending = False
        wav = self.wav_data
        if wav is None or self.iq_info is not None:
            return
        self.wav_render_gen += 1
        render_gen = self.wav_render_gen
        load_gen = self.wav_generation
        filter_gen = self.filter_generation
        duration = wav.duration_s
        rate = wav.sample_rate
        zoom = max(1.0, self.zoom)
        view_dur = duration / zoom if zoom > 1.001 else duration
        start_s = max(0.0, min(self.wav_view_start, max(0.0, duration - view_dur)))
        self.wav_view_start = start_s
        a = int(start_s * rate)
        b = int(min(duration, start_s + view_dur) * rate)
        fft = self.analysis_fft
        samples = self._display_samples()
        if samples is None:
            samples = wav.samples

        def work():
            cols = analysis.waveform_columns(samples, SPEC_VIEW_W, a, b)
            spec = analysis.build_spectrogram(samples, fft, SPEC_VIEW_W, SPEC_VIEW_H, a, b)
            return cols, spec

        def done(result) -> None:
            if (render_gen != self.wav_render_gen
                    or load_gen != self.wav_generation
                    or filter_gen != self.filter_generation
                    or self.wav_data is not wav):
                return
            cols, spec = result
            self.wav_wave = cols
            self.wav_spec = spec
            self.wav_spec_version += 1
            self._wav_spec_key = None
            self._wav_spec_image = None
            self._update_info()
            self._update_range_label()
            self.plot.update()

        self._run_bg(work, done, lambda exc: self._status(f"Рендер: {exc}"))

    def _wav_view_duration(self) -> float:
        if not self.wav_data:
            return 0.0
        return self.wav_data.duration_s / max(1.0, self.zoom)

    def _center_wav_view_on_pos(self) -> None:
        if not self.wav_data:
            return
        dur = self.wav_data.duration_s
        view = self._wav_view_duration()
        if dur <= view:
            self.wav_view_start = 0.0
        else:
            self.wav_view_start = max(0.0, min(dur - view, self.wav_pos - view / 2.0))

    def _seek_wav_to(self, seconds: float) -> None:
        if not self.wav_data:
            return
        target = max(0.0, min(self.wav_data.duration_s, float(seconds)))
        self.wav_pos = target
        if self.wav_playing:
            self.wav_player.seek(target)
        self._update_time_ui()
        self._update_range_label()
        self.plot.update()

    def _save_stop_wav(self) -> None:
        self.wav_player.stop()
        self.wav_playing = False
        self.play_btn.setText("▶ Відтворити")

    def _play_toggle(self) -> None:
        if self.iq_info is not None:
            self._iq_play_toggle()
            return
        if self.wav_data is None or not self.wav_path:
            self._status("Виберіть WAV-файл")
            return
        if self.wav_playing:
            self.wav_player.stop()
            self.wav_playing = False
            self.play_btn.setText("▶ Відтворити")
            self._update_time_ui()
            self.plot.update()
            return
        self._start_wav_playback()

    def _start_wav_playback(self) -> None:
        if self.wav_data is None:
            return
        path = self.filter_preview_path or self.wav_path
        if not path:
            self._status("Виберіть WAV-файл")
            return
        try:
            if self.wav_pos >= self.wav_data.duration_s - 0.05:
                self.wav_pos = 0.0
            self.wav_player.set_volume(self.volume)
            self.wav_player.play(path, start=self.wav_pos)
            self.wav_playing = True
            self.play_btn.setText("⏸ Пауза")
            self._status(f"Відтворення: {self.wav_name}")
        except Exception as exc:  # noqa: BLE001
            self.wav_playing = False
            self.play_btn.setText("▶ Відтворити")
            self._status(f"Відтворення: {exc}")

    def _stop_clicked(self) -> None:
        if self.iq_info is not None:
            self._stop_iq_audio(keep_position=False)
            self.iq_pos = 0.0
            self._update_iq_time_ui()
            self._update_info()
            self._request_iq_spectrum(0.0, force=True)
            self.plot.update()
            return
        if self.wav_data is None:
            return
        self.wav_player.stop()
        self.wav_playing = False
        self.play_btn.setText("▶ Відтворити")
        self.wav_pos = 0.0
        self.wav_view_start = 0.0
        self._update_time_ui()
        self._update_info()
        if self.zoom > 1.001:
            self.schedule_wav_render()
        self.plot.update()

    def _seek_changed(self, value: int) -> None:
        if self._syncing:
            return
        frac = max(0.0, min(1.0, float(value) / 1000.0))
        if self.iq_info is not None:
            try:
                duration = float(self.iq_info.get("duration_s") or 0.0)
            except (TypeError, ValueError):
                duration = 0.0
            target = duration * frac
            if self.iq_playing and self.seek_scale.isSliderDown():
                # Light preview while dragging: audio restarts once on release.
                self.iq_pos = max(0.0, min(duration, target))
                self._update_iq_time_ui()
                self._update_info()
                self._schedule_iq_spectrum()
                self.plot.update()
                return
            self._iq_seek_to(target)
        elif self.wav_data is not None:
            self._seek_wav_to(self.wav_data.duration_s * frac)

    def _seek_released(self) -> None:
        if self._syncing:
            return
        if self.iq_info is not None:
            if self.iq_playing:
                self._restart_iq_audio()
            else:
                self._schedule_iq_spectrum()

    def _playback_tick(self) -> None:
        try:
            if self.iq_info is not None:
                self._tick_iq()
            elif self.wav_playing and self.wav_data is not None:
                self._tick_wav()
        except Exception:  # noqa: BLE001
            pass

    def _loop_toggled(self) -> None:
        self.wav_loop = not self.wav_loop
        self.loop_btn.setText("🔁 По колу ✓" if self.wav_loop else "🔁 По колу")
        self._set_client_setting("analysis_loop", self.wav_loop)
        self._status("Повторення по колу: увімкнено" if self.wav_loop else "Повторення по колу: вимкнено")

    def _tick_wav(self) -> None:
        wav = self.wav_data
        if wav is None:
            return
        if self.wav_player.poll_eos():
            if self.wav_loop:
                self.wav_player.stop()
                self.wav_playing = False
                self.wav_pos = 0.0
                self._start_wav_playback()
                return
            self.wav_player.stop()
            self.wav_playing = False
            self.wav_pos = wav.duration_s
            self.play_btn.setText("▶ Відтворити")
            self._update_time_ui()
            self._update_range_label()
            self._status("Відтворення завершено")
            self.plot.update()
            return
        pos = self.wav_player.position()
        if pos is not None:
            self.wav_pos = max(0.0, min(wav.duration_s, pos))
        else:
            self.wav_pos = min(wav.duration_s, self.wav_pos + 0.1)
            if self.wav_pos >= wav.duration_s and not self.wav_player.playing:
                self.wav_player.stop()
                self.wav_playing = False
                self.play_btn.setText("▶ Відтворити")
                self._update_time_ui()
                self._update_range_label()
                self._status("Відтворення завершено")
                self.plot.update()
                return
        zoomed = self.zoom > 1.001
        if zoomed:
            view = self._wav_view_duration()
            if self.wav_pos < self.wav_view_start or self.wav_pos > self.wav_view_start + view:
                self._center_wav_view_on_pos()
                self.schedule_wav_render()
        self._update_time_ui()
        self.plot.update()

    def _update_time_ui(self) -> None:
        if self.iq_info is not None:
            self._update_iq_time_ui()
            return
        if self.wav_data is None:
            self.time_label.setText("0:00.0 / 0:00.0")
            return
        self.time_label.setText(
            f"{analysis.format_time(self.wav_pos)} / {analysis.format_time(self.wav_data.duration_s)}"
        )
        dur = max(0.05, self.wav_data.duration_s)
        self._syncing = True
        try:
            if not self.seek_scale.isSliderDown():
                frac = max(0.0, min(1.0, self.wav_pos / dur))
                self.seek_scale.setValue(int(round(frac * 1000.0)))
        finally:
            self._syncing = False

    # ---------------------------------------------------------- IQ: combo/open
    def _client_iq_dir(self) -> Path:
        raw = str(self._load_client_setting("iq_dir", "") or "").strip()
        try:
            return iq_api.default_iq_download_dir(raw or None)
        except OSError:
            return iq_api.default_iq_download_dir(None)

    def iq_refresh_recordings(self, select_id: str | None = None) -> None:
        api = self._api()

        def load():
            if api is None:
                return []
            try:
                return api.list_recordings()
            except Exception:  # noqa: BLE001 - still show local client recordings
                return []

        def done(items) -> None:
            server_items = [item for item in (items if isinstance(items, list) else [])
                            if isinstance(item, dict)]
            rows = iq_api.build_iq_rows(server_items, self._client_iq_dir())
            self.iq_recording_items = rows
            labels = [iq_api.format_iq_row(item) for item in rows] or ["—"]
            keep_id = select_id or self.iq_source_id or self._iq_pending_id
            keep_index = 0
            if keep_id:
                for idx, item in enumerate(rows):
                    if str(item.get("id")) == str(keep_id):
                        keep_index = idx
                        break
            self._combo_busy = True
            try:
                self.iq_combo.clear()
                self.iq_combo.addItems(labels)
                self.iq_combo.setCurrentIndex(keep_index if rows else 0)
                try:
                    self.iq_combo.view().setMinimumWidth(760)
                except Exception:  # noqa: BLE001
                    pass
            finally:
                self._combo_busy = False

        self._run_bg(load, done, None)

    def _iq_combo_changed(self, index: int) -> None:
        if self._combo_busy:
            return
        if index < 0 or index >= len(self.iq_recording_items):
            return
        rec = self.iq_recording_items[index]
        rec_id = str(rec.get("id") or "")
        if not rec_id or rec_id == self.iq_source_id or rec_id == self._iq_pending_id:
            return
        if rec.get("on_server"):
            self._open_iq_recording(rec_id)
        elif rec.get("on_client"):
            self._open_local_iq_row(rec)

    def _set_iq_combo_selection(self, rec_id: str | None) -> None:
        self._combo_busy = True
        try:
            if not rec_id:
                self.iq_combo.setCurrentIndex(0)
                return
            for idx, item in enumerate(self.iq_recording_items):
                if str(item.get("id")) == str(rec_id):
                    self.iq_combo.setCurrentIndex(idx)
                    return
        finally:
            self._combo_busy = False

    def _apply_local_iq_row(self, row: dict, sess) -> None:
        info = dict(sess.to_json())
        for key in ("mode", "offset_hz", "bandwidth_hz", "fft", "avg", "flatten"):
            if row.get(key) is not None:
                info[key] = row[key]
        self._apply_opened_iq(info, source_id=str(row.get("id") or ""), local_sess=sess)

    def _open_local_iq_row(self, row: dict) -> None:
        path = str(row.get("local_path") or "")
        rec_id = str(row.get("id") or "")
        if not path or not Path(path).is_file():
            self._status("Локальний IQ-файл відсутній: " + path)
            self._set_iq_combo_selection(self.iq_source_id)
            return
        if local_iq is None:
            self._status("Локальний IQ-аналіз потребує numpy (python3-numpy)")
            self._set_iq_combo_selection(self.iq_source_id)
            return
        try:
            sr = float(row.get("sample_rate") or 0.0)
        except (TypeError, ValueError):
            sr = 0.0
        if sr < 8000.0:
            sr = 2_400_000.0
        try:
            center = float(row.get("center_freq") or 0.0)
        except (TypeError, ValueError):
            center = 0.0
        self._iq_pending_id = rec_id
        self._status("Відкриття IQ локально: " + Path(path).name)

        def done(sess) -> None:
            self._iq_pending_id = None
            self._apply_local_iq_row(row, sess)
            self._set_iq_combo_selection(rec_id)
            self._status("IQ-запис відкрито локально: " + Path(path).name)

        def failed(exc) -> None:
            self._iq_pending_id = None
            self._status(f"IQ: {exc}")
            self._set_iq_combo_selection(self.iq_source_id)

        self._run_bg(lambda: local_iq.open_local_iq(path, "cu8", sr, center), done, failed)

    def _open_iq_recording(self, rec_id: str) -> None:
        api = self._api()
        if api is None:
            self._status("Потрібне підключення до сервера")
            self._set_iq_combo_selection(self.iq_source_id)
            return
        if rec_id == self.iq_source_id or rec_id == self._iq_pending_id:
            return
        self._iq_pending_id = rec_id
        self._status("Відкриття IQ-запису…")

        def done(info) -> None:
            if self._iq_pending_id == rec_id:
                self._iq_pending_id = None
            if not isinstance(info, dict) or not info.get("iq_id"):
                self._status("IQ-запис: сервер не повернув iq_id")
                self._set_iq_combo_selection(self.iq_source_id)
                return
            self._apply_opened_iq(info, source_id=rec_id)
            self._set_iq_combo_selection(rec_id)

        def failed(exc) -> None:
            if self._iq_pending_id == rec_id:
                self._iq_pending_id = None
            self._status(f"IQ-запис: {exc}")
            self._set_iq_combo_selection(self.iq_source_id)

        self._run_bg(lambda: api.open_recording(rec_id), done, failed)

    def _iq_open_clicked(self) -> None:
        try:
            rate_mhz = float(self.iq_rate_entry.text().strip().replace(",", "."))
        except ValueError:
            rate_mhz = -1.0
        if not (0.008 <= rate_mhz <= 100.0):
            self._status("Некоректна частота дискретизації IQ у МГц (0.008–100)")
            return
        center_text = self.iq_center_entry.text().strip().replace(",", ".")
        if center_text:
            try:
                center_mhz = float(center_text)
            except ValueError:
                center_mhz = -1.0
        else:
            center_mhz = 0.0
        if not (0.0 <= center_mhz <= 100000.0):
            self._status("Некоректна центральна частота IQ")
            return
        idx = self.iq_format_dd.currentIndex()
        fmt = IQ_FORMATS[idx] if 0 <= idx < len(IQ_FORMATS) else "auto"
        pattern = " ".join(f"*{ext}" for ext in (
            ".wav", ".cu8", ".cs16", ".cf32", ".raw", ".iq", ".bin",
            ".WAV", ".u8", ".c16", ".c32",
        ))
        path, _flt = QFileDialog.getOpenFileName(
            self, "Відкрити IQ-файл", "",
            f"IQ-файли ({pattern});;Усі файли (*)",
        )
        if path:
            self._upload_iq_file(path, fmt, rate_mhz * 1e6, center_mhz * 1e6)

    def _upload_iq_file(self, path: str, fmt: str, rate_hz: float, center_hz: float) -> None:
        api = self._api()
        self._save_stop_wav()
        self.iq_open_btn.setEnabled(False)
        # A picked file is already local: analyse it locally with zero upload.
        # Server recordings are opened from the list and analysed on the server.
        if local_iq is not None or api is None:
            if local_iq is None:
                self.iq_open_btn.setEnabled(True)
                self._status(
                    "Немає з'єднання із сервером; для локального IQ-аналізу "
                    "потрібен numpy (python3-numpy)"
                )
                return
            self._status("Відкриття IQ локально: " + Path(path).name)

            def work_local():
                return local_iq.open_local_iq(path, fmt, rate_hz, center_hz)

            def done_local(sess) -> None:
                self.iq_open_btn.setEnabled(True)
                self._apply_opened_iq(sess.to_json(), source_id=None, local_sess=sess)
                self._status("IQ-файл відкрито локально: " + Path(path).name)

            def failed_local(exc) -> None:
                self.iq_open_btn.setEnabled(True)
                self._status("IQ: " + str(exc))

            self._run_bg(work_local, done_local, failed_local)
            return
        self._status("Завантаження IQ: " + Path(path).name)

        def work():
            return api.upload(path, fmt, rate_hz, center_hz)

        def done(info) -> None:
            self.iq_open_btn.setEnabled(True)
            self._apply_opened_iq(info, source_id=None)
            self._status("IQ-файл відкрито: " + Path(path).name)

        def failed(exc) -> None:
            self.iq_open_btn.setEnabled(True)
            self._status("IQ: " + str(exc))

        self._run_bg(work, done, failed)

    def _apply_opened_iq(self, info: dict, source_id: str | None,
                         local_sess=None) -> None:
        if not isinstance(info, dict) or not info.get("iq_id"):
            return
        self.wav_generation += 1  # cancel a WAV load still in flight
        self._save_stop_wav()
        self._stop_iq_audio(keep_position=False)
        self._close_iq_session(delete_remote=True)
        self.iq_generation += 1
        self.iq_info = dict(info)
        self.iq_source_id = source_id
        self.iq_local = local_sess
        try:
            sr = float(self.iq_info.get("sample_rate") or 0.0)
        except (TypeError, ValueError):
            sr = 0.0
        mode = str(self.iq_info.get("mode") or "").strip().lower()
        if mode not in IQ_MODES:
            mode = "nfm"
        limit = max(0.0, sr * 0.48)
        try:
            offset = float(self.iq_info.get("offset_hz") or 0.0)
        except (TypeError, ValueError):
            offset = 0.0
        offset = max(-limit, min(limit, offset))
        try:
            bw_hz = float(self.iq_info.get("bandwidth_hz") or 0.0)
        except (TypeError, ValueError):
            bw_hz = 0.0
        bw_khz = bw_hz / 1000.0 if bw_hz > 0 else DEFAULT_IQ_BW_KHZ.get(mode, 12.5)
        if not (bw_khz > 0):
            bw_khz = 12.5
        self.iq_vfo = offset
        self.iq_view_center = 0.0
        self.iq_mode = mode
        self.iq_bw_khz = bw_khz
        try:
            avg = int(self.iq_info.get("avg") or 8)
        except (TypeError, ValueError):
            avg = 8
        self.iq_avg = max(1, min(12, avg))
        self.iq_flatten = bool(self.iq_info.get("flatten", False))
        meta_fft = self.iq_info.get("fft")
        if isinstance(meta_fft, (int, float)) and int(meta_fft) in ANALYSIS_FFTS:
            self.analysis_fft = int(meta_fft)
        elif self.analysis_fft not in ANALYSIS_FFTS:
            self.analysis_fft = 512
        self.iq_pos = 0.0
        self.iq_spec_raw = b""
        self.iq_spec_fft = 0
        self.iq_peak_db = None
        self.iq_wf_data = b""
        self.iq_wf_rows = 0
        self.iq_wf_cols = 0
        self._wf_cache_key = None
        self._wf_cache_image = None
        self._wf_cache_buf = None
        self.iq_scan_signals = []
        self._syncing = True
        try:
            self.iq_scan_combo.setVisible(False)
            self.iq_scan_combo.clear()
            self.iq_scan_combo.addItem("—")
            self.iq_scan_combo.setCurrentIndex(0)
        finally:
            self._syncing = False
        self._set_iq_controls_enabled(True)
        self.zoom = 1.0
        self.contrast = LIVE_CONTRAST
        self.offset = LIVE_OFFSET
        self._sync_controls_to_state()
        self._sync_iq_entries(update_vfo=True)
        self._update_iq_time_ui()
        self._update_info()
        self._update_filter_labels()
        self.plot.update()
        self._request_iq_waterfall()
        self._request_iq_spectrum(0.0, force=True)

    def _set_iq_controls_enabled(self, enabled: bool) -> None:
        self.iq_demod_row.setVisible(enabled)
        self.iq_scan_btn.setEnabled(enabled)
        self.avg_combo.setEnabled(enabled)
        self.flatten_check.setEnabled(enabled)
        self.seek_scale.setEnabled(bool(enabled) or getattr(self, "wav_data", None) is not None)
        if not enabled:
            self.iq_scan_combo.setVisible(False)

    def _close_iq_session(self, delete_remote: bool = True) -> None:
        info = self.iq_info
        if info is None:
            return
        iq_id = str(info.get("iq_id") or "")
        local = self.iq_local
        if delete_remote and iq_id and local is None:
            api = self._api()
            if api is not None:
                threading.Thread(
                    target=lambda: self._ignore_errors(lambda: api.close_session(iq_id)),
                    daemon=True,
                ).start()
        self.iq_info = None
        self.iq_source_id = None
        self.iq_local = None
        self.iq_generation += 1
        self._stop_iq_audio(keep_position=False)
        self.iq_spec_raw = b""
        self.iq_spec_fft = 0
        self.iq_peak_db = None
        self.iq_wf_data = b""
        self.iq_wf_rows = 0
        self.iq_wf_cols = 0
        self._wf_cache_key = None
        self._wf_cache_image = None
        self._wf_cache_buf = None
        self.iq_scan_signals = []
        self._syncing = True
        try:
            self.iq_scan_combo.clear()
            self.iq_scan_combo.addItem("—")
            self.iq_scan_combo.setCurrentIndex(0)
            self.iq_scan_combo.setVisible(False)
        finally:
            self._syncing = False
        self._set_iq_controls_enabled(False)
        self._update_info()
        self._update_time_ui()
        self._update_filter_labels()
        self.plot.update()

    @staticmethod
    def _ignore_errors(fn) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------- IQ UI sync
    def _sync_iq_entries(self, update_vfo: bool = False) -> None:
        info = self.iq_info
        if info is None:
            return
        self._syncing = True
        try:
            if self.iq_mode in IQ_MODES:
                self.iq_mode_dd.setCurrentIndex(IQ_MODES.index(self.iq_mode))
            self.iq_bw_entry.setText(f"{self.iq_bw_khz:g}")
            if update_vfo:
                center = float(info.get("center_freq") or 0.0)
                if center > 0:
                    self.iq_vfo_unit.setText("МГц")
                    self.iq_vfo_entry.setText(f"{(center + self.iq_vfo) / 1e6:.4f}")
                else:
                    self.iq_vfo_unit.setText("кГц від центру")
                    self.iq_vfo_entry.setText(f"{self.iq_vfo / 1000.0:+.1f}")
        finally:
            self._syncing = False

    def _v_to_slider(self, name: str, value: float) -> int:
        lo, hi = self._VSCALE_RANGES[name]
        try:
            v = float(value)
        except (TypeError, ValueError):
            v = lo
        if v != v:
            v = lo
        frac = (max(lo, min(hi, v)) - lo) / (hi - lo)
        return max(0, min(1000, int(round(frac * 1000.0))))

    def _slider_to_value(self, name: str) -> float:
        lo, hi = self._VSCALE_RANGES[name]
        slider = getattr(self, name + "_scale")
        return lo + (hi - lo) * (float(slider.value()) / 1000.0)

    def _sync_controls_to_state(self) -> None:
        self._syncing = True
        try:
            self.zoom_scale.setValue(self._v_to_slider("zoom", self.zoom))
            self.contrast_scale.setValue(self._v_to_slider("contrast", self.contrast))
            self.offset_scale.setValue(self._v_to_slider("offset", self.offset))
            self.volume_scale.setValue(self._v_to_slider("volume", self.volume))
            if self.analysis_fft in ANALYSIS_FFTS:
                self.fft_dd.setCurrentIndex(ANALYSIS_FFTS.index(self.analysis_fft))
            if self.iq_avg in IQ_AVG_OPTIONS:
                self.avg_combo.setCurrentIndex(IQ_AVG_OPTIONS.index(self.iq_avg))
            self.flatten_check.setChecked(self.iq_flatten)
        finally:
            self._syncing = False
        self.zoom_value.setText(_format_zoom_value(self.zoom))
        self.contrast_value.setText(f"{self.contrast:.2f}")
        self.offset_value.setText(_format_offset_value(self.offset))
        self.volume_value.setText(f"{int(round(self.volume * 100))}%")
        self.wav_player.set_volume(self.volume)
        self.stream_player.set_volume(self.volume)

    def _display_slider_changed(self, *_args) -> None:
        if self._syncing:
            return
        scale = self.sender()
        self.zoom = max(1.0, min(8.0, round(self._slider_to_value("zoom"), 2)))
        self.contrast = max(0.5, min(4.0, round(self._slider_to_value("contrast"), 2)))
        self.offset = max(-0.5, min(0.9, round(self._slider_to_value("offset"), 2)))
        self.volume = max(0.0, min(1.0, round(self._slider_to_value("volume"), 2)))
        self.zoom_value.setText(_format_zoom_value(self.zoom))
        self.contrast_value.setText(f"{self.contrast:.2f}")
        self.offset_value.setText(_format_offset_value(self.offset))
        self.volume_value.setText(f"{int(round(self.volume * 100))}%")
        self.wav_player.set_volume(self.volume)
        self.stream_player.set_volume(self.volume)
        if self.iq_info is not None:
            if scale is self.zoom_scale:
                self.iq_view_center = self.iq_vfo
                self._wf_cache_key = None
            self._update_info()
            self.plot.update()
            return
        if self.wav_data is not None:
            if scale is self.zoom_scale:
                self._center_wav_view_on_pos()
                self.schedule_wav_render()
            else:
                self.plot.update()
            self._update_info()

    def _fft_changed(self, index: int) -> None:
        if self._syncing:
            return
        if 0 <= index < len(ANALYSIS_FFTS):
            self.analysis_fft = ANALYSIS_FFTS[index]
        if self.iq_info is not None:
            self.iq_spec_raw = b""
            self.iq_spec_fft = 0
            self._request_iq_waterfall()
            self._request_iq_spectrum(self.iq_pos, force=True)
        elif self.wav_data is not None:
            self.schedule_wav_render()
        self._update_info()

    def _iq_wf_opt_changed(self, *_args) -> None:
        if self._syncing:
            return
        index = self.avg_combo.currentIndex()
        if 0 <= index < len(IQ_AVG_OPTIONS):
            self.iq_avg = IQ_AVG_OPTIONS[index]
        self.iq_flatten = bool(self.flatten_check.isChecked())
        if self.iq_info is not None:
            self._request_iq_waterfall()
            self._request_iq_spectrum(self.iq_pos, force=True)

    def _iq_mode_changed(self, index: int) -> None:
        if self._syncing or self.iq_info is None:
            return
        if not (0 <= index < len(IQ_MODES)):
            return
        mode = IQ_MODES[index]
        if mode == self.iq_mode:
            return
        self.iq_mode = mode
        self.iq_bw_khz = DEFAULT_IQ_BW_KHZ.get(mode, 12.5)
        self._sync_iq_entries(update_vfo=False)
        self._update_info()
        self.plot.update()
        if self.iq_playing:
            self._restart_iq_audio()

    def _apply_iq_params(self) -> None:
        if self._syncing or self.iq_info is None:
            return
        changed = False
        try:
            bw = float(self.iq_bw_entry.text().strip().replace(",", "."))
        except ValueError:
            bw = -1.0
        if 0.1 <= bw <= 250.0:
            if abs(bw - self.iq_bw_khz) > 1e-6:
                self.iq_bw_khz = bw
                changed = True
        else:
            self.iq_bw_entry.setText(f"{self.iq_bw_khz:g}")
        center = float(self.iq_info.get("center_freq") or 0.0)
        sr = float(self.iq_info.get("sample_rate") or 0.0)
        limit = max(0.0, sr * 0.48)
        try:
            value = float(self.iq_vfo_entry.text().strip().replace(",", "."))
        except ValueError:
            value = None
        if value is not None:
            if center > 0.0:
                new_offset = value * 1e6 - center if value > 0.0 else None
            else:
                new_offset = value * 1000.0
            if new_offset is not None:
                new_offset = max(-limit, min(limit, new_offset))
                if abs(new_offset - self.iq_vfo) > 1e-6:
                    self.iq_vfo = new_offset
                    self.iq_view_center = new_offset
                    changed = True
        self._sync_iq_entries(update_vfo=True)
        if not changed:
            return
        self._wf_cache_key = None
        self._update_info()
        self.plot.update()
        if self.iq_playing:
            self._restart_iq_audio()

    # ---------------------------------------------------------- IQ requests
    def _request_iq_waterfall(self) -> None:
        info = self.iq_info
        local_sess = self.iq_local
        api = None if local_sess is not None else self._api()
        if info is None or (local_sess is None and api is None):
            return
        generation = self.iq_generation
        self.iq_wf_request_gen += 1
        request_gen = self.iq_wf_request_gen
        iq_id = str(info.get("iq_id") or "")
        fft = self.analysis_fft
        avg = self.iq_avg
        flatten = self.iq_flatten

        def work():
            if local_sess is not None:
                return local_iq.waterfall_frame(
                    local_sess, rows=WF_ROWS, fft=fft, avg=avg, flatten=flatten
                )
            return api.waterfall(iq_id, rows=WF_ROWS, fft=fft, avg=avg, flatten=flatten)

        def done(resp) -> None:
            if (generation != self.iq_generation or request_gen != self.iq_wf_request_gen
                    or self.iq_info is None):
                return
            try:
                rows = int(resp.get("rows") or 0)
                cols = int(resp.get("fft") or 0)
                data = base64.b64decode(resp.get("data") or "")
            except Exception:  # noqa: BLE001
                return
            if rows <= 0 or cols < 2 or len(data) < rows * cols:
                return
            self.iq_wf_rows = rows
            self.iq_wf_cols = cols
            self.iq_wf_data = data[: rows * cols]
            self._wf_cache_key = None
            self._wf_cache_image = None
            self._wf_cache_buf = None
            self.plot.update()

        def failed(exc) -> None:
            if generation == self.iq_generation:
                self._status(f"IQ водоспад: {exc}")

        self._run_bg(work, done, failed)

    def _request_iq_spectrum(self, time_s: float, force: bool = False) -> None:
        info = self.iq_info
        local_sess = self.iq_local
        api = None if local_sess is not None else self._api()
        if info is None or (local_sess is None and api is None):
            return
        if self.iq_spectrum_busy:
            self.iq_spectrum_pending = time_s
            return
        self.iq_spectrum_busy = True
        self.iq_spectrum_pending = None
        generation = self.iq_generation
        iq_id = str(info.get("iq_id") or "")
        fft = self.analysis_fft
        avg = self.iq_avg
        flatten = self.iq_flatten

        def work():
            if local_sess is not None:
                return local_iq.spectrum_frame(
                    local_sess, time_s, fft=fft, avg=avg, flatten=flatten
                )
            return api.spectrum(iq_id, time_s, fft=fft, avg=avg, flatten=flatten)

        def finish() -> None:
            self.iq_spectrum_busy = False
            pending = self.iq_spectrum_pending
            self.iq_spectrum_pending = None
            if pending is not None and self.iq_info is not None:
                self._request_iq_spectrum(pending)

        def done(resp) -> None:
            if generation != self.iq_generation or self.iq_info is None:
                finish()
                return
            try:
                raw = base64.b64decode(resp.get("data") or "")
            except Exception:  # noqa: BLE001
                raw = b""
            if len(raw) >= 2:
                self.iq_spec_raw = raw
                self.iq_spec_fft = len(raw)
                peak = resp.get("peak_db")
                self.iq_peak_db = float(peak) if isinstance(peak, (int, float)) else None
                self._update_info()
                self.plot.update()
            finish()

        def failed(exc) -> None:
            finish()
            if generation == self.iq_generation:
                self._status(f"IQ спектр: {exc}")

        self._run_bg(work, done, failed)

    def _schedule_iq_spectrum(self) -> None:
        if self._iq_spectrum_timer.isActive():
            return
        self._iq_spectrum_timer.start(90)

    def _debounced_iq_spectrum(self) -> None:
        if self.iq_info is not None:
            self._request_iq_spectrum(self.iq_pos, force=True)

    # --------------------------------------------------- IQ seek / playback
    def _iq_seek_to(self, seconds: float) -> None:
        info = self.iq_info
        if info is None:
            return
        try:
            duration = float(info.get("duration_s") or 0.0)
        except (TypeError, ValueError):
            duration = 0.0
        target = max(0.0, min(duration, float(seconds)))
        was_playing = self.iq_playing
        self.iq_pos = target
        self._update_iq_time_ui()
        self._update_info()
        self.plot.update()
        if was_playing:
            self._stop_iq_audio(keep_position=True)
            self.iq_pos = target
            self._start_iq_audio()
        else:
            self._schedule_iq_spectrum()

    def _iq_play_toggle(self) -> None:
        if self.iq_info is None:
            return
        if self.iq_playing:
            self._stop_iq_audio(keep_position=True)
            return
        self._start_iq_audio()

    def _start_iq_audio(self) -> None:
        info = self.iq_info
        local_sess = self.iq_local
        api = None if local_sess is not None else self._api()
        if info is None:
            return
        if local_sess is None and api is None:
            self._status("Потрібне підключення до сервера")
            return
        try:
            duration = float(info.get("duration_s") or 0.0)
        except (TypeError, ValueError):
            duration = 0.0
        if self.iq_pos >= duration - 0.02:
            self.iq_pos = 0.0
        self._stop_iq_audio(keep_position=True)
        self.iq_audio_generation += 1
        generation = self.iq_audio_generation
        event = threading.Event()
        self.iq_audio_event = event
        self.iq_playing = True
        self.iq_play_start_pos = self.iq_pos
        self.iq_play_wall = time.monotonic()
        self.iq_last_poll = 0.0
        try:
            self.stream_player.set_volume(self.volume)
            self.stream_player.start()
        except Exception as exc:  # noqa: BLE001
            self.iq_playing = False
            self._status(f"IQ відтворення: {exc}")
            self.play_btn.setText("▶ Відтворити")
            return
        self.play_btn.setText("⏸ Пауза")
        iq_id = str(info.get("iq_id") or "")
        start_pos = self.iq_pos
        vfo = self.iq_vfo
        mode = self.iq_mode
        bw_hz = self.iq_bw_khz * 1000.0
        bridge = self._bridge
        push_cb = functools.partial(self._iq_audio_push, generation)
        fail_cb = functools.partial(self._iq_audio_failed, generation)

        def worker() -> None:
            next_t = start_pos
            try:
                while not event.is_set() and generation == self.iq_audio_generation:
                    if duration - next_t <= 0.002:
                        break
                    dur = min(1.0, duration - next_t)
                    try:
                        if local_sess is not None:
                            pcm = local_iq.demod_chunk(
                                local_sess, next_t, dur, vfo, mode, bw_hz
                            )
                        else:
                            pcm = api.audio(iq_id, next_t, dur, vfo, mode, bw_hz)
                    except Exception as exc:  # noqa: BLE001
                        if not event.is_set() and generation == self.iq_audio_generation:
                            try:
                                bridge.done.emit(fail_cb, str(exc), False)
                            except RuntimeError:
                                pass
                        break
                    if event.is_set() or generation != self.iq_audio_generation:
                        break
                    try:
                        bridge.done.emit(push_cb, pcm, False)
                    except RuntimeError:
                        break
                    next_t += dur
                    elapsed = time.monotonic() - self.iq_play_wall
                    lead = next_t - (start_pos + elapsed)
                    if lead > 2.0:
                        event.wait(0.1)
                    else:
                        event.wait(0.01)
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=worker, daemon=True).start()
        self._request_iq_spectrum(self.iq_pos, force=True)

    def _iq_audio_push(self, generation: int, pcm: bytes) -> None:
        if generation == self.iq_audio_generation and self.iq_playing:
            self.stream_player.push(pcm)

    def _iq_audio_failed(self, generation: int, message: str) -> None:
        if generation == self.iq_audio_generation:
            self._status("IQ аудіо: " + message)
            self._stop_iq_audio(keep_position=True)

    def _stop_iq_audio(self, keep_position: bool = True) -> None:
        self.iq_audio_generation += 1
        was_playing = self.iq_playing
        self.iq_playing = False
        event = self.iq_audio_event
        self.iq_audio_event = None
        if event is not None:
            event.set()
        try:
            self.stream_player.stop()
        except Exception:  # noqa: BLE001
            pass
        if not keep_position:
            self.iq_pos = 0.0
        if was_playing or not keep_position:
            try:
                self.play_btn.setText("▶ Відтворити")
            except Exception:  # noqa: BLE001
                pass
        if self.iq_info is not None:
            self._update_iq_time_ui()
            self._update_info()

    def _restart_iq_audio(self) -> None:
        if not self.iq_playing or self.iq_info is None:
            return
        pos = self.iq_pos
        self._stop_iq_audio(keep_position=True)
        self.iq_pos = pos
        self._start_iq_audio()

    def _tick_iq(self) -> None:
        info = self.iq_info
        if info is None:
            return
        if not self.iq_playing:
            return
        try:
            duration = float(info.get("duration_s") or 0.0)
        except (TypeError, ValueError):
            duration = 0.0
        elapsed = time.monotonic() - self.iq_play_wall
        pos = self.iq_play_start_pos + elapsed
        if pos >= duration:
            pos = duration
            self.iq_pos = pos
            self._update_iq_time_ui()
            self.plot.update()
            # give the sink a moment to play the buffered tail
            if elapsed - (duration - self.iq_play_start_pos) > 0.25:
                self._stop_iq_audio(keep_position=True)
            return
        self.iq_pos = max(0.0, min(duration, pos))
        self._update_iq_time_ui()
        self.plot.update()
        now = time.monotonic()
        if now - self.iq_last_poll >= 0.15:
            self.iq_last_poll = now
            self._request_iq_spectrum(self.iq_pos)

    def _update_iq_time_ui(self) -> None:
        info = self.iq_info
        if info is None:
            return
        try:
            duration = float(info.get("duration_s") or 0.0)
        except (TypeError, ValueError):
            duration = 0.0
        self.time_label.setText(
            f"{analysis.format_time(self.iq_pos)} / {analysis.format_time(duration)}"
        )
        self._syncing = True
        try:
            if not self.seek_scale.isSliderDown():
                frac = 0.0 if duration <= 0 else max(0.0, min(1.0, self.iq_pos / duration))
                self.seek_scale.setValue(int(round(frac * 1000.0)))
        finally:
            self._syncing = False

    # ------------------------------------------------------------ IQ scanning
    def _iq_scan_clicked(self) -> None:
        info = self.iq_info
        local_sess = self.iq_local
        api = None if local_sess is not None else self._api()
        if info is None or (local_sess is None and api is None):
            return
        iq_id = str(info.get("iq_id") or "")
        generation = self.iq_generation
        self.iq_scan_btn.setEnabled(False)
        self._status("Сканування IQ-файлу…")

        def work():
            if local_sess is not None:
                return local_iq.scan_file(local_sess, fft=4096, threshold_db=10.0)
            return api.scan(iq_id, fft=4096, threshold_db=10.0)

        def done(resp) -> None:
            self.iq_scan_btn.setEnabled(self.iq_info is not None)
            if generation != self.iq_generation:
                return
            signals = resp.get("signals") if isinstance(resp, dict) else None
            signals = [s for s in signals if isinstance(s, dict)] if isinstance(signals, list) else []
            self.iq_scan_signals = signals
            center = float((self.iq_info or {}).get("center_freq") or 0.0)
            labels = [iq_api.format_iq_scan_signal(sig, center) for sig in signals]
            self._syncing = True
            try:
                self.iq_scan_combo.clear()
                if labels:
                    self.iq_scan_combo.addItems(["—"] + labels)
                    self.iq_scan_combo.setCurrentIndex(0)
                    self.iq_scan_combo.setVisible(True)
                else:
                    self.iq_scan_combo.addItem("—")
                    self.iq_scan_combo.setCurrentIndex(0)
                    self.iq_scan_combo.setVisible(False)
            finally:
                self._syncing = False
            self._status(f"IQ: знайдено сигналів {len(signals)}")

        def failed(exc) -> None:
            self.iq_scan_btn.setEnabled(self.iq_info is not None)
            self._status(f"IQ сканування: {exc}")

        self._run_bg(work, done, failed)

    def _iq_scan_selected(self, index: int) -> None:
        if self._syncing or self.iq_info is None:
            return
        idx = index - 1
        if idx < 0 or idx >= len(self.iq_scan_signals):
            return
        sig = self.iq_scan_signals[idx]
        try:
            offset = float(sig.get("offset_hz") or 0.0)
        except (TypeError, ValueError):
            return
        sr = float(self.iq_info.get("sample_rate") or 0.0)
        limit = max(0.0, sr * 0.48)
        self.iq_vfo = max(-limit, min(limit, offset))
        self.iq_view_center = self.iq_vfo
        self._sync_iq_entries(update_vfo=True)
        self._wf_cache_key = None
        self._update_info()
        self.plot.update()
        if self.iq_playing:
            self._restart_iq_audio()

    # ---------------------------------------------- IQ recording manager/dir
    def _manage_iq_clicked(self) -> None:
        api = self._api()
        self._status("Отримання списку IQ-записів…")

        def load():
            items = []
            server_dir = ""
            error = ""
            if api is not None:
                try:
                    items = api.list_recordings()
                except Exception as exc:  # noqa: BLE001
                    error = str(exc)
                try:
                    server_dir = str((api.recordings_dir() or {}).get("path") or "")
                except Exception:  # noqa: BLE001
                    server_dir = ""
            return items, server_dir, error

        def done(result) -> None:
            items, server_dir, error = result
            if error:
                self._status(f"IQ записи: {error}")
            self._show_manage_dialog(items if isinstance(items, list) else [], server_dir, api)

        self._run_bg(load, done, lambda _exc: self._show_manage_dialog([], "", api))

    def _show_manage_dialog(self, items, server_dir: str = "",
                            api: IqApi | None = None) -> None:
        api = api if api is not None else self._api()
        self._close_manage_dialog()
        client_dir = str(self._client_iq_dir())
        rows = iq_api.build_iq_rows(items if isinstance(items, list) else [], client_dir)
        dialog = IqManageDialog(
            self,
            api,
            rows,
            client_dir,
            server_dir,
            on_changed=self._after_manage_changed,
            on_delete_requested=self._delete_iq_selected,
        )
        self._manage_dialog = dialog
        dialog.finished.connect(lambda _result, d=dialog: self._on_manage_finished(d))
        dialog.show()
        self._status(
            f"IQ-записів: {len(rows)} · сервер: {server_dir or '—'} · клієнт: {client_dir}"
        )

    def _on_manage_finished(self, dialog) -> None:
        if self._manage_dialog is dialog:
            self._manage_dialog = None

    def _after_manage_changed(self) -> None:
        self.iq_refresh_recordings()

    def _delete_iq_selected(self, kind: str, rows: list[dict]) -> None:
        items = [dict(row) for row in (rows or []) if isinstance(row, dict)]
        if not items:
            return
        if kind == "server":
            api = self._api()
            if api is None:
                self._status("Потрібне підключення до сервера")
                return
            ids = [str(row.get("id") or "") for row in items
                   if row.get("on_server") and row.get("id")]
            if not ids:
                return
            if self.iq_info is not None and self.iq_local is None:
                active = {str(self.iq_source_id or ""), str(self.iq_info.get("id") or "")}
                if any(rec_id in active for rec_id in ids):
                    self._close_iq_session(delete_remote=True)
            self._status(f"Видалення IQ-записів із сервера ({len(ids)})…")

            def work():
                removed = failed = 0
                last_error = ""
                for rec_id in ids:
                    try:
                        api.delete_recording(rec_id)
                        removed += 1
                    except Exception as exc:  # noqa: BLE001
                        failed += 1
                        last_error = str(exc)
                return removed, failed, last_error

            def done(result) -> None:
                removed, failed, last_error = result
                text = f"Видалено IQ-записів із сервера: {removed}"
                if failed:
                    text += f"; не вдалося: {failed}"
                    if last_error:
                        text += f" ({last_error})"
                self._status(text)
                self.iq_refresh_recordings()

            self._run_bg(work, done, lambda exc: self._status(f"Видалення IQ із сервера: {exc}"))
            return

        for row in items:
            if not row.get("on_client"):
                continue
            local_path = str(row.get("local_path") or "")
            local_sess = self.iq_local
            if local_sess is not None and local_path and str(getattr(local_sess, "path", "")) == local_path:
                self._close_iq_session(delete_remote=False)
        self._status(f"Видалення IQ-записів з клієнта ({len(items)})…")
        client_dir = self._client_iq_dir()

        def work_client():
            removed = failed = 0
            last_error = ""
            for row in items:
                if not row.get("on_client"):
                    continue
                try:
                    iq_api.delete_local_iq(row, client_dir)
                    removed += 1
                except Exception as exc:  # noqa: BLE001
                    failed += 1
                    last_error = str(exc)
            return removed, failed, last_error

        def done_client(result) -> None:
            removed, failed, last_error = result
            text = f"Видалено IQ-записів з клієнта: {removed}"
            if failed:
                text += f"; не вдалося: {failed}"
                if last_error:
                    text += f" ({last_error})"
            self._status(text)
            self.iq_refresh_recordings()

        self._run_bg(work_client, done_client,
                     lambda exc: self._status(f"Видалення IQ з клієнта: {exc}"))

    def _iq_client_dir_clicked(self) -> None:
        current = str(self._client_iq_dir())
        path = QFileDialog.getExistingDirectory(
            self, "Тека IQ-записів клієнта", current
        )
        if not path:
            return
        folder = Path(path).expanduser()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._status(f"Тека клієнта: {exc}")
            return
        self._set_client_setting("iq_dir", str(folder))
        self._status("Теку IQ-записів клієнта змінено: " + str(folder))
        self.iq_refresh_recordings()

    def _iq_dir_clicked(self) -> None:
        api = self._api()
        if api is None:
            self._status("Потрібне підключення до сервера")
            return
        self._run_bg(
            api.recordings_dir,
            lambda data: self._show_iq_dir_dialog(api, data),
            lambda exc: self._status(f"Тека IQ: {exc}"),
        )

    def _show_iq_dir_dialog(self, api: IqApi, data: dict) -> None:
        current = str((data or {}).get("path") or "")
        text, ok = QInputDialog.getText(
            self,
            "Тека IQ-записів сервера",
            "Тека на сервері, куди зберігаються IQ-записи:\n"
            "(порожнє поле повертає типову теку data/iq_recordings;\n"
            "не можна змінювати під час активного запису IQ)",
            QLineEdit.EchoMode.Normal,
            current,
        )
        if not ok:
            return
        self._save_iq_dir(api, text.strip())

    def _save_iq_dir(self, api: IqApi, path: str) -> None:
        self._status("Збереження теки IQ…")

        def done(result) -> None:
            new_path = str((result or {}).get("path") or path)
            self._status("Теку IQ-записів змінено: " + new_path)
            self.iq_refresh_recordings()

        def failed(exc) -> None:
            self._status(f"Тека IQ: {exc}")

        self._run_bg(lambda: api.set_recordings_dir(path), done, failed)

    # ------------------------------------------------------- auto/reset display
    def _auto_display(self) -> None:
        raw = self.iq_spec_raw if self.iq_info is not None else self.wav_spec
        if not raw:
            return
        values = sorted(raw)
        noise = values[int(len(values) * 0.35)] / 255.0
        peak = values[min(len(values) - 1, int((len(values) - 1) * 0.995))] / 255.0
        if peak - noise > 0.02:
            self.contrast = max(0.5, min(4.0, (0.92 - 0.04) / (peak - noise)))
            self.offset = max(-0.5, min(0.9, noise - 0.04 / self.contrast))
        self._sync_controls_to_state()
        if self.iq_info is not None:
            self._wf_cache_key = None
            self._update_info()
        self.plot.update()

    def _reset_display(self) -> None:
        self.zoom = 1.0
        self.volume = 1.0
        if self.iq_info is not None:
            self.contrast = LIVE_CONTRAST
            self.offset = LIVE_OFFSET
            self.iq_view_center = self.iq_vfo
            self._wf_cache_key = None
        else:
            self.contrast = DEFAULT_ANALYSIS_CONTRAST
            self.offset = DEFAULT_ANALYSIS_OFFSET
            if self.wav_data is not None:
                self._center_wav_view_on_pos()
                self.schedule_wav_render()
        self._sync_controls_to_state()
        self._update_info()
        self.plot.update()

    # ------------------------------------------------------------ info labels
    def _update_range_label(self) -> None:
        if self.iq_info is not None:
            left, span = self._iq_view()
            self.range_label.setText(
                f"{self._format_iq_freq(left)} : {self._format_iq_freq(left + span)}"
            )
        elif self.wav_data is not None:
            view = self._wav_view_duration()
            left = self.wav_view_start
            right = min(self.wav_data.duration_s, left + view)
            if self.zoom > 1.001:
                self.range_label.setText(
                    f"Вікно {analysis.format_time(left)} – {analysis.format_time(right)} "
                    f"(×{self.zoom:.2f})"
                )
            else:
                self.range_label.setText(
                    f"Тривалість {analysis.format_time(self.wav_data.duration_s)}"
                )
        else:
            self.range_label.setText("")

    def _update_info(self) -> None:
        info = self.iq_info
        if info is not None:
            try:
                sr = float(info.get("sample_rate") or 0.0)
                duration = float(info.get("duration_s") or 0.0)
                center = float(info.get("center_freq") or 0.0)
            except (TypeError, ValueError):
                sr = duration = center = 0.0
            center_text = f"{center / 1e6:.4f} МГц" if center > 0 else "0 (не задано)"
            fft = self.iq_spec_fft if self.iq_spec_fft > 0 else self.analysis_fft
            local_prefix = "локально · " if self.iq_local is not None else ""
            self.info_label.setText(
                f"{local_prefix}{info.get('name') or 'IQ'} · {str(info.get('format') or '').upper()} · "
                f"{sr / 1e6:.3f} МГц/с · {analysis.format_time(duration)} · центр {center_text} · "
                f"FFT {fft} · {self.iq_mode.upper()} {self.iq_bw_khz:g} кГц"
            )
            self.peak_label.setText(
                f"Пік +{self.iq_peak_db:.1f} дБ над шумом"
                if isinstance(self.iq_peak_db, (int, float))
                else ""
            )
            self._update_range_label()
            self._update_iq_time_ui()
            return
        wav = self.wav_data
        if wav is not None:
            channels = f"{wav.channels} кан." if wav.channels != 1 else "моно"
            zoom_text = ""
            if self.zoom > 1.001:
                view = self._wav_view_duration()
                zoom_text = (
                    f" · зум ×{self.zoom:.2f} ({self.wav_view_start:.1f}–"
                    f"{min(wav.duration_s, self.wav_view_start + view):.1f} с)"
                )
            self.info_label.setText(
                f"{self.wav_name} · {wav.sample_rate} Гц · {wav.duration_s:.1f} с · {channels} · "
                f"FFT {self.analysis_fft} · пік {wav.peak_db:.1f} dBFS · RMS {wav.rms_db:.1f} dBFS"
                f"{zoom_text}"
                + (" · фільтри: обхід" if self.filter_settings.get("bypass") else " · фільтри: увімкнено")
            )
            self.peak_label.setText(f"смуга 0…{wav.sample_rate / 2000.0:.1f} кГц")
            self._update_range_label()
            self._update_time_ui()
            return
        self.info_label.setText("Відкрийте WAV-файл або IQ-файл/запис для аналізу.")
        self.peak_label.setText("")
        self.range_label.setText("")
        self.time_label.setText("0:00.0 / 0:00.0")

    def _format_iq_freq(self, offset_hz: float) -> str:
        if self.iq_info is None:
            return "-"
        center = float(self.iq_info.get("center_freq") or 0.0)
        if center > 0:
            return f"{(center + offset_hz) / 1e6:.4f} МГц"
        return f"{offset_hz / 1000.0:+.1f} кГц"

    def _iq_view(self) -> tuple[float, float]:
        info = self.iq_info
        if info is None:
            return 0.0, 1.0
        try:
            sr = float(info.get("sample_rate") or 0.0)
        except (TypeError, ValueError):
            sr = 0.0
        if sr <= 0:
            return 0.0, 1.0
        span = sr / max(1.0, self.zoom)
        limit = max(0.0, sr / 2.0 - span / 2.0)
        center = max(-limit, min(limit, self.iq_view_center))
        return center - span / 2.0, span

    # ------------------------------------------------------------ pointer input
    def _max_wave_height(self, height: int) -> int:
        return max(WAVE_MIN_H, int(height) - SPLITTER_GAP - SPEC_MIN_H)

    def _panel_geometry(self, height: int) -> tuple[int, int, int]:
        height = max(1, int(height))
        max_h = self._max_wave_height(height)
        try:
            want = float(self.wave_height)
        except (TypeError, ValueError):
            want = float(WAVE_DEFAULT_H)
        if want != want:  # NaN
            want = float(WAVE_DEFAULT_H)
        wave_h = int(round(max(float(WAVE_MIN_H), min(float(max_h), want))))
        spec_top = wave_h + SPLITTER_GAP
        spec_h = max(20, height - spec_top)
        return wave_h, spec_top, spec_h

    def _near_splitter(self, y: float, height: int | None = None) -> bool:
        if height is None or height <= 0:
            height = self.plot.height() if hasattr(self, "plot") else 0
        if height <= 0:
            return False
        wave_h, spec_top, _spec_h = self._panel_geometry(height)
        return (wave_h - 1.0) <= float(y) <= (spec_top + 1.0)

    def _set_splitter_cursor(self, active: bool) -> None:
        if active == self._splitter_hover:
            return
        self._splitter_hover = active
        try:
            self.plot.setCursor(Qt.CursorShape.SizeVerCursor if active else Qt.CursorShape.ArrowCursor)
        except Exception:  # noqa: BLE001
            pass

    def _set_wave_height(self, value: float, height: int) -> bool:
        max_h = self._max_wave_height(height)
        new_h = max(float(WAVE_MIN_H), min(float(max_h), float(value)))
        if abs(new_h - self.wave_height) < 0.5:
            return False
        self.wave_height = new_h
        return True

    def _save_wave_height(self) -> None:
        try:
            self._set_client_setting("analysis_wave_height", int(round(float(self.wave_height))))
        except Exception:  # noqa: BLE001
            pass

    def _plot_press(self, x: float, y: float) -> None:
        height = self.plot.height()
        self._drag_start = (float(x), float(y))
        if height > 0 and self._near_splitter(y, height):
            # Dragging the waveform/spectrogram divider (WPF AnalysisSplitter).
            self._splitter_active = True
            self._splitter_start_h = float(self._panel_geometry(height)[0])
            self._wav_selection_drag = False
            self.plot.setCursor(Qt.CursorShape.SizeVerCursor)
            self.plot.update()
            return
        if self.iq_info is None and self.wav_data is not None:
            width = self.plot.width()
            if width > 0:
                frac = max(0.0, min(1.0, float(x) / width))
                self._wav_selection_anchor = self.wav_view_start + frac * self._wav_view_duration()
                self._wav_selection_drag = True
                if self.wav_sel is not None:
                    self.wav_sel = None
                    self._update_selection_label()
                    self.plot.update()
        self._pointer_at(x, y)

    def _plot_move(self, x: float, y: float, held: bool) -> None:
        if self._splitter_active:
            height = self.plot.height()
            self._hover = (float(x), float(y))
            if height > 0 and self._drag_start is not None:
                delta = float(y) - self._drag_start[1]
                if self._set_wave_height(self._splitter_start_h + delta, height):
                    self.plot.update()
            return
        if held and self._drag_start is not None:
            if self.iq_info is None:
                if self.wav_data is None or not self._wav_selection_drag:
                    return
                width = self.plot.width()
                if width <= 0:
                    return
                frac = max(0.0, min(1.0, x / width))
                t = self.wav_view_start + frac * self._wav_view_duration()
                anchor = self._wav_selection_anchor
                if abs(t - anchor) >= 0.04:
                    new_sel = (min(anchor, t), max(anchor, t))
                    if (self.wav_sel is None or abs(self.wav_sel[0] - new_sel[0]) > 1e-6
                            or abs(self.wav_sel[1] - new_sel[1]) > 1e-6):
                        self.wav_sel = new_sel
                        self._update_selection_label()
                        self.plot.update()
                return
            self._pointer_at(x, y)
            self._hover = (float(x), float(y))
            self.plot.update()
            return
        self._plot_hover(x, y)

    def _plot_release(self, x: float, y: float) -> None:
        if self._splitter_active:
            self._splitter_active = False
            self._save_wave_height()
            self._set_splitter_cursor(self._near_splitter(y, self.plot.height()))
            self.plot.update()
        self._wav_selection_drag = False
        self._drag_start = None

    def _plot_hover(self, x: float, y: float) -> None:
        self._hover = (float(x), float(y))
        if not self._splitter_active:
            self._set_splitter_cursor(self._near_splitter(y, self.plot.height()))
        self.plot.update()

    def _plot_leave(self) -> None:
        self._hover = None
        if not self._splitter_active:
            self._set_splitter_cursor(False)
        self.plot.update()

    def _pointer_at(self, x: float, y: float) -> None:
        width = self.plot.width()
        height = self.plot.height()
        if width <= 0 or height <= 0:
            return
        _wave_h, spec_top, spec_h = self._panel_geometry(height)
        x = max(0.0, min(float(width), x))
        y = max(0.0, min(float(height), y))
        if self.iq_info is not None:
            info = self.iq_info
            try:
                duration = float(info.get("duration_s") or 0.0)
                sr = float(info.get("sample_rate") or 0.0)
            except (TypeError, ValueError):
                duration = sr = 0.0
            if y >= spec_top and duration > 0:
                frac = max(0.0, min(1.0, (y - spec_top) / max(1, spec_h)))
                target = duration * frac
                if abs(target - self.iq_pos) > 1e-4:
                    self._iq_seek_to(target)
            left, span = self._iq_view()
            if span > 0:
                offset = left + (x / width) * span
                limit = max(0.0, sr * 0.48)
                offset = max(-limit, min(limit, offset))
                if abs(offset - self.iq_vfo) >= 1.0:
                    self.iq_vfo = offset
                    self._sync_iq_entries(update_vfo=True)
                    self._update_info()
                    self.plot.update()
                    if self.iq_playing:
                        self._restart_iq_audio()
            return
        if self.wav_data is not None:
            view = self._wav_view_duration()
            if view > 0:
                target = self.wav_view_start + (x / width) * view
                self._seek_wav_to(target)

    # ---------------------------------------------------------------- painting
    def _painter_font(self, p: QPainter, size: float) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(max(7, int(round(size * 1.15))))
        p.setFont(font)
        return font

    def _paint_text(self, p: QPainter, text: str, x: float, y: float, size: float = 10.0,
                    color: QColor | None = None, align: str = "left") -> None:
        if not text:
            return
        try:
            font = self._painter_font(p, size)
            fm = QFontMetricsF(font)
            w = fm.horizontalAdvance(text)
            if align == "center":
                x -= w / 2.0
            elif align == "right":
                x -= w
            p.setPen(color if color is not None else C_TEXT_MUTED)
            p.drawText(QPointF(x, y), text)
        except Exception:  # noqa: BLE001
            pass

    def _paint_overlay_text(self, p: QPainter, text: str, x: float, y: float, size: float = 10.0,
                            color: QColor | None = None, align: str = "right") -> None:
        if not text:
            return
        try:
            font = self._painter_font(p, size)
            fm = QFontMetricsF(font)
            w = fm.horizontalAdvance(text)
            asc = fm.ascent()
            if align == "right":
                left = x - w
            elif align == "center":
                left = x - w / 2.0
            else:
                left = x
            p.fillRect(
                QRectF(left - 4.0, y - asc - 1.0, w + 8.0, asc + fm.descent() + 3.0),
                QColor(11, 15, 21, 204),
            )
            p.setFont(font)
            p.setPen(color if color is not None else C_TEXT_MUTED)
            p.drawText(QPointF(left, y), text)
        except Exception:  # noqa: BLE001
            pass

    def _paint_splitter(self, p: QPainter, width: int, wave_h: int, spec_top: int) -> None:
        mid = wave_h + (spec_top - wave_h) / 2.0
        active = bool(self._splitter_active or self._splitter_hover)
        pen = QPen(C_ACCENT if active else C_SPLITTER, 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.drawLine(QPointF(6.0, mid), QPointF(max(6.0, float(width) - 6.0), mid))
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)

    def _paint_panel_frame(self, p: QPainter, x: float, y: float, w: float, h: float) -> None:
        p.setPen(QPen(C_FRAME, 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(QRectF(x + 0.5, y + 0.5, max(1.0, w - 1.0), max(1.0, h - 1.0)))

    def _paint_main(self, p: QPainter, width: int, height: int) -> None:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        p.fillRect(0, 0, width, height, C_BG_DARK)
        if width <= 2 or height <= 2:
            return
        wave_h, spec_top, spec_h = self._panel_geometry(height)
        if self.iq_info is not None:
            self._paint_iq(p, width, wave_h, spec_top, spec_h)
        elif self.wav_data is not None:
            self._paint_wav(p, width, wave_h, spec_top, spec_h)
        else:
            self._paint_text(
                p, "Відкрийте WAV-файл або IQ-файл/запис для аналізу",
                width / 2.0, height / 2.0, 13.0, C_TEXT_MUTED, "center",
            )
        range_text = self.range_label.text() if hasattr(self, "range_label") else ""
        peak_text = self.peak_label.text() if hasattr(self, "peak_label") else ""
        if range_text:
            self._paint_overlay_text(p, range_text, width - 8, 16, 10, C_OVERLAY_TEXT, "right")
        if peak_text:
            self._paint_overlay_text(p, peak_text, width - 8, spec_top + 16, 10, C_OVERLAY_TEXT, "right")
        self._paint_splitter(p, width, wave_h, spec_top)

    def _wav_spec_qimage(self) -> QImage | None:
        if not self.wav_spec:
            return None
        key = (self.wav_spec_version, round(self.contrast, 6), round(self.offset, 6))
        if key == self._wav_spec_key and self._wav_spec_image is not None:
            return self._wav_spec_image
        try:
            lut = analysis.build_lut(self.contrast, self.offset)
            bgrx = analysis.spectrogram_to_bgrx(
                self.wav_spec, SPEC_VIEW_W, SPEC_VIEW_H, lut, analysis.PALETTE
            )
            if not bgrx:
                return None
            img = QImage(
                bgrx, SPEC_VIEW_W, SPEC_VIEW_H, SPEC_VIEW_W * 4, QImage.Format.Format_RGB32
            ).copy()
        except Exception:  # noqa: BLE001
            return None
        self._wav_spec_key = key
        self._wav_spec_image = img
        return img

    def _paint_wav(self, p: QPainter, width: int, wave_h: int, spec_top: int, spec_h: int) -> None:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        # waveform panel
        p.fillRect(0, 0, width, wave_h, C_WAVE_BG)
        mid = wave_h / 2.0
        p.setPen(QPen(C_WAVE_MID, 1.0))
        p.drawLine(QPointF(0.0, mid), QPointF(float(width), mid))
        if self.wav_wave:
            half = wave_h / 2.0 - 2.0
            ncols = len(self.wav_wave)
            lines: list[QLineF] = []
            for x in range(int(width)):
                idx = min(ncols - 1, max(0, int(x * ncols / max(1, width))))
                lo, hi = self.wav_wave[idx]
                y_top = mid - hi * half
                y_bot = mid - lo * half
                if y_bot < y_top:
                    y_top, y_bot = y_bot, y_top
                y_top = max(1.0, min(wave_h - 2.0, y_top))
                y_bot = max(1.0, min(wave_h - 2.0, y_bot))
                lines.append(QLineF(x + 0.5, y_top, x + 0.5, y_bot))
            if lines:
                p.setPen(QPen(C_ACCENT, 1.0))
                p.drawLines(lines)
        filtered_view = (not self.filter_settings.get("bypass")
                         and self.wav_filtered is not None)
        self._paint_text(
            p, "Осцилограма" + (" · після фільтрів" if filtered_view else ""),
            8, 14, 10, C_TEXT_MUTED,
        )

        # spectrogram panel
        p.fillRect(0, spec_top, width, spec_h, C_SPEC_BG)
        if self.wav_spec:
            img = self._wav_spec_qimage()
            if img is not None and not img.isNull():
                p.save()
                p.setClipRect(0, spec_top, width, spec_h)
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                p.drawImage(
                    QRectF(0.0, float(spec_top), float(width), float(spec_h)),
                    img,
                    QRectF(0.0, 0.0, float(SPEC_VIEW_W), float(SPEC_VIEW_H)),
                )
                p.restore()
        self._paint_text(
            p, "Спектрограма" + (" · після фільтрів" if filtered_view else ""),
            8, spec_top + 14, 10, C_TEXT_MUTED,
        )
        self._paint_panel_frame(p, 0, spec_top, width, spec_h)
        self._paint_panel_frame(p, 0, 0, width, wave_h)

        view = self._wav_view_duration()
        # selection overlay
        if self.wav_sel and view > 0:
            a = max(self.wav_sel[0], self.wav_view_start)
            b = min(self.wav_sel[1], self.wav_view_start + view)
            if b > a:
                x0 = (a - self.wav_view_start) / view * width
                x1 = (b - self.wav_view_start) / view * width
                fill = QColor(C_ACCENT)
                fill.setAlpha(46)
                p.fillRect(QRectF(x0, 0.0, x1 - x0, float(wave_h)), fill)
                p.fillRect(QRectF(x0, float(spec_top), x1 - x0, float(spec_h)), fill)
                outline = QColor(C_ACCENT)
                outline.setAlpha(217)
                p.setPen(QPen(outline, 1.0))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRect(QRectF(x0 + 0.5, 0.5, max(1.0, x1 - x0 - 1.0), max(1.0, wave_h - 1.0)))
                p.drawRect(QRectF(x0 + 0.5, spec_top + 0.5, max(1.0, x1 - x0 - 1.0),
                                  max(1.0, spec_h - 1.0)))

        # cursor
        if view > 0:
            frac = (self.wav_pos - self.wav_view_start) / view
            if 0.0 <= frac <= 1.0:
                x = frac * width
                p.setPen(QPen(C_ACCENT, 1.5))
                p.drawLine(QPointF(x, 0.0), QPointF(x, float(wave_h)))
                p.drawLine(QPointF(x, float(spec_top)), QPointF(x, float(spec_top + spec_h)))
        # hover time
        if self._hover is not None and view > 0:
            hx = self._hover[0]
            frac = max(0.0, min(1.0, hx / max(1, width)))
            when = self.wav_view_start + frac * view
            self._paint_text(
                p, f"Час {analysis.format_time(when)}", width - 8, spec_top + 28, 10,
                C_ACCENT, "right",
            )

    def _paint_filter_spectrum(self, p: QPainter, width: int, height: int) -> None:
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        p.fillRect(0, 0, width, height, C_BG_DARK)
        self._paint_panel_frame(p, 0, 0, width, height)
        before = self.filter_spec_before
        after = self.filter_spec_after
        if (before is None or after is None or len(before) < 2 or len(after) < 2
                or self.wav_data is None or width <= 2 or height <= 2):
            self._paint_text(p, "Спектр до / після фільтрів (відкрийте WAV)", 8, height / 2.0,
                             10, C_TEXT_MUTED)
            return
        top = 18.0
        bottom = height - 5.0
        nyquist = max(1.0, self.wav_data.sample_rate / 2.0)

        def y_of(db: float) -> float:
            v = max(0.0, min(1.0, (db + 100.0) / 100.0))
            return bottom - v * (bottom - top)

        # grid
        p.setPen(QPen(C_FILTER_SPEC_GRID, 1.0))
        for db in (-20.0, -40.0, -60.0, -80.0):
            y = y_of(db)
            p.drawLine(QPointF(0.0, y), QPointF(float(width), y))
        f = 1000.0
        while f < nyquist:
            x = f / nyquist * (width - 1)
            p.drawLine(QPointF(x, top), QPointF(x, bottom))
            f += 1000.0

        def draw_curve(values: list[float], color: QColor) -> None:
            n = len(values)
            path = QPainterPath()
            for x in range(width):
                pos = (x / max(1, width - 1)) * (n - 1)
                lo = max(0, min(n - 1, int(pos)))
                hi = max(0, min(n - 1, lo + 1))
                frac = pos - int(pos)
                db = values[lo] + (values[hi] - values[lo]) * frac
                y = y_of(db)
                if x == 0:
                    path.moveTo(float(x), y)
                else:
                    path.lineTo(float(x), y)
            pen = QPen(color, 1.4)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        draw_curve(before, C_BEFORE)
        draw_curve(after, C_ACCENT)
        self._paint_overlay_text(p, "Спектр до / після фільтрів", 8, 14, 10,
                                 C_OVERLAY_TEXT, "left")
        self._paint_overlay_text(p, f"0…{nyquist / 1000.0:.1f} кГц", 8, height - 4, 9,
                                 C_OVERLAY_TEXT, "left")
        self._paint_overlay_text(p, "— до", width - 104, 14, 10, C_BEFORE, "right")
        self._paint_overlay_text(p, "— після", width - 8, 14, 10, C_ACCENT, "right")

    def _iq_waterfall_qimage(self, width: int, height: int, left: float, span: float,
                             sr: float, lut: list[int]) -> QImage | None:
        data = self.iq_wf_data
        rows, cols = self.iq_wf_rows, self.iq_wf_cols
        if not data or rows <= 0 or cols < 2 or width <= 0 or height <= 0:
            return None
        key = (id(data), width, height, round(left, 3), round(span, 3), round(sr, 1), tuple(lut))
        if key == self._wf_cache_key and self._wf_cache_image is not None:
            return self._wf_cache_image
        half = sr / 2.0
        if half <= 0:
            return None
        try:
            raw_bgrx = self._palette_waterfall_bytes(data, rows, cols, width, height, left, span, sr, lut)
        except Exception:  # noqa: BLE001
            return None
        if not raw_bgrx:
            return None
        img = QImage(raw_bgrx, width, height, width * 4, QImage.Format.Format_RGB32).copy()
        self._wf_cache_buf = raw_bgrx
        self._wf_cache_key = key
        self._wf_cache_image = img
        return img

    @staticmethod
    def _palette_waterfall_bytes(data: bytes, rows: int, cols: int, width: int, height: int,
                                 left: float, span: float, sr: float, lut: list[int]) -> bytes:
        """Map raw waterfall bytes to BGRX pixels for the visible IQ frequency view."""
        palette = analysis.PALETTE
        half = sr / 2.0
        if _np is not None:
            arr = _np.frombuffer(data, dtype=_np.uint8, count=rows * cols).reshape(rows, cols)
            xs = (left + ((_np.arange(width, dtype=_np.float64) + 0.5) / max(1, width)) * span + half) / sr * (cols - 1)
            pos = _np.clip(xs, 0.0, float(cols - 1))
            c0 = pos.astype(_np.int64)
            c1 = _np.minimum(cols - 1, c0 + 1)
            frac = pos - c0
            ys = _np.minimum(rows - 1, (_np.arange(height, dtype=_np.int64) * rows) // max(1, height))
            r0 = arr[ys[:, None], c0[None, :]].astype(_np.float64)
            r1 = arr[ys[:, None], c1[None, :]].astype(_np.float64)
            raw = (r0 * (1.0 - frac[None, :]) + r1 * frac[None, :] + 0.5).astype(_np.uint8)
            lut_arr = _np.asarray(lut, dtype=_np.uint8)
            pal_arr = _np.asarray(palette, dtype=_np.uint8)
            rgb = pal_arr[lut_arr[raw]]
            out = _np.empty((height, width, 4), dtype=_np.uint8)
            out[:, :, 0] = rgb[:, :, 2]
            out[:, :, 1] = rgb[:, :, 1]
            out[:, :, 2] = rgb[:, :, 0]
            out[:, :, 3] = 255
            return out.tobytes()
        buf = bytearray(width * height * 4)
        for y in range(height):
            src_row = min(rows - 1, max(0, int(y * rows / max(1, height))))
            row_off = src_row * cols
            out_off = y * width * 4
            for x in range(width):
                freq = left + ((x + 0.5) / max(1, width)) * span
                pos = (freq + half) / sr * (cols - 1)
                if pos <= 0.0:
                    c0 = c1 = 0
                    frac = 0.0
                elif pos >= cols - 1:
                    c0 = c1 = cols - 1
                    frac = 0.0
                else:
                    c0 = int(pos)
                    c1 = min(cols - 1, c0 + 1)
                    frac = pos - c0
                v0 = data[row_off + c0]
                v1 = data[row_off + c1] if c1 != c0 else v0
                raw = int(v0 * (1.0 - frac) + v1 * frac + 0.5)
                raw = 0 if raw < 0 else (255 if raw > 255 else raw)
                r, g, b = palette[lut[raw]]
                o = out_off + x * 4
                buf[o] = b
                buf[o + 1] = g
                buf[o + 2] = r
                buf[o + 3] = 255
        return bytes(buf)

    def _paint_iq(self, p: QPainter, width: int, wave_h: int, spec_top: int, spec_h: int) -> None:
        info = self.iq_info or {}
        lut = analysis.build_lut(self.contrast, self.offset)
        try:
            sr = float(info.get("sample_rate") or 0.0)
            duration = float(info.get("duration_s") or 0.0)
        except (TypeError, ValueError):
            sr = duration = 0.0
        left, span = self._iq_view()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        # panorama
        p.fillRect(0, 0, width, wave_h, C_PANEL_BG)
        p.setPen(QPen(C_GRID, 1.0))
        for gx in range(1, 4):
            x = width * gx / 4.0
            p.drawLine(QPointF(x, 0.0), QPointF(x, float(wave_h)))
        for gy in range(1, 4):
            y = wave_h * gy / 4.0
            p.drawLine(QPointF(0.0, y), QPointF(float(width), y))
        center_pen = QPen(C_YELLOW, 1.0, Qt.PenStyle.DashLine)
        center_pen.setDashPattern([4.0, 4.0])
        p.setPen(center_pen)
        p.drawLine(QPointF(width / 2.0, 0.0), QPointF(width / 2.0, float(wave_h)))

        raw = self.iq_spec_raw
        if raw and len(raw) >= 2 and sr > 0 and span > 0:
            n = len(raw)
            half = sr / 2.0
            ys: list[tuple[float, float]] = []
            for x in range(int(width)):
                freq = left + ((x + 0.5) / max(1, width)) * span
                pos = max(0.0, min(float(n - 1), (freq + half) / sr * (n - 1)))
                i0 = int(pos)
                i1 = min(n - 1, i0 + 1)
                frac = pos - i0
                rv = raw[i0] * (1.0 - frac) + raw[i1] * frac
                rv_i = max(0, min(255, int(round(rv))))
                mapped = lut[rv_i] / 255.0
                y = (wave_h - 1) - 2 - mapped * (wave_h - 5)
                y = max(1.0, min(wave_h - 2.0, y))
                ys.append((x + 0.5, y))
            if ys:
                fill_path = QPainterPath()
                fill_path.moveTo(ys[0][0], float(wave_h))
                for x, y in ys:
                    fill_path.lineTo(x, y)
                fill_path.lineTo(ys[-1][0], float(wave_h))
                fill_path.closeSubpath()
                p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                p.fillPath(fill_path, C_TRACE_FILL)
                trace = QPainterPath()
                trace.moveTo(ys[0][0], ys[0][1])
                for x, y in ys[1:]:
                    trace.lineTo(x, y)
                pen = QPen(C_ACCENT, 1.5)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(trace)
                p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        self._paint_text(p, "Панорама IQ", 8, 14, 10, C_TEXT_MUTED)

        # waterfall
        p.fillRect(0, spec_top, width, spec_h, C_SPEC_BG)
        img = self._iq_waterfall_qimage(int(width), int(spec_h), left, span, sr, lut)
        if img is not None and not img.isNull():
            p.drawImage(0, spec_top, img)
        else:
            self._paint_text(
                p, "Водоспад IQ: завантаження…", width / 2.0, spec_top + spec_h / 2.0,
                11, C_TEXT_MUTED, "center",
            )
        self._paint_text(p, "Спектрограма IQ", 8, spec_top + 14, 10, C_TEXT_MUTED)

        # overlays: VFO + passband on both panels
        if span > 0:
            vfo_frac = (self.iq_vfo - left) / span
            half_bw = self.iq_bw_khz * 1000.0 / 2.0
            left_frac = (self.iq_vfo - half_bw - left) / span
            right_frac = (self.iq_vfo + half_bw - left) / span
            for frac, color, line_w in (
                (left_frac, C_ORANGE, 1.0), (right_frac, C_ORANGE, 1.0), (vfo_frac, C_YELLOW, 1.5)
            ):
                if 0.0 <= frac <= 1.0:
                    x = frac * width
                    p.setPen(QPen(color, line_w))
                    p.drawLine(QPointF(x, 0.0), QPointF(x, float(wave_h)))
                    p.drawLine(QPointF(x, float(spec_top)), QPointF(x, float(spec_top + spec_h)))
            # time cursor
            if duration > 0:
                t_frac = max(0.0, min(1.0, self.iq_pos / duration))
                y = spec_top + t_frac * spec_h
                p.setPen(QPen(C_ACCENT, 1.5))
                p.drawLine(QPointF(0.0, y), QPointF(float(width), y))
            # texts
            vfo_text = (
                f"VFO {self._format_iq_freq(self.iq_vfo)} · {self.iq_mode.upper()} · "
                f"{self.iq_bw_khz:g} кГц"
            )
            self._paint_overlay_text(p, vfo_text, width / 2.0, 14, 10, C_YELLOW, "center")
            if self._hover is not None and self._hover[1] < spec_top:
                hx = self._hover[0]
                frac = max(0.0, min(1.0, hx / max(1, width)))
                self._paint_text(
                    p, self._format_iq_freq(left + frac * span), width - 8, wave_h - 8, 10,
                    C_ACCENT, "right",
                )

        # frequency scale under the waterfall
        if span > 0:
            ticks = 8
            decimals = 3 if span >= 1_000_000 else (4 if span >= 100_000 else 5)
            base_y = spec_top + spec_h
            center = float(info.get("center_freq") or 0.0)
            for i in range(ticks + 1):
                frac = i / float(ticks)
                x = frac * width
                p.setPen(QPen(C_GRID, 1.0))
                p.drawLine(QPointF(x, base_y - 5), QPointF(x, float(base_y)))
                offset = left + frac * span
                if center > 0:
                    text = f"{(center + offset) / 1e6:.{decimals}f}"
                else:
                    text = f"{offset / 1e6:+.3f} МГц"
                if i == 0:
                    self._paint_text(p, text, 4, base_y - 8, 9, C_TEXT_MUTED, "left")
                elif i == ticks:
                    self._paint_text(p, text, width - 4, base_y - 8, 9, C_TEXT_MUTED, "right")
                else:
                    self._paint_text(p, text, x, base_y - 8, 9, C_TEXT_MUTED, "center")

        self._paint_panel_frame(p, 0, spec_top, width, spec_h)
        self._paint_panel_frame(p, 0, 0, width, wave_h)

    # ----------------------------------------------------------- Qt events
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.FocusOut:
            if isinstance(obj, QLineEdit):
                if obj in self._filter_entries:
                    self._filter_entry_committed(obj)
                elif obj in self._iq_param_entries:
                    self._apply_iq_params()
        return super().eventFilter(obj, event)


__all__ = [
    "AnalysisPanel",
    "IqManageDialog",
    "IQ_FORMATS",
    "IQ_MODES",
    "FilePlayer",
    "StreamPlayer",
]
