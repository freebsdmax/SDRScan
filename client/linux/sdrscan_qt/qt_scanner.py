# SPDX-License-Identifier: GPL-3.0-or-later
"""Scanner / profile / recordings tab for the SDR Scan Qt client."""
from __future__ import annotations

import copy
import math
import sys
import threading
import urllib.request
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QListWidget, QMessageBox, QProgressBar, QPushButton,
    QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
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

import proscan  # noqa: E402

import qt_backend as B  # noqa: E402
from qt_widgets import make_button, make_card, make_label  # noqa: E402


class ScannerPanel(QWidget):
    sync_done_signal = Signal(int, int)

    def __init__(self, win) -> None:
        super().__init__()
        self.win = win
        self.profile: dict = {"name": "default", "entries": [], "squelch_db": 8.5}
        self.profile_entries: list[dict] = []
        self._rows: list[dict] = []
        self._syncing = False
        self._mode_syncing = False
        self._step_syncing = False
        self._syncing_wideband = False
        self._wb_dirty = False
        self.ignored_freqs: set[int] = set()
        self.signals: list[dict] = []
        self.local_items: list[dict] = []
        self.settings_open = False
        self.manual_recording = False
        self.live = False
        self._sync_busy = False
        self._build()

    # ---------------------------------------------------------------- build
    def _build(self) -> None:
        page = QVBoxLayout(self)
        page.setContentsMargins(10, 8, 10, 8)
        page.setSpacing(8)

        card = make_card()
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(14)
        self.state_label = make_label("idle", pill=True)
        self.freq_label = make_label("—", big=True)
        self.mode_label = make_label("", muted=True)
        top.addWidget(self.state_label)
        top.addWidget(self.freq_label)
        top.addWidget(self.mode_label)
        top.addStretch(1)
        cl.addLayout(top)

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(2)
        lab_box = QWidget()
        ll = QHBoxLayout(lab_box)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.setSpacing(8)
        ll.addWidget(make_label("Сила сигналу", muted=True))
        self.rssi_label = make_label("—", accent=True)
        ll.addWidget(self.rssi_label)
        ll.addStretch(1)
        lab_box.setFixedWidth(175)
        self.rssi_bar = QProgressBar()
        self.rssi_bar.setRange(0, 100)
        self.rssi_bar.setTextVisible(False)
        self.rssi_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        grid.addWidget(lab_box, 0, 0)
        grid.addWidget(self.rssi_bar, 0, 1)
        ticks = QHBoxLayout()
        ticks.setSpacing(0)
        for text in ("-120 dB", "-100", "-80", "-60", "-40", "-20", "0 dB"):
            lab = make_label(text, hint=True)
            lab.setStyleSheet("font-size: 8px; color: #62758a;")
            lab.setAlignment(Qt.AlignmentFlag.AlignLeft if text.startswith("-120") else
                             Qt.AlignmentFlag.AlignRight if text.startswith("0") else Qt.AlignmentFlag.AlignHCenter)
            ticks.addWidget(lab, 1)
        grid.addLayout(ticks, 1, 1)

        snr_box = QWidget()
        sl = QHBoxLayout(snr_box)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.setSpacing(8)
        sl.addWidget(make_label("SNR", muted=True))
        self.snr_label = make_label("—", accent=True)
        sl.addWidget(self.snr_label)
        sl.addStretch(1)
        snr_box.setFixedWidth(175)
        self.snr_bar = QProgressBar()
        self.snr_bar.setRange(0, 100)
        self.snr_bar.setTextVisible(False)
        self.snr_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        grid.addWidget(snr_box, 2, 0)
        grid.addWidget(self.snr_bar, 2, 1)
        cl.addLayout(grid)

        self.decoder_label = make_label("", hint=True, wrap=True)
        self.decoder_label.setVisible(False)
        cl.addWidget(self.decoder_label)

        controls = QHBoxLayout()
        controls.setSpacing(5)
        self.start_btn = make_button("▶ Сканувати", primary=True)
        self.start_btn.clicked.connect(lambda: self._send({"type": "start"}))
        self.stop_btn = make_button("■ Стоп")
        self.stop_btn.setToolTip("Зупинити лише сканер; водоспад і ручний прийом працюють далі")
        self.stop_btn.clicked.connect(lambda: self._send({"type": "stop_scan"}))
        self.live_btn = make_button("🔇 Live")
        self.live_btn.clicked.connect(lambda: self.win.toggle_live())
        controls.addWidget(self.start_btn)
        controls.addWidget(self.stop_btn)
        controls.addWidget(self.live_btn)
        controls.addWidget(make_label("Ручна частота", muted=True))
        self.tune_entry = QLineEdit("103.8856")
        self.tune_entry.setFixedWidth(104)
        self.tune_entry.returnPressed.connect(self._tune_from_entry)
        controls.addWidget(self.tune_entry)
        controls.addWidget(make_label("MHz", muted=True))
        self.tune_up = make_button("▲", tooltip="На крок вгору")
        self.tune_up.setFixedSize(26, 28)
        self.tune_up.clicked.connect(lambda: self._step_tune(+1))
        self.tune_dn = make_button("▼", tooltip="На крок вниз")
        self.tune_dn.setFixedSize(26, 28)
        self.tune_dn.clicked.connect(lambda: self._step_tune(-1))
        controls.addWidget(self.tune_up)
        controls.addWidget(self.tune_dn)
        controls.addWidget(make_label("Крок", muted=True))
        self.step_entry = QLineEdit(str(self.win.settings.get("step_khz", 5.0)))
        self.step_entry.setFixedWidth(52)
        self.step_entry.editingFinished.connect(self._on_step_edited)
        controls.addWidget(self.step_entry)
        controls.addWidget(make_label("кГц", muted=True))
        controls.addWidget(make_label("Режим", muted=True))
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(B.SPEC_MODES)
        self.mode_combo.setCurrentIndex(4)
        self.mode_combo.setFixedWidth(74)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        controls.addWidget(self.mode_combo)
        self.tune_btn = make_button("Налаштувати")
        self.tune_btn.clicked.connect(self._tune_from_entry)
        controls.addWidget(self.tune_btn)
        self.record_btn = make_button("● Запис", danger=True, tooltip="Ручний запис поточного сигналу")
        self.record_btn.clicked.connect(lambda: self.win.toggle_manual_record())
        controls.addWidget(self.record_btn)
        controls.addStretch(1)
        cl.addLayout(controls)
        page.addWidget(card)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.settings_toggle = make_button("▸  Налаштування частот")
        self.settings_toggle.clicked.connect(self._toggle_settings)
        self.ignored_btn = make_button("Пропущені частоти…")
        self.ignored_btn.setToolTip("Редагувати список частот, які сканер бачить, але не записує")
        self.ignored_btn.clicked.connect(lambda: self.win.open_ignored_freqs())
        self.filter_btn = make_button("Фільтр запису…")
        self.filter_btn.setToolTip(
            "Що саме записувати: голос/музику, слабкий голос у шумі, тон/несучу — "
            "та пороги кожного детектора"
        )
        self.filter_btn.clicked.connect(lambda: self.win.open_record_filter())
        btn_row.addWidget(self.settings_toggle)
        btn_row.addWidget(self.ignored_btn)
        btn_row.addWidget(self.filter_btn)
        btn_row.addStretch(1)
        page.addLayout(btn_row)

        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.settings_page = self._build_profile()
        self.recordings_page = self._build_recordings()
        self.stack.addWidget(self.settings_page)
        self.stack.addWidget(self.recordings_page)
        self.stack.setCurrentWidget(self.recordings_page)
        page.addWidget(self.stack, 1)

    # -------------------------------------------------------------- profile
    def _build_profile(self) -> QWidget:
        card = make_card()
        lay = QVBoxLayout(card)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(6)
        title = make_label("ПРОФІЛЬ СКАНУВАННЯ", section=True)
        lay.addWidget(title)
        headers = QHBoxLayout()
        headers.setSpacing(6)
        sp = make_label("", hint=True)
        sp.setFixedWidth(24)
        headers.addWidget(sp)
        h_kind = make_label("Тип", hint=True)
        h_kind.setFixedWidth(108)
        headers.addWidget(h_kind)
        h_freq = make_label("Частота, MHz   /   діапазон: від — до, крок кГц", hint=True)
        headers.addWidget(h_freq, 1)
        h_mode = make_label("Режим", hint=True)
        h_mode.setFixedWidth(96)
        headers.addWidget(h_mode)
        h_name = make_label("Назва", hint=True)
        h_name.setFixedWidth(250)
        headers.addWidget(h_name)
        h_del = make_label("", hint=True)
        h_del.setFixedWidth(34)
        headers.addWidget(h_del)
        lay.addLayout(headers)
        lay.addWidget(make_label(
            "Назва з колонки «Назва» потрапляє в ім'я файлу запису та в список записів.",
            hint=True, wrap=True,
        ))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.rows_host = QWidget()
        self.rows_layout = QVBoxLayout(self.rows_host)
        self.rows_layout.setContentsMargins(0, 0, 4, 0)
        self.rows_layout.setSpacing(4)
        self.rows_layout.addStretch(1)
        scroll.setWidget(self.rows_host)
        lay.addWidget(scroll, 1)

        add_row = QHBoxLayout()
        add_row.setSpacing(6)
        for text, slot, tip in (
            ("＋ Частота", self._add_freq, "Додати одну частоту"),
            ("＋ Діапазон", self._add_range, "Додати діапазон частот"),
            ("Імпорт ProScan…", self._import_proscan, "Імпорт списку каналів ProScan (CSV або HTML)"),
            ("Експорт ProScan…", self._export_proscan, "Експорт профілю у CSV або HTML для ProScan"),
        ):
            b = make_button(text, tooltip=tip)
            b.clicked.connect(slot)
            add_row.addWidget(b)
        clear_btn = make_button("Очистити список", danger=True)
        clear_btn.clicked.connect(self._clear_profile)
        add_row.addWidget(clear_btn)
        add_row.addStretch(1)
        lay.addLayout(add_row)
        self.proscan_status = make_label("", hint=True, wrap=True)
        lay.addWidget(self.proscan_status)

        bw_row = QHBoxLayout()
        bw_row.setSpacing(5)
        bw_row.addWidget(make_label("Смуги, кГц", muted=True))
        self.bw_entries: dict[str, QLineEdit] = {}
        for mode in B.SPEC_MODES:
            bw_row.addWidget(make_label(mode.upper(), muted=True))
            e = QLineEdit(f"{B.DEFAULT_BANDWIDTH_KHZ.get(mode, 12.5):g}")
            e.setFixedWidth(52)
            e.setToolTip(f"Смуга демодулятора {mode.upper()}, кГц (0.5–250)")
            e.editingFinished.connect(self._commit_bw_entries)
            bw_row.addWidget(e)
            self.bw_entries[mode] = e
        bw_row.addStretch(1)
        lay.addLayout(bw_row)

        wb_row = QHBoxLayout()
        wb_row.setSpacing(6)
        wb_row.addWidget(make_label("Широкосмуговий скан:", muted=True))
        wb_row.addWidget(make_label("Каналів", muted=True))
        self.wb_channels_entry = QLineEdit("3")
        self.wb_channels_entry.setFixedWidth(42)
        self.wb_channels_entry.setToolTip(
            "Скільки частот одночасно записувати в одній смузі приймача (1–32). "
            "Для Fobos SDR на 50 МГц можна ставити 10 і більше."
        )
        wb_row.addWidget(self.wb_channels_entry)
        wb_row.addWidget(make_label("Ширина плитки, %", muted=True))
        self.wb_tile_entry = QLineEdit("0")
        self.wb_tile_entry.setFixedWidth(48)
        self.wb_tile_entry.setToolTip(
            "Ширина однієї плитки широкосмугового сканування у відсотках від поточної "
            "смуги приймача. 0 — авто (84 % смуги, але не більше 16.8 МГц); 5–100 — "
            "відсоток смуги. Застосовується кнопкою «Застосувати»."
        )
        wb_row.addWidget(self.wb_tile_entry)
        self.wb_tile_hint = make_label("", hint=True)
        wb_row.addWidget(self.wb_tile_hint)
        self.wb_nearest_peak = QCheckBox("Частота найближче до піка")
        self.wb_nearest_peak.setToolTip(
            "Увімкнено — з кількох точок профілю на одному видимому піку брати "
            "найближчу до центру піка; вимкнено — найнижчу частоту плато (як було)."
        )
        self.wb_nearest_peak.toggled.connect(self._on_wb_changed)
        wb_row.addWidget(self.wb_nearest_peak)
        wb_row.addStretch(1)
        lay.addLayout(wb_row)

        params = QHBoxLayout()
        params.setSpacing(6)
        self.squelch_entry = QLineEdit("8.5")
        self.squelch_entry.setFixedWidth(62)
        self.min_entry = QLineEdit("400")
        self.min_entry.setFixedWidth(92)
        self.hang_entry = QLineEdit("1200")
        self.hang_entry.setFixedWidth(92)
        self.max_record_entry = QLineEdit("0")
        self.max_record_entry.setFixedWidth(72)
        self.max_record_entry.setToolTip("0 — використовувати значення з налаштувань сервера")
        for label_text, widget in (
            ("Поріг SNR, дБ", self.squelch_entry),
            ("Мін. сигнал, мс", self.min_entry),
            ("Утримання, мс", self.hang_entry),
            ("Макс. запис, с", self.max_record_entry),
        ):
            params.addWidget(make_label(label_text, muted=True))
            params.addWidget(widget)
        params.addWidget(make_label("(0 — як на сервері)", hint=True))
        params.addStretch(1)
        lay.addLayout(params)

        apply_row = QHBoxLayout()
        apply_row.setSpacing(10)
        self.apply_btn = make_button("Застосувати", primary=True)
        self.apply_btn.clicked.connect(self.apply_profile)
        self.profile_status = make_label("", hint=True)
        apply_row.addWidget(self.apply_btn)
        apply_row.addWidget(self.profile_status)
        apply_row.addStretch(1)
        lay.addLayout(apply_row)
        return card

    def _rebuild_rows(self) -> None:
        while self.rows_layout.count():
            item = self.rows_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._rows = []
        for idx, entry in enumerate(self.profile_entries):
            row_w = QWidget()
            row = QHBoxLayout(row_w)
            row.setContentsMargins(0, 2, 0, 2)
            row.setSpacing(6)
            refs: dict = {"widget": row_w}
            enabled = QCheckBox()
            enabled.setChecked(bool(entry.get("enabled", True)))
            enabled.setFixedWidth(24)
            row.addWidget(enabled)
            refs["enabled"] = enabled
            kind = QComboBox()
            kind.addItems(["freq", "range"])
            kind.setCurrentIndex(0 if entry.get("kind", "freq") == "freq" else 1)
            kind.setFixedWidth(108)
            kind.currentIndexChanged.connect(lambda _i, r=refs: self._on_kind_changed(r))
            row.addWidget(kind)
            refs["kind"] = kind
            freq_box = QWidget()
            fl = QHBoxLayout(freq_box)
            fl.setContentsMargins(0, 0, 0, 0)
            fl.setSpacing(5)
            if entry.get("kind", "freq") == "freq":
                freq = QLineEdit(str(round(float(entry.get("freq") or 145_500_000) / 1e6, 6)))
                freq.setFixedWidth(112)
                fl.addWidget(freq)
                refs["freq"] = freq
                fl.addWidget(make_label("MHz", muted=True))
                bs = QCheckBox("Пошук по смузі")
                bs.setChecked(bool(entry.get("band_search", False)))
                bs.setToolTip(
                    "Для частоти: слухати всю поточну смугу приймача навколо цієї "
                    "частоти і записувати будь-який сигнал поруч, навіть якщо на самій "
                    "частоті сигналу немає. Вимкнено — слухати лише цю частоту."
                )
                fl.addWidget(bs)
                refs["band_search"] = bs
            else:
                start = QLineEdit(str(round(float(entry.get("start") or 144_000_000) / 1e6, 6)))
                end = QLineEdit(str(round(float(entry.get("end") or 146_000_000) / 1e6, 6)))
                step = QLineEdit(str(float(entry.get("step") or 12_500) / 1000.0))
                for e in (start, end, step):
                    e.setFixedWidth(102)
                fl.addWidget(start)
                fl.addWidget(make_label("—", muted=True))
                fl.addWidget(end)
                fl.addWidget(step)
                fl.addWidget(make_label("кГц крок", muted=True))
                refs.update(start=start, end=end, step=step)
            fl.addStretch(1)
            row.addWidget(freq_box, 1)
            refs["freq_box"] = freq_box
            mode = QComboBox()
            mode.addItems(B.SPEC_MODES)
            m = str(entry.get("mode", "nfm"))
            mode.setCurrentIndex(B.SPEC_MODES.index(m) if m in B.SPEC_MODES else 0)
            mode.setFixedWidth(96)
            row.addWidget(mode)
            refs["mode"] = mode
            name = QLineEdit(str(entry.get("name") or ""))
            name.setPlaceholderText("назва")
            name.setFixedWidth(250)
            row.addWidget(name)
            refs["name"] = name
            delete = make_button("✕", tooltip="Видалити рядок")
            delete.setFixedWidth(34)
            delete.clicked.connect(lambda _c=False, r=refs: self._delete_row(r))
            row.addWidget(delete)
            refs["delete"] = delete
            self._rows.append(refs)
            self.rows_layout.addWidget(row_w)
        self.rows_layout.addStretch(1)

    def _on_kind_changed(self, refs: dict) -> None:
        self._collect_rows()
        idx = next((i for i, r in enumerate(self._rows) if r is refs), -1)
        if 0 <= idx < len(self.profile_entries):
            entry = self.profile_entries[idx]
            kind = "freq" if refs["kind"].currentIndex() == 0 else "range"
            if entry.get("kind") != kind:
                entry["kind"] = kind
                entry["band_search"] = False
                self._rebuild_rows()

    def _delete_row(self, refs: dict) -> None:
        self._collect_rows()
        idx = next((i for i, r in enumerate(self._rows) if r is refs), -1)
        if 0 <= idx < len(self.profile_entries):
            del self.profile_entries[idx]
            self._rebuild_rows()

    def _collect_rows(self) -> None:
        if len(self._rows) != len(self.profile_entries):
            return
        for entry, row in zip(self.profile_entries, self._rows):
            entry["enabled"] = bool(row["enabled"].isChecked())
            entry["mode"] = B.SPEC_MODES[row["mode"].currentIndex()] if 0 <= row["mode"].currentIndex() < len(B.SPEC_MODES) else "nfm"
            entry["name"] = row["name"].text().strip() or None
            if entry.get("kind") == "freq" and "freq" in row:
                try:
                    entry["freq"] = int(round(float(row["freq"].text().strip().replace(",", ".")) * 1e6))
                except ValueError:
                    entry["freq"] = int(entry.get("freq") or 0)
                bs = row.get("band_search")
                entry["band_search"] = bool(bs.isChecked()) if bs is not None else False
                entry.setdefault("step", 12_500)
            elif entry.get("kind") == "range" and "start" in row:
                try:
                    entry["start"] = int(round(float(row["start"].text().strip().replace(",", ".")) * 1e6))
                except ValueError:
                    pass
                try:
                    entry["end"] = int(round(float(row["end"].text().strip().replace(",", ".")) * 1e6))
                except ValueError:
                    pass
                try:
                    entry["step"] = max(1000, int(round(float(row["step"].text().strip().replace(",", ".")) * 1000)))
                except ValueError:
                    entry["step"] = 12_500
                entry["band_search"] = False

    def collect_entries(self) -> list[dict]:
        self._collect_rows()
        return [copy.deepcopy(e) for e in self.profile_entries]

    def _add_freq(self) -> None:
        self._collect_rows()
        self.profile_entries.append({
            "kind": "freq", "freq": 145_500_000, "mode": "nfm",
            "enabled": True, "band_search": False, "name": None, "step": 12_500,
        })
        self._rebuild_rows()

    def _add_range(self) -> None:
        self._collect_rows()
        self.profile_entries.append({
            "kind": "range", "start": 144_000_000, "end": 146_000_000,
            "step": 12_500, "mode": "nfm", "enabled": True,
            "band_search": False, "name": None,
        })
        self._rebuild_rows()

    def _import_proscan(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Імпорт списку ProScan", "",
            "ProScan (*.csv *.html *.htm);;Усі файли (*)",
        )
        if not path:
            return
        try:
            channels = proscan.import_channels(path)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Імпорт ProScan", str(exc))
            return
        self._collect_rows()
        entries = [copy.deepcopy(e) for e in self.profile_entries]
        added, count, duplicates = proscan.merge_import(entries, channels)
        if count:
            self.profile_entries = entries + added
            self._rebuild_rows()
        text = f"Додано {count}" + (f", вже є {duplicates}" if duplicates else "")
        self.proscan_status.setText(text)
        self.win.set_status(f"ProScan: {text} — натисніть «Застосувати профіль»")

    def _export_proscan(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self, "Експорт списку ProScan", "sdrscan-proscan.csv",
            "ProScan CSV (*.csv);;ProScan HTML (*.html *.htm)",
        )
        if not path:
            return
        if not Path(path).suffix:
            path += ".csv"
        entries = self.collect_entries()
        channels, skipped = proscan.expand(entries)
        try:
            proscan.export_channels(
                path, str(self.profile.get("name") or "sdrscan"), channels, datetime.now()
            )
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Експорт ProScan", str(exc))
            return
        text = f"Експортовано {len(channels)}"
        if skipped:
            text += f", пропущено діапазонів: {skipped}"
        self.proscan_status.setText(text)
        self.win.set_status("ProScan: " + text)

    def _clear_profile(self) -> None:
        self._collect_rows()
        if not self.profile_entries:
            self.proscan_status.setText("Список уже порожній")
            return
        answer = QMessageBox.question(
            self, "Очистити список",
            f"Очистити всі записи із списку ({len(self.profile_entries)})?",
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.profile_entries = []
            self._rebuild_rows()
            self.proscan_status.setText("Список очищено — натисніть «Застосувати профіль»")
            self.win.set_status("Список профілю очищено")

    def apply_profile_form(self, profile: dict) -> None:
        if not isinstance(profile, dict):
            return
        self.profile = copy.deepcopy(profile)
        entries = profile.get("entries") if isinstance(profile.get("entries"), list) else []
        self.profile_entries = []
        for item in entries:
            if not isinstance(item, dict):
                continue
            e = copy.deepcopy(item)
            e.setdefault("kind", "freq")
            e.setdefault("enabled", True)
            e.setdefault("mode", "nfm")
            e["band_search"] = bool(e.get("band_search", False)) if e.get("kind") == "freq" else False
            self.profile_entries.append(e)
        self._rebuild_rows()
        self.squelch_entry.setText(str(profile.get("squelch_db", 8.5)))
        self.min_entry.setText(str(profile.get("min_signal_ms", 400)))
        self.hang_entry.setText(str(profile.get("hang_ms", 1200)))
        self.max_record_entry.setText(str(profile.get("max_record_seconds", 0)))
        ignored = profile.get("ignored_freqs")
        if isinstance(ignored, list):
            self.ignored_freqs = {
                int(x) for x in ignored if str(x).lstrip("-").isdigit() and int(x) > 0
            }
            self.update_ignored_btn()
        self.profile_status.setText(
            f"Профіль <{profile.get('name') or 'default'}>, записів: {len(self.profile_entries)}"
        )
        try:
            self.win.squelch = float(profile.get("squelch_db", self.win.squelch))
        except (TypeError, ValueError):
            pass
        try:
            self.win.spec_panel.on_profile(profile)
        except Exception:
            pass

    def profile_payload(self) -> dict:
        def read_float(entry: QLineEdit, fallback: float) -> float:
            try:
                value = float(entry.text().strip().replace(",", "."))
                if math.isfinite(value):
                    return value
            except Exception:
                pass
            return fallback

        squelch = max(0.0, min(60.0, read_float(
            self.squelch_entry, float(self.profile.get("squelch_db", 8.5) or 8.5))))
        min_signal = int(max(0.0, min(60_000.0, read_float(
            self.min_entry, float(self.profile.get("min_signal_ms", 400) or 400)))))
        hang = int(max(0.0, min(60_000.0, read_float(
            self.hang_entry, float(self.profile.get("hang_ms", 1200) or 1200)))))
        max_record = int(max(0.0, min(3600.0, read_float(
            self.max_record_entry, float(self.profile.get("max_record_seconds", 0) or 0)))))
        return {
            "name": str(self.profile.get("name") or "default"),
            "entries": self.collect_entries(),
            "ignored_freqs": sorted(int(x) for x in self.ignored_freqs if int(x) > 0),
            "squelch_db": squelch,
            "min_signal_ms": min_signal,
            "hang_ms": hang,
            "settle_ms": int(self.profile.get("settle_ms", 60) or 60),
            "measure_ms": int(self.profile.get("measure_ms", 80) or 80),
            "max_record_seconds": max_record,
        }

    def _commit_bw_entries(self) -> None:
        changed = False
        for mode, entry in self.bw_entries.items():
            try:
                khz = float(entry.text().strip().replace(",", "."))
            except ValueError:
                khz = None
            if khz is None or not math.isfinite(khz) or not (0.5 <= khz <= 250.0):
                entry.setText(f"{self.win.bandwidth_by_mode.get(mode, 200.0):g}")
                continue
            if abs(self.win.bandwidth_by_mode.get(mode, 200.0) - khz) > 1e-9:
                self.win.bandwidth_by_mode[mode] = khz
                changed = True
        if changed:
            self.win.spec_panel.plot.set_bandwidth(self.win.bandwidth_by_mode.get(self.win.spec_panel.mode, 200.0))
            self.win.spec_panel.bw_entry.setText(f"{self.win.bandwidth_by_mode.get(self.win.spec_panel.mode, 200.0):g}")

    def sync_bandwidth_fields(self) -> None:
        for mode, entry in self.bw_entries.items():
            if entry.hasFocus():
                continue
            text = f"{self.win.bandwidth_by_mode.get(mode, 200.0):g}"
            if entry.text() != text:
                entry.setText(text)

    def _on_wb_changed(self, _checked: bool = False) -> None:
        if self._syncing_wideband:
            return
        self._wb_dirty = True

    def send_wideband_config(self, show_errors: bool = False) -> bool:
        try:
            channels = int(float(self.wb_channels_entry.text().strip().replace(",", ".")))
        except ValueError:
            channels = 3
        channels = max(1, min(32, channels))
        self.wb_channels_entry.setText(str(channels))
        try:
            tile = B.normalize_wideband_tile_percent(self.wb_tile_entry.text().strip() or "0")
        except ValueError:
            if show_errors:
                self.win.set_status("Некоректна ширина плитки: потрібно 0 або 5…100 %")
            return False
        self.wb_tile_entry.setText("0" if tile == 0 else f"{tile:g}")
        self._wb_dirty = False
        if self.win.connected:
            self.win.send({
                "type": "wideband_config", "channels": channels,
                "tile_percent": tile, "nearest_peak": bool(self.wb_nearest_peak.isChecked()),
            })
        return True

    def apply_profile(self) -> None:
        self._collect_rows()
        if not self.send_wideband_config(show_errors=True):
            return
        profile = self.profile_payload()
        self.win.squelch = float(profile.get("squelch_db", 8.5))
        if not self.win.connected:
            self.win.set_status("немає з'єднання")
            return
        self.win.send({"type": "profile", "profile": profile})
        self._commit_bw_entries()
        for mode in B.SPEC_MODES:
            self.win.spec_panel._send_bandwidth_for_mode(mode)
        self.profile_status.setText("Профіль застосовано")
        self.win.spec_panel.squelch = float(profile["squelch_db"])
        self.win.spec_panel.plot.set_squelch(self.win.spec_panel.squelch)
        self.win.spec_panel.threshold_label.setText(f"Поріг SNR: {self.win.spec_panel.squelch:.1f} дБ")
        self.win.set_status("профіль надіслано")

    def sync_wideband_from_state(self, state: dict) -> None:
        self._syncing_wideband = True
        try:
            channels = state.get("wideband_scan_channels")
            if isinstance(channels, (int, float)) and not self.wb_channels_entry.hasFocus():
                value = max(1, min(32, int(channels)))
                if self.wb_channels_entry.text() != str(value):
                    self.wb_channels_entry.setText(str(value))
            tile = state.get("wideband_tile_percent")
            if isinstance(tile, (int, float)) and not self.wb_tile_entry.hasFocus():
                value = float(tile)
                text = "0" if value < 5 else f"{round(value, 1):g}"
                if self.wb_tile_entry.text() != text:
                    self.wb_tile_entry.setText(text)
            nearest = state.get("wideband_nearest_peak")
            if isinstance(nearest, bool) and not self._wb_dirty:
                if self.wb_nearest_peak.isChecked() != nearest:
                    self.wb_nearest_peak.setChecked(nearest)
            tile_hz = state.get("wideband_tile_hz")
            if isinstance(tile_hz, (int, float)) and tile_hz > 0:
                self.wb_tile_hint.setText(f"≈ {float(tile_hz)/1e6:.2f} МГц")
            else:
                self.wb_tile_hint.setText("")
        finally:
            self._syncing_wideband = False

    def update_ignored_btn(self) -> None:
        count = len(self.ignored_freqs)
        self.ignored_btn.setText(f"Пропущені частоти ({count})…" if count else "Пропущені частоти…")

    # ---------------------------------------------------------- recordings
    def _build_recordings(self) -> QWidget:
        columns = QHBoxLayout()
        columns.setContentsMargins(0, 0, 0, 0)
        columns.setSpacing(8)
        server_card = make_card()
        sl = QVBoxLayout(server_card)
        sl.setContentsMargins(12, 10, 12, 10)
        sl.setSpacing(6)
        sl.addWidget(make_label("ЗАПИСИ (СЕРВЕР)", section=True))
        self.server_list = QListWidget()
        self.server_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.server_list.itemDoubleClicked.connect(lambda _i: self.play_server_selected())
        sl.addWidget(self.server_list, 1)
        sb = QHBoxLayout()
        sb.setSpacing(6)
        b = make_button("▶ Відтворити")
        b.clicked.connect(self.play_server_selected)
        sb.addWidget(b)
        self.pause_server_btn = make_button("⏸ Пауза")
        self.pause_server_btn.clicked.connect(lambda: self.win.toggle_pause_playback("server"))
        sb.addWidget(self.pause_server_btn)
        b = make_button("⬇ Зберегти як…")
        b.clicked.connect(self.save_server_selected)
        sb.addWidget(b)
        b = make_button("Не записувати частоту", tooltip="Додати частоту вибраного запису до пропущених")
        b.clicked.connect(self.ignore_selected_freq)
        sb.addWidget(b)
        sb.addStretch(1)
        sl.addLayout(sb)
        columns.addWidget(server_card, 1)

        local_card = make_card()
        ll = QVBoxLayout(local_card)
        ll.setContentsMargins(12, 10, 12, 10)
        ll.setSpacing(6)
        lh = QHBoxLayout()
        lh.addWidget(make_label("ЛОКАЛЬНІ ЗАПИСИ", section=True))
        lh.addStretch(1)
        sync = make_button("⟳ Синхронізувати")
        sync.clicked.connect(self.start_sync)
        lh.addWidget(sync)
        ll.addLayout(lh)
        self.sync_label = make_label("додано: 0", hint=True)
        ll.addWidget(self.sync_label)
        self.delete_after_check = QCheckBox("Видаляти з сервера після синхронізації")
        self.delete_after_check.setChecked(bool(self.win.settings.get("delete_after_sync", False)))
        self.delete_after_check.toggled.connect(self._on_delete_after_toggled)
        ll.addWidget(self.delete_after_check)
        folder_row = QHBoxLayout()
        folder_row.setSpacing(6)
        folder_row.addWidget(make_label("Тека:", muted=True))
        self.folder_label = make_label(str(self.win.store.dir), muted=True)
        self.folder_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.folder_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        folder_row.addWidget(self.folder_label, 1)
        ch = make_button("Змінити")
        ch.clicked.connect(self._choose_folder)
        folder_row.addWidget(ch)
        ll.addLayout(folder_row)
        self.local_list = QListWidget()
        self.local_list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self.local_list.itemDoubleClicked.connect(lambda _i: self.play_local_selected())
        ll.addWidget(self.local_list, 1)
        lb = QHBoxLayout()
        lb.setSpacing(6)
        b = make_button("▶ Відтворити")
        b.clicked.connect(self.play_local_selected)
        lb.addWidget(b)
        self.pause_local_btn = make_button("⏸ Пауза")
        self.pause_local_btn.clicked.connect(lambda: self.win.toggle_pause_playback("local"))
        lb.addWidget(self.pause_local_btn)
        b = make_button("📂 Тека")
        b.clicked.connect(self._open_recordings_folder)
        lb.addWidget(b)
        b = make_button("✕ Видалити")
        b.clicked.connect(self.delete_local_selected)
        lb.addWidget(b)
        b = make_button("🗑 Очистити")
        b.clicked.connect(self.clear_local)
        lb.addWidget(b)
        lb.addStretch(1)
        ll.addLayout(lb)
        columns.addWidget(local_card, 1)
        host = QWidget()
        host.setLayout(columns)
        self.refresh_local()
        return host

    def _toggle_settings(self) -> None:
        self.settings_open = not self.settings_open
        self.stack.setCurrentWidget(self.settings_page if self.settings_open else self.recordings_page)
        self.settings_toggle.setText("▾  Налаштування частот" if self.settings_open else "▸  Налаштування частот")

    def set_manual_recording(self, active: bool) -> None:
        self.manual_recording = bool(active)
        self.record_btn.setText("■ Стоп запису" if self.manual_recording else "● Запис")
        self.record_btn.setProperty("danger", True)
        self.record_btn.style().unpolish(self.record_btn)
        self.record_btn.style().polish(self.record_btn)

    def set_live(self, live: bool) -> None:
        self.live = bool(live)
        self.live_btn.setText("🔊 Live" if self.live else "🔇 Live")

    def _set_manual_recording(self, active: bool) -> None:
        self.set_manual_recording(active)

    # ------------------------------------------------------------- controls
    def _send(self, payload: dict) -> None:
        if self.win.connected:
            self.win.send(payload)
        else:
            self.win.set_status("немає з'єднання")

    def _step_khz(self) -> float:
        for entry in (self.step_entry, self.win.spec_panel.step_entry):
            try:
                value = float(entry.text().strip().replace(",", "."))
                if math.isfinite(value) and value > 0:
                    return value
            except Exception:
                continue
        return 5.0

    def _on_step_edited(self) -> None:
        if self._step_syncing:
            return
        try:
            value = float(self.step_entry.text().strip().replace(",", "."))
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
        self._tune_manual(mhz, self._current_mode())

    def _current_mode(self) -> str:
        idx = self.mode_combo.currentIndex()
        return B.SPEC_MODES[idx] if 0 <= idx < len(B.SPEC_MODES) else "nfm"

    def _tune_from_entry(self) -> None:
        try:
            mhz = float(self.tune_entry.text().strip().replace(",", "."))
        except ValueError:
            self.win.set_status("Некоректна частота")
            return
        self._tune_manual(mhz, self._current_mode())

    def _tune_manual(self, mhz: float, mode: str) -> None:
        if mode not in B.SPEC_MODES:
            mode = "nfm"
        mhz = max(0.1, min(9000.0, float(mhz)))
        text = f"{mhz:.4f}"
        self.tune_entry.setText(text)
        self.win.spec_panel.tune_entry.setText(text)
        self._syncing = True
        try:
            self.mode_combo.setCurrentIndex(B.SPEC_MODES.index(mode))
            self.win.spec_panel.mode_combo.setCurrentIndex(B.SPEC_MODES.index(mode))
        finally:
            self._syncing = False
        self.win.set_manual_recording(False)
        if self.win.connected:
            self.win.send({"type": "tune", "freq": int(round(mhz * 1e6)), "mode": mode})
            self.win.spec_panel._send_bandwidth_for_mode(mode)
        self.win.set_status(f"Налаштовано {mhz:.4f} МГц")

    def _on_mode_changed(self, index: int) -> None:
        if self._syncing or not (0 <= index < len(B.SPEC_MODES)):
            return
        mode = B.SPEC_MODES[index]
        self.win.set_mode(mode, from_panel=self)

    def set_mode(self, mode: str, from_panel=None) -> None:
        if mode not in B.SPEC_MODES:
            return
        self._mode_syncing = True
        try:
            if self.mode_combo.currentIndex() != B.SPEC_MODES.index(mode):
                self.mode_combo.setCurrentIndex(B.SPEC_MODES.index(mode))
            if from_panel is not self.win.spec_panel:
                idx = B.SPEC_MODES.index(mode)
                if self.win.spec_panel.mode_combo.currentIndex() != idx:
                    self.win.spec_panel.mode_combo.setCurrentIndex(idx)
        finally:
            self._mode_syncing = False

    def set_tuned_display(self, text: str, mode: str, from_spec: bool = False) -> None:
        if not self.tune_entry.hasFocus() and self.tune_entry.text() != text:
            self.tune_entry.setText(text)
        if mode in B.SPEC_MODES:
            idx = B.SPEC_MODES.index(mode)
            if self.mode_combo.currentIndex() != idx:
                self._mode_syncing = True
                try:
                    self.mode_combo.setCurrentIndex(idx)
                finally:
                    self._mode_syncing = False

    def set_squelch_display(self, value: float) -> None:
        if not self.squelch_entry.hasFocus():
            self.squelch_entry.setText(f"{value:.1f}")

    # ----------------------------------------------------------- server state
    def apply_state(self, state: dict) -> None:
        if not isinstance(state, dict):
            return
        self.win.last_state = dict(state)
        name = str(state.get("state", "idle"))
        self.state_label.setText(name)
        colors = {
            "scanning": "#39d98a", "recording": "#ffd166", "listening": "#39d98a",
            "error": "#ff5d5d", "idle": "#c6d4e2",
        }
        self.state_label.setStyleSheet(f"color: {colors.get(name, '#c6d4e2')};")
        freq = int(state.get("freq", 0) or 0)
        self.freq_label.setText(f"{freq/1e6:.4f} MHz" if freq else "—")
        mode = str(state.get("mode", "") or "")
        self.mode_label.setText(mode.upper())
        try:
            rssi = float(state.get("rssi", -100.0) or -100.0)
            snr = float(state.get("snr", 0.0) or 0.0)
        except (TypeError, ValueError):
            rssi, snr = -100.0, 0.0
        self.rssi_label.setText(f"{rssi:.1f} dBFS")
        self.snr_label.setText(f"{snr:.1f} дБ")
        self.rssi_bar.setValue(int(max(0, min(100, round((rssi + 120.0) / 120.0 * 100)))))
        self.snr_bar.setValue(int(max(0, min(100, round(snr / 30.0 * 100)))))
        decoder = state.get("decoder") if isinstance(state.get("decoder"), dict) else None
        if mode in ("p25", "dmr", "nxdn", "nxdn96"):
            if not decoder:
                line = f"Декодер {mode.upper()}: немає даних від сервера"
            elif not decoder.get("available", False):
                line = f"Декодер {mode.upper()}: DSD-FME не знайдено на сервері"
            elif not decoder.get("running", False):
                line = f"Декодер {mode.upper()}: запуск…"
            else:
                parts = [f"Декодер {mode.upper()}",
                         "синхронізація ✓" if decoder.get("sync") else "очікування сигналу"]
                for key, label in (("trunking", "транкинг"), ("nac", "NAC"), ("ran", "RAN"),
                                   ("cc", "CC"), ("tg", "TG"), ("src", "SRC")):
                    val = decoder.get(key)
                    if val is True or (val is not None and val is not False and key != "trunking"):
                        parts.append(label if key == "trunking" else f"{label} {val}")
                line = " · ".join(parts)
            self.decoder_label.setText(line)
            self.decoder_label.setVisible(True)
        else:
            self.decoder_label.setVisible(False)
        if isinstance(state.get("manual_record"), bool):
            if bool(state["manual_record"]) != self.manual_recording:
                self.set_manual_recording(bool(state["manual_record"]))
        self.sync_wideband_from_state(state)
        if isinstance(state.get("bandwidth_by_mode"), dict):
            for key, value in state["bandwidth_by_mode"].items():
                m = str(key).lower()
                if m in B.SPEC_MODES:
                    try:
                        khz = float(value) / 1000.0
                        if 0.5 <= khz <= 250.0:
                            self.win.bandwidth_by_mode[m] = khz
                    except (TypeError, ValueError):
                        pass
        active_bw = state.get("bandwidth_hz")
        if isinstance(active_bw, (int, float)) and active_bw > 0 and mode.lower() in B.SPEC_MODES:
            self.win.bandwidth_by_mode[mode.lower()] = float(active_bw) / 1000.0
        self.sync_bandwidth_fields()
        self.sync_tuning_from_state(state)

    def sync_tuning_from_state(self, state: dict) -> None:
        try:
            freq = int(state.get("freq") or 0)
        except (TypeError, ValueError):
            freq = 0
        if freq <= 0:
            return
        mode = str(state.get("mode") or "").strip().lower()
        if mode not in B.SPEC_MODES:
            mode = "nfm"
        self.set_mode(mode)
        text = f"{freq / 1e6:.4f}"
        if not self.tune_entry.hasFocus() and self.tune_entry.text() != text:
            self.tune_entry.setText(text)
        if not self.win.spec_panel.tune_entry.hasFocus() and self.win.spec_panel.tune_entry.text() != text:
            self.win.spec_panel.tune_entry.setText(text)
        bw = self.win.bandwidth_by_mode.get(mode, 200.0)
        self.win.spec_panel.bw_entry.setText(f"{bw:g}")
        self.win.spec_panel.plot.set_bandwidth(bw)
        self.win.spec_panel.mode = mode
        self.win.spec_panel._refresh_labels(state)

    # --------------------------------------------------------- recordings UI
    def set_server_recordings(self, items: list[dict]) -> None:
        self.signals = [dict(x) for x in items if isinstance(x, dict)]
        self._refresh_server_list()

    def upsert_signal(self, rec: dict) -> None:
        if not isinstance(rec, dict):
            return
        rid = rec.get("id")
        if not rid:
            return
        for i, item in enumerate(self.signals):
            if item.get("id") == rid:
                self.signals[i] = dict(rec)
                break
        else:
            self.signals.insert(0, dict(rec))
        self._refresh_server_list()

    def _refresh_server_list(self) -> None:
        selected = self.server_list.currentRow()
        self.server_list.blockSignals(True)
        self.server_list.clear()
        for rec in self.signals:
            suffix = "  локально" if self.win.store.has(str(rec.get("id") or "")) else ""
            self.server_list.addItem(B.display_recording(rec, suffix))
        if 0 <= selected < self.server_list.count():
            self.server_list.setCurrentRow(selected)
        elif self.server_list.count() > 0:
            self.server_list.setCurrentRow(0)
        self.server_list.blockSignals(False)

    def refresh_local(self) -> None:
        self.win.store.reconcile()
        self.local_items = self.win.store.all()
        selected = self.local_list.currentRow()
        self.local_list.blockSignals(True)
        self.local_list.clear()
        for item in self.local_items:
            self.local_list.addItem(B.display_recording(item, "  локально"))
        if 0 <= selected < self.local_list.count():
            self.local_list.setCurrentRow(selected)
        elif self.local_list.count() > 0:
            self.local_list.setCurrentRow(0)
        self.local_list.blockSignals(False)
        self.folder_label.setText(str(self.win.store.dir))
        self._refresh_server_list()
        try:
            self.win.analysis_panel.refresh_local_combo()
        except Exception:
            pass

    def play_server_selected(self) -> None:
        idx = self.server_list.currentRow()
        if idx < 0 and self.signals:
            idx = 0
            self.server_list.setCurrentRow(0)
        if 0 <= idx < len(self.signals):
            self.win.play_server_recording(self.signals[idx])

    def play_local_selected(self) -> None:
        idx = self.local_list.currentRow()
        if idx < 0 and self.local_items:
            idx = 0
            self.local_list.setCurrentRow(0)
        if 0 <= idx < len(self.local_items):
            self.win.play_record_file(self.local_items[idx]["path"], "local")

    def save_server_selected(self) -> None:
        idx = self.server_list.currentRow()
        if not (0 <= idx < len(self.signals)):
            return
        rec = self.signals[idx]
        rid = str(rec.get("id") or "")
        if not rid:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Зберегти запис", f"{float(rec.get('freq') or 0)/1e6:.4f}MHz_{rid}.wav",
            "WAV (*.wav)",
        )
        if not path:
            return
        self.win.set_status("Збереження запису…")

        def worker() -> None:
            try:
                data = self.win.backend.download(rid)
                if not data:
                    raise RuntimeError("порожній файл")
                Path(path).write_bytes(data)
                self.win.status_signal.emit(f"збережено: {path}")
            except Exception as exc:  # noqa: BLE001
                self.win.status_signal.emit(f"помилка: {exc}")

        threading.Thread(target=worker, daemon=True).start()

    def ignore_selected_freq(self) -> None:
        idx = self.server_list.currentRow()
        if not (0 <= idx < len(self.signals)):
            return
        try:
            freq = int(self.signals[idx].get("freq") or 0)
        except (TypeError, ValueError):
            freq = 0
        if freq <= 0:
            return
        if self.win.connected:
            self.win.send({"type": "ignore_freq", "freq": freq, "ignored": True})
            self.win.set_status(f"Частоту {freq/1e6:.4f} МГц додано до пропущених")

    def _choose_folder(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "Тека локальних записів", str(self.win.store.dir))
        if not directory:
            return
        self.win.store.change_directory(Path(directory))
        self.win.save_client_setting(recordings_dir=directory)
        self.refresh_local()

    def _open_recordings_folder(self) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.win.store.dir)))

    def delete_local_selected(self) -> None:
        idx = self.local_list.currentRow()
        if not (0 <= idx < len(self.local_items)):
            return
        item = self.local_items[idx]
        self.win.store.delete(str(item.get("id") or ""))
        self.refresh_local()

    def clear_local(self) -> None:
        if not self.local_items:
            return
        answer = QMessageBox.question(self, "Очистити локальні записи", "Видалити всі локальні записи?")
        if answer == QMessageBox.StandardButton.Yes:
            self.win.store.clear_all()
            self.refresh_local()

    def _on_delete_after_toggled(self, checked: bool) -> None:
        self.win.save_client_setting(delete_after_sync=bool(checked))

    def start_sync(self) -> None:
        if self._sync_busy or not self.win.connected:
            return
        self._sync_busy = True
        self.sync_label.setText("синхронізація…")
        delete_after = bool(self.delete_after_check.isChecked())

        def worker() -> None:
            added = 0
            deleted = 0
            try:
                rows = self.win.backend.fetch_recordings(0)
                for rec in rows:
                    rid = str(rec.get("id") or "")
                    if not rid or self.win.store.has(rid):
                        continue
                    try:
                        data = self.win.backend.download(rid)
                        if not data:
                            continue
                        path = self.win.store.new_path(
                            str(rec.get("started_at") or ""), int(rec.get("freq") or 0),
                            rec.get("name"),
                        )
                        path.write_bytes(data)
                        item = dict(rec)
                        item["id"] = rid
                        item["path"] = str(path)
                        item["source"] = "local"
                        self.win.store.add(item)
                        added += 1
                    except Exception:
                        continue
                if delete_after:
                    for rec in rows:
                        rid = str(rec.get("id") or "")
                        if not rid:
                            continue
                        try:
                            self.win.backend.delete_recording(rid)
                            deleted += 1
                        except Exception:
                            pass
            except Exception as exc:  # noqa: BLE001
                self.win.status_signal.emit(f"Синхронізація: {exc}")
            self.sync_done_signal.emit(added, deleted)
            self.win.status_signal.emit(
                f"Синхронізація завершена: додано {added}" + (f", видалено з сервера {deleted}" if deleted else "")
            )

        threading.Thread(target=worker, daemon=True).start()
