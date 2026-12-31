# SPDX-License-Identifier: GPL-3.0-or-later
"""SDR Scan Qt client for Linux (PySide6 / Qt 6 Widgets)."""
from __future__ import annotations

import copy
import json
import math
import os
import re
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal, QUrl, QPoint
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPixmap, QFont
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow,
    QMessageBox, QPushButton, QScrollArea, QSizeGrip, QSizePolicy, QStackedWidget,
    QVBoxLayout, QWidget, QButtonGroup, QTableWidget, QTableWidgetItem,
    QCheckBox, QPlainTextEdit, QDialog, QDialogButtonBox, QFormLayout,
    QInputDialog,
)

_APP_DIR = Path(__file__).resolve().parent
_LINUX_DIR = _APP_DIR.parent
for _p in (
    _APP_DIR,
    _LINUX_DIR / "sdrscan_gtk",
    _LINUX_DIR / "common",
    _LINUX_DIR.parents[1] / "shared",
):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import live_filter as live_audio_filter  # noqa: E402
import iq_api  # noqa: E402

import qt_backend as B  # noqa: E402
import qt_theme as T  # noqa: E402
from qt_widgets import make_button, make_card, make_label, make_hline  # noqa: E402
from qt_scanner import ScannerPanel  # noqa: E402
from qt_spectrum import SpectrumPanel  # noqa: E402

try:
    from qt_dialogs import IgnoredFreqsDialog, RecordFilterDialog, TaskManagerWindow
except Exception:  # noqa: BLE001
    IgnoredFreqsDialog = RecordFilterDialog = TaskManagerWindow = None
try:
    from qt_analysis import AnalysisPanel
except Exception:  # noqa: BLE001
    AnalysisPanel = None
try:
    import qt_update
except Exception:  # noqa: BLE001
    qt_update = None


class TitleBar(QWidget):
    def __init__(self, win: "MainWindow") -> None:
        super().__init__(win)
        self.win = win
        self.setObjectName("TitleBar")
        self.setFixedHeight(46)
        self._drag_offset: QPoint | None = None
        self._build()

    def _build(self) -> None:
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(
            "#TitleBar { background-color: %s; border-bottom: 1px solid #1c2937; }"
            "QLabel[hdr='true'] { font-size: 11px; color: #8b98a5; }" % T.CARD
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 0, 0, 0)
        lay.setSpacing(6)

        logo = QWidget()
        logo.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        ll = QHBoxLayout(logo)
        ll.setContentsMargins(0, 0, 8, 0)
        ll.setSpacing(5)
        icon_label = QLabel()
        pix = QPixmap(str(_APP_DIR / "sdrscan.png"))
        if not pix.isNull():
            icon_label.setPixmap(pix.scaled(20, 20, Qt.AspectRatioMode.KeepAspectRatio,
                                            Qt.TransformationMode.SmoothTransformation))
        icon_label.setFixedSize(20, 20)
        ll.addWidget(icon_label)
        sdr = QLabel("SDR")
        sdr.setStyleSheet(f"color: {T.ACCENT}; font-size: 15px; font-weight: 700;")
        scan = QLabel("Scan")
        scan.setStyleSheet("color: #f2f6fa; font-size: 15px; font-weight: 700;")
        ll.addWidget(sdr)
        ll.addWidget(scan)
        lay.addWidget(logo)

        div = QFrame()
        div.setFixedSize(1, 18)
        div.setStyleSheet("background: #24313f;")
        lay.addWidget(div)

        self.tab_buttons: list[QPushButton] = []
        self.tab_group = QButtonGroup(self)
        self.tab_group.setExclusive(True)
        for index, title in enumerate(["Сканер", "Спектр", "Пристрої", "UVD-декодер", "Аналіз записів"]):
            btn = make_button(title, checkable=True)
            self.tab_buttons.append(btn)
            self.tab_group.addButton(btn, index)
            lay.addWidget(btn)
        lay.addStretch(1)

        def hdr_label(text: str) -> QLabel:
            lab = QLabel(text)
            lab.setProperty("hdr", True)
            return lab

        self.server_tab_btn = make_button("Сервер", checkable=True)
        self.server_tab_btn.setToolTip(
            "Агент сервера: стан, логи, запуск/зупинка та налаштування"
        )
        self.tab_group.addButton(self.server_tab_btn, 5)
        self.server_tab_btn.clicked.connect(lambda _c=False: self.win.select_tab(5))
        lay.addWidget(self.server_tab_btn)
        self.host_entry = QLineEdit(str(self.win.settings.get("host", "127.0.0.1")))
        self.host_entry.setFixedWidth(100)
        self.host_entry.returnPressed.connect(self.win.on_connect_clicked)
        lay.addWidget(self.host_entry)
        lay.addWidget(hdr_label(":"))
        self.port_entry = QLineEdit(str(self.win.settings.get("port", 47391)))
        self.port_entry.setFixedWidth(50)
        self.port_entry.returnPressed.connect(self.win.on_connect_clicked)
        lay.addWidget(self.port_entry)
        self.connect_btn = make_button("Підключитись")
        self.connect_btn.setProperty("compact", True)
        self.connect_btn.clicked.connect(self.win.on_connect_clicked)
        lay.addWidget(self.connect_btn)
        self.conn_dot = QLabel("●")
        self.conn_dot.setStyleSheet(f"color: {T.DANGER}; font-size: 11px;")
        lay.addWidget(self.conn_dot)
        self.conn_label = hdr_label("offline")
        lay.addWidget(self.conn_label)
        # Keep the connection block near the centre, clearly apart from the
        # task-manager indicator on the right.
        lay.addStretch(3)
        self.sys_btn = make_button("CPU — · RAM — · ↓— ↑—")
        self.sys_btn.setProperty("compact", True)
        self.sys_btn.setMinimumWidth(196)
        self.sys_btn.setEnabled(False)
        self.sys_btn.setToolTip("Диспетчер задач сервера — натисніть, щоб відкрити")
        self.sys_btn.clicked.connect(self.win.open_task_manager)
        lay.addWidget(self.sys_btn)
        self.update_btn = make_button("⟳ Оновлення")
        self.update_btn.setProperty("compact", True)
        self.update_btn.setToolTip("Перевірити, чи є нова версія SDR Scan на GitHub")
        self.update_btn.clicked.connect(self.win.on_update_clicked)
        lay.addWidget(self.update_btn)
        for text, slot, tip in (
            ("─", self.win.showMinimized, "Згорнути"),
            ("□", self.win.toggle_maximize, "Розгорнути"),
            ("✕", self.win.close, "Закрити"),
        ):
            b = make_button(text, flat=True, tooltip=tip)
            b.setFixedSize(36, 46)
            b.setStyleSheet(
                "QPushButton { border-radius: 0; border: none; background: transparent; }"
                "QPushButton:hover { background: #243244; }"
            )
            b.clicked.connect(slot)
            lay.addWidget(b)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            win = self.win
            handle = win.windowHandle()
            if handle is not None and handle.startSystemMove():
                event.accept()
                return
            self._drag_offset = event.globalPosition().toPoint() - win.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.win.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.win.toggle_maximize()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class MainWindow(QMainWindow):
    bridgeMessage = Signal(dict)
    status_signal = Signal(str)
    system_signal = Signal(object)
    update_signal = Signal(object)
    server_records_signal = Signal(object)
    play_path_signal = Signal(str, str)
    iq_signal = Signal(str, object)

    def __init__(self) -> None:
        super().__init__()
        self.settings = B.load_client_settings()
        self.setWindowTitle("SDR Scan")
        self.setWindowIcon(QIcon(str(_APP_DIR / "sdrscan.png")))
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        self.setMinimumSize(1080, 640)
        self.resize(1420, 800)

        self.store = B.LocalStore(B.DATA_DIR / "index.json", B.Path(self.settings.get("recordings_dir") or B.REC_DIR))
        self.backend = B.Backend(self.bridgeMessage.emit)
        self.connected = False
        self.live = False
        self.manual_recording = False
        self.hello_device: dict = {}
        self.last_state: dict = {}
        self.state_devices: list[dict] = []
        self.state_span_choices: list[dict] = []
        self.panorama_slices: list[dict] = []
        self.multi_overlap_percent = 25.0
        self.state_sample_rate = 0
        self.span = int(self.settings.get("spectrum_span_hz", 2_400_000))
        self.squelch = 8.5
        self.mode = "wfm"
        self.profile: dict = {"name": "default", "entries": [], "squelch_db": 8.5}
        self.bandwidth_by_mode: dict[str, float] = dict(B.DEFAULT_BANDWIDTH_KHZ)
        self.profile_entries: list[dict] = []
        self.ignored_freqs: set[int] = set()
        self.record_filter: dict = dict(B.RECORD_FILTER_DEFAULTS)
        self.record_filter_builtins: dict[str, dict] = {}
        self.record_filter_presets: dict[str, dict] = {}
        self.record_filter_dialog = None
        self.ignored_dialog = None
        self.task_manager = None
        self.update_info: dict | None = None
        self.update_dialog = None
        self.server_version = ""

        self.live_filter_mode = live_audio_filter.normalize_live_mode(
            self.settings.get("live_filter", "off")
        )
        self.live_custom_settings = live_audio_filter.normalize_live_custom_settings(
            self.settings.get("live_filter_custom")
        )
        self.live_filter = live_audio_filter.create_live_filter(
            self.live_filter_mode, self.live_custom_settings
        )
        self.live_filter_lock = threading.Lock()
        self.player = B.make_live_player()
        self.record_player = B.make_file_player()
        self.record_source = ""
        self.recording_paused = False

        self.writer = None
        self.writer_path: Path | None = None
        self.writer_info: dict | None = None
        self.writer_lock = threading.Lock()
        self._auto_downloading: set[str] = set()

        self._sys_busy = False
        self._sys_generation = 0
        self._sys_snapshot: dict | None = None
        self._reconnecting = False
        self._iq_recording_active = False
        self._iq_record_started = 0.0
        self._iq_busy = False

        # Devices / UVD tab state (WPF parity: rebuild cards only when their
        # structure changes, update activity/centre labels in place).
        self._devices_ui_key: str | None = None
        self._devices_building = False
        self._device_activity_labels: dict[str, QLabel] = {}
        self._device_center_labels: dict[str, QLabel] = {}
        self._uvd_list_key = None

        self._build_ui()
        self.bridgeMessage.connect(self._dispatch_message)
        self.status_signal.connect(self._on_status_signal)
        self.system_signal.connect(self._apply_system_snapshot)
        self.update_signal.connect(self._on_update_info)
        self.server_records_signal.connect(self._on_server_records)
        self.play_path_signal.connect(self._on_play_path)
        self.iq_signal.connect(self._on_iq_signal)

        self.system_timer = QTimer(self)
        self.system_timer.setInterval(2000)
        self.system_timer.timeout.connect(self._system_poll_tick)
        self.system_timer.start()
        self.update_timer = QTimer(self)
        self.update_timer.setInterval(200)
        self.update_timer.timeout.connect(self._tick_recording_ui)
        self.update_timer.start()
        self.sync_done_connected = False
        threading.Thread(target=self._check_updates_bg, args=(True,), daemon=True).start()
        self.center_on_screen()
        # Optional initial tab (0..4), handy for screenshots/tests; default = Сканер.
        try:
            start_tab = int(os.environ.get("SDRSCAN_START_TAB", "0") or 0)
        except ValueError:
            start_tab = 0
        if 0 < start_tab < self.stack.count():
            self.select_tab(start_tab)
        # Like the Windows client: try the saved server right after startup.
        QTimer.singleShot(250, self._auto_connect)

    def center_on_screen(self) -> None:
        try:
            screen = QApplication.primaryScreen()
            if screen is not None:
                geo = screen.availableGeometry()
                width = min(self.width(), max(1080, geo.width() - 20))
                height = min(self.height(), max(640, geo.height() - 20))
                if width != self.width() or height != self.height():
                    self.resize(width, height)
                self.move(geo.x() + max(0, (geo.width() - self.width()) // 2),
                          geo.y() + max(0, (geo.height() - self.height()) // 2))
        except Exception:
            pass

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("AppRoot")
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.titlebar = TitleBar(self)
        root.addWidget(self.titlebar)
        for idx, btn in enumerate(self.titlebar.tab_buttons):
            btn.clicked.connect(lambda _c=False, i=idx: self.select_tab(i))
        self.titlebar.tab_buttons[0].setChecked(True)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)
        self.scanner = ScannerPanel(self)
        self.stack.addWidget(self.scanner)
        self.spec_panel = SpectrumPanel(self)
        self.stack.addWidget(self.spec_panel)
        self.devices_page = self._build_devices_page()
        self.stack.addWidget(self.devices_page)
        self.uvd_page = self._build_uvd_page()
        self.stack.addWidget(self.uvd_page)
        if AnalysisPanel is not None:
            try:
                self.analysis_panel = AnalysisPanel(self)
            except Exception as exc:  # noqa: BLE001
                self.analysis_panel = self._build_analysis_placeholder(f"Аналіз записів: {exc}")
        else:
            self.analysis_panel = self._build_analysis_placeholder("Аналіз записів: модуль qt_analysis.py недоступний")
        self.stack.addWidget(self.analysis_panel)
        self.agent_page = self._build_agent_page()
        self.stack.addWidget(self.agent_page)
        self._agent_timer = QTimer(self)
        self._agent_timer.setInterval(1500)
        self._agent_timer.timeout.connect(self._poll_agent)
        self._agent_timer.start()

        status = QFrame()
        status.setObjectName("StatusBar")
        status.setStyleSheet("#StatusBar { background: %s; border-top: 1px solid #1c2937; }" % T.CARD)
        status.setFixedHeight(30)
        sl = QHBoxLayout(status)
        sl.setContentsMargins(12, 0, 8, 0)
        self.status_label = make_label("Готово", hint=True)
        sl.addWidget(self.status_label, 1)
        grip = QSizeGrip(status)
        grip.setFixedSize(16, 16)
        sl.addWidget(grip, 0, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight)
        root.addWidget(status)

        self.setCentralWidget(central)
        self.scanner.sync_done_signal.connect(self._on_sync_done)

    def _build_analysis_placeholder(self, text: str) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 20, 20, 20)
        lab = make_label(text, muted=True)
        lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(lab)
        return w

    _DEVICE_ROLES = [
        ("both", "Універсальний (спектр + скан)"),
        ("spectrum", "Тільки спектр / панорама"),
        ("scan", "Тільки сканер частот"),
        ("uvd", "UVD-декодер (740 МГц)"),
    ]

    def _build_devices_page(self) -> QWidget:
        """«Пристрої» tab — same header card + device cards as the Windows client."""
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(0)

        header = make_card()
        hl = QVBoxLayout(header)
        hl.setContentsMargins(14, 10, 14, 10)
        hl.setSpacing(0)
        title = QLabel("Пристрої та розподіл роботи")
        title.setStyleSheet(f"font-size: 15px; font-weight: 600; color: {T.TEXT};")
        hl.addWidget(title)
        hl.addSpacing(5)
        self.devices_summary = QLabel("Підключені SDR і їхні ролі у мульти-SDR.")
        self.devices_summary.setWordWrap(True)
        self.devices_summary.setStyleSheet(f"font-size: 11px; color: {T.MUTED};")
        hl.addWidget(self.devices_summary)
        hl.addSpacing(6)
        hint = QLabel(
            "Роль визначає, чим займається приймач: «Спектр» — панорама й ручне "
            "прослуховування, «Сканер» — частоти профілю та запис, «Універсальний» — усе разом.\n"
            "«UVD-декодер» приймає 740 МГц для окремої вкладки UVD (без вибраного сканера "
            "декодер не працює). Смуга (Fs) задається окремо для кожного приймача."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"font-size: 10px; color: {T.MUTED};")
        hl.addWidget(hint)
        outer.addWidget(header)
        outer.addSpacing(8)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; } "
            "QScrollArea > QWidget > QWidget { background: transparent; }"
        )
        host = QWidget()
        host.setStyleSheet("background: transparent;")
        self.devices_host_layout = QVBoxLayout(host)
        self.devices_host_layout.setContentsMargins(0, 0, 0, 0)
        self.devices_host_layout.setSpacing(8)
        scroll.setWidget(host)
        outer.addWidget(scroll, 1)
        return page

    def _build_uvd_page(self) -> QWidget:
        """«UVD-декодер» tab — header card + 4-column message table (WPF layout)."""
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(0)

        header = make_card()
        hl = QVBoxLayout(header)
        hl.setContentsMargins(14, 10, 14, 10)
        hl.setSpacing(0)
        title = QLabel("UVD-декодер · 740 МГц")
        title.setStyleSheet(f"font-size: 15px; font-weight: 600; color: {T.TEXT};")
        hl.addWidget(title)
        hl.addSpacing(5)
        self.uvd_status = QLabel("Сканер не вибраний. Декодер не працює.")
        self.uvd_status.setWordWrap(True)
        self.uvd_status.setStyleSheet(f"font-size: 12px; color: {T.MUTED};")
        hl.addWidget(self.uvd_status)
        hl.addSpacing(6)
        hint = QLabel(
            "Щоб увімкнути декодер, відкрийте вкладку «Пристрої» і виберіть для потрібного SDR "
            "роль «UVD-декодер (740 МГц)». Без вибраного сканера декодер не працює.\n"
            "Приймач автоматично настроюється на 740 МГц (2 MS/s; для Fobos — 8 MS/s із "
            "програмною децимацією)."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"font-size: 10px; color: {T.MUTED};")
        hl.addWidget(hint)
        outer.addWidget(header)
        outer.addSpacing(8)

        # Column captions strip
        cols = QFrame()
        cols.setStyleSheet(f"QFrame {{ background: {T.CARD2}; border: none; border-radius: 8px; }}")
        cl = QHBoxLayout(cols)
        cl.setContentsMargins(10, 7, 10, 7)
        cl.setSpacing(0)
        for text, width in (("ЧАС", 110), ("ТИП", 70), ("ДАНІ", 0), ("СИРИЙ КОД", 150)):
            lab = QLabel(text)
            lab.setStyleSheet(f"font-size: 10px; color: {T.MUTED}; background: transparent;")
            if width:
                lab.setFixedWidth(width)
                cl.addWidget(lab)
            else:
                cl.addWidget(lab, 1)
        outer.addWidget(cols)
        outer.addSpacing(8)

        # Messages list card
        list_card = QFrame()
        list_card.setStyleSheet(
            f"QFrame#UvdListCard {{ background: {T.PLOT_BG.name()}; border: 1px solid {T.LINE};"
            " border-radius: 10px; }"
        )
        list_card.setObjectName("UvdListCard")
        lcl = QVBoxLayout(list_card)
        lcl.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; } "
            "QScrollArea > QWidget > QWidget { background: transparent; }"
        )
        rows_host = QWidget()
        rows_host.setStyleSheet("background: transparent;")
        self.uvd_rows_layout = QVBoxLayout(rows_host)
        self.uvd_rows_layout.setContentsMargins(10, 6, 10, 6)
        self.uvd_rows_layout.setSpacing(0)
        self.uvd_rows_layout.addStretch(1)
        scroll.setWidget(rows_host)
        lcl.addWidget(scroll)
        outer.addWidget(list_card, 1)
        return page

    # ------------------------------------------------------------- server agent
    def _agent_base(self) -> str:
        host = self.titlebar.host_entry.text().strip() or "127.0.0.1"
        if host.startswith("ws://"):
            host = host[5:]
        elif host.startswith("http://"):
            host = host[7:]
        host = host.split("/", 1)[0] or "127.0.0.1"
        try:
            port = int(self.titlebar.port_entry.text().strip())
        except (TypeError, ValueError):
            port = 47391
        if not (0 < port < 65535):
            port = 47391
        return f"http://{host}:{port + 1}"

    @staticmethod
    def _agent_request(url: str, data: dict | None = None, timeout: float = 1.2):
        body = None if data is None else json.dumps(data).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json"},
            method="GET" if data is None else "POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
        return json.loads(raw) if raw.strip() else {}

    def _build_agent_page(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(0)
        row = QHBoxLayout()
        row.setSpacing(12)

        left_card = make_card()
        left_card.setFixedWidth(410)
        ll = QVBoxLayout(left_card)
        ll.setContentsMargins(14, 12, 14, 12)
        ll.setSpacing(8)
        buttons = QHBoxLayout()
        self.agent_start_btn = make_button("▶  Старт")
        self.agent_start_btn.setToolTip("Запустити ядро сервера")
        self.agent_stop_btn = make_button("■  Стоп")
        self.agent_stop_btn.setToolTip("Зупинити ядро сервера")
        self.agent_restart_btn = make_button("⟳  Рестарт")
        self.agent_restart_btn.setToolTip("Перезапустити ядро сервера")
        self.agent_start_btn.clicked.connect(lambda: self._agent_action("/agent/start", "запуск ядра…"))
        self.agent_stop_btn.clicked.connect(lambda: self._agent_action("/agent/stop", "зупинка ядра…"))
        self.agent_restart_btn.clicked.connect(lambda: self._agent_action("/agent/restart", "перезапуск ядра…"))
        for btn in (self.agent_start_btn, self.agent_stop_btn, self.agent_restart_btn):
            btn.setProperty("compact", True)
            btn.setMinimumWidth(0)
            buttons.addWidget(btn, 1)
        ll.addLayout(buttons)

        state_card = QFrame()
        state_card.setProperty("card2", True)
        state_card.setStyleSheet(f"background: {T.CARD2}; border-radius: 8px;")
        sl = QVBoxLayout(state_card)
        sl.setContentsMargins(10, 8, 10, 8)
        sl.setSpacing(3)
        state_cap = QLabel("СТАН ЯДРА")
        state_cap.setStyleSheet(f"font-size: 10px; color: {T.MUTED}; font-weight: 600;")
        sl.addWidget(state_cap)
        self.agent_state_label = QLabel("агент не підключений")
        self.agent_state_label.setStyleSheet(f"font-size: 15px; font-weight: 600; color: {T.TEXT};")
        sl.addWidget(self.agent_state_label)
        self.agent_detail_label = QLabel("—")
        self.agent_detail_label.setWordWrap(True)
        self.agent_detail_label.setStyleSheet(f"font-size: 11px; color: {T.MUTED};")
        sl.addWidget(self.agent_detail_label)
        ll.addWidget(state_card)

        self.agent_settings_btn = make_button("⚙  Налаштування сервера")
        self.agent_settings_btn.clicked.connect(self._agent_open_settings)
        ll.addWidget(self.agent_settings_btn)

        addr_cap = QLabel("АДРЕСИ ТА ШЛЯХИ")
        addr_cap.setStyleSheet(f"font-size: 10px; color: {T.MUTED}; font-weight: 600;")
        ll.addWidget(addr_cap)
        self.agent_addresses_label = QLabel("—")
        self.agent_addresses_label.setWordWrap(True)
        self.agent_addresses_label.setStyleSheet(f"font-size: 11px; color: {T.MUTED};")
        ll.addWidget(self.agent_addresses_label)
        hint = QLabel(
            "Агент працює на порту ядра + 1 (типово 47392) і доступний навіть коли ядро "
            "зупинене або впало. Налаштування записуються в config.json сервера; "
            "для застосування потрібен перезапуск ядра."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet(f"font-size: 10px; color: {T.MUTED};")
        ll.addWidget(hint)
        ll.addStretch(1)
        row.addWidget(left_card)

        right_card = make_card()
        rl = QVBoxLayout(right_card)
        rl.setContentsMargins(14, 12, 14, 12)
        rl.setSpacing(8)
        log_head = QHBoxLayout()
        log_cap = QLabel("ЖУРНАЛ ЯДРА / АГЕНТА")
        log_cap.setStyleSheet(f"font-size: 10px; color: {T.MUTED}; font-weight: 600;")
        log_head.addWidget(log_cap)
        log_head.addStretch(1)
        log_refresh = make_button("Оновити")
        log_refresh.clicked.connect(self._agent_refresh_log)
        log_head.addWidget(log_refresh)
        rl.addLayout(log_head)
        self.agent_log = QPlainTextEdit()
        self.agent_log.setReadOnly(True)
        self.agent_log.setStyleSheet(
            f"background: #0E151D; color: {T.TEXT}; border: 1px solid {T.LINE}; "
            "font-family: Consolas, monospace; font-size: 11px;"
        )
        rl.addWidget(self.agent_log, 1)
        row.addWidget(right_card, 1)
        outer.addLayout(row)
        return page

    def _agent_action(self, path: str, status_text: str) -> None:
        try:
            self._agent_request(self._agent_base() + path, {})
            self.set_status("Агент: " + status_text)
            QTimer.singleShot(350, self._poll_agent)
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"Агент: помилка — {exc}")

    def _agent_refresh_log(self) -> None:
        try:
            data = self._agent_request(self._agent_base() + "/agent/logs?lines=500")
            lines = data.get("lines") if isinstance(data, dict) else []
            text = "\n".join(str(x) for x in (lines or []))
            if self.agent_log.toPlainText() != text:
                self.agent_log.setPlainText(text)
                sb = self.agent_log.verticalScrollBar()
                sb.setValue(sb.maximum())
        except Exception:  # noqa: BLE001
            pass

    def _poll_agent(self) -> None:
        if not hasattr(self, "agent_state_label"):
            return
        try:
            health = self._agent_request(self._agent_base() + "/agent/health")
        except Exception as exc:  # noqa: BLE001
            self.agent_state_label.setText("агент не підключений")
            self.agent_state_label.setStyleSheet(f"font-size: 15px; font-weight: 600; color: {T.MUTED};")
            base = self._agent_base()
            self.agent_detail_label.setText(f"{base} · {exc}")
            self.agent_addresses_label.setText(
                "Агент не відповідає. Перевірте, що процес sdrscan-agent встановлений і запущений."
            )
            for btn in (self.agent_start_btn, self.agent_stop_btn,
                        self.agent_restart_btn, self.agent_settings_btn):
                btn.setEnabled(False)
            return
        running = bool(health.get("core_running"))
        state = str(health.get("core_state") or "")
        engine = str(health.get("engine") or "python")
        if running:
            self.agent_state_label.setText(f"працює · {engine}")
            color = T.ACCENT
        elif state == "failed":
            self.agent_state_label.setText("ядро не запущене (помилка)")
            color = T.DANGER
        else:
            self.agent_state_label.setText("зупинено")
            color = T.MUTED
        self.agent_state_label.setStyleSheet(f"font-size: 15px; font-weight: 600; color: {color};")
        parts = [f"стан: {state}", f"ядро: {engine}"]
        if health.get("core_pid") is not None:
            parts.append(f"PID {health.get('core_pid')}")
        if health.get("exit_code") is not None:
            parts.append(f"exit {health.get('exit_code')}")
        if health.get("last_event"):
            parts.append(str(health.get("last_event")))
        self.agent_detail_label.setText(" · ".join(parts))
        addr = []
        addr.append(f"Клієнт: {health.get('host', '0.0.0.0')}:{health.get('port', 47391)}")
        if health.get("lan_address"):
            addr.append(f"LAN: {health.get('lan_address')}:{health.get('port', 47391)}")
        if health.get("config_path"):
            addr.append(f"config: {health.get('config_path')}")
        if health.get("log_path"):
            addr.append(f"log: {health.get('log_path')}")
        addr.append(f"агент: v{health.get('agent_version', '?')} · {self._agent_base().split('://', 1)[-1]}")
        self.agent_addresses_label.setText("\n".join(addr))
        self.agent_start_btn.setEnabled(not running)
        self.agent_stop_btn.setEnabled(running)
        self.agent_restart_btn.setEnabled(True)
        self.agent_settings_btn.setEnabled(True)
        if 0 <= self.stack.currentIndex() < len(self.titlebar.tab_buttons) and                 self.stack.currentIndex() == len(self.titlebar.tab_buttons) - 1:
            self._agent_refresh_log()

    def _agent_open_settings(self) -> None:
        try:
            cfg = self._agent_request(self._agent_base() + "/agent/config")
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"Агент: не вдалося прочитати налаштування — {exc}")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("Налаштування сервера")
        form = QFormLayout(dlg)
        fields = {}

        def add_line(key: str, label: str, default: str = "") -> None:
            edit = QLineEdit(str(cfg.get(key, default) if cfg.get(key) is not None else default))
            fields[key] = edit
            form.addRow(label, edit)

        add_line("host", "Адреса (host)", "0.0.0.0")
        add_line("port", "Порт", "47391")
        backend = QComboBox()
        backend.addItems(["auto", "mock", "b200"])
        backend_name = str(cfg.get("backend") or "auto").lower()
        backend.setCurrentText(backend_name if backend_name in ("auto", "mock", "b200") else "auto")
        form.addRow("Режим (backend)", backend)
        engine = QComboBox()
        engine.addItems(["python", "rust"])
        engine.setCurrentText("python" if str(cfg.get("server_engine") or "rust").lower() == "python" else "rust")
        form.addRow("Ядро сервера", engine)
        add_line("rtl_tcp_port", "Базовий порт RTL-TCP", "1234")
        add_line("rtl_gain", "Підсилення RTL-SDR (auto/дБ)", "auto")
        add_line("multi_overlap_percent", "Перекриття панорами, %", "25")
        add_line("retention_hours", "Зберігати записи, год", "72")
        add_line("max_record_seconds", "Макс. запис, с", "300")
        add_line("data_dir", "Тека даних (порожньо = типово)", "")
        add_line("iq_recordings_dir", "Тека IQ (порожньо = типово)", "")
        mock_folder_edit = QLineEdit(str(cfg.get("mock_folder") or ""))
        mock_folder_row = QWidget()
        mock_folder_layout = QHBoxLayout(mock_folder_row)
        mock_folder_layout.setContentsMargins(0, 0, 0, 0)
        mock_folder_layout.addWidget(mock_folder_edit, 1)
        mock_browse = QPushButton("Огляд…")
        def _pick_mock_folder() -> None:
            start = mock_folder_edit.text().strip()
            path = QFileDialog.getExistingDirectory(
                self, "Тека з WAV-файлами для емулятора SDR", start if os.path.isdir(start) else ""
            )
            if path:
                mock_folder_edit.setText(path)
        mock_browse.clicked.connect(_pick_mock_folder)
        mock_folder_layout.addWidget(mock_browse)
        form.addRow("Емулятор SDR: тека WAV", mock_folder_row)
        add_line("mock_stations", "Емулятор SDR: станцій (1–12)", "4")
        mock_mod_combo = QComboBox()
        mock_mod_combo.addItems(["random", "am", "nfm", "wfm", "usb", "lsb"])
        mock_mod = str(cfg.get("mock_modulation") or "random").lower()
        mock_mod_combo.setCurrentText(mock_mod if mock_mod in ("random", "am", "nfm", "wfm", "usb", "lsb") else "random")
        form.addRow("Емулятор SDR: модуляція", mock_mod_combo)
        add_line("mock_snr_db", "Емулятор SDR: SNR, дБ (5–50)", "22")
        add_line("mock_seed", "Емулятор SDR: seed (0 = випадково)", "0")
        mock_subdirs_check = QCheckBox("Включати підтеки")
        mock_subdirs_check.setChecked(bool(cfg.get("mock_subdirs", True)))
        form.addRow("", mock_subdirs_check)
        restart_check = QCheckBox("Перезапустити ядро після збереження")
        restart_check.setChecked(True)
        form.addRow("", restart_check)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form.addRow(buttons)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            port = int(fields["port"].text().strip())
            rtl_port = int(fields["rtl_tcp_port"].text().strip())
            overlap = float(fields["multi_overlap_percent"].text().strip().replace(",", "."))
            retention = int(fields["retention_hours"].text().strip())
            max_record = int(fields["max_record_seconds"].text().strip())
            gain_text = fields["rtl_gain"].text().strip()
            if not (0 < port < 65536 and 0 < rtl_port < 65536) or not (0 <= overlap <= 50)                     or retention < 1 or max_record < 0:
                raise ValueError("перевірте числові поля")
            if gain_text.lower() in ("", "auto"):
                gain_value: object = "auto"
            else:
                gain = float(gain_text.replace(",", "."))
                if not (0 <= gain <= 50):
                    raise ValueError("підсилення 0..50")
                gain_value = gain
            mock_stations = int(fields["mock_stations"].text().strip())
            mock_snr = float(fields["mock_snr_db"].text().strip().replace(",", "."))
            mock_seed = int(fields["mock_seed"].text().strip())
            if not (1 <= mock_stations <= 12 and 5.0 <= mock_snr <= 50.0 and 0 <= mock_seed <= 999999):
                raise ValueError("емулятор SDR: станції 1..12, SNR 5..50, seed 0..999999")
            patch = {
                "host": fields["host"].text().strip(),
                "port": port,
                "backend": backend.currentText(),
                "server_engine": engine.currentText(),
                "rtl_tcp_port": rtl_port,
                "rtl_gain": gain_value,
                "multi_overlap_percent": overlap,
                "retention_hours": retention,
                "max_record_seconds": max_record,
                "data_dir": fields["data_dir"].text().strip(),
                "iq_recordings_dir": fields["iq_recordings_dir"].text().strip(),
                "mock_folder": mock_folder_edit.text().strip(),
                "mock_stations": mock_stations,
                "mock_modulation": mock_mod_combo.currentText(),
                "mock_snr_db": round(mock_snr, 1),
                "mock_seed": mock_seed,
                "mock_subdirs": mock_subdirs_check.isChecked(),
            }
            self._agent_request(self._agent_base() + "/agent/config", patch)
            if restart_check.isChecked():
                self._agent_request(self._agent_base() + "/agent/restart", {})
                self.set_status("Налаштування сервера збережено; ядро перезапускається")
            else:
                self.set_status("Налаштування сервера збережено (потрібен перезапуск ядра)")
            QTimer.singleShot(350, self._poll_agent)
        except Exception as exc:  # noqa: BLE001
            self.show_message("Налаштування сервера", f"Не вдалося зберегти: {exc}", warn=True)

    def select_tab(self, index: int) -> None:
        if 0 <= index < self.stack.count():
            self.stack.setCurrentIndex(index)
            for i, btn in enumerate(self.titlebar.tab_buttons):
                btn.setChecked(i == index)
            if hasattr(self.titlebar, "server_tab_btn"):
                self.titlebar.server_tab_btn.setChecked(index == 5)
            self._send_spectrum_subscription()

    def _send_spectrum_subscription(self, on: bool | None = None) -> None:
        # Pause live spectrum frames on the server while another tab is shown.
        if not getattr(self, "connected", False):
            return
        if on is None:
            on = self.stack.currentIndex() == 1
        self.send({"type": "spectrum_subscribe", "on": bool(on)})

    # ------------------------------------------------------------- status
    def _on_status_signal(self, text: str) -> None:
        self.status_label.setText(text)

    def set_status(self, text: str) -> None:
        self.status_label.setText(text)

    def status(self, text: str) -> None:
        self.status_label.setText(text)

    def save_client_setting(self, **values) -> None:
        self.settings.update(values)
        B.save_client_settings(self.settings)

    def show_message(self, title: str, text: str, warn: bool = False) -> None:
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setText(text)
        box.setIcon(QMessageBox.Icon.Warning if warn else QMessageBox.Icon.Information)
        box.exec()

    # ------------------------------------------------------------- connect
    def on_connect_clicked(self) -> None:
        if self.connected:
            self.backend.disconnect()
            self._set_connected(False)
            self.set_status("відключено")
            return
        host = self.titlebar.host_entry.text().strip()
        if not host:
            self.set_status("вкажіть IP або ім'я сервера")
            return
        try:
            port = int(self.titlebar.port_entry.text().strip())
        except ValueError:
            self.set_status("некоректний порт")
            return
        if not (0 < port < 65536):
            self.set_status("некоректний порт")
            return
        self.save_client_setting(host=host, port=port)
        self.set_status("підключення…")
        self.backend.connect(f"http://{host}:{port}")

    def _auto_connect(self) -> None:
        """Non-interactive connect to the saved server on startup (WPF parity)."""
        if self.connected:
            return
        host = self.titlebar.host_entry.text().strip()
        if not host:
            return
        try:
            port = int(self.titlebar.port_entry.text().strip())
        except ValueError:
            return
        if not (0 < port < 65536):
            return
        self.set_status("підключення…")
        self.backend.connect(f"http://{host}:{port}")

    def _set_connected(self, connected: bool) -> None:
        self.connected = bool(connected)
        tb = self.titlebar
        tb.conn_dot.setStyleSheet(f"color: {T.ACCENT if connected else T.DANGER}; font-size: 11px;")
        tb.conn_label.setText("online" if connected else "offline")
        tb.connect_btn.setText("Відключитись" if connected else "Підключитись")
        self._sys_generation += 1
        self._sys_busy = False
        if connected:
            self._poll_system_async()
            try:
                self.analysis_panel.on_connected()
            except Exception:
                pass
            self.sync_iq_record_status()
        else:
            self.live = False
            self.scanner.set_live(False)
            self.spec_panel.set_live(False)
            self.manual_recording = False
            self.scanner.set_manual_recording(False)
            self._apply_system_snapshot(None)
            self.spec_panel.on_disconnected()
            self._iq_recording_active = False
            self.spec_panel.set_iq_state(False)
            try:
                self.analysis_panel.on_disconnected()
            except Exception:
                pass
            self._finish_recording(None, partial=True)
        self._render_devices_tab()

    # --------------------------------------------------------- ws dispatch
    def send(self, payload: dict) -> None:
        self.backend.send(payload)

    def _dispatch_message(self, message: dict) -> None:
        if not isinstance(message, dict):
            return
        kind = message.get("type")
        if kind == "hello":
            self.server_version = str(message.get("version") or "")
            self.hello_device = dict(message.get("device") or {})
            self._apply_profile_form(message.get("profile", self.profile))
            self._apply_record_filter_config(message)
            self._apply_state(message.get("state") or {})
            self._set_connected(True)
            self.set_status("підключено")
            threading.Thread(target=self._fetch_recordings_bg, daemon=True).start()
            self.spec_panel.send_all_settings()
            self._send_spectrum_subscription()
            self.sync_iq_record_status()
        elif kind == "state":
            self._apply_state(message)
            if self.status_label.text().startswith("помилка"):
                self.set_status("онлайн")
        elif kind == "profile":
            self._apply_profile_form(message.get("profile", self.profile))
            self.set_status("профіль застосовано")
        elif kind == "record_filter":
            self._apply_record_filter_config(message)
        elif kind == "spectrum":
            self.spec_panel.on_spectrum(message)
        elif kind == "uvd":
            self._apply_uvd(message.get("uvd"))
        elif kind == "signal_start":
            rec = message.get("recording") or {}
            if isinstance(rec, dict):
                if not rec.get("wideband"):
                    self._begin_recording(rec)
                self.scanner.upsert_signal(rec)
        elif kind == "signal_end":
            rec = message.get("recording") or {}
            if isinstance(rec, dict):
                if not rec.get("wideband"):
                    self._finish_recording(rec, partial=False)
                self.scanner.upsert_signal(rec)
                self._auto_download(rec)
        elif kind == "signal_discard":
            self._discard_recording(str(message.get("rec_id") or ""))
        elif kind == "_audio":
            self._on_audio(str(message.get("rec_id") or ""), message.get("data") or b"")
        elif kind == "_error":
            self._set_connected(False)
            self.set_status("помилка: " + str(message.get("message", "")))
        elif kind == "_reconnecting":
            if not self.connected:
                self.set_status("перепідключення…")
        elif kind == "_closed":
            self._set_connected(False)
            self.set_status("з'єднання втрачено — перепідключення…")
        elif kind in ("error", "warn"):
            self.set_status(str(message.get("message", kind)))

    def _apply_state(self, state: dict) -> None:
        if not isinstance(state, dict):
            return
        self.last_state = dict(state)
        if isinstance(state.get("devices"), list):
            self.state_devices = [dict(x) for x in state["devices"] if isinstance(x, dict)]
        if isinstance(state.get("span_choices"), list):
            self.state_span_choices = [dict(x) for x in state["span_choices"] if isinstance(x, dict)]
        if state.get("multi_overlap_percent") is not None:
            try:
                self.multi_overlap_percent = float(state["multi_overlap_percent"])
            except (TypeError, ValueError):
                pass
        try:
            if state.get("sample_rate"):
                self.state_sample_rate = int(state["sample_rate"])
                self.span = self.state_sample_rate
        except (TypeError, ValueError):
            pass
        mode = str(state.get("mode") or "").strip().lower()
        if mode in B.SPEC_MODES:
            self.mode = mode
        if isinstance(state.get("uvd"), dict):
            self._apply_uvd(state["uvd"])
        self.scanner.apply_state(state)
        self.spec_panel.on_state(state)
        self._render_devices_tab()

    def _apply_profile_form(self, profile: dict) -> None:
        if not isinstance(profile, dict):
            return
        self.profile = copy.deepcopy(profile)
        entries = profile.get("entries") if isinstance(profile.get("entries"), list) else []
        self.profile_entries = [copy.deepcopy(e) for e in entries if isinstance(e, dict)]
        ignored = profile.get("ignored_freqs")
        if isinstance(ignored, list):
            self.ignored_freqs = {int(x) for x in ignored if str(x).lstrip("-").isdigit() and int(x) > 0}
        self.scanner.apply_profile_form(profile)
        self.spec_panel.on_profile(profile)

    def _apply_record_filter_config(self, message: dict) -> None:
        cfg = message.get("record_filter")
        if isinstance(cfg, dict):
            merged = dict(B.RECORD_FILTER_DEFAULTS)
            merged.update({k: v for k, v in cfg.items() if k in B.RECORD_FILTER_DEFAULTS})
            self.record_filter = merged
        builtins = message.get("record_filter_builtins")
        if isinstance(builtins, dict):
            self.record_filter_builtins = {str(k): dict(v) for k, v in builtins.items() if isinstance(v, dict)}
        presets = message.get("record_filter_presets")
        if isinstance(presets, dict):
            self.record_filter_presets = {str(k): dict(v) for k, v in presets.items() if isinstance(v, dict)}

    # --------------------------------------------------------- profiles/panels glue
    def send_profile_with_squelch(self, squelch: float) -> None:
        self.squelch = max(0.0, min(60.0, float(squelch)))
        self.profile["squelch_db"] = self.squelch
        self.scanner.set_squelch_display(self.squelch)
        if not self.connected:
            return
        payload = self.scanner.profile_payload()
        payload["squelch_db"] = self.squelch
        self.send({"type": "profile", "profile": payload})

    def set_squelch_display(self, value: float) -> None:
        self.squelch = float(value)
        self.scanner.set_squelch_display(value)

    def set_step_khz(self, value: float) -> None:
        for entry in (self.scanner.step_entry, self.spec_panel.step_entry):
            if entry.hasFocus():
                continue
            entry.blockSignals(True)
            entry.setText(f"{value:g}")
            entry.blockSignals(False)

    def set_mode(self, mode: str, from_panel=None) -> None:
        if mode not in B.SPEC_MODES:
            return
        self.mode = mode
        self.scanner.set_mode(mode, from_panel=from_panel)
        if from_panel is not self.spec_panel:
            idx = B.SPEC_MODES.index(mode)
            sp = self.spec_panel
            sp._syncing = True
            try:
                if sp.mode_combo.currentIndex() != idx:
                    sp.mode_combo.setCurrentIndex(idx)
            finally:
                sp._syncing = False
            sp.mode = mode
            bw = self.bandwidth_by_mode.get(mode, 200.0)
            sp.bw_entry.setText(f"{bw:g}")
            sp.plot.set_bandwidth(bw)
            if self.connected:
                sp._send_bandwidth_for_mode(mode)
                self.send({"type": "mode", "mode": mode})
            sp._refresh_labels()

    def set_tuned_display(self, text: str, mode: str, from_spec: bool = False) -> None:
        self.scanner.set_tuned_display(text, mode, from_spec=from_spec)
        if mode in B.SPEC_MODES:
            self.mode = mode

    def sync_scanner_bandwidth(self) -> None:
        self.scanner.sync_bandwidth_fields()

    def set_manual_recording(self, active: bool) -> None:
        self.manual_recording = bool(active)
        self.scanner.set_manual_recording(self.manual_recording)

    def toggle_manual_record(self) -> None:
        if not self.connected:
            self.set_status("немає з'єднання")
            return
        self.set_manual_recording(not self.manual_recording)
        self.send({"type": "record", "on": self.manual_recording})
        self.set_status("Ручний запис: увімкнено" if self.manual_recording else "Ручний запис: вимкнено")

    def _tick_recording_ui(self) -> None:
        if self._iq_recording_active:
            elapsed = max(0.0, time.monotonic() - self._iq_record_started)
            self.spec_panel.set_iq_label(f"● IQ запис {elapsed:.1f} с")
        else:
            self.spec_panel.set_iq_label("")

    # --------------------------------------------------------- live / audio
    def toggle_live(self) -> None:
        self.live = not self.live
        self.scanner.set_live(self.live)
        self.spec_panel.set_live(self.live)
        if not self.live:
            self.record_player.stop()
        self.set_status("Live: увімкнено" if self.live else "Live: вимкнено")

    def set_live_filter_mode(self, mode: str, save: bool = True) -> None:
        mode = live_audio_filter.normalize_live_mode(mode)
        self.live_filter_mode = mode
        with self.live_filter_lock:
            if mode == "custom":
                self.live_filter.set_mode("custom", self.live_custom_settings)
            else:
                self.live_filter.set_mode(mode)
        self.spec_panel.sync_live_filter_mode(mode)
        if save:
            self.save_client_setting(live_filter=mode, live_filter_custom=self.live_custom_settings)

    def _on_audio(self, rec_id: str, pcm: bytes) -> None:
        with self.writer_lock:
            if self.writer is not None and self.writer_info and self.writer_info.get("id") == rec_id:
                self.writer.write(pcm)
        if self.live and pcm:
            out = pcm
            if self.live_filter_mode != "off":
                with self.live_filter_lock:
                    out = self.live_filter.process_pcm16(pcm)
            if out:
                self.player.push(out)

    def _begin_recording(self, info: dict) -> None:
        with self.writer_lock:
            if self.writer is not None:
                try:
                    self.writer.close()
                except Exception:
                    pass
            try:
                path = self.store.new_path(
                    info.get("started_at", ""), int(info.get("freq") or 0), info.get("name")
                )
                self.writer = B.WavWriter(path)
                self.writer_path = path
                self.writer_info = dict(info)
            except Exception as exc:  # noqa: BLE001
                self.writer = None
                self.writer_path = None
                self.writer_info = None
                self.set_status(f"запис: {exc}")

    def _finish_recording(self, info: dict | None, partial: bool) -> None:
        entry = None
        with self.writer_lock:
            writer = self.writer
            if writer is None:
                return
            if info is not None and self.writer_info is not None and self.writer_info.get("id") != info.get("id"):
                return
            current = info or self.writer_info
            path = self.writer_path
            try:
                writer.close()
            except Exception:
                pass
            self.writer = None
            self.writer_path = None
            self.writer_info = None
            if not current:
                return
            if path is None:
                item = self.store.find(str(current.get("id") or ""))
                path = Path(item["path"]) if item and item.get("path") else None
            if path is None or not path.exists():
                return
            try:
                size = path.stat().st_size
            except OSError:
                return
            if size <= 44:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
                return
            entry = {
                "id": current.get("id", ""),
                "freq": current.get("freq", 0),
                "mode": current.get("mode", "nfm"),
                "name": current.get("name"),
                "started_at": current.get("started_at", ""),
                "duration_ms": int((size - 44) / 32) if partial else current.get("duration_ms", 0),
                "source": "local-partial" if partial else "local",
                "path": str(path),
            }
        if entry:
            self.store.add(entry)
            self.scanner.refresh_local()

    def _discard_recording(self, rec_id: str) -> None:
        path = None
        with self.writer_lock:
            if self.writer_info and self.writer_info.get("id") == rec_id:
                if self.writer is not None:
                    try:
                        self.writer.close()
                    except Exception:
                        pass
                path = self.writer_path
                self.writer = None
                self.writer_path = None
                self.writer_info = None
        if path is not None:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                pass
        self.scanner.refresh_local()

    def _auto_download(self, rec: dict) -> None:
        # Local WAV is already written live; nothing else to do for now.
        return

    # ------------------------------------------------------ playback/server sync
    def _fetch_recordings_bg(self) -> None:
        try:
            rows = self.backend.fetch_recordings(0)
            self.server_records_signal.emit(rows)
        except Exception:
            pass

    def _on_server_records(self, rows) -> None:
        if isinstance(rows, list):
            self.scanner.set_server_recordings(rows)

    def play_record_file(self, path: str, source: str) -> None:
        try:
            self.record_player.set_volume(1.0)
            self.record_player.play(str(path))
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"Відтворення: {exc}")
            return
        self.record_source = source
        self.recording_paused = False
        self._update_pause_buttons()
        self.set_status(f"Відтворення: {Path(path).name}")

    def play_server_recording(self, rec: dict) -> None:
        rid = str(rec.get("id") or "")
        if not rid:
            return
        folder = Path(tempfile.gettempdir()) / "sdrscan_qt"
        folder.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", rid)
        path = folder / f"{safe}.wav"
        if path.exists() and path.stat().st_size > 1024:
            self.play_record_file(str(path), "server")
            return

        def worker() -> None:
            try:
                url = f"{self.backend.url}/api/recordings/{rid}/audio"
                with urllib.request.urlopen(url, timeout=30) as response:
                    data = response.read()
                if not data:
                    raise RuntimeError("порожній файл")
                path.write_bytes(data)
            except Exception as exc:  # noqa: BLE001
                self.status_signal.emit(f"помилка: {exc}")
                return
            self.play_path_signal.emit(str(path), "server")

        self.set_status("Завантаження запису…")
        threading.Thread(target=worker, daemon=True).start()

    def _on_play_path(self, path: str, source: str) -> None:
        self.play_record_file(path, source)

    def toggle_pause_playback(self, source: str) -> None:
        if not self.record_player.playing or self.record_source != source:
            self.set_status("Спочатку відтворіть запис")
            return
        if self.recording_paused:
            self.record_player.resume()
            self.recording_paused = False
            self.set_status("Відтворення продовжено")
        else:
            self.record_player.pause()
            self.recording_paused = True
            self.set_status("Пауза")
        self._update_pause_buttons()

    def _update_pause_buttons(self) -> None:
        label = "▶ Продовжити" if self.record_player.playing and self.recording_paused else "⏸ Пауза"
        try:
            self.scanner.pause_server_btn.setText(label)
            self.scanner.pause_local_btn.setText(label)
        except Exception:
            pass

    def _on_sync_done(self, added: int, deleted: int) -> None:
        self.scanner._sync_busy = False
        self.scanner.sync_label.setText(
            f"додано: {added}" + (f", видалено з сервера: {deleted}" if deleted else "")
        )
        self.scanner.refresh_local()

    # ---------------------------------------------------------- ignored / filter dialogs
    def _update_ignored_btn(self) -> None:
        self.scanner.ignored_freqs = set(self.ignored_freqs)
        self.scanner.update_ignored_btn()

    def open_ignored_freqs(self) -> None:
        if IgnoredFreqsDialog is None:
            self.show_message("Пропущені частоти", "Модуль діалогів qt_dialogs.py недоступний.", warn=True)
            return

        def on_apply(freqs: list[int]) -> None:
            new = {int(f) for f in freqs if int(f) > 0}
            old = set(self.ignored_freqs)
            for freq in sorted(new - old):
                self.send({"type": "ignore_freq", "freq": freq, "ignored": True})
            for freq in sorted(old - new):
                self.send({"type": "ignore_freq", "freq": freq, "ignored": False})
            self.ignored_freqs = new
            self.profile["ignored_freqs"] = sorted(new)
            self._update_ignored_btn()
            self.set_status(f"Пропущені частоти: {len(new)}")

        dialog = IgnoredFreqsDialog(self, sorted(self.ignored_freqs), on_apply)
        self.ignored_dialog = dialog
        dialog.exec()
        self.ignored_dialog = None

    def open_record_filter(self) -> None:
        if RecordFilterDialog is None:
            self.show_message("Фільтр запису", "Модуль діалогів qt_dialogs.py недоступний.", warn=True)
            return

        def on_apply(filter_data: dict) -> None:
            self.record_filter = dict(filter_data)
            self.send({"type": "record_filter", "filter": dict(filter_data)})
            self.set_status("фільтр запису збережено")

        def on_save_preset(name: str, filter_data: dict) -> None:
            self.record_filter_presets[str(name)] = dict(filter_data)
            self.send({"type": "record_filter_preset", "name": str(name), "filter": dict(filter_data)})

        def on_delete_preset(name: str) -> None:
            self.record_filter_presets.pop(str(name), None)
            self.send({"type": "record_filter_preset_delete", "name": str(name)})

        dialog = RecordFilterDialog(
            self, self.record_filter, self.record_filter_builtins,
            self.record_filter_presets, on_apply, on_save_preset, on_delete_preset,
        )
        self.record_filter_dialog = dialog
        dialog.exec()
        self.record_filter_dialog = None

    # --------------------------------------------------------------- IQ record
    def _iq_api(self):
        if not self.connected or not self.backend.url:
            return None
        return iq_api.IqApi(self.backend.url)

    def sync_iq_record_status(self) -> None:
        api = self._iq_api()
        if api is None or self._iq_busy:
            return

        def worker() -> None:
            try:
                status = api.record_status()
            except Exception as exc:  # noqa: BLE001
                self.iq_signal.emit("error", str(exc))
                return
            self.iq_signal.emit("status", status)

        threading.Thread(target=worker, daemon=True).start()

    def toggle_iq_record(self) -> None:
        api = self._iq_api()
        if api is None:
            self.set_status("немає з'єднання")
            return
        if self._iq_busy:
            return
        self._iq_busy = True
        if not self._iq_recording_active:
            self.set_status("Отримання списку приймачів…")

            def worker() -> None:
                try:
                    devices = api.record_devices()
                except Exception:  # noqa: BLE001 - older server: fall back to plain start
                    devices = None
                self.iq_signal.emit("devices", devices)

            threading.Thread(target=worker, daemon=True).start()
        else:
            self.set_status("Зупинка запису IQ…")

            def worker() -> None:
                try:
                    result = api.stop_record()
                except Exception as exc:  # noqa: BLE001
                    self.iq_signal.emit("stop_error", str(exc))
                    return
                self.iq_signal.emit("stopped", result)

            threading.Thread(target=worker, daemon=True).start()

    def _choose_iq_devices(self, devices: list[dict]) -> list[str]:
        dlg = QDialog(self)
        dlg.setWindowTitle("Вибір приймачів для запису IQ")
        dlg.setModal(True)
        outer = QVBoxLayout(dlg)
        hint = QLabel(
            "Позначте один або кілька приймачів — кожен писатиме власний "
            "сирий IQ (cu8) у файл із діапазоном частот у назві:"
        )
        hint.setWordWrap(True)
        outer.addWidget(hint)
        boxes: list[QCheckBox] = []
        for idx, d in enumerate(devices):
            cb = QCheckBox(iq_api.format_iq_device(d))
            cb.setChecked(idx == 0)
            cb.setToolTip(str(d.get("id") or ""))
            boxes.append(cb)
            outer.addWidget(cb)
        row = QHBoxLayout()
        all_btn = QPushButton("Усі приймачі")

        def _check_all() -> None:
            for cb in boxes:
                cb.setChecked(True)

        all_btn.clicked.connect(_check_all)
        row.addWidget(all_btn)
        row.addStretch(1)
        cancel = QPushButton("Скасувати")
        cancel.clicked.connect(dlg.reject)
        row.addWidget(cancel)
        ok = QPushButton("Почати запис IQ")
        ok.setDefault(True)
        ok.clicked.connect(dlg.accept)
        row.addWidget(ok)
        outer.addLayout(row)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return []
        return [
            str(d.get("id") or "")
            for cb, d in zip(boxes, devices)
            if cb.isChecked() and str(d.get("id") or "")
        ]

    def _start_iq_record_async(self, device_ids: list[str] | None = None) -> None:
        api = self._iq_api()
        if api is None:
            self._iq_busy = False
            self.set_status("немає з'єднання")
            return
        self._iq_busy = True
        self.set_status("Запуск запису IQ…")

        def worker() -> None:
            try:
                info = api.start_record(device_ids=device_ids)
            except Exception as exc:  # noqa: BLE001
                self.iq_signal.emit("start_error", str(exc))
                return
            self.iq_signal.emit("started", info)

        threading.Thread(target=worker, daemon=True).start()

    def _on_iq_signal(self, kind: str, data) -> None:
        self._iq_busy = False
        if kind == "devices":
            devices = data if isinstance(data, list) else []
            selected: list[str] = []
            if len(devices) > 1:
                selected = self._choose_iq_devices(devices)
                if not selected:
                    self.set_status("Запис IQ скасовано")
                    return
            elif len(devices) == 1:
                dev_id = str(devices[0].get("id") or "")
                if dev_id:
                    selected = [dev_id]
            self._start_iq_record_async(selected)
            return
        if kind == "status":
            if isinstance(data, dict):
                active = bool(data.get("active"))
                if active and not self._iq_recording_active:
                    self._iq_record_started = time.monotonic()
                self._iq_recording_active = active
                self.spec_panel.set_iq_state(active)
            elif not self._iq_recording_active:
                self.spec_panel.set_iq_state(False)
        elif kind == "started":
            if isinstance(data, dict) and data.get("active", True):
                self._iq_recording_active = True
                self._iq_record_started = time.monotonic()
                self.spec_panel.set_iq_state(True)
                recs = data.get("recordings") if isinstance(data.get("recordings"), list) else []
                if not recs:
                    rec = data.get("recording") if isinstance(data.get("recording"), dict) else None
                    recs = [rec] if rec else []
                names = [
                    str(r.get("device_name") or r.get("device_id") or "").strip()
                    for r in recs if isinstance(r, dict)
                ]
                names = [n for n in names if n]
                if len(names) > 1:
                    suffix = f" ({len(names)} приймачі: {', '.join(names)})"
                elif names:
                    suffix = f" ({names[0]})"
                else:
                    suffix = ""
                self.set_status("Запис IQ розпочато" + suffix)
            else:
                self._iq_recording_active = False
                self.spec_panel.set_iq_state(False)
                self.set_status("Сервер не почав запис IQ")
        elif kind == "stopped":
            self._iq_recording_active = False
            self.spec_panel.set_iq_state(False)
            recs = data.get("recordings") if isinstance(data, dict) else None
            if not isinstance(recs, list):
                recs = []
            if not recs and isinstance(data, dict) and isinstance(data.get("recording"), dict):
                recs = [data["recording"]]
            recs = [r for r in recs if isinstance(r, dict) and r.get("id")]
            if recs:
                if len(recs) == 1:
                    self.set_status("IQ-запис збережено: " + str(recs[0].get("name") or recs[0]["id"]))
                else:
                    self.set_status(
                        f"IQ-записів збережено: {len(recs)} — "
                        + "; ".join(str(r.get("name") or r["id"]) for r in recs)
                    )
                try:
                    if hasattr(self.analysis_panel, "iq_refresh_recordings"):
                        self.analysis_panel.iq_refresh_recordings(select_id=str(recs[0]["id"]))
                        self.analysis_panel._open_iq_recording(str(recs[0]["id"]))
                except Exception:
                    pass
            else:
                self.set_status("Запис IQ зупинено (файл порожній)")
        elif kind in ("start_error", "stop_error"):
            if kind == "start_error":
                self._iq_recording_active = False
                self.spec_panel.set_iq_state(False)
            self.set_status(f"IQ запис: {data}")
            self.iq_signal.emit("refresh_needed", None)
            QTimer.singleShot(500, self.sync_iq_record_status)
        elif kind == "error":
            self.sync_iq_record_status()

    # ------------------------------------------------------------ system monitor
    def _system_poll_tick(self) -> None:
        if self.connected and not self._sys_busy:
            self._poll_system_async()
        elif not self.connected:
            self._apply_system_snapshot(None)

    def _poll_system_async(self) -> None:
        if self._sys_busy:
            return
        self._sys_busy = True
        gen = self._sys_generation

        def worker() -> None:
            snap = None
            try:
                snap = self.backend.system_snapshot()
            except Exception:
                snap = None
            if gen == self._sys_generation:
                self.system_signal.emit(snap)

        threading.Thread(target=worker, daemon=True).start()

    def _apply_system_snapshot(self, snapshot) -> None:
        self._sys_busy = False
        self._sys_snapshot = snapshot if isinstance(snapshot, dict) else None
        if not self.connected or not isinstance(snapshot, dict):
            self.titlebar.sys_btn.setText("CPU — · RAM — · ↓— ↑—")
            self.titlebar.sys_btn.setEnabled(False)
            self.titlebar.sys_btn.setToolTip("Диспетчер задач сервера — натисніть, щоб відкрити")
            return
        try:
            cpu = float(snapshot.get("cpu_percent") or 0.0)
            mem = float(snapshot.get("mem_percent") or 0.0)
        except (TypeError, ValueError):
            cpu = mem = 0.0
        rx = tx = 0.0
        has_traffic = False
        for proc in snapshot.get("processes") or []:
            if not isinstance(proc, dict):
                continue
            prx, ptx = proc.get("net_rx_mbps"), proc.get("net_tx_mbps")
            if prx is None or ptx is None:
                continue
            try:
                rx += max(0.0, float(prx))
                tx += max(0.0, float(ptx))
                has_traffic = True
            except (TypeError, ValueError):
                continue
        traffic = f"↓{rx:.2f} ↑{tx:.2f}" if has_traffic else "↓— ↑—"
        self.titlebar.sys_btn.setText(f"CPU {cpu:.0f}% · RAM {mem:.0f}% · {traffic}")
        self.titlebar.sys_btn.setEnabled(True)
        host = str(snapshot.get("hostname") or "сервер").strip() or "сервер"
        tip = (
            "Диспетчер задач сервера — натисніть, щоб відкрити\n"
            f"{host}: CPU {cpu:.1f}% · RAM {mem:.1f}%"
        )
        if has_traffic:
            tip += f"\nТрафік SDR Scan Server: ↓ {rx:.2f} · ↑ {tx:.2f} Мбіт/с"
        else:
            tip += "\nТрафік SDR Scan Server: —"
        self.titlebar.sys_btn.setToolTip(tip)

    def open_task_manager(self) -> None:
        if not self.connected:
            self.set_status("немає з'єднання")
            return
        if TaskManagerWindow is None:
            self.show_message("Диспетчер задач", "Модуль діалогів qt_dialogs.py недоступний.", warn=True)
            return
        if self.task_manager is not None:
            try:
                self.task_manager.show()
                self.task_manager.raise_()
                self.task_manager.activateWindow()
                return
            except Exception:
                self.task_manager = None
        win = TaskManagerWindow(self, self.backend.url)
        self.task_manager = win
        try:
            win.finished.connect(lambda *_: setattr(self, "task_manager", None))
        except Exception:
            pass
        win.show()
        win.raise_()
        win.activateWindow()

    # ----------------------------------------------------------------- updates
    def _check_updates_bg(self, silent: bool = False) -> None:
        info = B.check_for_update()
        self.update_signal.emit(info)

    def _on_update_info(self, info) -> None:
        self.update_info = info if isinstance(info, dict) else None
        if self.update_info:
            self.titlebar.update_btn.setText(f"⬇ Доступна версія {self.update_info.get('version')}")
            self.titlebar.update_btn.setStyleSheet(f"color: {T.ACCENT}; border-color: {T.ACCENT};")

    def on_update_clicked(self) -> None:
        if qt_update is None:
            if self.update_info and self.update_info.get("page"):
                QDesktopServices.openUrl(QUrl(self.update_info["page"]))
            return
        server_connected = bool(self.connected and self.backend.url)
        dialog = qt_update.UpdateDialog(
            self,
            server_url=self.backend.url if server_connected else "",
            server_connected=server_connected,
            server_version=self.server_version,
        )
        self.update_dialog = dialog
        try:
            dialog.exec()
        finally:
            self.update_dialog = None

    # ------------------------------------------------------------------ devices/UVD
    @staticmethod
    def _format_msps(hz) -> str:
        try:
            value = float(hz) / 1e6
        except (TypeError, ValueError):
            return "—"
        return f"{value:.3f}".rstrip("0").rstrip(".") + " MS/s"

    @staticmethod
    def _format_mhz(hz) -> str:
        try:
            value = float(hz) / 1e6
        except (TypeError, ValueError):
            return "—"
        return f"{value:.3f}".rstrip("0").rstrip(".") + " МГц"

    @staticmethod
    def _device_connected(dev: dict) -> bool:
        return bool(dev.get("connected", True))

    @staticmethod
    def _device_activity_text(dev: dict) -> str:
        error = str(dev.get("error") or "").strip()
        if not MainWindow._device_connected(dev):
            return f"очікування: {error}" if error else "очікування підключення"
        activity = str(dev.get("activity") or "").strip().lower()
        return {
            "scanning": "сканерить частоти профілю",
            "recording": "знайшов сигнал — записує",
            "listening": "ручне прослуховування (VFO)",
            "spectrum": "показує спектр / панораму",
            "uvd": "UVD-декодер: приймає 740 МГц",
            "scan_ready": "готовий сканувати частоти",
            "standby": "у резерві",
        }.get(activity, "підключено")

    @classmethod
    def _device_center_text(cls, dev: dict) -> str:
        def _num(key: str) -> float:
            try:
                return float(dev.get(key) or 0)
            except (TypeError, ValueError):
                return 0.0

        center = _num("center_hz")
        span = _num("span_hz") or _num("desired_rate")
        rate = _num("desired_rate")
        parts: list[str] = []
        if center > 0:
            parts.append(f"центр {center / 1e6:.4f} МГц")
        if span > 0:
            parts.append("смуга " + cls._format_mhz(span))
        if rate > 0:
            parts.append("Fs " + cls._format_msps(rate))
        return " · ".join(parts)

    @staticmethod
    def _device_rate_choices(dev: dict) -> list[int]:
        raw = dev.get("rate_choices")
        rates: list[int] = []
        if isinstance(raw, str):
            for token in raw.split():
                if token.isdigit() and int(token) > 0:
                    rates.append(int(token))
        elif isinstance(raw, (list, tuple)):
            for item in raw:
                try:
                    value = int(item)
                except (TypeError, ValueError):
                    continue
                if value > 0:
                    rates.append(value)
        rates = sorted(set(rates))
        if not rates:
            try:
                desired = int(dev.get("desired_rate") or 0)
            except (TypeError, ValueError):
                desired = 0
            if desired > 0:
                rates = [desired]
        return rates

    def _render_devices_tab(self) -> None:
        if not hasattr(self, "devices_host_layout"):
            return
        devices = [dict(d) for d in self.state_devices if isinstance(d, dict)]
        multi = len(devices) > 1 or bool((self.last_state or {}).get("multi"))
        key = "|".join(
            f"{d.get('id')}:{d.get('connected')}:{d.get('work_role')}:{d.get('desired_rate')}:"
            f"{','.join(str(x) for x in (d.get('rate_choices') or []))}:{d.get('driver')}:"
            f"{d.get('name')}:{d.get('tuner')}:"
            f"lna={d.get('lna_db')}:vga={d.get('vga_db')}:amp={d.get('amp')}:"
            f"bias={d.get('bias_tee')}:filter={d.get('baseband_filter_hz')}:"
            f"antenna={d.get('antenna')}:wire={d.get('wire_format')}:"
            f"frames={d.get('num_recv_frames')}:frame_size={d.get('recv_frame_size')}:"
            f"mclk={d.get('master_clock_rate')}:clk={d.get('clock_source')}:time={d.get('time_source')}:"
            f"ppm={d.get('ppm')}:off={d.get('offset_tuning')}:"
            f"ds={d.get('direct_sampling')}:agc={d.get('digital_agc')}"
            for d in devices
        ) + f"|multi={int(multi)}|online={int(self.connected)}"
        if key != self._devices_ui_key:
            self._devices_ui_key = key
            self._rebuild_devices_list(devices, multi)
        connected = sum(1 for d in devices if self._device_connected(d))
        if not devices:
            self.devices_summary.setText("Пристрої не знайдені. Підключіть SDR до сервера.")
        else:
            suffix = (
                "мульти-SDR: ролі та смуга налаштовуються окремо для кожного приймача."
                if multi
                else "один приймач: можна призначити роль «UVD-декодер (740 МГц)» або "
                     "користуватись як універсальним."
            )
            self.devices_summary.setText(f"{connected} з {len(devices)} підключено · {suffix}")
        for dev in devices:
            did = str(dev.get("id") or "")
            act = self._device_activity_labels.get(did)
            if act is not None:
                act.setText(self._device_activity_text(dev))
                color = T.ACCENT if self._device_connected(dev) else T.MUTED
                act.setStyleSheet(f"font-size: 11px; color: {color};")
            cen = self._device_center_labels.get(did)
            if cen is not None:
                cen.setText(self._device_center_text(dev))

    def _rebuild_devices_list(self, devices: list[dict], multi: bool) -> None:
        self._devices_building = True
        try:
            while self.devices_host_layout.count():
                item = self.devices_host_layout.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.hide()
                    widget.setParent(None)
                    widget.deleteLater()
            self._device_activity_labels.clear()
            self._device_center_labels.clear()
            if not devices:
                empty = QLabel("Немає підключених пристроїв.")
                empty.setStyleSheet(f"font-size: 12px; color: {T.MUTED};")
                empty.setContentsMargins(4, 8, 4, 8)
                self.devices_host_layout.addWidget(empty)
            else:
                for dev in devices:
                    self.devices_host_layout.addWidget(self._build_device_card(dev))
            self.devices_host_layout.addStretch(1)
        finally:
            self._devices_building = False

    def _build_device_card(self, dev: dict) -> QWidget:
        did = str(dev.get("id") or "")
        connected = self._device_connected(dev)
        card = make_card()
        outer = QVBoxLayout(card)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(8)
        grid = QHBoxLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(10)

        # ---- info column: name / driver · id / activity / center · span · Fs
        info = QVBoxLayout()
        info.setContentsMargins(0, 0, 0, 0)
        info.setSpacing(0)
        name_text = str(dev.get("name") or did or "SDR")
        name = QLabel(name_text)
        name.setStyleSheet(f"font-size: 13px; font-weight: 600; color: {T.TEXT};")
        name.setToolTip(name_text)
        info.addWidget(name)
        info.addSpacing(2)
        driver = str(dev.get("driver") or "—")
        tuner = str(dev.get("tuner") or "")
        sub_text = f"{driver} · {did}" + (f" · {tuner}" if tuner and tuner != driver else "")
        sub = QLabel(sub_text)
        sub.setStyleSheet(f"font-size: 10px; color: {T.MUTED};")
        sub.setToolTip(sub_text)
        info.addWidget(sub)
        info.addSpacing(5)
        activity = QLabel(self._device_activity_text(dev))
        activity.setWordWrap(True)
        activity.setStyleSheet(
            f"font-size: 11px; color: {T.ACCENT if connected else T.MUTED};"
        )
        info.addWidget(activity)
        info.addSpacing(2)
        center = QLabel(self._device_center_text(dev))
        center.setWordWrap(True)
        center.setStyleSheet(f"font-size: 10px; color: {T.MUTED};")
        info.addWidget(center)
        grid.addLayout(info, 1)

        cur_role = str(dev.get("work_role") or "both").strip().lower()
        role_values = [value for value, _label in self._DEVICE_ROLES]
        if cur_role not in role_values:
            cur_role = "both"

        # ---- role column (250 DIP like WPF)
        role_panel = QWidget()
        role_panel.setFixedWidth(250)
        rl = QVBoxLayout(role_panel)
        rl.setContentsMargins(0, 0, 10, 0)
        rl.setSpacing(0)
        rl.addStretch(1)
        role_cap = QLabel("Роль у мульти-SDR")
        role_cap.setStyleSheet(f"font-size: 10px; color: {T.MUTED};")
        rl.addWidget(role_cap)
        rl.addSpacing(3)
        role_combo = QComboBox()
        for value, label in self._DEVICE_ROLES:
            role_combo.addItem(label, value)
        role_combo.setCurrentIndex(role_values.index(cur_role))
        role_combo.setEnabled(connected)
        role_combo.setToolTip(
            "Чим займається цей приймач: панорама/спектр, сканер частот, універсальний "
            "або UVD-декодер 740 МГц."
        )
        role_combo.currentIndexChanged.connect(
            lambda _idx, d=did, rc=role_combo, old=cur_role:
                self._on_device_role_changed(d, rc, old)
        )
        rl.addWidget(role_combo)
        rl.addStretch(1)
        grid.addWidget(role_panel)

        # ---- sample-rate column (150 DIP like WPF)
        rate_panel = QWidget()
        rate_panel.setFixedWidth(150)
        ral = QVBoxLayout(rate_panel)
        ral.setContentsMargins(0, 0, 0, 0)
        ral.setSpacing(0)
        ral.addStretch(1)
        rate_cap = QLabel("Смуга (Fs), MS/s")
        rate_cap.setStyleSheet(f"font-size: 10px; color: {T.MUTED};")
        ral.addWidget(rate_cap)
        ral.addSpacing(3)
        rates = self._device_rate_choices(dev)
        try:
            desired = int(dev.get("desired_rate") or 0)
        except (TypeError, ValueError):
            desired = 0
        rate_combo = QComboBox()
        for hz in rates:
            rate_combo.addItem(self._format_msps(hz), hz)
        if desired in rates:
            rate_combo.setCurrentIndex(rates.index(desired))
        is_uvd = cur_role == "uvd"
        rate_combo.setEnabled(len(rates) > 1 and connected and not is_uvd)
        rate_combo.setToolTip(
            "Для UVD-декодера смуга фіксована: 2 MS/s (Fobos — 8 MS/s із децимацією до 2 MS/s)."
            if is_uvd
            else "Ширина IQ-смуги (частота дискретизації) цього приймача в мульти-SDR."
        )
        rate_combo.currentIndexChanged.connect(
            lambda _idx, d=did, rc=rate_combo, old=desired:
                self._on_device_rate_changed(d, rc, old)
        )
        ral.addWidget(rate_combo)
        ral.addStretch(1)
        grid.addWidget(rate_panel)

        lna_choices = list(dev.get("lna_choices") or [])
        has_options = any(
            bool(dev.get(flag))
            for flag in (
                "antenna_supported",
                "wire_format_supported",
                "num_recv_frames_supported",
                "recv_frame_size_supported",
                "master_clock_rate_supported",
                "clock_source_supported",
                "time_source_supported",
                "bias_tee_supported",
                "baseband_filter_supported",
                "ppm_supported",
                "offset_tuning_supported",
                "direct_sampling_supported",
                "digital_agc_supported",
            )
        )
        is_uhd = str(dev.get("driver") or "").lower() in ("b200", "uhd")
        settings_cells: list[QWidget] = []
        if lna_choices or has_options:
            # Settings flow in a balanced equal-width grid across the full
            # width of this receiver's card, with a caption above each control.
            def add_setting(control: QWidget, caption: str | None = None) -> None:
                cell = QWidget()
                lay = QHBoxLayout(cell)
                lay.setContentsMargins(0, 0, 0, 0)
                lay.setSpacing(8)
                if caption:
                    cap = QLabel(caption)
                    cap.setFixedWidth(130)
                    cap.setWordWrap(True)
                    cap.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
                    cap.setStyleSheet(f"font-size: 10.5px; color: {T.MUTED};")
                    lay.addWidget(cap)
                control.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
                lay.addWidget(control, 1)
                settings_cells.append(cell)

            def _nearest_index(values: list[float], current: object) -> int:
                try:
                    target = float(current)
                except (TypeError, ValueError):
                    target = 0.0
                return min(range(len(values)), key=lambda i: abs(values[i] - target))

            if lna_choices:
                lna_values = [float(x) for x in lna_choices]
                lna_combo = QComboBox()
                for value in lna_values:
                    lna_combo.addItem(f"{value:g} дБ", value)
                lna_combo.setCurrentIndex(_nearest_index(lna_values, dev.get("lna_db")))
                lna_combo.setEnabled(connected)
                lna_combo.setToolTip(
                    "Підсилення приймача USRP B200mini (0–76 дБ, крок 1 дБ)."
                    if is_uhd
                    else "LNA — підсилювач радіочастотного входу (чутливість до слабких сигналів)."
                )
                lna_combo.currentIndexChanged.connect(
                    lambda _idx, d=did, cb=lna_combo, old=dev.get("lna_db"):
                        self._on_device_lna_changed(d, cb, old)
                )
                add_setting(lna_combo, "Підсилення RX" if is_uhd else "LNA")

                if dev.get("vga_supported", True) is not False:
                    try:
                        vga_min = float(dev.get("vga_min") or 0.0)
                        vga_max = float(dev.get("vga_max") if dev.get("vga_max") is not None else 62.0)
                        vga_step = float(dev.get("vga_step") or 2.0)
                    except (TypeError, ValueError):
                        vga_min, vga_max, vga_step = 0.0, 62.0, 2.0
                    if vga_step <= 0:
                        vga_step = 2.0
                    vga_values: list[float] = []
                    value = vga_min
                    while value <= vga_max + 1e-6:
                        vga_values.append(round(value, 1))
                        value += vga_step
                    vga_combo = QComboBox()
                    for value in vga_values:
                        vga_combo.addItem(f"VGA {value:g} дБ", value)
                    if vga_values:
                        vga_combo.setCurrentIndex(_nearest_index(vga_values, dev.get("vga_db")))
                    vga_combo.setEnabled(connected)
                    vga_combo.setToolTip(
                        "VGA — підсилення базової смуги перед АЦП (рівень без кліпінгу)."
                    )
                    vga_combo.currentIndexChanged.connect(
                        lambda _idx, d=did, cb=vga_combo, old=dev.get("vga_db"):
                            self._on_device_vga_changed(d, cb, old)
                    )
                    add_setting(vga_combo, "VGA")

                if bool(dev.get("amp_supported")):
                    amp_check = QCheckBox("AMP (+14 дБ)")
                    amp_check.setChecked(bool(dev.get("amp")))
                    amp_check.setEnabled(connected)
                    amp_check.setToolTip(
                        "Додатковий підсилювач HackRF +14 дБ (для потужних станцій краще вимкнути)."
                    )
                    amp_check.toggled.connect(
                        lambda checked, d=did: self._on_device_amp_changed(d, bool(checked))
                    )
                    add_setting(amp_check, "Підсилювач")

            if has_options:
                if bool(dev.get("antenna_supported")):
                    antenna_combo = QComboBox()
                    antenna_names = [
                        str(item) for item in (dev.get("antenna_options") or ["TX/RX", "RX2"])
                        if str(item).strip()
                    ]
                    current_antenna = str(dev.get("antenna") or "")
                    for name in antenna_names:
                        antenna_combo.addItem(name, name)
                    try:
                        antenna_idx = antenna_names.index(current_antenna)
                    except ValueError:
                        antenna_idx = 0
                    antenna_combo.setCurrentIndex(antenna_idx)
                    antenna_combo.setEnabled(connected)
                    antenna_combo.setToolTip(
                        "Вхід антени USRP B200mini: TX/RX (основний) або RX2 (тільки прийом)."
                    )
                    antenna_combo.activated.connect(
                        lambda _idx, d=did, cb=antenna_combo, old=current_antenna:
                            self._on_device_antenna_changed(d, cb, old)
                    )
                    add_setting(antenna_combo, "Антена")

                if bool(dev.get("wire_format_supported")):
                    wire_combo = QComboBox()
                    wire_options = [
                        str(item).lower()
                        for item in (dev.get("wire_format_options") or ["sc16", "sc12", "sc8"])
                        if str(item).strip()
                    ]
                    wire_labels = {"sc16": "sc16 (16 біт)", "sc12": "sc12 (12 біт)", "sc8": "sc8 (8 біт)"}
                    for name in wire_options:
                        wire_combo.addItem(wire_labels.get(name, name), name)
                    current_wire = str(dev.get("wire_format") or "sc16").lower()
                    wire_idx = wire_options.index(current_wire) if current_wire in wire_options else 0
                    wire_combo.setCurrentIndex(wire_idx)
                    wire_combo.setEnabled(connected)
                    wire_combo.setToolTip(
                        "Формат IQ на USB (otw_format): sc16 — 16 біт, sc12 — 12 біт (-25% трафіку), sc8 — 8 біт (-50% трафіку)."
                    )
                    wire_combo.activated.connect(
                        lambda _idx, d=did, cb=wire_combo, old=current_wire:
                            self._on_device_wire_format_changed(d, cb, old)
                    )
                    add_setting(wire_combo, "Формат IQ (USB)")

                if bool(dev.get("num_recv_frames_supported")):
                    frames_combo = QComboBox()
                    frames_combo.addItem("Авто", None)
                    frame_options = [
                        int(x) for x in (dev.get("num_recv_frames_options") or [16, 32, 64, 128, 256, 512, 1024])
                        if int(x) > 0
                    ]
                    for frames in frame_options:
                        frames_combo.addItem(str(frames), frames)
                    current_frames = dev.get("num_recv_frames")
                    if current_frames not in (None, ""):
                        try:
                            target_frames = int(current_frames)
                            idx = frame_options.index(target_frames) + 1 if target_frames in frame_options else 0
                            frames_combo.setCurrentIndex(idx)
                        except (TypeError, ValueError):
                            pass
                    frames_combo.setEnabled(connected)
                    frames_combo.setToolTip(
                        "Кількість USB-буферів прийому (num_recv_frames). Авто: Windows 64, Linux 256. На Windows міст включає WinUSB RAW_IO; 64×12280 дозволяє 50 MS/s sc12 на Rust-ядрі (поодинокі пропуски ще можливі; Python-ядро на 50 MS/s не встигає). На Linux стабільність на високих Fs ще треба перевірити."
                    )
                    frames_combo.activated.connect(
                        lambda _idx, d=did, cb=frames_combo, old=dev.get("num_recv_frames"):
                            self._on_device_recv_frames_changed(d, cb, old)
                    )
                    add_setting(frames_combo, "USB-буфери, кадрів")

                if bool(dev.get("recv_frame_size_supported")):
                    size_combo = QComboBox()
                    size_combo.addItem("Авто", None)
                    size_options = [
                        int(x) for x in (dev.get("recv_frame_size_options") or [8176, 16360])
                        if int(x) > 0
                    ]
                    for size in size_options:
                        size_combo.addItem(f"{size} Б", size)
                    current_size = dev.get("recv_frame_size")
                    if current_size not in (None, ""):
                        try:
                            target_size = int(current_size)
                            idx = size_options.index(target_size) + 1 if target_size in size_options else 0
                            size_combo.setCurrentIndex(idx)
                        except (TypeError, ValueError):
                            pass
                    size_combo.setEnabled(connected)
                    size_combo.setToolTip(
                        "Розмір одного USB-буфера прийому (recv_frame_size). Авто: Windows 12280 Б (RAW_IO округлює до 12288 Б), Linux 16384 Б (UHD зводить до 16360 Б). На Windows понад 12280 Б ламає потік UHD."
                    )
                    size_combo.activated.connect(
                        lambda _idx, d=did, cb=size_combo, old=dev.get("recv_frame_size"):
                            self._on_device_recv_frame_size_changed(d, cb, old)
                    )
                    add_setting(size_combo, "USB-буфер, байт")

                if bool(dev.get("master_clock_rate_supported")):
                    mclk_combo = QComboBox()
                    mclk_combo.addItem("Авто", None)
                    mclk_values = sorted({
                        int(hz) for hz in (dev.get("master_clock_rate_choices") or [])
                        if int(hz) > 0
                    })
                    current_mclk = dev.get("master_clock_rate")
                    if current_mclk not in (None, "", 0) and int(current_mclk) not in mclk_values:
                        mclk_values.append(int(current_mclk))
                        mclk_values.sort()
                    for hz in mclk_values:
                        mclk_combo.addItem(f"{hz / 1e6:g} МГц", hz)
                    if current_mclk not in (None, "", 0):
                        idx = mclk_values.index(int(current_mclk)) + 1 if int(current_mclk) in mclk_values else 0
                        mclk_combo.setCurrentIndex(idx)
                    mclk_combo.setEnabled(connected)
                    mclk_combo.setToolTip(
                        "master_clock_rate — внутрішня частота АЦП/ЦАП B200mini (5–56 МГц); Авто — UHD підбирає під Fs."
                    )
                    mclk_combo.activated.connect(
                        lambda _idx, d=did, cb=mclk_combo, old=dev.get("master_clock_rate"):
                            self._on_device_master_clock_changed(d, cb, old)
                    )
                    add_setting(mclk_combo, "Master clock")

                if bool(dev.get("clock_source_supported")):
                    ref_combo = QComboBox()
                    ref_options = [
                        str(x) for x in (dev.get("clock_source_options") or ["internal", "external"])
                        if str(x).strip()
                    ]
                    for name in ref_options:
                        ref_combo.addItem(name, name)
                    current_ref = str(dev.get("clock_source") or "internal")
                    ref_idx = ref_options.index(current_ref) if current_ref in ref_options else 0
                    ref_combo.setCurrentIndex(ref_idx)
                    ref_combo.setEnabled(connected)
                    ref_combo.setToolTip(
                        "clock_source: internal — внутрішній кварц; external — зовнішні 10 МГц на REF IN."
                    )
                    ref_combo.activated.connect(
                        lambda _idx, d=did, cb=ref_combo, old=current_ref:
                            self._on_device_clock_source_changed(d, cb, old)
                    )
                    add_setting(ref_combo, "Джерело такту (REF)")

                if bool(dev.get("time_source_supported")):
                    pps_combo = QComboBox()
                    pps_options = [
                        str(x) for x in (dev.get("time_source_options") or ["internal", "external"])
                        if str(x).strip()
                    ]
                    for name in pps_options:
                        pps_combo.addItem(name, name)
                    current_pps = str(dev.get("time_source") or "internal")
                    pps_idx = pps_options.index(current_pps) if current_pps in pps_options else 0
                    pps_combo.setCurrentIndex(pps_idx)
                    pps_combo.setEnabled(connected)
                    pps_combo.setToolTip("time_source: internal або external (зовнішній 1 PPS).")
                    pps_combo.activated.connect(
                        lambda _idx, d=did, cb=pps_combo, old=current_pps:
                            self._on_device_time_source_changed(d, cb, old)
                    )
                    add_setting(pps_combo, "Джерело часу (PPS)")

                if bool(dev.get("bias_tee_supported")):
                    bias_check = QCheckBox("Bias tee 3.3 В")
                    bias_check.setChecked(bool(dev.get("bias_tee")))
                    bias_check.setEnabled(connected)
                    bias_check.setToolTip(
                        "Живлення активної антени / LNA (3.3 В на антенному роз'ємі)."
                    )
                    bias_check.toggled.connect(
                        lambda checked, d=did: self._on_device_bool_option_changed(d, "bias_tee", bool(checked))
                    )
                    add_setting(bias_check, "Живлення антени")

                if bool(dev.get("baseband_filter_supported")):
                    filter_combo = QComboBox()
                    filter_combo.addItem("Авто", None)
                    filter_choices = sorted({
                        float(hz) for hz in (dev.get("baseband_filter_choices") or [])
                        if hz is not None and float(hz) > 0
                    })
                    for hz in filter_choices:
                        filter_combo.addItem(f"{hz / 1e6:g} МГц", hz)
                    current_filter = dev.get("baseband_filter_hz")
                    if current_filter not in (None, "", 0, 0.0) and filter_choices:
                        try:
                            target = float(current_filter)
                            idx = min(range(len(filter_choices)), key=lambda i: abs(filter_choices[i] - target))
                            filter_combo.setCurrentIndex(idx + 1)
                        except (TypeError, ValueError):
                            filter_combo.setCurrentIndex(0)
                    filter_combo.setEnabled(connected)
                    filter_combo.setToolTip(
                        "Апаратний фільтр НЧ baseband: Авто або фіксована смуга в МГц."
                    )
                    filter_combo.currentIndexChanged.connect(
                        lambda _idx, d=did, cb=filter_combo, old=dev.get("baseband_filter_hz"):
                            self._on_device_filter_changed(d, cb, old)
                    )
                    add_setting(filter_combo, "Апаратний фільтр")

                if bool(dev.get("ppm_supported")):
                    ppm_edit = QLineEdit(str(int(round(float(dev.get("ppm") or 0)))))
                    ppm_edit.setEnabled(connected)
                    ppm_edit.setToolTip("Корекція частоти RTL-SDR у ppm (-1000…1000).")
                    ppm_edit.editingFinished.connect(
                        lambda d=did, e=ppm_edit, old=dev.get("ppm"):
                            self._on_device_ppm_changed(d, e, old)
                    )
                    add_setting(ppm_edit, "PPM-корекція")

                if bool(dev.get("offset_tuning_supported")):
                    offset_check = QCheckBox("Offset tuning")
                    offset_check.setChecked(bool(dev.get("offset_tuning")))
                    offset_check.setEnabled(connected)
                    offset_check.setToolTip(
                        "Зсув налаштування R820T (для низьких частот / DC-піку)."
                    )
                    offset_check.toggled.connect(
                        lambda checked, d=did: self._on_device_bool_option_changed(d, "offset_tuning", bool(checked))
                    )
                    add_setting(offset_check, "Налаштування R820T")

                if bool(dev.get("direct_sampling_supported")):
                    direct_combo = QComboBox()
                    direct_combo.addItem("Вимк", 0)
                    direct_combo.addItem("I", 1)
                    direct_combo.addItem("Q (HF)", 2)
                    try:
                        direct_value = int(dev.get("direct_sampling") or 0)
                    except (TypeError, ValueError):
                        direct_value = 0
                    direct_combo.setCurrentIndex(max(0, min(2, direct_value)))
                    direct_combo.setEnabled(connected)
                    direct_combo.setToolTip(
                        "Direct sampling RTL-SDR: вимк, I-гілка або Q-гілка (HF вхід)."
                    )
                    direct_combo.currentIndexChanged.connect(
                        lambda _idx, d=did, cb=direct_combo, old=dev.get("direct_sampling"):
                            self._on_device_direct_sampling_changed(d, cb, old)
                    )
                    add_setting(direct_combo, "Direct sampling")

                if bool(dev.get("digital_agc_supported")):
                    agc_check = QCheckBox("Цифровий AGC")
                    agc_check.setChecked(bool(dev.get("digital_agc")))
                    agc_check.setEnabled(connected)
                    agc_check.setToolTip("Цифровий AGC RTL2832U (окремо від tuner AGC).")
                    agc_check.toggled.connect(
                        lambda checked, d=did: self._on_device_bool_option_changed(d, "digital_agc", bool(checked))
                    )
                    add_setting(agc_check, "AGC RTL2832U")

            if settings_cells:
                n = len(settings_cells)
                rows = max(1, (n + 3) // 4)
                cols = max(1, (n + rows - 1) // rows)
                settings = QGridLayout()
                settings.setContentsMargins(0, 2, 0, 0)
                settings.setHorizontalSpacing(12)
                settings.setVerticalSpacing(8)
                for idx, cell in enumerate(settings_cells):
                    settings.addWidget(cell, idx // cols, idx % cols)
                for col in range(cols):
                    settings.setColumnStretch(col, 1)
                outer.addLayout(settings)

        self._device_activity_labels[did] = activity
        self._device_center_labels[did] = center
        return card

    def _on_device_role_changed(self, dev_id: str, combo: QComboBox, old_role: str) -> None:
        if self._devices_building:
            return
        role = str(combo.currentData() or "both")
        if role != old_role:
            self._send_device_config(dev_id, role=role)

    def _on_device_rate_changed(self, dev_id: str, combo: QComboBox, old_rate: int) -> None:
        if self._devices_building:
            return
        try:
            hz = int(combo.currentData() or 0)
        except (TypeError, ValueError):
            hz = 0
        if hz and hz != old_rate:
            self._send_device_config(dev_id, sample_rate=hz)

    def _on_device_lna_changed(self, dev_id: str, combo: QComboBox, old: object) -> None:
        if self._devices_building:
            return
        try:
            value = float(combo.currentData())
            previous = float(old) if old is not None else None
        except (TypeError, ValueError):
            return
        if previous is None or abs(value - previous) > 0.05:
            self._send_device_config(dev_id, lna_gain=value)

    def _on_device_vga_changed(self, dev_id: str, combo: QComboBox, old: object) -> None:
        if self._devices_building:
            return
        try:
            value = float(combo.currentData())
            previous = float(old) if old is not None else None
        except (TypeError, ValueError):
            return
        if previous is None or abs(value - previous) > 0.05:
            self._send_device_config(dev_id, vga_gain=value)

    def _on_device_amp_changed(self, dev_id: str, checked: bool) -> None:
        if self._devices_building:
            return
        self._send_device_config(dev_id, amp=bool(checked))

    def _on_device_bool_option_changed(self, dev_id: str, key: str, checked: bool) -> None:
        if self._devices_building:
            return
        self._send_device_config(dev_id, **{key: bool(checked)})

    def _on_device_master_clock_changed(self, dev_id: str, combo: QComboBox, old: object) -> None:
        if self._devices_building:
            return
        value = combo.currentData()
        old_value = None if old in (None, "", 0, "0") else int(old)
        new_value = None if value in (None, "", 0, "0") else int(value)
        if new_value != old_value:
            self._send_device_config(dev_id, set_master_clock_rate=True, master_clock_rate=new_value)

    def _on_device_clock_source_changed(self, dev_id: str, combo: QComboBox, old: str) -> None:
        if self._devices_building:
            return
        value = str(combo.currentData() or "").strip().lower()
        if value and value != str(old or "internal").strip().lower():
            self._send_device_config(dev_id, clock_source=value)

    def _on_device_time_source_changed(self, dev_id: str, combo: QComboBox, old: str) -> None:
        if self._devices_building:
            return
        value = str(combo.currentData() or "").strip().lower()
        if value and value != str(old or "internal").strip().lower():
            self._send_device_config(dev_id, time_source=value)

    def _on_device_wire_format_changed(self, dev_id: str, combo: QComboBox, old: str) -> None:
        if self._devices_building:
            return
        value = str(combo.currentData() or "").strip().lower()
        if value and value != str(old or "").strip().lower():
            self._send_device_config(dev_id, wire_format=value)

    def _on_device_recv_frames_changed(self, dev_id: str, combo: QComboBox, old: object) -> None:
        if self._devices_building:
            return
        value = combo.currentData()
        old_value = None if old in (None, "", 0, "0") else int(old)
        new_value = None if value in (None, "", 0, "0") else int(value)
        if new_value != old_value:
            self._send_device_config(dev_id, set_num_recv_frames=True, num_recv_frames=new_value)

    def _on_device_recv_frame_size_changed(self, dev_id: str, combo: QComboBox, old: object) -> None:
        if self._devices_building:
            return
        value = combo.currentData()
        old_value = None if old in (None, "", 0, "0") else int(old)
        new_value = None if value in (None, "", 0, "0") else int(value)
        if new_value != old_value:
            self._send_device_config(dev_id, set_recv_frame_size=True, recv_frame_size=new_value)

    def _on_device_antenna_changed(self, dev_id: str, combo: QComboBox, old: str) -> None:
        if self._devices_building:
            return
        value = str(combo.currentData() or "").strip()
        if value and value != str(old or "").strip():
            self._send_device_config(dev_id, antenna=value)

    def _on_device_filter_changed(self, dev_id: str, combo: QComboBox, old: object) -> None:
        if self._devices_building:
            return
        value = combo.currentData()
        try:
            new_hz = None if value in (None, "") else int(round(float(value)))
            old_hz = None if old in (None, "", 0, 0.0) else int(round(float(old)))
        except (TypeError, ValueError):
            return
        if new_hz == old_hz:
            return
        self._send_device_config(
            dev_id, set_baseband_filter=True, baseband_filter_hz=new_hz
        )

    def _on_device_ppm_changed(self, dev_id: str, edit: QLineEdit, old: object) -> None:
        if self._devices_building:
            return
        try:
            old_value = int(round(float(old or 0)))
        except (TypeError, ValueError):
            old_value = 0
        try:
            value = int(round(float(edit.text().strip().replace(",", "."))))
        except (TypeError, ValueError):
            edit.setText(str(old_value))
            return
        if not (-1000 <= value <= 1000):
            edit.setText(str(old_value))
            return
        if value != old_value:
            self._send_device_config(dev_id, ppm=value)

    def _on_device_direct_sampling_changed(
        self, dev_id: str, combo: QComboBox, old: object
    ) -> None:
        if self._devices_building:
            return
        try:
            value = int(combo.currentData() or 0)
            old_value = int(old or 0)
        except (TypeError, ValueError):
            return
        if value != old_value:
            self._send_device_config(dev_id, direct_sampling=value)

    def _send_device_config(
        self,
        dev_id: str,
        *,
        role: str | None = None,
        sample_rate: int | None = None,
        lna_gain: float | None = None,
        vga_gain: float | None = None,
        amp: bool | None = None,
        bias_tee: bool | None = None,
        set_baseband_filter: bool = False,
        baseband_filter_hz: int | None = None,
        ppm: int | None = None,
        offset_tuning: bool | None = None,
        direct_sampling: int | None = None,
        digital_agc: bool | None = None,
        antenna: str | None = None,
        wire_format: str | None = None,
        set_num_recv_frames: bool = False,
        num_recv_frames: int | None = None,
        set_recv_frame_size: bool = False,
        recv_frame_size: int | None = None,
        set_master_clock_rate: bool = False,
        master_clock_rate: int | None = None,
        clock_source: str | None = None,
        time_source: str | None = None,
    ) -> None:
        if not self.connected:
            return
        payload: dict = {"type": "device_config", "id": dev_id}
        if sample_rate:
            payload["sample_rate"] = int(sample_rate)
        elif role is not None:
            payload["role"] = role
        if lna_gain is not None:
            payload["lna_gain"] = float(lna_gain)
        if vga_gain is not None:
            payload["vga_gain"] = float(vga_gain)
        if amp is not None:
            payload["amp"] = bool(amp)
        if bias_tee is not None:
            payload["bias_tee"] = bool(bias_tee)
        if set_baseband_filter:
            payload["baseband_filter_hz"] = (
                None if baseband_filter_hz is None else int(baseband_filter_hz)
            )
        if ppm is not None:
            payload["ppm"] = int(ppm)
        if offset_tuning is not None:
            payload["offset_tuning"] = bool(offset_tuning)
        if direct_sampling is not None:
            payload["direct_sampling"] = int(direct_sampling)
        if digital_agc is not None:
            payload["digital_agc"] = bool(digital_agc)
        if antenna is not None:
            payload["antenna"] = str(antenna)
        if wire_format is not None:
            payload["wire_format"] = str(wire_format)
        if set_num_recv_frames:
            payload["num_recv_frames"] = None if num_recv_frames is None else int(num_recv_frames)
        if set_recv_frame_size:
            payload["recv_frame_size"] = None if recv_frame_size is None else int(recv_frame_size)
        if set_master_clock_rate:
            payload["master_clock_rate"] = None if master_clock_rate is None else int(master_clock_rate)
        if clock_source is not None:
            payload["clock_source"] = str(clock_source)
        if time_source is not None:
            payload["time_source"] = str(time_source)
        self.send(payload)
        if lna_gain is not None or vga_gain is not None or amp is not None:
            parts = []
            if lna_gain is not None:
                parts.append(f"підсилення {lna_gain:g} дБ")
            if vga_gain is not None:
                parts.append(f"VGA {vga_gain:g} дБ")
            if amp is not None:
                parts.append("AMP увімк." if amp else "AMP вимк.")
            self.set_status("Підсилення: " + ", ".join(parts))
        elif (
            antenna is not None or wire_format is not None
            or set_num_recv_frames or set_recv_frame_size
            or set_master_clock_rate or clock_source is not None or time_source is not None
            or bias_tee is not None or set_baseband_filter or ppm is not None
            or offset_tuning is not None or direct_sampling is not None
            or digital_agc is not None
        ):
            parts = []
            if antenna is not None:
                parts.append(f"антена {antenna}")
            if wire_format is not None:
                parts.append(f"USB {wire_format}")
            if set_num_recv_frames:
                parts.append("буфери Авто" if num_recv_frames is None else f"буфери {num_recv_frames}")
            if set_recv_frame_size:
                parts.append("кадр Авто" if recv_frame_size is None else f"кадр {recv_frame_size} Б")
            if set_master_clock_rate:
                parts.append("MCLK Авто" if master_clock_rate is None else f"MCLK {master_clock_rate / 1e6:g} МГц")
            if clock_source is not None:
                parts.append(f"REF {clock_source}")
            if time_source is not None:
                parts.append(f"PPS {time_source}")
            if bias_tee is not None:
                parts.append("Bias tee увімк." if bias_tee else "Bias tee вимк.")
            if set_baseband_filter:
                parts.append(
                    "фільтр Авто"
                    if baseband_filter_hz is None
                    else f"фільтр {baseband_filter_hz / 1e6:g} МГц"
                )
            if ppm is not None:
                parts.append(f"PPM {ppm}")
            if offset_tuning is not None:
                parts.append("offset tuning увімк." if offset_tuning else "offset tuning вимк.")
            if direct_sampling is not None:
                parts.append(f"direct sampling {direct_sampling}")
            if digital_agc is not None:
                parts.append("цифровий AGC увімк." if digital_agc else "цифровий AGC вимк.")
            self.set_status("Налаштування: " + ", ".join(parts))
        elif sample_rate:
            self.set_status(f"Смугу приймача змінено на {self._format_msps(sample_rate)}")
        elif role is not None:
            role_text = {
                "uvd": "UVD-декодер (740 МГц)",
                "spectrum": "Тільки спектр / панорама",
                "scan": "Тільки сканер частот",
                "both": "Універсальний",
            }.get(role, role)
            self.set_status(f"Роль приймача змінено: {role_text}")

    # --------------------------------------------------------------------- UVD
    def _rebuild_uvd_rows(self, messages: list[dict]) -> None:
        if not hasattr(self, "uvd_rows_layout"):
            return
        while self.uvd_rows_layout.count():
            item = self.uvd_rows_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        if not messages:
            empty = QLabel("Повідомлень поки немає.")
            empty.setStyleSheet(f"font-size: 11px; color: {T.MUTED};")
            empty.setContentsMargins(0, 3, 0, 3)
            self.uvd_rows_layout.addWidget(empty)
            self.uvd_rows_layout.addStretch(1)
            return
        mono = '"Consolas", "DejaVu Sans Mono", "Liberation Mono", monospace'
        for msg in messages:
            row = QWidget()
            row.setStyleSheet("background: transparent;")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 3, 0, 3)
            rl.setSpacing(0)
            time_lab = QLabel(str(msg.get("time") or ""))
            time_lab.setFixedWidth(110)
            time_lab.setStyleSheet(f"font-family: {mono}; font-size: 11px; color: {T.MUTED};")
            type_lab = QLabel(str(msg.get("type") or ""))
            type_lab.setFixedWidth(70)
            type_lab.setStyleSheet(
                f"font-family: {mono}; font-size: 11px; font-weight: 600; color: {T.ACCENT};"
            )
            details_lab = QLabel(str(msg.get("details") or ""))
            details_lab.setWordWrap(True)
            details_lab.setStyleSheet(f"font-size: 12px; color: {T.TEXT};")
            details_lab.setContentsMargins(0, 0, 10, 0)
            raw_lab = QLabel(str(msg.get("raw") or ""))
            raw_lab.setFixedWidth(150)
            raw_lab.setStyleSheet(f"font-family: {mono}; font-size: 11px; color: {T.MUTED};")
            rl.addWidget(time_lab)
            rl.addWidget(type_lab)
            rl.addWidget(details_lab, 1)
            rl.addWidget(raw_lab)
            self.uvd_rows_layout.addWidget(row)
        self.uvd_rows_layout.addStretch(1)

    def _apply_uvd(self, uvd) -> None:
        if not hasattr(self, "uvd_status"):
            return
        if not isinstance(uvd, dict):
            self.uvd_status.setText(
                "UVD-декодер: немає даних від сервера — підключіться до сервера."
            )
            self.uvd_status.setStyleSheet(f"font-size: 12px; color: {T.MUTED};")
            self._uvd_list_key = None
            self._rebuild_uvd_rows([])
            return
        selected = bool(uvd.get("selected"))
        running = bool(uvd.get("running"))
        try:
            freq_hz = float(uvd.get("freq_hz") or 0.0)
        except (TypeError, ValueError):
            freq_hz = 0.0
        if freq_hz <= 0:
            freq_hz = 740_000_000.0
        if not selected:
            self.uvd_status.setText(
                "Сканер не вибраний. Декодер не працює. Виберіть роль «UVD-декодер (740 МГц)» "
                "для потрібного SDR у вкладці «Пристрої»."
            )
            self.uvd_status.setStyleSheet(f"font-size: 12px; color: {T.MUTED};")
        else:
            name = str(uvd.get("scanner_name") or "").strip() or str(uvd.get("scanner_id") or "—")
            try:
                rate = float(uvd.get("sample_rate") or 0.0)
            except (TypeError, ValueError):
                rate = 0.0
            rate_text = f" · Fs {self._format_msps(rate)}" if rate > 0 else ""
            status = str(uvd.get("status") or "").strip() or "—"
            total = uvd.get("messages_total", 0)
            self.uvd_status.setText(
                f"Приймач: {name} · {freq_hz / 1e6:.4f} МГц{rate_text} · {status} · "
                f"повідомлень: {total}"
            )
            self.uvd_status.setStyleSheet(
                f"font-size: 12px; color: {T.ACCENT if running else T.MUTED};"
            )
        messages = uvd.get("messages") if isinstance(uvd.get("messages"), list) else []
        dict_messages = [m for m in messages if isinstance(m, dict)]
        top_id = dict_messages[0].get("id") if dict_messages else -1
        key = (uvd.get("messages_total"), top_id, len(messages))
        if key != self._uvd_list_key:
            self._uvd_list_key = key
            self._rebuild_uvd_rows(dict_messages)

    # --------------------------------------------------------------- window
    def toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def closeEvent(self, event) -> None:
        try:
            self.backend.disconnect()
        except Exception:
            pass
        try:
            self.player.shutdown()
            self.record_player.stop()
        except Exception:
            pass
        try:
            if self.writer is not None:
                self.writer.close()
        except Exception:
            pass
        try:
            if hasattr(self.analysis_panel, "cleanup"):
                self.analysis_panel.cleanup()
        except Exception:
            pass
        for timer in (self.system_timer, self.update_timer):
            try:
                timer.stop()
            except Exception:
                pass
        super().closeEvent(event)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("SDR Scan")
    app.setApplicationDisplayName("SDR Scan")
    app.setOrganizationName("SDRScan")
    T.apply_theme(app)
    win = MainWindow()
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
