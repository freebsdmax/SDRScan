# SPDX-License-Identifier: GPL-3.0-or-later
"""Spectrum + waterfall tab for the SDR Scan Qt client."""
from __future__ import annotations

import base64
import math
import sys
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QScrollArea, QSizePolicy, QSlider, QVBoxLayout, QWidget,
)

_THIS = Path(__file__).resolve()
_LINUX_DIR = _THIS.parents[1]
for _p in (
    _LINUX_DIR / "sdrscan_gtk",
    _LINUX_DIR / "common",
    _LINUX_DIR.parents[1] / "shared",
):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import live_filter as live_audio_filter  # noqa: E402
from span_menu import build_span_options  # noqa: E402

import qt_backend as B  # noqa: E402
import qt_theme as T  # noqa: E402
from qt_widgets import SpectrumWidget, make_button, make_label  # noqa: E402


class ReleaseSlider(QSlider):
    released = Signal()

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        self.released.emit()


class VScale(QWidget):
    """Vertical slider card matching the compact WPF side panel."""

    valueChanged = Signal(float)
    released = Signal()

    def __init__(self, lo: float, hi: float, value: float, digits: int,
                 formatter, parent=None, top_margin: int = 2) -> None:
        super().__init__(parent)
        self._lo = float(lo)
        self._hi = float(hi)
        self._digits = int(digits)
        self._formatter = formatter
        self._syncing = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, int(top_margin), 0, 0)
        lay.setSpacing(2)
        self.value_label = make_label("", accent=True)
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.slider = ReleaseSlider(Qt.Orientation.Vertical)
        self.slider.setRange(0, 1000)
        # Same vertical slider size as the WPF side panel (24x68 DIP).
        self.slider.setFixedSize(24, 68)
        self.slider.setValue(self._to_slider(value))
        self.slider.setToolTip("")
        self.caption = make_label("", hint=True)
        self.caption.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        lay.addWidget(self.value_label, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addWidget(self.slider, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addWidget(self.caption, 0, Qt.AlignmentFlag.AlignHCenter)
        self.slider.valueChanged.connect(self._on_changed)
        self.slider.sliderReleased.connect(self.released.emit)
        self.set_value(value)

    def _to_slider(self, value: float) -> int:
        if self._hi <= self._lo:
            return 0
        frac = (float(value) - self._lo) / (self._hi - self._lo)
        return max(0, min(1000, int(round(frac * 1000))))

    def _from_slider(self, raw: int) -> float:
        return self._lo + (self._hi - self._lo) * (float(raw) / 1000.0)

    def value(self) -> float:
        return self._from_slider(self.slider.value())

    def set_value(self, value: float) -> None:
        self._syncing = True
        try:
            self.slider.setValue(self._to_slider(value))
            self.value_label.setText(self._formatter(float(value)))
        finally:
            self._syncing = False

    def set_range(self, lo: float, hi: float) -> None:
        """Change the scale (e.g. RF gain ceiling when receivers change)."""
        lo = float(lo)
        hi = float(hi)
        if hi <= lo:
            hi = lo + 1.0
        if abs(self._lo - lo) < 1e-9 and abs(self._hi - hi) < 1e-9:
            return
        current = self.value()
        self._syncing = True
        try:
            self._lo, self._hi = lo, hi
            clamped = max(lo, min(hi, current))
            self.slider.setValue(self._to_slider(clamped))
            self.value_label.setText(self._formatter(float(clamped)))
        finally:
            self._syncing = False

    def set_caption(self, text: str) -> None:
        self.caption.setText(text)

    def set_tooltip(self, text: str) -> None:
        self.slider.setToolTip(text)
        self.setToolTip(text)

    def _on_changed(self, raw: int) -> None:
        value = self._from_slider(raw)
        self.value_label.setText(self._formatter(value))
        if not self._syncing:
            self.valueChanged.emit(value)


class SpectrumPanel(QWidget):
    def __init__(self, win) -> None:
        super().__init__()
        self.win = win
        self._syncing = False
        self._span_syncing = False
        self._offset_timer = QTimer(self)
        self._offset_timer.setSingleShot(True)
        self._offset_timer.setInterval(50)
        self._offset_timer.timeout.connect(self._flush_offset)
        self._threshold_timer = QTimer(self)
        self._threshold_timer.setSingleShot(True)
        self._threshold_timer.setInterval(250)
        self._threshold_timer.timeout.connect(self._flush_threshold)
        self._bw_timer = QTimer(self)
        self._bw_timer.setSingleShot(True)
        self._bw_timer.setInterval(70)
        self._bw_timer.timeout.connect(self._flush_bandwidth)
        self._gain_timer = QTimer(self)
        self._gain_timer.setSingleShot(True)
        self._gain_timer.setInterval(180)
        self._gain_timer.timeout.connect(self._flush_gain)
        self._display_timer = QTimer(self)
        self._display_timer.setSingleShot(True)
        self._display_timer.setInterval(450)
        self._display_timer.timeout.connect(self._save_display_settings)

        settings = B.load_client_settings()
        self.fft = int(settings.get("spectrum_fft", 1024)) if settings.get("spectrum_fft") in B.FFT_OPTIONS else 1024
        self.avg = int(settings.get("waterfall_avg", 8)) if settings.get("waterfall_avg") in B.AVG_OPTIONS else 8
        self.flatten = bool(settings.get("waterfall_flatten", False))
        self.fps = B.normalize_spectrum_fps(settings.get("spectrum_fps", "auto"))
        self.filter_window = B.normalize_filter_window(settings.get("channel_filter_window", "blackman-harris-4"))
        self.filter_order = B.normalize_filter_order(settings.get("channel_filter_order", 0))
        self.filter_audio = bool(settings.get("filter_audio", True))
        try:
            self.zoom = max(1.0, min(8.0, float(settings.get("display_zoom", 1.0))))
        except (TypeError, ValueError):
            self.zoom = 1.0
        try:
            self.contrast = max(0.5, min(4.0, float(settings.get("display_contrast", 2.3428571428571434))))
        except (TypeError, ValueError):
            self.contrast = 2.3428571428571434
        try:
            self.offset = max(-0.5, min(0.9, float(settings.get("display_offset", 0.2857142857142859))))
        except (TypeError, ValueError):
            self.offset = 0.2857142857142859
        self.split = max(0.12, min(0.72, float(settings.get("spectrum_split", 0.28))))
        self.mode = "wfm"
        self.squelch = 8.5
        self.span = int(settings.get("spectrum_span_hz", 2_400_000))
        self.gain: float | None = None
        self.gain_pending: float | None = None
        self.gain_dirty = False
        self.pending_offset: float | None = None
        self.last_offset_send = 0.0
        self.pending_threshold = False
        self.pending_bw_mode: str | None = None
        self.spec: dict | None = None
        self.span_options: list[dict] = []
        self._live_filter_syncing = False
        self.live_filter_mode = live_audio_filter.normalize_live_mode(
            settings.get("live_filter", "off")
        )
        self._build()
        self.sync_live_filter_mode(self.live_filter_mode)

    # ---------------------------------------------------------------- build
    def _build(self) -> None:
        # Side panel spans the full page height (alongside the toolbar, like GTK/WPF).
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)
        left = QVBoxLayout()
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(4)
        root.addLayout(left, 1)

        # Toolbar in horizontal scroll area (same fields as WPF).
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setFixedHeight(62)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; }")
        toolbar = QWidget()
        bar = QHBoxLayout(toolbar)
        bar.setContentsMargins(2, 0, 2, 2)
        bar.setSpacing(6)

        def field(caption: str, widget: QWidget) -> QWidget:
            box = QWidget()
            lay = QVBoxLayout(box)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(2)
            lab = make_label(caption, hint=True)
            lay.addWidget(lab)
            lay.addWidget(widget)
            return box

        def btn_slot(widget: QWidget) -> QWidget:
            box = QWidget()
            lay = QVBoxLayout(box)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(2)
            spacer = make_label(" ", hint=True)
            lay.addWidget(spacer)
            lay.addWidget(widget)
            return box

        freq_box = QWidget()
        fl = QHBoxLayout(freq_box)
        fl.setContentsMargins(0, 0, 0, 0)
        fl.setSpacing(3)
        self.tune_entry = QLineEdit("103.8856")
        self.tune_entry.setFixedWidth(94)
        self.tune_entry.setToolTip(
            "Центральна частота панорами, MHz (Enter — застосувати, ↑/↓ — крок підстройки)"
        )
        self.tune_entry.returnPressed.connect(self._tune_from_entry)
        up = make_button("▲", tooltip="На крок вгору")
        up.setFixedSize(24, 28)
        dn = make_button("▼", tooltip="На крок вниз")
        dn.setFixedSize(24, 28)
        up.clicked.connect(lambda: self._step_tune(+1))
        dn.clicked.connect(lambda: self._step_tune(-1))
        fl.addWidget(self.tune_entry)
        fl.addWidget(up)
        fl.addWidget(dn)
        bar.addWidget(field("Частота, MHz", freq_box))

        self.step_entry = QLineEdit("5.0")
        self.step_entry.setFixedWidth(56)
        self.step_entry.setToolTip("Крок підстройки, кГц (спільний зі вкладкою «Сканер»)")
        self.step_entry.editingFinished.connect(self._on_step_edited)
        bar.addWidget(field("Крок, кГц", self.step_entry))

        self.mode_combo = QComboBox()
        self.mode_combo.addItems(B.SPEC_MODES)
        self.mode_combo.setCurrentIndex(4)
        self.mode_combo.setFixedWidth(80)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        bar.addWidget(field("Режим", self.mode_combo))

        self.bw_entry = QLineEdit("200")
        self.bw_entry.setFixedWidth(58)
        self.bw_entry.setToolTip(
            "Ширина каналу демодулятора, кГц. Можна також тягнути помаранчеві лінії на графіку."
        )
        self.bw_entry.editingFinished.connect(self._commit_bw_entry)
        bar.addWidget(field("Смуга, кГц", self.bw_entry))

        self.filter_combo = QComboBox()
        self.filter_combo.addItems([label for _k, label in B.FILTER_WINDOW_CHOICES])
        keys = [k for k, _l in B.FILTER_WINDOW_CHOICES]
        if self.filter_window in keys:
            self.filter_combo.setCurrentIndex(keys.index(self.filter_window))
        self.filter_combo.setFixedWidth(176)
        self.filter_combo.setToolTip(
            "Вікно цифрового фільтра каналу (як у SDR#). Blackman-Harris 4 дає "
            "найвище придушення сусідніх станцій і шумів."
        )
        self.filter_combo.currentIndexChanged.connect(self._on_filter_changed)
        bar.addWidget(field("Фільтр", self.filter_combo))

        self.order_combo = QComboBox()
        self.order_combo.addItems([label for _v, label in B.FILTER_ORDER_CHOICES])
        orders = [v for v, _l in B.FILTER_ORDER_CHOICES]
        if self.filter_order in orders:
            self.order_combo.setCurrentIndex(orders.index(self.filter_order))
        self.order_combo.setFixedWidth(82)
        self.order_combo.setToolTip(
            "Порядок (кількість відліків) фільтра каналу. Авто = 250 для WFM і "
            "1000 для інших режимів (як у SDR#)."
        )
        self.order_combo.currentIndexChanged.connect(self._on_order_changed)
        bar.addWidget(field("Порядок", self.order_combo))

        tune_btn = make_button("Налаштувати")
        tune_btn.clicked.connect(self._tune_from_entry)
        bar.addWidget(btn_slot(tune_btn))
        self.live_btn = make_button("🔇 Live", tooltip="Увімкнути / вимкнути прослуховування звуку")
        self.live_btn.clicked.connect(lambda: self.win.toggle_live())
        bar.addWidget(btn_slot(self.live_btn))

        self.audio_filter_combo = QComboBox()
        self.audio_filter_combo.addItems(list(live_audio_filter.LIVE_MODE_LABELS))
        self.audio_filter_combo.setFixedWidth(196)
        self.audio_filter_combo.setToolTip(
            "Обробка живого звуку на клієнті (типово вимкнено): очищення мовлення як в аналізі, "
            "смуги голос/авіа/FM/широкий. Записи на сервері не змінюються."
        )
        self.audio_filter_combo.currentIndexChanged.connect(self._on_live_filter_changed)
        bar.addWidget(field("Фільтр звуку", self.audio_filter_combo))

        self.iq_btn = make_button("● IQ", tooltip="Записати сирий IQ-потік із донгла (cu8) для аналізу")
        self.iq_btn.clicked.connect(lambda: self.win.toggle_iq_record())
        bar.addWidget(btn_slot(self.iq_btn))

        self.fft_combo = QComboBox()
        self.fft_combo.addItems([str(v) for v in B.FFT_OPTIONS])
        if self.fft in B.FFT_OPTIONS:
            self.fft_combo.setCurrentIndex(B.FFT_OPTIONS.index(self.fft))
        self.fft_combo.setFixedWidth(80)
        self.fft_combo.currentIndexChanged.connect(self._on_fft_changed)
        bar.addWidget(field("FFT", self.fft_combo))

        self.span_combo = QComboBox()
        self.span_combo.addItem("—")
        self.span_combo.setFixedWidth(156)
        self.span_combo.currentIndexChanged.connect(self._on_span_changed)
        bar.addWidget(field("Огляд", self.span_combo))
        bar.addStretch(1)
        toolbar.setObjectName("SpecToolbar")
        scroll.setWidget(toolbar)
        left.addWidget(scroll)

        # Canvas column (left); the side panel is added straight to `root`.
        self.slice_legend = make_label("", hint=True)
        self.slice_legend.setTextFormat(Qt.TextFormat.RichText)
        self.slice_legend.setVisible(False)
        left.addWidget(self.slice_legend)
        self.plot = SpectrumWidget()
        self.plot.set_split(self.split)
        self.plot.set_display(self.zoom, self.contrast, self.offset)
        self.plot.set_squelch(self.squelch)
        self.plot.tuneRequested.connect(self._on_plot_tune)
        self.plot.offsetCommitRequested.connect(self._flush_offset)
        self.plot.bandwidthRequested.connect(self._on_plot_bandwidth)
        self.plot.squelchRequested.connect(self._on_plot_squelch)
        self.plot.splitterChanged.connect(self._on_plot_splitter)
        self.plot.zoomRequested.connect(self._on_plot_zoom)
        left.addWidget(self.plot, 1)
        self.scan_info = make_label("", hint=True, wrap=True)
        self.scan_info.setVisible(False)
        left.addWidget(self.scan_info)
        self.info_label = make_label("Спектр · очікування даних…", hint=True, wrap=True)
        left.addWidget(self.info_label)
        self.iq_label = make_label("", accent=True)
        info_row = QHBoxLayout()
        info_row.setContentsMargins(0, 0, 0, 0)
        info_row.addWidget(self.info_label, 1)
        info_row.addWidget(self.iq_label, 0, Qt.AlignmentFlag.AlignRight)
        left.addLayout(info_row)
        # The threshold value is painted on the yellow line inside the plot;
        # the bottom caption row is kept hidden so the spectrum pane uses the
        # full remaining height (WPF/GTK-style tall canvas).
        self.threshold_label = make_label("Поріг SNR: 8.5 дБ")
        self.threshold_label.setVisible(False)

        # Side "ВИГЛЯД" card 118px, same as Analysis display card.
        side = QFrame()
        side.setProperty("panel", True)
        side.setObjectName("SidePanel")
        side.setFixedWidth(118)
        side.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        sl = QVBoxLayout(side)
        # Card padding / vertical rhythm mirrors the WPF «ВИГЛЯД» StackPanel so
        # in a maximized window the controls fill the card like on Windows.
        sl.setContentsMargins(12, 8, 12, 8)
        sl.setSpacing(0)
        title = make_label("ВИГЛЯД", section=True)
        title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        sl.addWidget(title)

        self.zoom_ctl = VScale(1.0, 8.0, self.zoom, 2, lambda v: f"×{v:.2f}", top_margin=6)
        self.zoom_ctl.set_caption("Зум")
        self.zoom_ctl.set_tooltip("Зум панорами навколо центру (1×…8×). Колесо миші над водоспадом також змінює зум.")
        self.zoom_ctl.valueChanged.connect(self._on_display_slider)
        self.zoom_ctl.released.connect(self._save_display_settings)
        sl.addWidget(self.zoom_ctl, 0, Qt.AlignmentFlag.AlignHCenter)

        self.contrast_ctl = VScale(0.5, 4.0, self.contrast, 2, lambda v: f"{v:.2f}", top_margin=5)
        self.contrast_ctl.set_caption("Контраст")
        self.contrast_ctl.set_tooltip("Контраст кольорів водоспаду та кривої спектра")
        self.contrast_ctl.valueChanged.connect(self._on_display_slider)
        self.contrast_ctl.released.connect(self._save_display_settings)
        sl.addWidget(self.contrast_ctl, 0, Qt.AlignmentFlag.AlignHCenter)

        self.offset_ctl = VScale(-0.5, 0.9, self.offset, 2, lambda v: f"{v:+.2f}", top_margin=5)
        self.offset_ctl.set_caption("Зсув")
        self.offset_ctl.set_tooltip("Зміщення (offset) рівня кольорів: більше — темніше, менше — яскравіше")
        self.offset_ctl.valueChanged.connect(self._on_display_slider)
        self.offset_ctl.released.connect(self._save_display_settings)
        sl.addWidget(self.offset_ctl, 0, Qt.AlignmentFlag.AlignHCenter)

        gain_row = QWidget()
        gl = QHBoxLayout(gain_row)
        gl.setContentsMargins(0, 5, 0, 0)
        gl.setSpacing(3)
        self.gain_value_label = make_label("авто", accent=True)
        self.rf_auto_btn = make_button("Авто", tooltip="Скинути RF gain на автоматичний (AGC донгла)")
        self.rf_auto_btn.setFixedHeight(22)
        self.rf_auto_btn.clicked.connect(self._rf_gain_auto)
        gl.addWidget(self.gain_value_label)
        gl.addWidget(self.rf_auto_btn)
        sl.addWidget(gain_row, 0, Qt.AlignmentFlag.AlignHCenter)
        self.gain_ctl = VScale(0.0, 50.0, 0.0, 1, lambda v: f"{v:.1f} дБ", top_margin=2)
        self._gain_max = 50.0
        self.gain_ctl.set_tooltip(
            "RF gain (підсилення приймача), дБ: 0…максимум; у мульти-SDR — до меншого максимуму серед підключених. "
            "Більше — сильніший сигнал, менше — менше шуму"
        )
        self.gain_ctl.gain_scale = True
        self.gain_ctl.valueChanged.connect(self._on_gain_slider)
        self.gain_ctl.released.connect(self._flush_gain)
        sl.addWidget(self.gain_ctl, 0, Qt.AlignmentFlag.AlignHCenter)
        # keep caption "RF gain" under the slider, value shown in the row above
        self.gain_ctl.value_label.setVisible(False)
        self.gain_ctl.set_caption("RF gain")

        sl.addSpacing(8)
        sl.addWidget(self._make_sep())
        sl.addSpacing(6)
        avg_cap = make_label("Усередн.", hint=True)
        avg_cap.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        sl.addWidget(avg_cap)
        sl.addSpacing(3)
        self.avg_combo = QComboBox()
        self.avg_combo.addItems([str(v) for v in B.AVG_OPTIONS])
        if self.avg in B.AVG_OPTIONS:
            self.avg_combo.setCurrentIndex(B.AVG_OPTIONS.index(self.avg))
        self.avg_combo.setFixedSize(58, 26)
        self.avg_combo.setToolTip(
            "Усереднення кадрів спектра (1…12): більше — чистіша картинка й плавніше "
            "згасання шуму, менше — швидша реакція"
        )
        self.avg_combo.currentIndexChanged.connect(self._on_avg_changed)
        sl.addWidget(self.avg_combo, 0, Qt.AlignmentFlag.AlignHCenter)
        sl.addSpacing(7)
        self.flatten_check = QCheckBox("Рівний шум")
        self.flatten_check.setChecked(self.flatten)
        self.flatten_check.setToolTip(
            "Вирівнювати шумову доріжку по кожному біну (прибирає нахил/гірки АЧХ тракту)"
        )
        self.flatten_check.toggled.connect(self._on_flatten_toggled)
        sl.addWidget(self.flatten_check, 0, Qt.AlignmentFlag.AlignHCenter)
        sl.addSpacing(5)
        self.audio_filter_check = QCheckBox("Фільтр аудіо")
        self.audio_filter_check.setChecked(self.filter_audio)
        self.audio_filter_check.setToolTip(
            "Фільтр низьких частот після демодулятора (як Filter Audio у SDR#): "
            "прибирає шипіння й аліаси перед 16 кГц виходом"
        )
        self.audio_filter_check.toggled.connect(self._on_filter_audio_toggled)
        sl.addWidget(self.audio_filter_check, 0, Qt.AlignmentFlag.AlignHCenter)
        sl.addSpacing(8)
        btns = QHBoxLayout()
        btns.setContentsMargins(0, 0, 0, 0)
        btns.setSpacing(3)
        auto_btn = make_button("Авто")
        auto_btn.clicked.connect(self._display_auto)
        reset_btn = make_button("Скинути")
        reset_btn.clicked.connect(self._display_reset)
        btns.addWidget(auto_btn)
        btns.addWidget(reset_btn)
        sl.addLayout(btns)
        sl.addSpacing(7)
        sl.addWidget(self._make_sep())
        sl.addSpacing(5)
        fps_cap = make_label("Кадри/с", hint=True)
        fps_cap.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        sl.addWidget(fps_cap)
        sl.addSpacing(2)
        self.fps_combo = QComboBox()
        self.fps_combo.addItems(B.SPECTRUM_FPS_CHOICES)
        self._set_fps_combo(self.fps)
        self.fps_combo.setFixedSize(72, 25)
        self.fps_combo.setToolTip(
            "Частота оновлення водоспаду. «Авто» тримає ~15 кадр/с; 5–30 — стабільні "
            "сталі значення (30 кадр/с потребує потужнішого CPU)."
        )
        self.fps_combo.currentIndexChanged.connect(self._on_fps_changed)
        sl.addWidget(self.fps_combo, 0, Qt.AlignmentFlag.AlignHCenter)
        sl.addStretch(1)
        root.addWidget(side, 0)

    @staticmethod
    def _make_sep() -> QFrame:
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color: #24313f; background: #24313f; max-height: 1px;")
        sep.setFixedHeight(1)
        return sep

    # -------------------------------------------------------------- helpers
    def _set_fps_combo(self, fps: str) -> None:
        label = "Авто" if fps == "auto" else fps
        idx = B.SPECTRUM_FPS_CHOICES.index(label) if label in B.SPECTRUM_FPS_CHOICES else 0
        self._syncing = True
        try:
            self.fps_combo.setCurrentIndex(idx)
        finally:
            self._syncing = False

    def sync_live_filter_mode(self, mode: str) -> None:
        self.live_filter_mode = live_audio_filter.normalize_live_mode(mode)
        keys = list(live_audio_filter.LIVE_MODE_KEYS)
        if self.live_filter_mode in keys:
            idx = keys.index(self.live_filter_mode)
            self._live_filter_syncing = True
            try:
                self.audio_filter_combo.setCurrentIndex(idx)
            finally:
                self._live_filter_syncing = False

    def set_live(self, live: bool) -> None:
        self.live_btn.setText("🔊 Live" if live else "🔇 Live")

    def set_iq_state(self, active: bool, tooltip: str = "") -> None:
        self.iq_btn.setText("■ Стоп IQ" if active else "● IQ")
        if active:
            self.iq_btn.setProperty("danger", True)
        else:
            self.iq_btn.setProperty("danger", False)
        self.iq_btn.style().unpolish(self.iq_btn)
        self.iq_btn.style().polish(self.iq_btn)
        if tooltip:
            self.iq_btn.setToolTip(tooltip)

    def set_iq_label(self, text: str) -> None:
        self.iq_label.setText(text)

    def set_threshold_entry_callback(self, value: float) -> None:
        # Update the scanner's squelch field as the same threshold is shared.
        try:
            self.win.set_squelch_display(value)
        except Exception:
            pass

    # --------------------------------------------------------------- state
    def on_profile(self, profile: dict) -> None:
        try:
            value = float(profile.get("squelch_db", self.squelch))
        except (TypeError, ValueError):
            return
        self.squelch = max(0.0, min(60.0, value))
        self.plot.set_squelch(self.squelch)
        self.threshold_label.setText(f"Поріг SNR: {self.squelch:.1f} дБ")
        self.set_threshold_entry_callback(self.squelch)

    def on_state(self, state: dict) -> None:
        if not isinstance(state, dict):
            return
        if state.get("fft") in B.FFT_OPTIONS:
            self.fft = int(state["fft"])
        if state.get("sample_rate"):
            self.span = int(state["sample_rate"])
        if isinstance(state.get("bandwidth_by_mode"), dict):
            for key, value in state["bandwidth_by_mode"].items():
                mode = str(key).lower()
                if mode in B.SPEC_MODES:
                    try:
                        khz = float(value) / 1000.0
                    except (TypeError, ValueError):
                        continue
                    if 0.5 <= khz <= 250.0:
                        self.win.bandwidth_by_mode[mode] = khz
        if state.get("squelch_db") is not None:
            try:
                self.squelch = max(0.0, min(60.0, float(state["squelch_db"])))
            except (TypeError, ValueError):
                pass
            self.plot.set_squelch(self.squelch)
            self.threshold_label.setText(f"Поріг SNR: {self.squelch:.1f} дБ")
            self.set_threshold_entry_callback(self.squelch)
        mode = str(state.get("mode") or "").strip().lower()
        if mode in B.SPEC_MODES:
            self.mode = mode
        if state.get("channel_filter_window") is not None:
            self.filter_window = B.normalize_filter_window(state.get("channel_filter_window"))
        if state.get("channel_filter_order") is not None:
            self.filter_order = B.normalize_filter_order(state.get("channel_filter_order"))
        if state.get("filter_audio") is not None:
            self.filter_audio = bool(state.get("filter_audio"))
        if state.get("spectrum_fps") is not None:
            self.fps = B.normalize_spectrum_fps(state.get("spectrum_fps"))
        if state.get("spectrum_avg") in B.AVG_OPTIONS:
            self.avg = int(state["spectrum_avg"])
        if "spectrum_flatten" in state:
            self.flatten = bool(state.get("spectrum_flatten"))
        self._apply_gain_range(state)
        gain = None
        device = state.get("device")
        if isinstance(device, dict) and device.get("gain_db") is not None:
            try:
                gain = float(device["gain_db"])
            except (TypeError, ValueError):
                gain = None
        if not self._gain_timer.isActive():
            self.gain = gain
        self.mode = self.mode if self.mode in B.SPEC_MODES else "wfm"
        self._sync_controls_from_state(state)
        # span choices / overview menu
        try:
            menu = build_span_options(
                driver=str(self.win.hello_device.get("driver") or ""),
                devices=self.win.state_devices,
                hello_device=self.win.hello_device,
                sample_rate=self.win.state_sample_rate or self.span,
                span_choices=self.win.state_span_choices,
                overlap_percent=self.win.multi_overlap_percent,
                current_span=self.span,
            )
        except Exception:
            menu = {}
        options = menu.get("options") or []
        if not options:
            options = [{"hz": int(self.span), "label": "—", "kind": "waiting", "overlap": None}]
        selected = int(menu.get("selected") or 0)
        self.span_options = list(options)
        self._span_syncing = True
        try:
            self.span_combo.clear()
            for opt in options:
                self.span_combo.addItem(str(opt.get("label") or "—"))
            if 0 <= selected < len(options):
                self.span_combo.setCurrentIndex(selected)
                self.span = int(options[selected].get("hz") or self.span)
        finally:
            self._span_syncing = False
        # slices
        self.win.panorama_slices = [dict(x) for x in (state.get("panorama_slices") or []) if isinstance(x, dict)]
        self._update_slice_legend()
        driver = str(self.win.hello_device.get("driver") or "").lower()
        self.plot.set_slices(self.win.panorama_slices if driver == "multi" else [], driver)
        self.mode = self.mode if self.mode in B.SPEC_MODES else "wfm"
        self.plot.set_bandwidth(self.win.bandwidth_by_mode.get(self.mode, 200.0))
        self.plot.set_live_state(
            signal_text=self._signal_text(),
            rssi=float(state.get("rssi", -100.0) or -100.0),
            scan_tile=state.get("scan_tile"),
            active_channels=state.get("active_channels"),
        )
        self._update_scan_info(state)
        self._refresh_labels(state)

    def _apply_gain_range(self, state: dict) -> None:
        """Single receiver: its full range; multi: the smallest max gain."""
        max_gain = None
        raw = state.get("gain_max_db")
        try:
            if raw is not None:
                max_gain = float(raw)
        except (TypeError, ValueError):
            max_gain = None
        if max_gain is None or not math.isfinite(max_gain) or max_gain <= 0.0:
            values: list[float] = []
            devices = getattr(self.win, "state_devices", None) or state.get("devices") or []
            for dev in devices:
                if not isinstance(dev, dict):
                    continue
                if dev.get("connected") is False:
                    continue
                try:
                    value = float(dev.get("gain_max_db") or 50.0)
                except (TypeError, ValueError):
                    value = 50.0
                if math.isfinite(value) and value > 0.0:
                    values.append(value)
            max_gain = min(values) if values else 50.0
        max_gain = max(1.0, min(100.0, float(max_gain)))
        if abs(self._gain_max - max_gain) < 0.01:
            return
        self._gain_max = max_gain
        self._syncing = True
        try:
            self.gain_ctl.set_range(0.0, max_gain)
            if self.gain is not None and self.gain > max_gain:
                self.gain = max_gain
            self.gain_ctl.set_value(0.0 if self.gain is None else self.gain)
        finally:
            self._syncing = False
        self.gain_ctl.set_tooltip(
            f"RF gain (підсилення приймача), дБ: 0…{max_gain:g}. "
            "У мульти-SDR — до меншого максимуму серед підключених приймачів. "
            "Більше — сильніший сигнал, менше — менше шуму"
        )

    def _signal_text(self) -> str:
        st = self.win.last_state or {}
        return f"Сигнал: {float(st.get('rssi', -100.0) or -100.0):.1f} dBFS · SNR {float(st.get('snr', 0.0) or 0.0):.1f} дБ"

    def _sync_controls_from_state(self, state: dict) -> None:
        self._syncing = True
        try:
            if self.fft in B.FFT_OPTIONS and self.fft_combo.currentIndex() != B.FFT_OPTIONS.index(self.fft):
                self.fft_combo.setCurrentIndex(B.FFT_OPTIONS.index(self.fft))
            if self.avg in B.AVG_OPTIONS and self.avg_combo.currentIndex() != B.AVG_OPTIONS.index(self.avg):
                self.avg_combo.setCurrentIndex(B.AVG_OPTIONS.index(self.avg))
            self.flatten_check.setChecked(self.flatten)
            self.audio_filter_check.setChecked(self.filter_audio)
            keys = [k for k, _l in B.FILTER_WINDOW_CHOICES]
            if self.filter_window in keys and self.filter_combo.currentIndex() != keys.index(self.filter_window):
                self.filter_combo.setCurrentIndex(keys.index(self.filter_window))
            orders = [v for v, _l in B.FILTER_ORDER_CHOICES]
            if self.filter_order in orders and self.order_combo.currentIndex() != orders.index(self.filter_order):
                self.order_combo.setCurrentIndex(orders.index(self.filter_order))
            self._set_fps_combo(self.fps)
            self.gain_ctl.set_value(0.0 if self.gain is None else self.gain)
            self.gain_value_label.setText("авто" if self.gain is None else f"{self.gain:.1f} дБ")
            mode = str(state.get("mode") or self.mode or "").lower()
            if mode in B.SPEC_MODES and self.mode_combo.currentIndex() != B.SPEC_MODES.index(mode):
                self.mode_combo.setCurrentIndex(B.SPEC_MODES.index(mode))
            if self.bw_entry.text().strip() != f"{self.win.bandwidth_by_mode.get(mode, 200.0):g}" and not self.bw_entry.hasFocus():
                self.bw_entry.setText(f"{self.win.bandwidth_by_mode.get(mode, 200.0):g}")
        finally:
            self._syncing = False

    def _update_slice_legend(self) -> None:
        driver = str(self.win.hello_device.get("driver") or "").lower()
        slices = [
            item for item in self.win.panorama_slices
            if float(item.get("hi_hz") or 0.0) > float(item.get("lo_hz") or 0.0)
        ] if driver == "multi" else []
        if not slices:
            self.slice_legend.setVisible(False)
            self.slice_legend.setText("")
            return
        parts = []
        for idx, item in enumerate(slices):
            r, g, b = B.SPECTRUM_SLICE_COLORS[idx % len(B.SPECTRUM_SLICE_COLORS)]
            name = str(item.get("name") or item.get("driver") or "SDR").strip()
            if "@" in name:
                name = name.split("@", 1)[0].strip()
            lo = float(item.get("lo_hz") or 0.0) / 1e6
            hi = float(item.get("hi_hz") or 0.0) / 1e6
            color = f"#{round(r*255):02x}{round(g*255):02x}{round(b*255):02x}"
            parts.append(f'<span style="color:{color}; font-weight:600">{name} · {lo:.3f}–{hi:.3f} МГц</span>')
        self.slice_legend.setText("&nbsp;&nbsp;&nbsp;".join(parts))
        self.slice_legend.setVisible(True)

    def _update_scan_info(self, state: dict) -> None:
        tile = state.get("scan_tile") if isinstance(state.get("scan_tile"), dict) else None
        channels = [c for c in (state.get("active_channels") or []) if isinstance(c, dict)]
        parts: list[str] = []
        if tile:
            try:
                tlo = float(tile.get("low_hz") or 0.0)
                thi = float(tile.get("high_hz") or 0.0)
            except (TypeError, ValueError):
                tlo = thi = 0.0
            name = str(tile.get("name") or "").strip()
            tag = f" ({name})" if name else ""
            if thi > tlo > 0:
                kind = "Пошук по смузі" if tile.get("band_search") else "Плитка"
                parts.append(f"{kind} {tlo/1e6:.3f}–{thi/1e6:.3f} МГц{tag}")
            elif tile.get("center_hz"):
                parts.append(f"Плитка {float(tile['center_hz'])/1e6:.3f} МГц{tag}")
        rec = [c for c in channels if str(c.get("state") or "") == "recording"]
        cand = [c for c in channels if str(c.get("state") or "") != "recording"]
        if cand:
            names = []
            for c in cand[:4]:
                freq = float(c.get("freq") or 0.0) / 1e6
                label = str(c.get("name") or f"{freq:.4f}")
                snr = c.get("spectral_snr")
                if snr is not None:
                    try:
                        label += f" {float(snr):.1f} дБ"
                    except (TypeError, ValueError):
                        pass
                names.append(label)
            more = f" +{len(cand) - 4}" if len(cand) > 4 else ""
            parts.append("Кандидати: " + ", ".join(names) + more)
        if rec:
            parts.append("Запис: " + ", ".join(str(c.get("name") or f"{float(c.get('freq') or 0)/1e6:.4f}") for c in rec[:4]))
        self.scan_info.setText("   •   ".join(parts))
        self.scan_info.setVisible(bool(parts))

    def _refresh_labels(self, state: dict | None = None) -> None:
        st = state if state is not None else (self.win.last_state or {})
        mode = str(st.get("mode") or self.mode or "nfm").lower()
        freq = float(st.get("freq") or 0.0)
        offset = float((self.spec or {}).get("offset") or 0.0)
        tuned = float((self.spec or {}).get("tuned") or 0.0) or (freq + offset)
        sr = float((self.spec or {}).get("sr") or st.get("sample_rate") or self.span or 240000.0)
        visible = sr / max(0.1, self.zoom)
        zoom_suffix = f" · зум ×{self.zoom:.2f}" if self.zoom > 1.001 else ""
        if freq > 0:
            self.info_label.setText(
                f"VFO {tuned/1e6:.4f} МГц · LO {freq/1e6:.4f} МГц · "
                f"видима ±{visible/2000:.2f} кГц{zoom_suffix} · "
                f"{len((self.spec or {}).get('data') or b'')} FFT · "
                f"{self.win.bandwidth_by_mode.get(mode, 200.0):g} кГц · {mode.upper()}"
            )
        else:
            self.info_label.setText("Спектр · очікування даних…")
        self.plot.set_live_state(
            signal_text=self._signal_text(),
            rssi=float(st.get("rssi", -100.0) or -100.0),
            scan_tile=st.get("scan_tile"),
            active_channels=st.get("active_channels"),
        )
        self.threshold_label.setText(f"Поріг SNR: {self.squelch:.1f} дБ")

    # ----------------------------------------------------------- network in
    def on_spectrum(self, message: dict) -> None:
        try:
            data = base64.b64decode(message.get("data", "") or "")
        except Exception:
            return
        if not data:
            return
        freq = float(message.get("freq") or 0.0)
        sr = float(message.get("sr") or self.win.state_sample_rate or 240000.0)
        mode = str(message.get("mode") or self.mode or "nfm").lower()
        offset = float(message.get("offset") or 0.0)
        lo = float(message.get("lo", -10.0))
        hi = float(message.get("hi", 30.0))
        tuned = float(message.get("tuned") or 0.0) or (freq + offset)
        self.spec = {
            "freq": freq, "sr": sr, "mode": mode, "offset": offset,
            "tuned": tuned, "lo": lo, "hi": hi, "data": data,
        }
        self.mode = mode if mode in B.SPEC_MODES else self.mode
        self.plot.set_spectrum(data, freq=freq, sr=sr, mode=mode, offset=offset, lo=lo, hi=hi)
        # Show optimistic tuned frequency in the entry unless user is typing.
        if not self.tune_entry.hasFocus() and tuned > 0:
            text = f"{tuned/1e6:.4f}"
            if self.tune_entry.text() != text:
                self.tune_entry.setText(text)
        self._refresh_labels()

    # -------------------------------------------------------------- actions
    def _step_khz(self) -> float:
        for entry in (self.step_entry, getattr(self.win, "step_entry", None)):
            if entry is None:
                continue
            try:
                value = float(entry.text().strip().replace(",", "."))
                if math.isfinite(value) and value > 0:
                    return value
            except Exception:
                continue
        return 5.0

    def _on_step_edited(self) -> None:
        if self._syncing:
            return
        text = self.step_entry.text().strip().replace(",", ".")
        try:
            value = float(text)
            if not math.isfinite(value) or value <= 0:
                raise ValueError
        except ValueError:
            return
        self.win.set_step_khz(value)
        self.win.save_client_setting(step_khz=value)

    def _step_tune(self, direction: int) -> None:
        try:
            mhz = float(self.tune_entry.text().strip().replace(",", "."))
        except ValueError:
            self.win.set_status("Некоректна частота")
            return
        mhz = max(0.1, min(9000.0, mhz + direction * self._step_khz() / 1000.0))
        self._tune_manual(mhz, self.mode)

    def _tune_from_entry(self) -> None:
        try:
            mhz = float(self.tune_entry.text().strip().replace(",", "."))
        except ValueError:
            self.win.set_status("Некоректна частота")
            return
        self._tune_manual(mhz, self.mode)

    def _tune_manual(self, mhz: float, mode: str) -> None:
        if mode not in B.SPEC_MODES:
            mode = "nfm"
        mhz = max(0.1, min(9000.0, float(mhz)))
        self.mode = mode
        self.tune_entry.setText(f"{mhz:.4f}")
        self._syncing = True
        try:
            self.mode_combo.setCurrentIndex(B.SPEC_MODES.index(mode))
        finally:
            self._syncing = False
        self.win.set_manual_recording(False)
        self.win.set_tuned_display(f"{mhz:.4f}", mode, from_spec=True)
        if self.win.connected:
            self.win.send({"type": "tune", "freq": int(round(mhz * 1e6)), "mode": mode})
            self._send_bandwidth_for_mode(mode)
        self.bw_entry.setText(f"{self.win.bandwidth_by_mode.get(mode, 200.0):g}")
        self.plot.set_bandwidth(self.win.bandwidth_by_mode.get(mode, 200.0))
        self._refresh_labels()
        self.win.set_status(f"Налаштовано {mhz:.4f} МГц")

    def _on_mode_changed(self, index: int) -> None:
        if self._syncing or not (0 <= index < len(B.SPEC_MODES)):
            return
        mode = B.SPEC_MODES[index]
        self.mode = mode
        self.win.set_mode(mode, from_panel=self)
        self._send_bandwidth_for_mode(mode)
        self.win.send({"type": "mode", "mode": mode})
        self.bw_entry.setText(f"{self.win.bandwidth_by_mode.get(mode, 200.0):g}")
        self.plot.set_bandwidth(self.win.bandwidth_by_mode.get(mode, 200.0))
        self._refresh_labels()

    def _commit_bw_entry(self) -> None:
        try:
            bw = float(self.bw_entry.text().strip().replace(",", "."))
        except ValueError:
            bw = -1.0
        cur = self.win.bandwidth_by_mode.get(self.mode, 200.0)
        if not math.isfinite(bw) or not (0.5 <= bw <= 250.0):
            self.bw_entry.setText(f"{cur:g}")
            self.win.set_status("Некоректна смуга демодулятора (0.5–250 кГц)")
            return
        self.win.bandwidth_by_mode[self.mode] = bw
        self.plot.set_bandwidth(bw)
        self.win.sync_scanner_bandwidth()
        self._send_bandwidth_for_mode(self.mode)
        self._refresh_labels()

    def _send_bandwidth_for_mode(self, mode: str) -> None:
        if not self.win.connected:
            return
        hz = int(round(self.win.bandwidth_by_mode.get(mode, 200.0) * 1000.0))
        self.win.send({"type": "bandwidth", "hz": max(500, min(250000, hz)), "mode": mode})

    def _on_plot_tune(self, target_hz: float) -> None:
        spec = self.spec
        if not spec or not self.win.connected:
            return
        lo = float(spec.get("freq") or 0.0)
        off = target_hz - lo
        spec["offset"] = off
        spec["tuned"] = target_hz
        self.win.set_manual_recording(False)
        text = f"{target_hz/1e6:.4f}"
        if not self.tune_entry.hasFocus():
            self.tune_entry.setText(text)
        self.win.set_tuned_display(text, self.mode, from_spec=True)
        self.pending_offset = off
        now = time.monotonic()
        if now - self.last_offset_send >= 0.045:
            self._flush_offset()
        elif not self._offset_timer.isActive():
            self._offset_timer.start()
        self._refresh_labels()
        self.win.set_status(f"Налаштовано {target_hz/1e6:.4f} МГц")

    def _flush_offset(self) -> None:
        if self._offset_timer.isActive():
            self._offset_timer.stop()
        if self.pending_offset is None:
            return
        value = self.pending_offset
        self.pending_offset = None
        self.last_offset_send = time.monotonic()
        if self.win.connected:
            self.win.send({"type": "offset", "hz": int(round(value))})

    def _on_plot_bandwidth(self, khz: float, commit: bool) -> None:
        self.win.bandwidth_by_mode[self.mode] = max(0.5, min(250.0, float(khz)))
        self.bw_entry.setText(f"{self.win.bandwidth_by_mode[self.mode]:g}")
        self.win.sync_scanner_bandwidth()
        self.plot.set_bandwidth(self.win.bandwidth_by_mode[self.mode])
        self.pending_bw_mode = self.mode
        if commit:
            self._flush_bandwidth()
        elif not self._bw_timer.isActive():
            self._bw_timer.start()
        self._refresh_labels()

    def _flush_bandwidth(self) -> None:
        if self._bw_timer.isActive():
            self._bw_timer.stop()
        if self.pending_bw_mode:
            mode = self.pending_bw_mode
            self.pending_bw_mode = None
            self._send_bandwidth_for_mode(mode)

    def _on_plot_squelch(self, value: float, commit: bool) -> None:
        self.squelch = max(0.0, min(60.0, float(value)))
        self.plot.set_squelch(self.squelch)
        self.threshold_label.setText(f"Поріг SNR: {self.squelch:.1f} дБ")
        self.set_threshold_entry_callback(self.squelch)
        self.pending_threshold = True
        if commit:
            self._flush_threshold()
        elif not self._threshold_timer.isActive():
            self._threshold_timer.start()

    def _flush_threshold(self) -> None:
        if self._threshold_timer.isActive():
            self._threshold_timer.stop()
        if not self.pending_threshold:
            return
        self.pending_threshold = False
        self.win.set_status(f"поріг SNR {self.squelch:.1f} дБ над шумом")
        self.win.send_profile_with_squelch(self.squelch)

    def _on_plot_splitter(self, ratio: float, commit: bool) -> None:
        self.split = max(0.12, min(0.72, ratio))
        if commit:
            self.win.save_client_setting(spectrum_split=round(self.split, 4))

    def _on_plot_zoom(self, zoom: float) -> None:
        self.zoom = max(1.0, min(8.0, zoom))
        self.zoom_ctl.set_value(self.zoom)
        self.plot.set_display(self.zoom, self.contrast, self.offset)
        self._refresh_labels()
        self.win.save_client_setting(display_zoom=round(self.zoom, 4))

    # ----------------------------------------------------------- toolbar
    def _on_fft_changed(self, index: int) -> None:
        if self._syncing or not (0 <= index < len(B.FFT_OPTIONS)):
            return
        self.fft = B.FFT_OPTIONS[index]
        self.win.save_client_setting(spectrum_fft=self.fft)
        self._send_config()

    def _on_avg_changed(self, index: int) -> None:
        if self._syncing or not (0 <= index < len(B.AVG_OPTIONS)):
            return
        self.avg = B.AVG_OPTIONS[index]
        self.win.save_client_setting(waterfall_avg=self.avg)
        self._send_config()

    def _on_flatten_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self.flatten = bool(checked)
        self.win.save_client_setting(waterfall_flatten=self.flatten)
        self._send_config()

    def _on_filter_changed(self, index: int) -> None:
        if self._syncing or not (0 <= index < len(B.FILTER_WINDOW_CHOICES)):
            return
        self.filter_window = B.FILTER_WINDOW_CHOICES[index][0]
        self.win.save_client_setting(channel_filter_window=self.filter_window)
        self._send_config()

    def _on_order_changed(self, index: int) -> None:
        if self._syncing or not (0 <= index < len(B.FILTER_ORDER_CHOICES)):
            return
        self.filter_order = B.FILTER_ORDER_CHOICES[index][0]
        self.win.save_client_setting(channel_filter_order=self.filter_order)
        self._send_config()

    def _on_filter_audio_toggled(self, checked: bool) -> None:
        if self._syncing:
            return
        self.filter_audio = bool(checked)
        self.win.save_client_setting(filter_audio=self.filter_audio)
        self._send_config()

    def _on_fps_changed(self, index: int) -> None:
        if self._syncing or not (0 <= index < len(B.SPECTRUM_FPS_CHOICES)):
            return
        label = B.SPECTRUM_FPS_CHOICES[index]
        value = "auto" if label == "Авто" else B.normalize_spectrum_fps(label)
        if value == self.fps:
            return
        self.fps = value
        self.win.save_client_setting(spectrum_fps=self.fps)
        self._send_config()

    def _on_live_filter_changed(self, index: int) -> None:
        if self._live_filter_syncing:
            return
        keys = list(live_audio_filter.LIVE_MODE_KEYS)
        if not (0 <= index < len(keys)):
            return
        mode = keys[index]
        self.live_filter_mode = mode
        self.win.set_live_filter_mode(mode, save=True)
        labels = list(live_audio_filter.LIVE_MODE_LABELS)
        label = labels[index] if 0 <= index < len(labels) else mode
        self.win.set_status(f"Фільтр звуку (Спектр): {label}")

    def _send_config(self) -> None:
        if not self.win.connected:
            return
        self.win.send({
            "type": "spectrum_config",
            "fft": self.fft,
            "avg": self.avg,
            "flatten": self.flatten,
            "fps": self.fps,
            "window": self.filter_window,
            "order": self.filter_order,
            "audio": self.filter_audio,
        })

    def send_all_settings(self) -> None:
        self._send_config()
        self._send_bandwidth_for_mode(self.mode)

    def _on_span_changed(self, index: int) -> None:
        if self._span_syncing or self._syncing:
            return
        if not (0 <= index < len(self.span_options)):
            return
        option = self.span_options[index]
        kind = str(option.get("kind") or "")
        self.span = int(option.get("hz") or self.span)
        self._refresh_labels()
        if not self.win.connected or kind in ("fixed", "waiting"):
            return
        if kind == "overlap":
            pct = option.get("overlap")
            if pct is not None:
                self.win.send({"type": "multi_overlap", "percent": float(pct)})
        elif kind == "rate":
            self.win.send({"type": "sample_rate", "hz": int(option.get("hz") or self.span)})

    # --------------------------------------------------------- display panel
    def _on_display_slider(self, _value: float = 0.0) -> None:
        if self._syncing:
            return
        self.zoom = self.zoom_ctl.value()
        self.contrast = self.contrast_ctl.value()
        self.offset = self.offset_ctl.value()
        self.plot.set_display(self.zoom, self.contrast, self.offset)
        self._refresh_labels()
        self._display_timer.start()

    def _save_display_settings(self) -> None:
        if self._display_timer.isActive():
            self._display_timer.stop()
        self.win.save_client_setting(
            display_zoom=round(self.zoom, 4),
            display_contrast=round(self.contrast, 4),
            display_offset=round(self.offset, 4),
        )

    def _display_auto(self) -> None:
        spec = self.spec
        if not spec or not spec.get("data"):
            return
        values = sorted(spec["data"])
        noise = values[int(len(values) * 0.35)] / 255.0
        peak = values[min(len(values) - 1, int((len(values) - 1) * 0.995))] / 255.0
        if peak - noise > 0.02:
            self.contrast = min(4.0, max(0.5, (0.92 - 0.04) / (peak - noise)))
            self.offset = min(0.9, max(-0.5, noise - 0.04 / self.contrast))
        self._sync_display_widgets()
        self.plot.set_display(self.zoom, self.contrast, self.offset)
        self._refresh_labels()
        self._save_display_settings()

    def _display_reset(self) -> None:
        self.contrast = 2.3428571428571434
        self.offset = 0.2857142857142859
        self.zoom = 1.0
        self._sync_display_widgets()
        self.plot.set_display(self.zoom, self.contrast, self.offset)
        self._refresh_labels()
        self._save_display_settings()

    def _sync_display_widgets(self) -> None:
        self._syncing = True
        try:
            self.zoom_ctl.set_value(self.zoom)
            self.contrast_ctl.set_value(self.contrast)
            self.offset_ctl.set_value(self.offset)
        finally:
            self._syncing = False

    def _on_gain_slider(self, value: float) -> None:
        if self._syncing:
            return
        self.gain = max(0.0, min(float(self._gain_max), float(value)))
        self.gain_pending = self.gain
        self.gain_value_label.setText(f"{self.gain:.1f} дБ")
        self._gain_timer.start()

    def _flush_gain(self) -> None:
        if self._gain_timer.isActive():
            self._gain_timer.stop()
        if self.gain_pending is None:
            return
        value = self.gain_pending
        self.gain_pending = None
        if self.win.connected:
            self.win.send({"type": "gain", "db": round(value, 1)})

    def _rf_gain_auto(self) -> None:
        self.gain = None
        self.gain_pending = None
        self._syncing = True
        try:
            self.gain_ctl.set_value(0.0)
        finally:
            self._syncing = False
        self.gain_value_label.setText("авто")
        if self.win.connected:
            self.win.send({"type": "gain", "db": None})

    def on_disconnected(self) -> None:
        for timer in (self._offset_timer, self._threshold_timer, self._bw_timer, self._gain_timer, self._display_timer):
            timer.stop()
        self.spec = None
        self.plot.spec = None
        self.plot.set_live_state(signal_text="", rssi=-100.0, scan_tile=None, active_channels=[])
        self.plot.clear_waterfall()
        self.info_label.setText("Спектр · очікування даних…")
        self.scan_info.setVisible(False)
        self.plot.update()
