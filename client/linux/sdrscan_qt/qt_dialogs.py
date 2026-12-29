# SPDX-License-Identifier: GPL-3.0-or-later
"""Reusable PySide6 dialogs for the Linux SDR Scan Qt client.

This module is deliberately self-contained (stdlib + PySide6 only) and does
not import the main application or ``qt_widgets`` so it can be imported from
the client without creating import cycles.  It ports the three dark, app-themed
windows of the GTK client (which in turn mirror the Windows WPF client):

* :class:`IgnoredFreqsDialog` -- editor for frequencies the scanner sees but
  never records ("Пропущені частоти").
* :class:`RecordFilterDialog` -- editor for the recording filter
  ("Фільтр запису") with built-in and user-defined presets.
* :class:`TaskManagerWindow` -- non-modal server task manager polling
  ``GET {base_url}/api/system`` ("Диспетчер задач сервера").

Widgets rely on the global Qt stylesheet (``qt_theme.build_qss``) for colours,
borders, buttons, entries, check boxes, progress bars and tables.  Only small
widget-scoped styles are added where the global sheet has no variant (selected
preset chip, coloured progress chunk, flat "✕" row button, table row states).
No window is created at import time.
"""
from __future__ import annotations

import json
import math
import time
from functools import cmp_to_key
from pathlib import Path
from typing import Callable, Iterable

from PySide6.QtCore import (
    QPoint,
    QRect,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QKeyEvent, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QLayoutItem,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSizePolicy,
    QStackedLayout,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

__all__ = ["IgnoredFreqsDialog", "RecordFilterDialog", "TaskManagerWindow"]


# Palette (kept in sync with qt_theme.py so the module works standalone too).
TEXT = "#e6edf3"
MUTED = "#8b98a5"
ACCENT = "#39d98a"
DANGER = "#ff5d5d"
WARN = "#ffb020"
BLUE = "#7cc4ff"
CARD = "#141c26"
CARD2 = "#1b2532"

_BAR_COLORS = {
    "ok": ACCENT,
    "warn": WARN,
    "danger": DANGER,
    "blue": BLUE,
}


# ---------------------------------------------------------------------------
# Small shared widget helpers (same property names as qt_widgets/qt_theme)
# ---------------------------------------------------------------------------
def _make_label(
    text: str = "",
    *,
    muted: bool = False,
    hint: bool = False,
    section: bool = False,
    wrap: bool = False,
) -> QLabel:
    label = QLabel(text)
    if muted:
        label.setProperty("muted", True)
    if hint:
        label.setProperty("hint", True)
    if section:
        label.setProperty("section", True)
    if wrap:
        label.setWordWrap(True)
    return label


def _make_button(
    text: str,
    *,
    primary: bool = False,
    danger: bool = False,
    flat: bool = False,
    tooltip: str = "",
) -> QPushButton:
    button = QPushButton(text)
    if primary:
        button.setProperty("primary", True)
    if danger:
        button.setProperty("danger", True)
    if flat:
        button.setProperty("flat", True)
    if tooltip:
        button.setToolTip(tooltip)
    # Dialog buttons should never fire accidentally when Enter is pressed in a
    # line edit (the edits have their own returnPressed handlers).
    button.setAutoDefault(False)
    button.setDefault(False)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def _make_card(*, panel: bool = False) -> QFrame:
    frame = QFrame()
    frame.setProperty("panel" if panel else "card", True)
    return frame


_DIALOG_CHROME_QSS = (
    "QDialog#ThemedDialog { background-color: #0b1016; border: 1px solid #24313f; }"
)


class _DialogTitleBar(QFrame):
    """Dark in-app title bar for the frameless dialogs (matches the Qt client
    window chrome: icon, title, optional min/max buttons, red-hover close).
    Wayland-safe dragging via windowHandle().startSystemMove()."""

    def __init__(self, dialog: QDialog, title: str, *, resizable: bool = False) -> None:
        super().__init__(dialog)
        self._dialog = dialog
        self._drag_offset: QPoint | None = None
        self.setObjectName("DialogTitleBar")
        self.setFixedHeight(40)
        self.setStyleSheet(
            "#DialogTitleBar { background-color: #141c26; border: none;"
            " border-bottom: 1px solid #1c2937; }"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 0, 0, 0)
        lay.setSpacing(8)

        icon_path = Path(__file__).resolve().parent / "sdrscan.png"
        if icon_path.is_file():
            icon_label = QLabel()
            pix = QPixmap(str(icon_path))
            if not pix.isNull():
                icon_label.setPixmap(
                    pix.scaled(16, 16, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
                )
            icon_label.setFixedSize(16, 16)
            icon_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            lay.addWidget(icon_label)

        label = QLabel(title)
        label.setStyleSheet(
            "color: #e6edf3; font-size: 13px; font-weight: 600; background: transparent;"
        )
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(label)
        lay.addStretch(1)

        def win_btn(text: str, tip: str, slot, *, close: bool = False) -> QPushButton:
            btn = QPushButton(text)
            btn.setFixedSize(40, 40)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(tip)
            btn.setAutoDefault(False)
            btn.setDefault(False)
            style = (
                "QPushButton { background: transparent; border: none; color: #b8c7d6;"
                " font-size: 13px; font-weight: 400; padding: 0; min-height: 0; }"
            )
            if close:
                style += "QPushButton:hover { background-color: #c42b1c; color: #ffffff; }"
                style += "QPushButton:pressed { background-color: #b10f1e; color: #ffffff; }"
            else:
                style += "QPushButton:hover { background-color: #243244; color: #f2f6fa; }"
                style += "QPushButton:pressed { background-color: #2b3b4e; }"
            btn.setStyleSheet(style)
            btn.clicked.connect(slot)
            return btn

        self._max_btn: QPushButton | None = None
        if resizable:
            lay.addWidget(win_btn("─", "Згорнути", dialog.showMinimized))
            self._max_btn = win_btn("□", "Розгорнути", self._toggle_max)
            lay.addWidget(self._max_btn)
        lay.addWidget(win_btn("✕", "Закрити", dialog.close, close=True))

    def _toggle_max(self) -> None:
        if self._dialog.isMaximized():
            self._dialog.showNormal()
            if self._max_btn is not None:
                self._max_btn.setText("□")
                self._max_btn.setToolTip("Розгорнути")
        else:
            self._dialog.showMaximized()
            if self._max_btn is not None:
                self._max_btn.setText("❐")
                self._max_btn.setToolTip("Відновити")

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if event.button() == Qt.MouseButton.LeftButton:
            handle = self._dialog.windowHandle()
            if handle is not None and handle.startSystemMove():
                event.accept()
                return
            self._drag_offset = (
                event.globalPosition().toPoint() - self._dialog.frameGeometry().topLeft()
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            if not self._dialog.isMaximized():
                self._dialog.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if self._max_btn is not None and event.button() == Qt.MouseButton.LeftButton:
            self._toggle_max()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


def _setup_themed_dialog(dialog: QDialog, title: str, *, resizable: bool = False) -> _DialogTitleBar:
    """Frameless dark dialog chrome replacing the light native title bar."""
    dialog.setObjectName("ThemedDialog")
    dialog.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    dialog.setStyleSheet(_DIALOG_CHROME_QSS)
    dialog.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
    return _DialogTitleBar(dialog, title, resizable=resizable)


def _elide_free_label(label: QLabel) -> QLabel:
    """Let a value label shrink inside a tile/card instead of widening it."""
    label.setMinimumWidth(0)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return label


def _fmt_num(value: float) -> str:
    """Format a number like C# ``0.####`` with invariant culture."""
    try:
        text = f"{float(value):.4f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return "0"
    if text in ("", "-0"):
        return "0"
    return text


def _coerce_num(value, default: float = 0.0) -> float:
    if isinstance(value, bool) or value is None:
        return default
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(result):
        return default
    return result


def _coerce_int(value, default: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(result):
        return default
    try:
        return int(result)
    except (OverflowError, ValueError):
        return default


def _opt_num(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(result):
        return None
    return result


def _clean_text(value) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _cmp(a, b) -> int:
    return (a > b) - (a < b)


# ===========================================================================
# 1) IgnoredFreqsDialog
# ===========================================================================
_REMOVE_BTN_QSS = (
    "QPushButton { color: #8b98a5; background-color: transparent; border: none; "
    "border-radius: 6px; padding: 0px; min-height: 22px; }"
    "QPushButton:hover { color: #ff5d5d; background-color: #2a1414; }"
    "QPushButton:pressed { background-color: #3f1d1f; }"
)

_IGNORED_LIST_QSS = (
    "QListWidget { background-color: transparent; border: none; outline: none; }"
    "QListWidget::item { padding: 0px; margin: 0px; border-radius: 7px; }"
    "QListWidget::item:hover { background-color: #1b2532; }"
    "QListWidget::item:selected { background-color: #1f3a2c; color: #f2f6fa; }"
)


class _IgnoredListWidget(QListWidget):
    """QListWidget that reports Delete presses so the dialog can remove rows."""

    deletePressed = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 (Qt API)
        if event.key() == Qt.Key.Key_Delete:
            self.deletePressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class IgnoredFreqsDialog(QDialog):
    """Dark modal editor for frequencies scanned but never recorded.

    Parameters
    ----------
    parent:
        Optional parent widget (used for window centering/modality).
    freqs:
        Iterable of ignored frequencies in Hz.
    on_apply:
        Called with a sorted, duplicate-free ``list[int]`` (Hz) when the user
        clicks "Зберегти".  "Скасувати" / Escape / closing the dialog accept
        nothing and never call the callback.
    """

    TITLE = "Пропущені частоти"
    INTRO = (
        "Ці частоти сканер і далі бачить на спектрі та перевіряє, "
        "але не створює для них нових записів."
    )
    EMPTY_TEXT = "Список порожній — жодна частота не пропускається."
    BAD_INPUT_HINT = "Введіть частоту в МГц, наприклад 91.4 або 105.300"

    def __init__(
        self,
        parent,
        freqs: Iterable[int],
        on_apply: Callable[[list[int]], None],
    ) -> None:
        super().__init__(parent)
        self._on_apply = on_apply
        self._freqs: set[int] = set()
        self._rows_by_freq: dict[int, QListWidgetItem] = {}
        self.result_freqs: list[int] = []
        self.applied = False
        self._focus_once = False

        for value in freqs or []:
            freq = self._coerce_freq(value)
            if freq is not None:
                self._freqs.add(freq)

        self.setWindowTitle(self.TITLE)
        self.setModal(True)
        self._chrome = _setup_themed_dialog(self, self.TITLE)
        self.resize(470, 570)
        self.setMinimumSize(400, 470)

        self._build_ui()
        self._populate()

    # ------------------------------------------------------------------ API
    @staticmethod
    def _coerce_freq(value) -> int | None:
        if isinstance(value, bool) or value is None:
            return None
        try:
            freq = int(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if freq <= 0:
            return None
        return freq

    @staticmethod
    def _format_mhz(freq: int) -> str:
        return f"{freq / 1_000_000.0:.4f} МГц"

    def current_freqs(self) -> list[int]:
        """Return the current editor contents (sorted, Hz)."""
        return sorted(int(f) for f in self._freqs)

    # --------------------------------------------------------------- layout
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._chrome)
        body = QVBoxLayout()
        body.setContentsMargins(14, 12, 14, 14)
        body.setSpacing(0)
        root.addLayout(body, 1)

        intro = _make_label(self.INTRO, wrap=True)
        intro.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
        intro.setContentsMargins(0, 0, 0, 10)
        body.addWidget(intro)

        # ---- list card ----------------------------------------------------
        list_card = _make_card()
        list_layout = QVBoxLayout(list_card)
        list_layout.setContentsMargins(6, 6, 6, 6)
        list_layout.setSpacing(0)

        self._list = _IgnoredListWidget()
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._list.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._list.setFrameShape(QFrame.Shape.NoFrame)
        self._list.setSpacing(2)
        self._list.setStyleSheet(_IGNORED_LIST_QSS)
        self._list.deletePressed.connect(self._remove_selected)
        self._list.itemDoubleClicked.connect(self._on_item_double_clicked)
        list_layout.addWidget(self._list, 1)

        self._empty_label = QLabel(self.EMPTY_TEXT)
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.setWordWrap(True)
        self._empty_label.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
        self._empty_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        list_layout.addWidget(self._empty_label, 1)

        body.addWidget(list_card, 1)

        # ---- add-frequency card ------------------------------------------
        add_card = _make_card()
        add_layout = QHBoxLayout(add_card)
        add_layout.setContentsMargins(10, 10, 10, 10)
        add_layout.setSpacing(8)

        input_label = _make_label("Частота, МГц", hint=True)
        add_layout.addWidget(input_label)

        self._entry = QLineEdit()
        self._entry.setPlaceholderText("91.4 або 105.300")
        self._entry.setToolTip("Наприклад: 91.4 або 105.300")
        self._entry.setClearButtonEnabled(False)
        self._entry.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._entry.returnPressed.connect(self._add_from_input)
        add_layout.addWidget(self._entry, 1)

        self._add_btn = _make_button("Додати", primary=True)
        self._add_btn.clicked.connect(lambda _checked=False: self._add_from_input())
        add_layout.addWidget(self._add_btn)

        add_wrap = QVBoxLayout()
        add_wrap.setContentsMargins(0, 10, 0, 0)
        add_wrap.setSpacing(0)
        add_wrap.addWidget(add_card)
        body.addLayout(add_wrap)

        # ---- hint line ----------------------------------------------------
        self._hint_label = _make_label("", hint=True, wrap=True)
        self._hint_label.setContentsMargins(2, 8, 2, 0)
        self._hint_label.setMinimumWidth(0)
        body.addWidget(self._hint_label)

        # ---- footer -------------------------------------------------------
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 12, 0, 0)
        footer.setSpacing(8)

        self._clear_btn = _make_button("Очистити все", danger=True)
        self._clear_btn.clicked.connect(lambda _checked=False: self._clear_all())
        footer.addWidget(self._clear_btn)
        footer.addStretch(1)

        cancel_btn = _make_button("Скасувати")
        cancel_btn.setMinimumWidth(88)
        cancel_btn.clicked.connect(lambda _checked=False: self.reject())
        footer.addWidget(cancel_btn)

        save_btn = _make_button("Зберегти", primary=True)
        save_btn.setMinimumWidth(96)
        save_btn.clicked.connect(lambda _checked=False: self._apply())
        footer.addWidget(save_btn)
        body.addLayout(footer)

    def _populate(self) -> None:
        for freq in sorted(self._freqs):
            self._insert_row(freq)
        self._refresh_state()

    # ------------------------------------------------------------- UI helpers
    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().showEvent(event)
        if not self._focus_once:
            self._focus_once = True
            QTimer.singleShot(0, self._focus_entry)

    def _focus_entry(self) -> None:
        try:
            self._entry.setFocus(Qt.FocusReason.OtherFocusReason)
            self._entry.selectAll()
        except Exception:  # noqa: BLE001
            pass

    def _make_row_widget(self, freq: int) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(10, 5, 4, 5)
        layout.setSpacing(6)

        label = QLabel(self._format_mhz(freq))
        label.setStyleSheet(f"font-size: 13px; color: {TEXT}; background: transparent;")
        label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout.addWidget(label, 1)

        remove_btn = QPushButton("✕")
        remove_btn.setProperty("flat", True)
        remove_btn.setFixedSize(26, 24)
        remove_btn.setAutoDefault(False)
        remove_btn.setDefault(False)
        remove_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        remove_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        remove_btn.setToolTip("Видалити цю частоту")
        remove_btn.setStyleSheet(_REMOVE_BTN_QSS)
        remove_btn.clicked.connect(lambda _checked=False, f=int(freq): self._remove_freq(f))
        layout.addWidget(remove_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    def _insert_row(self, freq: int) -> QListWidgetItem:
        ordered = sorted(self._freqs)
        index = ordered.index(freq) if freq in ordered else len(ordered)
        row_widget = self._make_row_widget(freq)
        item = QListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, int(freq))
        item.setSizeHint(QSize(0, 36))
        self._list.insertItem(index, item)
        self._list.setItemWidget(item, row_widget)
        self._rows_by_freq[freq] = item
        return item

    def _take_row(self, item: QListWidgetItem) -> None:
        row = self._list.row(item)
        if row < 0:
            return
        self._list.removeItemWidget(item)
        self._list.takeItem(row)

    # ----------------------------------------------------------- hint/state
    def _default_hint(self) -> str:
        count = len(self._freqs)
        return f"Пропущено частот: {count}" if count else ""

    def _set_hint_style(self, error: bool) -> None:
        self._hint_label.setStyleSheet(f"color: {DANGER};" if error else "")

    def _set_hint_text(self, text: str) -> None:
        self._hint_label.setText(text)

    def _refresh_state(self) -> None:
        count = len(self._freqs)
        self._empty_label.setVisible(count == 0)
        self._list.setVisible(count > 0)
        self._clear_btn.setEnabled(count > 0)
        current = self._hint_label.text()
        if not current or current.startswith("Пропущено"):
            self._set_hint_text(self._default_hint())

    def _update_hint(self, text: str) -> None:
        self._set_hint_style(False)
        if text:
            text = f"{text}  У списку: {len(self._freqs)}."
        else:
            text = self._default_hint()
        self._set_hint_text(text)
        self._refresh_state()

    def _show_error_hint(self, text: str) -> None:
        self._set_hint_style(True)
        self._set_hint_text(text)

    # -------------------------------------------------------------- actions
    def _add_from_input(self) -> None:
        text = self._entry.text().strip().replace(",", ".")
        freq: int | None = None
        if text:
            try:
                mhz = float(text)
            except ValueError:
                mhz = float("nan")
            if math.isfinite(mhz) and 0.0 < mhz <= 9000.0:
                freq = int(round(mhz * 1_000_000.0))
        if freq is None or freq <= 0:
            self._update_hint(self.BAD_INPUT_HINT)
            self._entry.setFocus(Qt.FocusReason.OtherFocusReason)
            self._entry.selectAll()
            return
        if freq in self._freqs:
            self._update_hint("Така частота вже у списку")
            self._entry.selectAll()
            return

        self._freqs.add(freq)
        item = self._insert_row(freq)
        self._list.setCurrentItem(item)
        self._entry.setText("")
        # Keep focus in the entry so several frequencies can be typed in a row.
        self._entry.setFocus(Qt.FocusReason.OtherFocusReason)
        self._update_hint(f"Додано {self._format_mhz(freq)}")
        self._list.scrollToItem(item, QAbstractItemView.ScrollHint.EnsureVisible)

    def _remove_freq(self, freq: int) -> None:
        item = self._rows_by_freq.pop(freq, None)
        if item is None:
            return
        self._freqs.discard(freq)
        self._take_row(item)
        self._update_hint(f"Видалено {self._format_mhz(freq)}")

    def _on_item_double_clicked(self, item: QListWidgetItem) -> None:
        freq = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(freq, int) and not isinstance(freq, bool):
            self._remove_freq(int(freq))

    def _remove_selected(self) -> None:
        items = list(self._list.selectedItems())
        if not items:
            return
        removed = 0
        for item in items:
            freq = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(freq, int) or isinstance(freq, bool):
                continue
            self._freqs.discard(int(freq))
            self._rows_by_freq.pop(int(freq), None)
            self._take_row(item)
            removed += 1
        if removed:
            self._update_hint(f"Видалено частот: {removed}")

    def _clear_all(self) -> None:
        self._list.clear()
        self._rows_by_freq.clear()
        self._freqs.clear()
        self._update_hint("Список очищено.")
        self._entry.setFocus(Qt.FocusReason.OtherFocusReason)

    def _apply(self) -> None:
        freqs = sorted(int(f) for f in self._freqs)
        try:
            self._on_apply(list(freqs))
        except Exception as exc:  # noqa: BLE001
            self._show_error_hint(f"Не вдалося застосувати: {exc}")
            return
        self.result_freqs = freqs
        self.applied = True
        self.accept()


# ===========================================================================
# 2) RecordFilterDialog
# ===========================================================================
RECORD_FILTER_DEFAULTS: dict = {
    "voice_enabled": True,
    "voice_std_db": 3.2,
    "voice_jitter_db": 1.8,
    "voice_window_ms": 320.0,
    "weak_enabled": True,
    "weak_min_corr": 0.10,
    "weak_min_share": 0.50,
    "weak_window_ms": 760.0,
    "weak_max_peak": 0.30,
    "weak_min_std_db": 1.2,
    "weak_wait_ms": 1300.0,
    "weak_min_level_dbfs": 0.0,
    "tone_enabled": True,
    "tone_purity": 0.94,
    "tone_flatness": 0.025,
    "confirm_percent": 33,
}

# Same ranges as the server (analysis.py _RECORD_FILTER_RANGES) and GTK dialogs.
_RF_RANGES: dict[str, tuple[float, float]] = {
    "voice_std_db": (0.5, 12.0),
    "voice_jitter_db": (0.2, 10.0),
    "voice_window_ms": (100.0, 1500.0),
    "weak_min_corr": (0.0, 0.95),
    "weak_min_share": (0.0, 1.0),
    "weak_window_ms": (300.0, 2000.0),
    "weak_max_peak": (0.02, 1.0),
    "weak_min_std_db": (0.0, 8.0),
    "weak_wait_ms": (300.0, 5000.0),
    "weak_min_level_dbfs": (-80.0, 0.0),
    "tone_purity": (0.5, 0.999),
    "tone_flatness": (0.001, 0.3),
    "confirm_percent": (10.0, 90.0),
}
_RF_BOOL_KEYS = ("voice_enabled", "weak_enabled", "tone_enabled")
_RF_FLOAT_KEYS = (
    "voice_std_db",
    "voice_jitter_db",
    "voice_window_ms",
    "weak_min_corr",
    "weak_min_share",
    "weak_window_ms",
    "weak_max_peak",
    "weak_min_std_db",
    "weak_wait_ms",
    "weak_min_level_dbfs",
    "tone_purity",
    "tone_flatness",
)
# Order used when validating fields (matches WPF ReadFilter / GTK).
_RF_READ_ORDER = (
    "voice_std_db",
    "voice_jitter_db",
    "voice_window_ms",
    "weak_min_corr",
    "weak_min_share",
    "weak_window_ms",
    "weak_max_peak",
    "weak_min_std_db",
    "weak_wait_ms",
    "weak_min_level_dbfs",
    "tone_purity",
    "tone_flatness",
    "confirm_percent",
)
_RF_BUILTIN_LABELS = {
    "weak_am": "Слабкий AM (8 дБ)",
    "sensitive": "Чутливий",
    "balanced": "Збалансований",
    "strict": "Суворий",
}
_RF_RESERVED_NAMES = ("Слабкий AM (8 дБ)", "Чутливий", "Збалансований", "Суворий")

_PRESET_SELECTED_QSS = (
    "QPushButton { background-color: #1f3a2c; color: #39d98a; "
    "border: 1px solid #2f6f4e; font-weight: 700; }"
    "QPushButton:hover { background-color: #24473a; }"
    "QPushButton:pressed { background-color: #1a3126; }"
)


def _rf_bool(raw, default: bool) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    text = str(raw).strip().lower() if raw is not None else ""
    if text in ("1", "true", "yes", "on", "так"):
        return True
    if text in ("0", "false", "no", "off", "ні"):
        return False
    return default


def _normalize_record_filter(data, base: dict | None = None) -> dict:
    """Merge *data* over defaults and clamp/convert all 16 fields.

    Mirrors ``normalize_record_filter`` in ``server/core/app/analysis.py`` and
    the GTK dialog: always returns a fresh dict with all 16 keys (bools,
    rounded floats and an int for ``confirm_percent``) in canonical order.
    """
    source = base if isinstance(base, dict) else RECORD_FILTER_DEFAULTS
    merged: dict = {}
    for key, default in RECORD_FILTER_DEFAULTS.items():
        merged[key] = source.get(key, default) if isinstance(source, dict) else default
    if isinstance(data, dict):
        for key in RECORD_FILTER_DEFAULTS:
            if key in data and data[key] is not None:
                merged[key] = data[key]

    out: dict = {}
    for key in _RF_BOOL_KEYS:
        out[key] = _rf_bool(merged.get(key), bool(RECORD_FILTER_DEFAULTS[key]))
    for key, (lo, hi) in _RF_RANGES.items():
        raw = merged.get(key)
        try:
            if isinstance(raw, bool):
                raise ValueError("bool is not a number")
            if isinstance(raw, (int, float)):
                value = float(raw)
            else:
                value = float(str(raw).strip().replace(",", "."))
        except (TypeError, ValueError, OverflowError):
            value = float(RECORD_FILTER_DEFAULTS[key])
        if not math.isfinite(value):
            value = float(RECORD_FILTER_DEFAULTS[key])
        value = max(float(lo), min(float(hi), value))
        out[key] = round(value, 4)
    raw_confirm = merged.get("confirm_percent", RECORD_FILTER_DEFAULTS["confirm_percent"])
    try:
        if isinstance(raw_confirm, bool):
            raise ValueError("bool is not a number")
        if isinstance(raw_confirm, (int, float)):
            confirm_value = float(raw_confirm)
        else:
            confirm_value = float(str(raw_confirm).strip().replace(",", "."))
        confirm = int(round(confirm_value)) if math.isfinite(confirm_value) else 33
    except (TypeError, ValueError, OverflowError):
        confirm = 33
    lo_c, hi_c = _RF_RANGES["confirm_percent"]
    out["confirm_percent"] = int(max(lo_c, min(hi_c, confirm)))
    return {key: out[key] for key in RECORD_FILTER_DEFAULTS}


class _PresetItem:
    __slots__ = ("kind", "key", "label", "filter")

    def __init__(self, kind: str, key: str, label: str, filter_dict: dict) -> None:
        self.kind = kind          # "builtin" | "custom"
        self.key = key
        self.label = label
        self.filter = filter_dict


class _Field:
    __slots__ = ("label", "entry", "min", "max", "is_int")

    def __init__(self, label: str, entry: QLineEdit, lo: float, hi: float, is_int: bool = False) -> None:
        self.label = label
        self.entry = entry
        self.min = lo
        self.max = hi
        self.is_int = is_int


class _FlowLayout(QLayout):
    """Minimal wrapping layout (Qt's classic FlowLayout) for preset chips."""

    def __init__(self, parent: QWidget | None = None, h_spacing: int = 6, v_spacing: int = 4) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._h_space = int(h_spacing)
        self._v_space = int(v_spacing)
        self.setContentsMargins(0, 4, 0, 4)

    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802 (Qt API)
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:  # noqa: N802
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, int(width), 0), True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(margins.left() + margins.right(), margins.top() + margins.bottom())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(margins.left(), margins.top(), -margins.right(), -margins.bottom())
        x = effective.x()
        y = effective.y()
        line_height = 0
        for item in self._items:
            widget = item.widget()
            if widget is not None and widget.isHidden():
                continue
            hint = item.sizeHint()
            width = hint.width()
            height = hint.height()
            next_x = x + width + self._h_space
            if next_x - self._h_space > effective.right() + 1 and line_height > 0:
                x = effective.x()
                y = y + line_height + self._v_space
                next_x = x + width + self._h_space
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, height)
        return y + line_height - rect.y() + margins.bottom()


class RecordFilterDialog(QDialog):
    """Editor for the recording filter ("Фільтр запису").

    ``on_apply(filter_dict)`` is called by "Застосувати" with all 16 filter
    keys; the dialog closes on success.  ``on_save_preset(name, filter_dict)``
    and ``on_delete_preset(name)`` are called by the preset buttons; the local
    preset list is updated immediately after the callbacks return.
    """

    TITLE = "Фільтр запису"
    INTRO = (
        "Що вважати сигналом і записувати. Більші пороги — суворіше: менше хибних записів, "
        "але можна пропустити слабкий сигнал. Зміни діють одразу після «Застосувати» "
        "(для нових перевірок каналів)."
    )
    ENTRY_WIDTH = 68

    def __init__(
        self,
        parent,
        filter_data: dict,
        builtins: dict[str, dict],
        presets: dict[str, dict],
        on_apply: Callable[[dict], None],
        on_save_preset: Callable[[str, dict], None],
        on_delete_preset: Callable[[str], None],
    ) -> None:
        super().__init__(parent)
        self._on_apply = on_apply
        self._on_save_preset = on_save_preset
        self._on_delete_preset = on_delete_preset

        self._initial = _normalize_record_filter(filter_data)
        self._builtins: dict[str, dict] = {}
        for key, value in (builtins or {}).items():
            if isinstance(value, dict):
                self._builtins[str(key)] = _normalize_record_filter(value)
        self._presets: dict[str, dict] = {}
        for key, value in (presets or {}).items():
            if not isinstance(value, dict):
                continue
            name = str(key).strip()[:40]
            if name:
                self._presets[name] = _normalize_record_filter(value)

        self._fields: dict[str, _Field] = {}
        self._preset_items: list[_PresetItem] = []
        self._preset_buttons: list[tuple[QPushButton, _PresetItem]] = []
        self._selected_preset: _PresetItem | None = None
        self._modified = False
        self._loading = False

        self.applied_filter: dict | None = None
        self.applied = False

        self.setWindowTitle(self.TITLE)
        self.setModal(True)
        self._chrome = _setup_themed_dialog(self, self.TITLE)
        self.resize(780, 700)
        self.setMinimumSize(720, 560)

        self._build_ui()

        # Initial state: load filter, build presets, select matching preset.
        self._load_filter(self._initial)
        self._rebuild_presets()
        self._select_matching_preset()

    # ------------------------------------------------------------ properties
    @property
    def latest_presets(self) -> dict[str, dict]:
        """Current custom presets (name -> filter copy)."""
        return {name: dict(value) for name, value in self._presets.items()}

    # --------------------------------------------------------------- layout
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._chrome)

        # ---- scrollable body ---------------------------------------------
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)

        body = QWidget()
        body.setObjectName("recordFilterBody")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(14, 10, 14, 6)
        body_layout.setSpacing(0)

        intro = _make_label(self.INTRO, wrap=True)
        intro.setStyleSheet(f"color: {MUTED}; font-size: 12px;")
        intro.setContentsMargins(0, 0, 0, 8)
        body_layout.addWidget(intro)

        body_layout.addWidget(self._build_presets_card())

        columns = QHBoxLayout()
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(14)

        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(0)
        left.addWidget(self._build_voice_card())
        left.addWidget(self._build_tone_card())
        left.addWidget(self._build_general_card())
        left.addStretch(1)

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        right.addWidget(self._build_weak_card())
        right.addStretch(1)

        columns.addLayout(left, 1)
        columns.addLayout(right, 1)
        body_layout.addLayout(columns)
        body_layout.addStretch(1)

        scroll.setWidget(body)
        root.addWidget(scroll, 1)

        # ---- bottom bar ---------------------------------------------------
        bottom = QWidget()
        bottom_layout = QHBoxLayout(bottom)
        bottom_layout.setContentsMargins(14, 4, 14, 12)
        bottom_layout.setSpacing(8)

        self._status = QLabel("")
        self._status.setWordWrap(True)
        self._status.setMinimumWidth(0)
        self._status.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._status.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        bottom_layout.addWidget(self._status, 1)

        reset_btn = _make_button("Скинути зміни")
        reset_btn.clicked.connect(lambda _checked=False: self._reset_changes())
        bottom_layout.addWidget(reset_btn)

        apply_btn = _make_button("Застосувати", primary=True)
        apply_btn.setMinimumWidth(130)
        apply_btn.clicked.connect(lambda _checked=False: self._apply_clicked())
        bottom_layout.addWidget(apply_btn)

        close_btn = _make_button("Закрити")
        close_btn.clicked.connect(lambda _checked=False: self.reject())
        bottom_layout.addWidget(close_btn)

        root.addWidget(bottom)

    def _build_presets_card(self) -> QFrame:
        card = _make_card()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(2)

        layout.addWidget(_make_label("Набори (пресети)", section=True))

        self._preset_flow = _FlowLayout(h_spacing=6, v_spacing=4)
        layout.addLayout(self._preset_flow)

        self._state_label = _make_label("", hint=True)
        self._state_label.setMinimumWidth(0)
        self._state_label.setContentsMargins(4, 0, 4, 0)
        layout.addWidget(self._state_label)

        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 2, 0, 0)
        name_row.setSpacing(8)

        name_label = _make_label("Своя назва:", hint=True)
        name_row.addWidget(name_label)

        self._name_entry = QLineEdit()
        self._name_entry.setPlaceholderText("Назва власного набору (до 40 символів)")
        self._name_entry.setToolTip("Назва власного набору (до 40 символів)")
        self._name_entry.setFixedWidth(260)
        self._name_entry.returnPressed.connect(self._save_preset)
        name_row.addWidget(self._name_entry)

        self._save_preset_btn = _make_button("Зберегти як свій")
        self._save_preset_btn.clicked.connect(lambda _checked=False: self._save_preset())
        name_row.addWidget(self._save_preset_btn)

        self._delete_btn = _make_button("Видалити", danger=True)
        self._delete_btn.clicked.connect(lambda _checked=False: self._delete_preset())
        name_row.addWidget(self._delete_btn)
        name_row.addStretch(1)

        layout.addLayout(name_row)
        return card

    def _make_fields_host(self) -> tuple[QWidget, QVBoxLayout]:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(0)
        return host, layout

    def _add_param_row(
        self,
        stack: QVBoxLayout,
        key: str,
        label: str,
        help_text: str,
        lo: float,
        hi: float,
        is_int: bool = False,
    ) -> None:
        """Add one parameter: label + right-aligned entry on top, help below."""
        tip = f"{label}: від {_fmt_num(lo)} до {_fmt_num(hi)}. {help_text}"

        row = QWidget()
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(0, 5, 0, 0)
        row_layout.setSpacing(1)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(8)

        lbl = QLabel(label)
        lbl.setMinimumWidth(0)
        lbl.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lbl.setToolTip(tip)
        top.addWidget(lbl, 1)

        entry = QLineEdit()
        entry.setAlignment(Qt.AlignmentFlag.AlignRight)
        entry.setFixedWidth(self.ENTRY_WIDTH)
        entry.setToolTip(tip)
        entry.textChanged.connect(self._on_entry_changed)
        top.addWidget(entry)
        row_layout.addLayout(top)

        help_label = QLabel(help_text)
        help_label.setProperty("hint", True)
        help_label.setWordWrap(True)
        help_label.setMinimumWidth(0)
        help_label.setToolTip(tip)
        row_layout.addWidget(help_label)

        stack.addWidget(row)
        self._fields[key] = _Field(label, entry, float(lo), float(hi), bool(is_int))

    @staticmethod
    def _make_card_shell() -> tuple[QFrame, QVBoxLayout]:
        card = _make_card()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(2)
        return card, layout

    def _make_section(
        self,
        toggle: QCheckBox,
        title: str,
        hint_text: str,
        fields_widget: QWidget,
    ) -> QFrame:
        card, layout = self._make_card_shell()
        toggle.setText(title)
        toggle.setStyleSheet("font-weight: 700;")
        toggle.toggled.connect(self._on_toggle)
        layout.addWidget(toggle)

        hint_row = QWidget()
        hint_layout = QHBoxLayout(hint_row)
        hint_layout.setContentsMargins(22, 2, 0, 0)
        hint_layout.setSpacing(0)
        hint_layout.addWidget(_make_label(hint_text, hint=True, wrap=True), 1)
        layout.addWidget(hint_row)

        layout.addWidget(fields_widget)
        return card

    def _make_titled_section(self, title: str, hint_text: str, fields_widget: QWidget) -> QFrame:
        card, layout = self._make_card_shell()
        layout.addWidget(_make_label(title, section=True))
        hint = _make_label(hint_text, hint=True, wrap=True)
        layout.addWidget(hint)
        layout.addWidget(fields_widget)
        return card

    def _build_voice_card(self) -> QFrame:
        host, stack = self._make_fields_host()
        self._add_param_row(
            stack, "voice_std_db", "Глибина модуляції, дБ",
            "наскільки має «гуляти» гучність; більше — суворіше", 0.5, 12.0,
        )
        self._add_param_row(
            stack, "voice_jitter_db", "Дрижання гучності, дБ",
            "швидкі стрибки гучності між 20-мс кадрами; більше — суворіше", 0.2, 10.0,
        )
        self._add_param_row(
            stack, "voice_window_ms", "Вікно аналізу, мс",
            "скільки мс історії гучності враховувати (100–1500)", 100.0, 1500.0,
        )
        self._voice_check = QCheckBox()
        card = self._make_section(
            self._voice_check,
            "Записувати голос / музику (чіткий сигнал)",
            "Модуляція гучності в такт складам — сильні та середні станції.",
            host,
        )
        card.setContentsMargins(0, 0, 0, 8)
        return card

    def _build_tone_card(self) -> QFrame:
        host, stack = self._make_fields_host()
        self._add_param_row(
            stack, "tone_purity", "Частка енергії в піку",
            "мінімум енергії в одній лінії (0.5–0.999); ближче до 1 — суворіше", 0.5, 0.999,
        )
        self._add_param_row(
            stack, "tone_flatness", "Спектральна плоскість",
            "максимум «розмазаності» спектру (0.001–0.3); менше — суворіше", 0.001, 0.3,
        )
        self._tone_check = QCheckBox()
        card = self._make_section(
            self._tone_check,
            "Записувати тон / несучу (CW, бекон, тест-тон)",
            "Майже чиста синусоїда: несуча, морзянка, тестовий тон.",
            host,
        )
        card.setContentsMargins(0, 0, 0, 8)
        return card

    def _build_general_card(self) -> QFrame:
        host, stack = self._make_fields_host()
        self._add_param_row(
            stack, "confirm_percent", "Частка блоків, %",
            "скільки блоків мають бути сигналом (33 % ≈ 1/3); більше — суворіше",
            10.0, 90.0, is_int=True,
        )
        card = self._make_titled_section(
            "Загальне",
            "Спільне для всіх типів: коли починати запис і коли його продовжувати.",
            host,
        )
        card.setContentsMargins(0, 0, 0, 8)
        return card

    def _build_weak_card(self) -> QFrame:
        host, stack = self._make_fields_host()
        self._add_param_row(
            stack, "weak_min_corr", "Поріг кореляції",
            "середня синхронність обвідних підсмуг 300–3600 Гц; більше — суворіше", 0.0, 0.95,
        )
        self._add_param_row(
            stack, "weak_min_share", "Частка пар",
            "яка частка пар підсмуг має кореляцію ≥ 0.15; більше — суворіше", 0.0, 1.0,
        )
        self._add_param_row(
            stack, "weak_window_ms", "Вікно аналізу, мс",
            "довжина вікна спостереження (300–2000)", 300.0, 2000.0,
        )
        self._add_param_row(
            stack, "weak_max_peak", "Макс. домінування лінії",
            "якщо одна вузька лінія займає більшу частку — не рахувати голосом", 0.02, 1.0,
        )
        self._add_param_row(
            stack, "weak_min_std_db", "Залишкова модуляція, дБ",
            "мінімальна глибина модуляції підсмуг; більше — суворіше", 0.0, 8.0,
        )
        self._add_param_row(
            stack, "weak_wait_ms", "Макс. очікування, мс",
            "скільки чекати підтвердження (більше — чутливіше, але повільніше сканування)",
            300.0, 5000.0,
        )
        self._add_param_row(
            stack, "weak_min_level_dbfs", "Мін. рівень звуку, dBFS",
            "0 — без ліміту; напр. −30 не записує тихі канали зі слабким сигналом", -80.0, 0.0,
        )
        self._weak_check = QCheckBox()
        card = self._make_section(
            self._weak_check,
            "Записувати слабкий голос у шумі",
            "Голос тоне в статиці, але підсмуги 300–3600 Гц модулюються разом (як на 91.5 МГц). "
            "Найчутливіший детектор — і головне джерело хибних записів на порожніх каналах.",
            host,
        )
        card.setContentsMargins(0, 0, 0, 8)
        return card

    # ------------------------------------------------------------ presets UI
    @staticmethod
    def _builtin_label(key: str) -> str:
        return _RF_BUILTIN_LABELS.get(key, key)

    def _clear_preset_flow(self) -> None:
        while self._preset_flow.count():
            item = self._preset_flow.takeAt(0)
            if item is None:
                break
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()

    def _rebuild_presets(self) -> None:
        self._preset_items = []
        self._preset_buttons = []
        for key in ("weak_am", "sensitive", "balanced", "strict"):
            filter_value = self._builtins.get(key)
            if filter_value is not None:
                self._preset_items.append(
                    _PresetItem("builtin", key, self._builtin_label(key),
                                _normalize_record_filter(filter_value))
                )
        for key in sorted(self._presets.keys(), key=lambda name: name.casefold()):
            self._preset_items.append(
                _PresetItem("custom", key, key, _normalize_record_filter(self._presets[key]))
            )

        self._clear_preset_flow()
        for item in self._preset_items:
            btn = _make_button(item.label, tooltip=item.label)
            btn.setProperty("preset", True)
            btn.setAutoDefault(False)
            btn.clicked.connect(lambda _checked=False, it=item: self._select_preset(it, True))
            self._preset_flow.addWidget(btn)
            self._preset_buttons.append((btn, item))
        self._preset_flow.invalidate()
        self._update_preset_buttons()

    def _update_preset_buttons(self) -> None:
        for btn, item in self._preset_buttons:
            selected = item is self._selected_preset
            btn.setProperty("selected", bool(selected))
            btn.setStyleSheet(_PRESET_SELECTED_QSS if selected else "")

    def _update_state_label(self) -> None:
        name = self._selected_preset.label if self._selected_preset is not None else "Свій набір"
        text = f"{name} — змінено (ще не збережено)" if self._modified else name
        self._state_label.setText(text)
        self._state_label.setToolTip(text)
        is_custom = self._selected_preset is not None and self._selected_preset.kind == "custom"
        self._delete_btn.setEnabled(is_custom)

    def _select_preset(self, item: _PresetItem, load_values: bool) -> None:
        self._selected_preset = item
        if load_values:
            self._load_filter(item.filter)
            self._modified = False
        self._update_preset_buttons()
        self._update_state_label()

    def _select_matching_preset(self) -> None:
        self._selected_preset = None
        for item in self._preset_items:
            if self._filters_equal(item.filter, self._initial):
                self._selected_preset = item
                break
        self._modified = self._selected_preset is None
        self._update_preset_buttons()
        self._update_state_label()

    @staticmethod
    def _filters_equal(a: dict, b: dict) -> bool:
        def near(x, y) -> bool:
            return abs(float(x) - float(y)) < 1e-4

        for key in _RF_BOOL_KEYS:
            if bool(a.get(key)) != bool(b.get(key)):
                return False
        for key in _RF_FLOAT_KEYS:
            if not near(a.get(key, 0.0), b.get(key, 0.0)):
                return False
        return int(a.get("confirm_percent", 0)) == int(b.get("confirm_percent", 0))

    # --------------------------------------------------------- load / read
    def _load_filter(self, filter_dict: dict) -> None:
        f = _normalize_record_filter(filter_dict)
        previous = self._loading
        self._loading = True
        try:
            self._voice_check.setChecked(bool(f["voice_enabled"]))
            self._weak_check.setChecked(bool(f["weak_enabled"]))
            self._tone_check.setChecked(bool(f["tone_enabled"]))
            for key in _RF_READ_ORDER:
                self._fields[key].entry.setText(_fmt_num(f[key]))
        finally:
            self._loading = previous

    def _try_field(self, key: str) -> float | None:
        field = self._fields[key]
        text = (field.entry.text() or "").strip().replace(",", ".")
        try:
            value = float(text)
        except ValueError:
            value = float("nan")
        if not text or not math.isfinite(value):
            self._show_error(f"«{field.label}»: введи число")
            field.entry.setFocus(Qt.FocusReason.OtherFocusReason)
            field.entry.selectAll()
            return None
        if value < field.min - 1e-9 or value > field.max + 1e-9:
            self._show_error(
                f"«{field.label}»: допустимо від {_fmt_num(field.min)} до {_fmt_num(field.max)}"
            )
            field.entry.setFocus(Qt.FocusReason.OtherFocusReason)
            field.entry.selectAll()
            return None
        return value

    def _read_filter(self) -> dict | None:
        values: dict[str, float] = {}
        for key in _RF_READ_ORDER:
            value = self._try_field(key)
            if value is None:
                return None
            values[key] = value
        raw = {
            "voice_enabled": bool(self._voice_check.isChecked()),
            "weak_enabled": bool(self._weak_check.isChecked()),
            "tone_enabled": bool(self._tone_check.isChecked()),
        }
        for key in _RF_FLOAT_KEYS:
            raw[key] = values[key]
        raw["confirm_percent"] = values["confirm_percent"]
        return _normalize_record_filter(raw)

    # -------------------------------------------------------------- events
    def _on_toggle(self, _checked: bool = False) -> None:
        self._on_any_edited()

    def _on_entry_changed(self, _text: str = "") -> None:
        self._on_any_edited()

    def _on_any_edited(self) -> None:
        if self._loading:
            return
        self._modified = True
        self._update_state_label()

    # ------------------------------------------------------------- status
    def _set_status(self, text: str, color: str | None) -> None:
        self._status.setStyleSheet(f"color: {color};" if color else "")
        self._status.setText(text)

    def _show_error(self, message: str) -> None:
        self._set_status(message, DANGER)

    def _show_ok(self, message: str) -> None:
        self._set_status(message, ACCENT)

    def _clear_status(self) -> None:
        self._set_status("", None)

    # ------------------------------------------------------------ actions
    def _reset_changes(self) -> None:
        self._load_filter(self._initial)
        self._modified = False
        self._select_matching_preset()
        self._clear_status()

    def _apply_clicked(self) -> None:
        filter_dict = self._read_filter()
        if filter_dict is None:
            return
        try:
            self._on_apply(dict(filter_dict))
        except Exception as exc:  # noqa: BLE001
            self._show_error(f"Не вдалося застосувати: {exc}")
            return
        self.applied_filter = filter_dict
        self.applied = True
        self.accept()

    def _save_preset(self) -> None:
        name = (self._name_entry.text() or "").strip()
        if not name:
            self._show_error("Вкажи назву свого набору")
            self._name_entry.setFocus(Qt.FocusReason.OtherFocusReason)
            return
        if len(name) > 40:
            name = name[:40]
        if name in _RF_RESERVED_NAMES:
            self._show_error("Ця назва зарезервована для вбудованого набору — вибери іншу")
            self._name_entry.setFocus(Qt.FocusReason.OtherFocusReason)
            return
        filter_dict = self._read_filter()
        if filter_dict is None:
            return
        try:
            self._on_save_preset(name, dict(filter_dict))
        except Exception as exc:  # noqa: BLE001
            self._show_error(f"Не вдалося зберегти набір: {exc}")
            return
        self._presets[name] = _normalize_record_filter(filter_dict)
        self._selected_preset = None
        self._modified = False
        self._rebuild_presets()
        item = next(
            (p for p in self._preset_items if p.kind == "custom" and p.key == name), None
        )
        if item is not None:
            self._select_preset(item, load_values=False)
        self._update_state_label()
        self._name_entry.setText("")
        self._show_ok(f"Набір «{name}» збережено. Щоб він діяв, натисни «Застосувати».")

    def _delete_preset(self) -> None:
        if self._selected_preset is None or self._selected_preset.kind != "custom":
            return
        name = self._selected_preset.key
        try:
            self._on_delete_preset(name)
        except Exception as exc:  # noqa: BLE001
            self._show_error(f"Не вдалося видалити набір: {exc}")
            return
        self._presets.pop(name, None)
        self._selected_preset = None
        self._rebuild_presets()
        fallback = next(
            (p for p in self._preset_items if p.kind == "builtin" and p.key == "balanced"), None
        )
        if fallback is None and self._preset_items:
            fallback = self._preset_items[0]
        if fallback is not None:
            self._select_preset(fallback, load_values=True)
        else:
            self._update_state_label()
        self._show_ok(f"Набір «{name}» видалено")


# ===========================================================================
# 3) TaskManagerWindow
# ===========================================================================
# Fixed column widths (total incl. padding, like WPF GridView columns).
_IDX_PID = 0
_IDX_NAME = 1
_IDX_CPU = 2
_IDX_MEM = 3
_IDX_DISK = 4
_IDX_NET = 5
_PROC_COLUMNS = (
    ("PID", 58, False),
    ("Процес", 120, True),
    ("ЦП %", 58, False),
    ("Пам'ять", 140, False),
    ("Диск", 165, False),
    ("Мережа", 175, False),
)
_NET_HINT = "Мережа процесу вимірюється лише для SDR Scan Server; для інших процесів — «—»"
_ANDROID_NOTE = "Android показує лише процеси застосунку"
_FOOTER_BASE = _NET_HINT + ". Натисніть на заголовок стовпця, щоб змінити сортування."
_FOOTER_ANDROID = (
    _NET_HINT + ". " + _ANDROID_NOTE + ". Натисніть на заголовок стовпця, щоб змінити сортування."
)
_STATUS_TIP = "GET /api/system · опитування кожні 1.5 с"
_STATUS_TIP_RETRY = "GET /api/system · повторна спроба кожні 1.5 с"

_TABLE_QSS = f"""
QTableWidget {{
    background-color: transparent;
    border: none;
    outline: none;
    gridline-color: #1f2d3d;
    alternate-background-color: #131c26;
    color: {TEXT};
    selection-background-color: #1c3350;
    selection-color: #f2f6fa;
}}
QTableWidget::item {{ padding: 3px 6px; border: none; }}
QTableWidget::item:hover {{ background-color: #182434; }}
QTableWidget::item:selected {{ background-color: #1c3350; color: #f2f6fa; }}
QHeaderView {{ background-color: {CARD}; border: none; }}
QHeaderView::section {{
    background-color: {CARD};
    color: {MUTED};
    border: none;
    border-bottom: 1px solid #24313f;
    padding: 4px 6px;
    font-size: 11px;
}}
QHeaderView::section:hover {{ color: {TEXT}; background-color: #1b2532; }}
QTableCornerButton::section {{ background-color: {CARD}; border: none; }}
"""


def _format_os(os_name: str) -> str:
    value = (os_name or "").strip()
    if not value:
        return "—"
    low = value.lower()
    if low == "windows":
        return "Windows"
    if low == "linux":
        return "Linux"
    if low == "android":
        return "Android"
    return value


def _format_bytes(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "0 МБ"
    gb = num_bytes / 1073741824.0
    if gb >= 1.0:
        return f"{gb:.2f} ГБ"
    return f"{num_bytes / 1048576.0:.1f} МБ"


class _ProcessRow:
    """Plain data holder for one server process (persisted across polls)."""

    __slots__ = (
        "pid", "name", "cpu_percent", "mem_bytes", "mem_percent",
        "disk_read_mbps", "disk_write_mbps", "net_rx_mbps", "net_tx_mbps",
    )

    def __init__(self, pid: int) -> None:
        self.pid = int(pid)
        self.name = "—"
        self.cpu_percent = 0.0
        self.mem_bytes = 0
        self.mem_percent = 0.0
        self.disk_read_mbps = 0.0
        self.disk_write_mbps = 0.0
        self.net_rx_mbps: float | None = None
        self.net_tx_mbps: float | None = None

    @property
    def net_total(self) -> float | None:
        if self.net_rx_mbps is None and self.net_tx_mbps is None:
            return None
        return float(self.net_rx_mbps or 0.0) + float(self.net_tx_mbps or 0.0)

    def update_from(self, info: dict) -> None:
        self.name = _clean_text(info.get("name")) or "—"
        self.cpu_percent = _coerce_num(info.get("cpu_percent"))
        self.mem_bytes = max(0, _coerce_int(info.get("mem_bytes")))
        self.mem_percent = _coerce_num(info.get("mem_percent"))
        self.disk_read_mbps = _coerce_num(info.get("disk_read_mbps"))
        self.disk_write_mbps = _coerce_num(info.get("disk_write_mbps"))
        self.net_rx_mbps = _opt_num(info.get("net_rx_mbps"))
        self.net_tx_mbps = _opt_num(info.get("net_tx_mbps"))


class TaskManagerWindow(QDialog):
    """Non-modal server task manager polling ``GET {base_url}/api/system``.

    Polling starts when the window is first shown, repeats every 1.5 s through
    a QTimer and fetches JSON with QNetworkAccessManager (4 s timeout, never
    blocks the UI thread).  Closing the window hides it (delete-on-close is
    disabled) and stops polling; showing the same instance again restarts it,
    so a parent can simply call ``show(); raise_(); activateWindow()``.
    """

    TITLE = "Диспетчер задач сервера"
    POLL_INTERVAL_MS = 1500
    HTTP_TIMEOUT_S = 4.0

    def __init__(self, parent, base_url: str) -> None:
        super().__init__(parent)
        self._base_url = self._normalize_base_url(base_url)

        # Window behaviour: non-modal, keeps its instance when closed.
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, False)
        self.setModal(False)
        self._chrome = _setup_themed_dialog(self, self.TITLE, resizable=True)
        self.setWindowTitle(self.TITLE)
        self.resize(980, 620)
        self.setMinimumSize(760, 500)

        # Polling state.
        self._polling = False
        self._in_flight = False
        self._generation = 0
        self._has_snapshot = False
        self._last_success = ""
        self._active_reply: QNetworkReply | None = None

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(self.POLL_INTERVAL_MS)
        self._poll_timer.timeout.connect(self._poll_tick)

        self._http_timeout = QTimer(self)
        self._http_timeout.setSingleShot(True)
        self._http_timeout.setInterval(int(self.HTTP_TIMEOUT_S * 1000))
        self._http_timeout.timeout.connect(self._on_http_timeout)

        self._nam = QNetworkAccessManager(self)

        # Data state.
        self._rows_by_pid: dict[int, _ProcessRow] = {}
        self._ordered_pids: list[int] = []
        self._sort_column = _IDX_CPU
        self._sort_desc = True
        self._os_name = ""

        self._build_ui()

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _normalize_base_url(base_url: str | None) -> str:
        url = str(base_url or "").strip().rstrip("/")
        if url and not url.lower().startswith("http"):
            url = "http://" + url
        return url

    # ---------------------------------------------------------------- layout
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._chrome)
        body = QVBoxLayout()
        body.setContentsMargins(14, 12, 14, 12)
        body.setSpacing(0)
        root.addLayout(body, 1)

        body.addWidget(self._build_summary_card())
        body.addSpacing(10)
        body.addWidget(self._build_table_card(), 1)

        footer_row = QWidget()
        footer_layout = QHBoxLayout(footer_row)
        footer_layout.setContentsMargins(2, 8, 2, 0)
        footer_layout.setSpacing(0)
        self._footer_label = _make_label(_FOOTER_BASE, hint=True, wrap=True)
        self._footer_label.setMinimumWidth(0)
        footer_layout.addWidget(self._footer_label, 1)
        grip = QSizeGrip(footer_row)
        grip.setFixedSize(16, 16)
        footer_layout.addWidget(
            grip, 0, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight
        )
        body.addWidget(footer_row)

    def _build_summary_card(self) -> QFrame:
        card = _make_card()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(0)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(12)

        host_stack = QVBoxLayout()
        host_stack.setContentsMargins(0, 0, 0, 0)
        host_stack.setSpacing(2)

        self._host_label = QLabel("Сервер")
        self._host_label.setStyleSheet(f"font-size: 16px; font-weight: 700; color: {TEXT};")
        _elide_free_label(self._host_label)
        host_stack.addWidget(self._host_label)

        self._meta_label = _make_label("ОС: — · Ядра: — · Процесів: —", hint=True, wrap=True)
        self._meta_label.setMinimumWidth(0)
        host_stack.addWidget(self._meta_label)

        head.addLayout(host_stack, 1)

        self._status_label = QLabel("завантаження…")
        self._status_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._status_label.setStyleSheet(f"color: {MUTED}; font-size: 11px;")
        self._status_label.setToolTip(_STATUS_TIP)
        self._status_label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        head.addWidget(self._status_label, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(head)

        tiles = QHBoxLayout()
        tiles.setContentsMargins(0, 10, 0, 0)
        tiles.setSpacing(8)

        self._cpu_value = QLabel("—")
        self._cpu_bar = self._make_bar()
        tiles.addWidget(self._make_tile("ЦП", self._cpu_value, self._cpu_bar), 1)

        self._ram_value = QLabel("—")
        self._ram_bar = self._make_bar()
        tiles.addWidget(self._make_tile("Пам'ять", self._ram_value, self._ram_bar), 1)

        self._net_value = QLabel("↓ — · ↑ —")
        tiles.addWidget(self._make_tile("Мережа сервера, Мбіт/с", self._net_value, None), 1)

        self._disk_value = QLabel("Чит. — · Зап. —")
        tiles.addWidget(self._make_tile("Диск сервера, МБ/с", self._disk_value, None), 1)

        layout.addLayout(tiles)
        return card

    @staticmethod
    def _make_bar() -> QProgressBar:
        bar = QProgressBar()
        bar.setRange(0, 1000)
        bar.setValue(0)
        bar.setTextVisible(False)
        bar.setFixedHeight(6)
        bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        return bar

    @staticmethod
    def _make_tile(title: str, value_label: QLabel, bar: QProgressBar | None) -> QFrame:
        tile = _make_card(panel=True)
        layout = QVBoxLayout(tile)
        layout.setContentsMargins(10, 8, 10, 9)
        layout.setSpacing(2)

        title_label = _make_label(title, section=True)
        _elide_free_label(title_label)
        title_label.setToolTip(title)
        layout.addWidget(title_label)

        value_label.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {TEXT};")
        _elide_free_label(value_label)
        layout.addWidget(value_label)

        if bar is not None:
            layout.addSpacing(5)
            layout.addWidget(bar)
        return tile

    def _build_table_card(self) -> QFrame:
        card = _make_card()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(0)

        self._table = QTableWidget(0, len(_PROC_COLUMNS))
        self._table.setHorizontalHeaderLabels([col[0] for col in _PROC_COLUMNS])
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(26)
        self._table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        self._table.setShowGrid(False)
        self._table.setAlternatingRowColors(False)
        self._table.setWordWrap(False)
        self._table.setCornerButtonEnabled(False)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSortingEnabled(False)
        self._table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._table.setStyleSheet(_TABLE_QSS)
        self._table.setMinimumHeight(120)

        header = self._table.horizontalHeader()
        header.setSectionsClickable(True)
        header.setHighlightSections(False)
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(36)
        header.setFixedHeight(30)
        header.setSortIndicatorShown(True)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(_IDX_NAME, QHeaderView.ResizeMode.Stretch)
        for col, (_title, width, _expand) in enumerate(_PROC_COLUMNS):
            if col != _IDX_NAME:
                self._table.setColumnWidth(col, int(width))
        header.sectionClicked.connect(self._on_header_clicked)
        header.setToolTip("Натисніть на заголовок стовпця, щоб змінити сортування")

        self._table_effect = QGraphicsOpacityEffect(self._table)
        self._table_effect.setOpacity(0.55)
        self._table_effect.setEnabled(False)
        self._table.setGraphicsEffect(self._table_effect)

        self._empty_label = QLabel("Завантаження даних сервера…")
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.setWordWrap(True)
        self._empty_label.setStyleSheet(f"color: {MUTED}; font-size: 12px; background: transparent;")
        self._empty_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._stack = QStackedLayout()
        self._stack.setContentsMargins(0, 0, 0, 0)
        self._stack.setStackingMode(QStackedLayout.StackingMode.StackAll)
        self._stack.addWidget(self._table)
        self._stack.addWidget(self._empty_label)
        layout.addLayout(self._stack, 1)

        self._empty_label.setVisible(True)
        self._table.setVisible(False)

        self._update_header_labels()
        return card

    # -------------------------------------------------------------- events
    def showEvent(self, event) -> None:  # noqa: N802 (Qt API)
        super().showEvent(event)
        if self._polling:
            return
        self._polling = True
        if not self._has_snapshot:
            self._empty_label.setText("Завантаження даних сервера…")
            self._empty_label.setVisible(True)
        self._poll_timer.start()
        self._kick_fetch()

    def hideEvent(self, event) -> None:  # noqa: N802 (Qt API)
        self._stop_polling()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt API)
        # Keep the instance alive (no WA_DeleteOnClose): QDialog.closeEvent()
        # rejects/hides it; showing the same window again restarts polling.
        self._stop_polling()
        super().closeEvent(event)

    # ------------------------------------------------------------ polling
    def _poll_tick(self) -> None:
        if not self._polling:
            return
        self._kick_fetch()

    def _kick_fetch(self) -> None:
        if not self._polling or self._in_flight:
            return
        if not self._base_url:
            self._apply_error()
            return
        try:
            request = QNetworkRequest(QUrl(f"{self._base_url}/api/system"))
            request.setRawHeader(b"Accept", b"application/json")
            try:
                request.setTransferTimeout(int(self.HTTP_TIMEOUT_S * 1000))
            except Exception:  # noqa: BLE001 (older Qt without transfer timeout)
                pass
            reply = self._nam.get(request)
        except Exception:  # noqa: BLE001
            self._in_flight = False
            self._apply_error()
            return
        self._in_flight = True
        generation = self._generation
        self._active_reply = reply
        reply.finished.connect(
            lambda r=reply, g=generation: self._on_reply_finished(r, g)
        )
        self._http_timeout.start()

    def _on_http_timeout(self) -> None:
        reply = self._active_reply
        if reply is None:
            return
        # Clear state first so the finished signal (emitted by abort()) is
        # ignored and the timeout itself reports the failure once.
        self._active_reply = None
        self._in_flight = False
        try:
            reply.abort()
        except Exception:  # noqa: BLE001
            pass
        try:
            reply.deleteLater()
        except Exception:  # noqa: BLE001
            pass
        if self._polling:
            self._apply_error()

    def _on_reply_finished(self, reply: QNetworkReply, generation: int) -> None:
        if generation != self._generation or reply is not self._active_reply:
            try:
                reply.deleteLater()
            except Exception:  # noqa: BLE001
                pass
            return
        self._http_timeout.stop()
        self._active_reply = None
        self._in_flight = False

        snapshot: dict | None = None
        try:
            if reply.error() == QNetworkReply.NetworkError.NoError:
                raw = bytes(reply.readAll())
                data = json.loads(raw.decode("utf-8", errors="replace"))
                if isinstance(data, dict):
                    snapshot = data
        except Exception:  # noqa: BLE001
            snapshot = None
        try:
            reply.deleteLater()
        except Exception:  # noqa: BLE001
            pass

        if not self._polling or generation != self._generation:
            return
        if snapshot is not None:
            try:
                self._apply_snapshot(snapshot)
            except Exception:  # noqa: BLE001
                self._apply_error()
        else:
            self._apply_error()

    def _stop_polling(self) -> None:
        """Stop timers, abort the in-flight request and ignore late results."""
        self._polling = False
        self._generation += 1
        self._in_flight = False
        try:
            self._poll_timer.stop()
            self._http_timeout.stop()
        except Exception:  # noqa: BLE001
            pass
        reply = self._active_reply
        self._active_reply = None
        if reply is not None:
            try:
                reply.abort()
            except Exception:  # noqa: BLE001
                pass
            try:
                reply.deleteLater()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------ snapshot -> UI
    def _set_status(self, text: str, color: str, tooltip: str) -> None:
        self._status_label.setText(text)
        self._status_label.setStyleSheet(f"color: {color}; font-size: 11px;")
        self._status_label.setToolTip(tooltip)

    def _apply_snapshot(self, snapshot: dict) -> None:
        self._has_snapshot = True
        self._last_success = time.strftime("%H:%M:%S")
        self._set_status("оновлено " + self._last_success, MUTED, _STATUS_TIP)
        self._table_effect.setEnabled(False)

        os_raw = snapshot.get("os")
        os_name = os_raw.strip() if isinstance(os_raw, str) else _clean_text(os_raw)
        self._os_name = os_name
        android = os_name.lower() == "android"

        raw_processes = snapshot.get("processes")
        processes = raw_processes if isinstance(raw_processes, list) else []
        count = self._update_processes(processes)

        hostname = _clean_text(snapshot.get("hostname")) or "—"
        self._host_label.setText(hostname)
        self._host_label.setToolTip(hostname)

        meta = (
            f"ОС: {_format_os(os_name)} · Ядра: {_coerce_int(snapshot.get('cpu_count'))} · "
            f"Процесів: {count}"
        )
        if android:
            meta += " · " + _ANDROID_NOTE
        self._meta_label.setText(meta)
        self._footer_label.setText(_FOOTER_ANDROID if android else _FOOTER_BASE)

        cpu_percent = _coerce_num(snapshot.get("cpu_percent"))
        self._cpu_value.setText(f"{cpu_percent:.1f}%")
        self._cpu_value.setToolTip(f"{cpu_percent:.1f}%")
        if cpu_percent >= 90.0:
            cpu_tone = "danger"
        elif cpu_percent >= 75.0:
            cpu_tone = "warn"
        else:
            cpu_tone = "ok"
        self._set_bar(self._cpu_bar, cpu_percent, cpu_tone)

        mem_total = max(0, _coerce_int(snapshot.get("mem_total")))
        mem_used = max(0, _coerce_int(snapshot.get("mem_used")))
        mem_percent = _coerce_num(snapshot.get("mem_percent"))
        if mem_total >= 1073741824:
            used_text = f"{mem_used / 1073741824.0:.2f}"
        else:
            used_text = f"{mem_used / 1048576.0:.1f}"
        ram_text = f"{used_text} / {_format_bytes(mem_total)} · {mem_percent:.1f}%"
        self._ram_value.setText(ram_text)
        self._ram_value.setToolTip(ram_text)
        if mem_percent >= 90.0:
            ram_tone = "danger"
        elif mem_percent >= 80.0:
            ram_tone = "warn"
        else:
            ram_tone = "blue"
        self._set_bar(self._ram_bar, mem_percent, ram_tone)

        net_rx = _coerce_num(snapshot.get("net_rx_mbps"))
        net_tx = _coerce_num(snapshot.get("net_tx_mbps"))
        net_text = f"↓ {net_rx:.2f} · ↑ {net_tx:.2f} Мбіт/с"
        self._net_value.setText(net_text)
        self._net_value.setToolTip(net_text)

        disk_read = _coerce_num(snapshot.get("disk_read_mbps"))
        disk_write = _coerce_num(snapshot.get("disk_write_mbps"))
        disk_text = f"Чит. {disk_read:.2f} · Зап. {disk_write:.2f} МБ/с"
        self._disk_value.setText(disk_text)
        self._disk_value.setToolTip(disk_text)

    def _apply_error(self) -> None:
        stale = self._has_snapshot and bool(self._last_success)
        if stale:
            self._set_status(
                f"Немає звʼязку з сервером · останні дані {self._last_success}",
                DANGER,
                _STATUS_TIP_RETRY,
            )
        else:
            self._set_status("Немає звʼязку з сервером…", DANGER, _STATUS_TIP_RETRY)

        if not stale:
            self._table_effect.setEnabled(False)
            self._table.setVisible(False)
            if not self._base_url:
                self._empty_label.setText(
                    "Немає звʼязку з сервером…\nАдресу сервера не вказано."
                )
            else:
                self._empty_label.setText(
                    "Немає звʼязку з сервером…\n"
                    "Не вдається отримати GET /api/system. Повторна спроба…"
                )
            self._empty_label.setVisible(True)
            return

        # Stale data: keep the last table visible but dimmed.
        if self._table.rowCount() > 0:
            self._table.setVisible(True)
            self._empty_label.setVisible(False)
            self._table_effect.setEnabled(True)

    @staticmethod
    def _set_bar(bar: QProgressBar, percent: float, tone: str) -> None:
        clamped = max(0.0, min(100.0, _coerce_num(percent)))
        bar.setValue(int(round(clamped * 10.0)))
        if bar.property("tone") != tone:
            bar.setProperty("tone", tone)
            color = _BAR_COLORS.get(tone, ACCENT)
            bar.setStyleSheet(
                "QProgressBar::chunk { background-color: "
                f"{color}; border-radius: 3px; }}"
            )

    # -------------------------------------------------- process rows / sort
    def _update_processes(self, processes: list) -> int:
        seen: dict[int, _ProcessRow] = {}
        for info in processes:
            if not isinstance(info, dict):
                continue
            pid = _coerce_int(info.get("pid"), 0)
            if pid in seen:
                continue
            proc = self._rows_by_pid.get(pid)
            if proc is None:
                proc = _ProcessRow(pid)
                self._rows_by_pid[pid] = proc
            proc.update_from(info)
            seen[pid] = proc

        # Drop rows for processes that disappeared.
        for pid in list(self._rows_by_pid.keys()):
            if pid not in seen:
                self._rows_by_pid.pop(pid, None)

        if not seen:
            self._ordered_pids = []
            self._table.clearContents()
            self._table.setRowCount(0)
            self._empty_label.setText("Сервер не повернув жодного процесу.")
            self._empty_label.setVisible(True)
            self._table.setVisible(False)
            return 0

        self._empty_label.setVisible(False)
        self._table.setVisible(True)
        rows = sorted(seen.values(), key=cmp_to_key(self._compare_rows))
        self._render_rows(rows)
        return len(seen)

    def _format_cells(self, proc: _ProcessRow) -> list[tuple[str, str]]:
        """Return ``(text, tooltip)`` for each column of one process row."""
        mem_text = f"{proc.mem_bytes / 1048576.0:.1f} МБ · {proc.mem_percent:.1f}%"
        disk_text = f"R {proc.disk_read_mbps:.2f} · W {proc.disk_write_mbps:.2f} МБ/с"
        if proc.net_rx_mbps is None and proc.net_tx_mbps is None:
            net_text = "—"
        else:
            rx = "—" if proc.net_rx_mbps is None else f"{proc.net_rx_mbps:.2f}"
            tx = "—" if proc.net_tx_mbps is None else f"{proc.net_tx_mbps:.2f}"
            net_text = f"↓ {rx} · ↑ {tx} Мбіт/с"
        return [
            (str(proc.pid), ""),
            (proc.name, proc.name),
            (f"{proc.cpu_percent:.1f}", ""),
            (mem_text, mem_text),
            (disk_text, disk_text),
            (net_text, _NET_HINT),
        ]

    @staticmethod
    def _make_cell(text: str, tooltip: str = "") -> QTableWidgetItem:
        item = QTableWidgetItem(text)
        item.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
        item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        if tooltip:
            item.setToolTip(tooltip)
        return item

    def _fill_row(self, row: int, cells: list[tuple[str, str]], *, update_only: bool) -> None:
        for col, (text, tooltip) in enumerate(cells):
            if update_only:
                item = self._table.item(row, col)
                if item is not None:
                    if item.text() != text:
                        item.setText(text)
                    if tooltip and item.toolTip() != tooltip:
                        item.setToolTip(tooltip)
                    continue
            self._table.setItem(row, col, self._make_cell(text, tooltip))

    def _wanted_selection(self) -> list[int]:
        """PIDs selected/current before a rebuild, current first."""
        wanted: list[int] = []
        try:
            current = self._table.currentRow()
            if 0 <= current < len(self._ordered_pids):
                wanted.append(self._ordered_pids[current])
            rows = sorted({idx.row() for idx in self._table.selectionModel().selectedRows()})
            for row in rows:
                if 0 <= row < len(self._ordered_pids):
                    pid = self._ordered_pids[row]
                    if pid not in wanted:
                        wanted.append(pid)
        except Exception:  # noqa: BLE001
            pass
        return wanted

    def _render_rows(self, rows: list[_ProcessRow]) -> None:
        """Show sorted *rows*, updating items in place when order is unchanged."""
        order = [p.pid for p in rows]
        same_order = (
            order == self._ordered_pids
            and self._table.rowCount() == len(rows)
            and self._table.columnCount() == len(_PROC_COLUMNS)
        )
        if same_order:
            for r, proc in enumerate(rows):
                self._fill_row(r, self._format_cells(proc), update_only=True)
            return

        wanted = self._wanted_selection()
        scroll_bar = self._table.verticalScrollBar()
        scroll_value = int(scroll_bar.value())
        self._table.setUpdatesEnabled(False)
        try:
            self._table.clearContents()
            self._table.setRowCount(len(rows))
            for r, proc in enumerate(rows):
                self._fill_row(r, self._format_cells(proc), update_only=False)
            self._ordered_pids = order
            if wanted:
                row_by_pid = {proc.pid: r for r, proc in enumerate(rows)}
                for pid in wanted:
                    target = row_by_pid.get(pid)
                    if target is not None:
                        self._table.selectRow(target)
                        break
        finally:
            self._table.setUpdatesEnabled(True)
        if scroll_value > 0:
            QTimer.singleShot(0, lambda value=scroll_value: self._restore_scroll(value))

    def _restore_scroll(self, value: int) -> None:
        try:
            bar = self._table.verticalScrollBar()
            bar.setValue(min(int(value), int(bar.maximum())))
        except Exception:  # noqa: BLE001
            pass

    def _compare_rows(self, a: _ProcessRow, b: _ProcessRow) -> int:
        col = self._sort_column
        desc = self._sort_desc
        if col == _IDX_NET:
            a_net = a.net_total
            b_net = b.net_total
            if a_net is None and b_net is None:
                c = 0
            elif a_net is None:
                return 1           # null network always last
            elif b_net is None:
                return -1
            elif desc:
                c = _cmp(b_net, a_net)
            else:
                c = _cmp(a_net, b_net)
        else:
            if col == _IDX_PID:
                c = _cmp(a.pid, b.pid)
            elif col == _IDX_NAME:
                c = _cmp(a.name.casefold(), b.name.casefold())
            elif col == _IDX_CPU:
                c = _cmp(a.cpu_percent, b.cpu_percent)
            elif col == _IDX_MEM:
                c = _cmp(a.mem_bytes, b.mem_bytes)
            elif col == _IDX_DISK:
                c = _cmp(a.disk_read_mbps + a.disk_write_mbps,
                         b.disk_read_mbps + b.disk_write_mbps)
            else:
                c = _cmp(a.cpu_percent, b.cpu_percent)
            if desc:
                c = -c
        if c != 0:
            return c

        # Deterministic tie-breakers keep rows from jumping between polls.
        c = _cmp(b.cpu_percent, a.cpu_percent)
        if c != 0:
            return c
        c = _cmp(b.mem_bytes, a.mem_bytes)
        if c != 0:
            return c
        c = _cmp(a.name.casefold(), b.name.casefold())
        if c != 0:
            return c
        return _cmp(a.pid, b.pid)

    def _resort_rows(self) -> None:
        rows = sorted(self._rows_by_pid.values(), key=cmp_to_key(self._compare_rows))
        self._render_rows(rows)

    def _update_header_labels(self) -> None:
        for col, (title, _width, _expand) in enumerate(_PROC_COLUMNS):
            if col == self._sort_column:
                suffix = " ▼" if self._sort_desc else " ▲"
            else:
                suffix = ""
            header_item = QTableWidgetItem(title + suffix)
            header_item.setTextAlignment(
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            )
            header_item.setToolTip("Натисніть, щоб змінити сортування")
            self._table.setHorizontalHeaderItem(col, header_item)
        try:
            self._table.horizontalHeader().setSortIndicator(
                self._sort_column,
                Qt.SortOrder.DescendingOrder if self._sort_desc else Qt.SortOrder.AscendingOrder,
            )
        except Exception:  # noqa: BLE001
            pass

    def _on_header_clicked(self, col: int) -> None:
        if col < 0 or col >= len(_PROC_COLUMNS):
            return
        if self._sort_column == col:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_column = col
            self._sort_desc = col != _IDX_NAME  # text ascending, numeric descending
        self._update_header_labels()
        self._resort_rows()
