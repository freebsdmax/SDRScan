#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""SDR Scan Server - native Qt 6 (PySide6) control window for Linux.

Qt Widgets port of the GTK4 server window (../sdrscan_server_gtk/app.py).
Starts and stops the Python server core (core/app/main.py) as a child
process, shows its live state, connected clients, discovered SDR devices and
the server log, and edits config.json.  The pure-Python helpers (logic.py)
and ProScan import/export (shared/proscan.py) are shared with the GTK window
and the Linux client.
"""
from __future__ import annotations

import copy
import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
LINUX_DIR = HERE.parent
SERVER_DIR = LINUX_DIR.parent
CORE_DIR = SERVER_DIR / "core"

# Repo layout:     <repo>/server/linux/sdrscan_server_qt, .../server/common (no),
#                  <repo>/shared/proscan.py, <repo>/server/linux/sdrscan_server_gtk/logic.py
# Tarball layout:  sdrscan-server-linux/linux/sdrscan_server_qt,
#                  sdrscan-server-linux/linux/sdrscan_server_gtk/logic.py,
#                  sdrscan-server-linux/common/proscan.py
for _candidate in (
    HERE,
    LINUX_DIR / "sdrscan_server_gtk",
    SERVER_DIR / "common",
    LINUX_DIR / "common",
    HERE.parents[2] / "shared" if len(HERE.parents) > 2 else None,
):
    if _candidate is not None and Path(_candidate).is_dir():
        text = str(_candidate)
        if text not in sys.path:
            sys.path.insert(0, text)

try:
    from PySide6.QtCore import QPoint, QThread, QTimer, Qt, QUrl, Signal
    from PySide6.QtGui import QCloseEvent, QDesktopServices, QIcon
    from PySide6.QtWidgets import (
        QApplication,
        QButtonGroup,
        QCheckBox,
        QComboBox,
        QFileDialog,
        QFrame,
        QGridLayout,
        QHBoxLayout,
        QLabel,
        QLineEdit,
        QMainWindow,
        QMessageBox,
        QPlainTextEdit,
        QPushButton,
        QScrollArea,
        QSizeGrip,
        QSizePolicy,
        QStackedWidget,
        QVBoxLayout,
        QWidget,
    )
except Exception as exc:  # pragma: no cover - shown to the user
    print(
        "PySide6 (Qt 6) не знайдено. Встановіть його:\n"
        "  ./install.sh   (створює .venv і встановлює PySide6)\n"
        f"({exc})",
        file=sys.stderr,
    )
    raise SystemExit(1)

import logic  # noqa: E402
import proscan  # noqa: E402

import qt_theme as T  # noqa: E402


def _read_version() -> str:
    for candidate in (
        HERE.parents[2] / "VERSION" if len(HERE.parents) > 2 else None,
        SERVER_DIR / "VERSION",
    ):
        try:
            if candidate is not None and candidate.is_file():
                text = candidate.read_text("utf-8").strip()
                if text:
                    return text
        except OSError:
            pass
    return "0.2.7"


APP_ID = "org.sdrscan.Server"
APP_VERSION = _read_version()
UPDATE_REPO = "freebsdmax/SDRScan"
UPDATE_ASSET = "sdrscan-server-linux.tar.gz"

CONFIG_PATH = Path(
    os.environ.get("SDRSCAN_CONFIG", str(SERVER_DIR / "config.json"))
).expanduser()
STATE_PATH = Path(
    os.environ.get("SDRSCAN_STATE", str(SERVER_DIR / "state.json"))
).expanduser()
GUI_DIR = Path(
    os.environ.get("SDRSCAN_GUI_HOME", str(Path.home() / ".config" / "sdrscan"))
).expanduser()
GUI_SETTINGS_PATH = GUI_DIR / "server-gui.json"
# Same path as the GTK window; SDRSCAN_AUTOSTART is a test/portable override.
AUTOSTART_PATH = Path(
    os.environ.get(
        "SDRSCAN_AUTOSTART",
        str(Path.home() / ".config" / "autostart" / "sdrscan-server-gui.desktop"),
    )
).expanduser()
ICON_PATH = HERE / "sdrscan-server.png"


def _parse_version(text: str) -> list[int]:
    raw = str(text or "").strip().lstrip("vV")
    core = raw.split("-", 1)[0].split("+", 1)[0]
    parts = core.split(".")
    suffix = raw.split("-", 1)[1].split("+", 1)[0] if "-" in raw else ""
    out: list[int] = []
    for i in range(3):
        chunk = parts[i] if i < len(parts) else "0"
        digits = ""
        for ch in chunk:
            if ch.isdigit():
                digits += ch
            else:
                break
        out.append(int(digits) if digits else 0)
        if i == 2:
            if not suffix and len(chunk) > len(digits):
                suffix = chunk[len(digits):]
            # Stable (no suffix) ranks above same-version letter betas:
            # 0.2.6 > 0.2.6f, while 0.2.7 > 0.2.6 and 0.2.6a < 0.2.6b.
            rank = 99
            if suffix:
                rank = 0
                for ch in suffix:
                    if ch.isalpha():
                        rank = max(1, min(26, ord(ch.lower()) - ord("a") + 1))
                        break
                    if ch.isdigit():
                        rank = max(1, min(98, int(ch)))
                        break
                if rank == 0:
                    rank = 98
            out.append(rank)
    return out


def check_for_update(asset_name: str = UPDATE_ASSET) -> dict | None:
    try:
        request = urllib.request.Request(
            f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest",
            headers={"User-Agent": "SDR-Scan-Updater", "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(request, timeout=8) as response:
            data = json.loads(response.read().decode("utf-8"))
        version = str(data.get("tag_name") or "").lstrip("vV")
        if not version or _parse_version(version) <= _parse_version(APP_VERSION):
            return None
        page = str(data.get("html_url") or "")
        download = page
        for asset in data.get("assets") or []:
            if str(asset.get("name") or "").lower() == asset_name.lower():
                download = str(asset.get("browser_download_url") or page)
                break
        notes = str(data.get("body") or "").strip()
        if len(notes) > 1400:
            notes = notes[:1400].rstrip() + "…"
        return {"version": version, "page": page, "download": download or page, "notes": notes}
    except Exception:  # noqa: BLE001
        return None


def _http_json(method: str, url: str, payload=None, timeout: float = 8.0):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
        if response.status != 200:
            raise OSError(f"HTTP {response.status}")
    if not raw:
        return None
    return json.loads(raw.decode("utf-8"))


# -- native dialog wrappers (module-level so tests can substitute them) ----
def _get_open_file_name(parent: QWidget, title: str, directory: str, filters: str) -> str:
    path, _selected = QFileDialog.getOpenFileName(parent, title, directory, filters)
    return path or ""


def _get_save_file_name(parent: QWidget, title: str, directory: str, filters: str) -> str:
    path, _selected = QFileDialog.getSaveFileName(parent, title, directory, filters)
    return path or ""


def _get_existing_directory(parent: QWidget, title: str, directory: str) -> str:
    if directory:
        return QFileDialog.getExistingDirectory(parent, title, directory) or ""
    return QFileDialog.getExistingDirectory(parent, title) or ""


# -- small widget helpers ---------------------------------------------------
def _make_label(
    text: str = "",
    *,
    wrap: bool = False,
    selectable: bool = False,
    align: Qt.AlignmentFlag | None = None,
    **props,
) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    for key, value in props.items():
        label.setProperty(key, value)
    if wrap:
        label.setWordWrap(True)
    if selectable:
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    if align is not None:
        label.setAlignment(align)
    return label


def _make_card(inner: bool = False) -> QFrame:
    card = QFrame()
    card.setProperty("innerCard" if inner else "card", True)
    return card


def _repolish(widget: QWidget) -> None:
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    widget.update()


def _set_prop(widget: QWidget, name: str, value: bool) -> None:
    """Set a boolean style property and re-polish the widget if it changed."""
    if bool(widget.property(name)) == bool(value):
        return
    widget.setProperty(name, bool(value))
    _repolish(widget)


def _make_text_view(object_name: str, *, profile: bool = False) -> QPlainTextEdit:
    """Read-only monospace text view (the font comes from the QSS stack)."""
    view = QPlainTextEdit()
    view.setObjectName(object_name)
    view.setReadOnly(True)
    view.setTextInteractionFlags(
        Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
    )
    view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
    view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    view.setCursorWidth(0)
    if profile:
        view.setMinimumHeight(180)
    return view


class _HeaderBar(QFrame):
    """Dark title bar of the frameless window: drag via startSystemMove,
    double-click toggles maximize (Wayland-safe, same as the Qt client)."""

    def __init__(self, window: "ServerWindow") -> None:
        super().__init__()
        self._window = window
        self._drag_offset: QPoint | None = None
        self.setObjectName("HeaderBar")
        self.setFixedHeight(46)

    def mousePressEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        if event.button() == Qt.MouseButton.LeftButton:
            handle = self._window.windowHandle()
            if handle is not None and handle.startSystemMove():
                event.accept()
                return
            self._drag_offset = (
                event.globalPosition().toPoint() - self._window.frameGeometry().topLeft()
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            if not self._window.isMaximized():
                self._window.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._window._toggle_maximize()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class ServerWindow(QMainWindow):
    # Runs a Python callable on the GUI thread when emitted from a worker thread.
    _dispatch = Signal(object)

    def __init__(self, auto_start_flag: bool = False) -> None:
        super().__init__()
        self.setWindowTitle("SDR Scan Server")
        self.setObjectName("ServerWindow")
        # Frameless dark window: the in-app header doubles as the title bar with
        # its own minimize / maximize / close buttons (no white native strip).
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Window)
        if ICON_PATH.is_file():
            self.setWindowIcon(QIcon(str(ICON_PATH)))
        self.resize(1160, 780)
        self.setMinimumSize(1060, 560)
        self._auto_start_flag = auto_start_flag
        self._loaded_config = logic.load_config(CONFIG_PATH)
        self._gui_settings = self._load_gui_settings()
        self._process: subprocess.Popen | None = None
        self._running = False
        self._started_at = 0.0
        self._profile: dict | None = None
        self._profile_text_cache = ""
        self._state_text_cache: dict[str, str] = {}
        self._devices_key = None
        self._uvd_ui_key = ""
        self._update_info: dict | None = None
        self._loading = True
        self._tick_count = 0
        self._shutting_down = threading.Event()

        self._dispatch.connect(self._on_dispatch)

        self._build()
        self._state_timer = QTimer(self)
        self._state_timer.setInterval(1000)
        self._state_timer.timeout.connect(self._tick)
        self._state_timer.start()
        self._address_timer = QTimer(self)
        self._address_timer.setInterval(5000)
        self._address_timer.timeout.connect(self._tick_addresses)
        self._address_timer.start()
        threading.Thread(target=self._check_updates, args=(True,), daemon=True).start()
        QTimer.singleShot(300, self._initial_start)
        self._refresh_state()
        self._refresh_addresses()
        self._center_on_screen()

    def _center_on_screen(self) -> None:
        try:
            screen = QApplication.primaryScreen()
            if screen is None:
                return
            geo = screen.availableGeometry()
            width = min(self.width(), max(1060, geo.width() - 40))
            height = min(self.height(), max(560, geo.height() - 40))
            if width != self.width() or height != self.height():
                self.resize(width, height)
            self.move(
                geo.x() + max(0, (geo.width() - self.width()) // 2),
                geo.y() + max(0, (geo.height() - self.height()) // 2),
            )
        except Exception:  # noqa: BLE001
            pass

    def _toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
            label = "□"
        else:
            self.showMaximized()
            label = "❐"
        if hasattr(self, "_max_btn"):
            self._max_btn.setText(label)
            self._max_btn.setToolTip("Відновити" if self.isMaximized() else "Розгорнути")

    # -- thread marshalling ------------------------------------------------
    def _on_dispatch(self, fn) -> None:
        fn()

    def _call_in_gui_thread(self, fn) -> None:
        """Run ``fn`` on the Qt GUI thread (directly when already there)."""
        if QThread.currentThread() == self.thread():
            fn()
            return
        if self._shutting_down.is_set():
            return
        try:
            self._dispatch.emit(fn)
        except RuntimeError:
            pass

    # -- settings / paths ------------------------------------------------
    def _load_gui_settings(self) -> dict:
        data = logic.read_json_file(GUI_SETTINGS_PATH, {})
        gui = {"auto_start": True}
        if isinstance(data, dict):
            if "auto_start" in data:
                gui["auto_start"] = bool(data.get("auto_start"))
        return gui

    def _save_gui_settings(self) -> None:
        try:
            GUI_DIR.mkdir(parents=True, exist_ok=True)
            GUI_SETTINGS_PATH.write_text(
                json.dumps(self._gui_settings, indent=2) + "\n", "utf-8"
            )
        except OSError:
            pass

    def _login_autostart_enabled(self) -> bool:
        return AUTOSTART_PATH.is_file()

    def _set_login_autostart(self, enabled: bool) -> None:
        try:
            if enabled:
                script = (LINUX_DIR / "run-gui.sh").resolve()
                AUTOSTART_PATH.parent.mkdir(parents=True, exist_ok=True)
                exec_path = str(script).replace('"', '\\"')
                content = (
                    "[Desktop Entry]\n"
                    "Type=Application\n"
                    "Name=SDR Scan Server\n"
                    "Comment=SDR Scan server control window\n"
                    f'Exec="{exec_path}" --start\n'
                    "Terminal=false\n"
                    "X-GNOME-Autostart-enabled=true\n"
                )
                AUTOSTART_PATH.write_text(content, "utf-8")
                self._set_status("Автозапуск при вході в систему увімкнено")
            else:
                AUTOSTART_PATH.unlink(missing_ok=True)
                self._set_status("Автозапуск при вході в систему вимкнено")
        except OSError as exc:
            self._message("Автозапуск", f"Не вдалося змінити автозапуск: {exc}", warn=True)
            self._loading = True
            self._login_check.setChecked(self._login_autostart_enabled())
            self._loading = False

    # -- small UI helpers ------------------------------------------------
    def _set_status(self, text: str) -> None:
        self.status_label.setText(text)

    def _set_label(self, label: QLabel, key: str, text: str) -> None:
        if self._state_text_cache.get(key) == text:
            return
        self._state_text_cache[key] = text
        label.setText(text)

    def _message(self, title: str, text: str, warn: bool = False, on_yes=None) -> None:
        box = QMessageBox(self)
        box.setWindowTitle(title)
        box.setIcon(QMessageBox.Icon.Warning if warn else QMessageBox.Icon.Information)
        box.setText(title)
        box.setInformativeText(text)
        if on_yes is not None:
            box.setStandardButtons(
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            )
            box.setDefaultButton(QMessageBox.StandardButton.No)
        else:
            box.setStandardButtons(QMessageBox.StandardButton.Ok)
            box.setDefaultButton(QMessageBox.StandardButton.Ok)
        result = box.exec()
        if on_yes is not None and result == QMessageBox.StandardButton.Yes:
            on_yes()

    def _open_folder(self, path: Path) -> None:
        try:
            path.mkdir(parents=True, exist_ok=True)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.resolve()))):
                raise OSError("openUrl failed")
        except Exception:  # noqa: BLE001
            try:
                subprocess.Popen(["xdg-open", str(path)])
            except Exception:  # noqa: BLE001
                self._set_status(f"Тека: {path}")

    def _open_url(self, url: str) -> None:
        if not url:
            return
        try:
            if QDesktopServices.openUrl(QUrl(url)):
                return
        except Exception:  # noqa: BLE001
            pass
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass

    # -- build -----------------------------------------------------------
    def _build(self) -> None:
        root = QWidget()
        root.setObjectName("AppRoot")
        root.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCentralWidget(root)
        outer = QVBoxLayout(root)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        outer.addWidget(self._build_header())

        self.stack = QStackedWidget()
        self.stack.setObjectName("Pages")
        self.stack.addWidget(self._build_server_tab())
        self.stack.addWidget(self._build_scan_tab())
        self.stack.addWidget(self._build_devices_tab())
        self.stack.addWidget(self._build_uvd_tab())
        self.stack.addWidget(self._build_settings_tab())
        outer.addWidget(self.stack, 1)

        status_bar = QFrame()
        status_bar.setObjectName("StatusBar")
        status_bar.setFixedHeight(30)
        status_layout = QHBoxLayout(status_bar)
        status_layout.setContentsMargins(12, 0, 6, 0)
        status_layout.setSpacing(0)
        self.status_label = QLabel("Готово")
        self.status_label.setObjectName("StatusLabel")
        self.status_label.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.status_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        status_layout.addWidget(self.status_label, 1)
        grip = QSizeGrip(status_bar)
        grip.setFixedSize(16, 16)
        status_layout.addWidget(
            grip, 0, Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignRight
        )
        outer.addWidget(status_bar)

        self._loading = False
        self._set_running_ui(False)

    def _make_win_button(self, text: str, tooltip: str, slot, *, close: bool = False) -> QPushButton:
        button = QPushButton(text)
        button.setProperty("winBtn", True)
        if close:
            button.setProperty("winClose", True)
        button.setFixedSize(42, 46)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setToolTip(tooltip)
        button.clicked.connect(slot)
        return button

    def _build_header(self) -> QFrame:
        """One dark title bar like the Windows server GUI: logo + tabs +
        centered status + update button + window buttons."""
        header = _HeaderBar(self)
        lay = QHBoxLayout(header)
        lay.setContentsMargins(10, 0, 0, 0)
        lay.setSpacing(4)

        logo_sdr = QLabel("⌁ SDR")
        logo_sdr.setStyleSheet(f"color: {T.ACCENT}; font-size: 16px; font-weight: 700;")
        logo_scan = QLabel("Scan")
        logo_scan.setStyleSheet("color: #f2f6fa; font-size: 16px; font-weight: 700;")
        lay.addWidget(logo_sdr)
        lay.addWidget(logo_scan)
        lay.addSpacing(2)

        caption = _make_label("SERVER", brand=True)
        lay.addWidget(caption)
        lay.addSpacing(4)

        divider = QFrame()
        divider.setFixedSize(1, 16)
        divider.setStyleSheet(f"background-color: {T.LINE}; border: none;")
        lay.addWidget(divider)
        lay.addSpacing(4)

        # Main tabs rendered inside the title bar (Windows server layout).
        self._tab_group = QButtonGroup(self)
        self._tab_group.setExclusive(True)
        self.tab_buttons: list[QPushButton] = []
        tab_titles = [
            ("Сервер", "Стан сервера, клієнти та журнал"),
            ("Сканування", "Профілі сканування ProScan"),
            ("Пристрої", "Виявлені SDR і що кожен зараз робить"),
            ("UVD-декодер", "UVD-декодер 740 МГц: стан і прийняті повідомлення"),
            ("Налаштування", "Налаштування сервера та автозапуску"),
        ]
        for index, (title, tip) in enumerate(tab_titles):
            button = QPushButton(title)
            button.setCheckable(True)
            button.setProperty("tab", True)
            button.setFixedHeight(34)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setToolTip(tip)
            button.setChecked(index == 0)
            button.clicked.connect(
                lambda _checked=False, i=index: self.stack.setCurrentIndex(i)
            )
            self._tab_group.addButton(button, index)
            self.tab_buttons.append(button)
            button.setMinimumWidth(button.sizeHint().width())
            lay.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)

        lay.addStretch(1)
        # Status centred between the tabs and the update button.
        status_box = QWidget()
        sb = QHBoxLayout(status_box)
        sb.setContentsMargins(0, 0, 0, 0)
        sb.setSpacing(5)
        self.header_dot = _make_label("●", dot=True, err=True)
        self.header_status = _make_label("Зупинено", muted=True)
        sb.addWidget(self.header_dot)
        sb.addWidget(self.header_status)
        lay.addWidget(status_box, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addStretch(1)

        self.update_button = QPushButton("⟳ Оновлення")
        self.update_button.setToolTip("Перевірити, чи є нова версія SDR Scan на GitHub")
        self.update_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.update_button.setFixedHeight(28)
        self.update_button.clicked.connect(self._on_update_clicked)
        lay.addWidget(self.update_button, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addSpacing(6)

        # Window controls (in-theme replacement for the native title bar).
        self._min_btn = self._make_win_button("─", "Згорнути", self.showMinimized)
        self._max_btn = self._make_win_button("□", "Розгорнути", self._toggle_maximize)
        close_btn = self._make_win_button("✕", "Закрити", self.close, close=True)
        lay.addWidget(self._min_btn)
        lay.addWidget(self._max_btn)
        lay.addWidget(close_btn)
        return header

    def _page_box(self) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(16, 12, 16, 12)
        box.setSpacing(10)
        return page, box

    def _build_server_tab(self) -> QWidget:
        page, box = self._page_box()
        columns = QHBoxLayout()
        columns.setSpacing(12)

        # Left card: controls, current signal, clients and addresses.
        left = _make_card()
        left.setFixedWidth(410)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(12, 12, 12, 12)
        ll.setSpacing(10)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.start_button = QPushButton("▶ Запустити")
        self.start_button.setProperty("start", True)
        self.start_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.start_button.clicked.connect(lambda *_: self._start_server())
        self.stop_button = QPushButton("■ Зупинити")
        self.stop_button.setProperty("stop", True)
        self.stop_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.stop_button.clicked.connect(lambda *_: self._stop_server())
        controls.addWidget(self.start_button)
        controls.addWidget(self.stop_button)
        controls.addStretch(1)
        ll.addLayout(controls)

        signal_card = _make_card(inner=True)
        sl = QVBoxLayout(signal_card)
        sl.setContentsMargins(10, 10, 10, 10)
        sl.setSpacing(3)
        sl.addWidget(_make_label("СИГНАЛ ЗАРАЗ", tinyTitle=True))
        self.server_signal_state = _make_label("Сервер зупинено", wrap=True)
        self.server_signal_text = _make_label("Сигнал: -", accent=True, wrap=True)
        sl.addWidget(self.server_signal_state)
        sl.addWidget(self.server_signal_text)
        ll.addWidget(signal_card)

        ll.addWidget(_make_label("ПІДКЛЮЧЕНІ КЛІЄНТИ", tinyTitle=True))
        self.clients_label = _make_label(
            "Сервер зупинено", muted=True, wrap=True, selectable=True, mono=True
        )
        ll.addWidget(self.clients_label)

        ll.addWidget(_make_label("АДРЕСИ ДЛЯ КЛІЄНТІВ", tinyTitle=True))
        self.port_text = _make_label("Порт: 47391", muted=True)
        self.address_label = _make_label("127.0.0.1", selectable=True, mono=True)
        ll.addWidget(self.port_text)
        ll.addWidget(self.address_label)
        ll.addWidget(
            _make_label("У клієнті введіть хост і порт окремими полями.", hint=True, wrap=True)
        )
        ll.addSpacing(4)
        ll.addWidget(
            _make_label(
                "Параметри сервера, драйвер і автозапуск — на вкладці «Налаштування».",
                muted=True,
                wrap=True,
            )
        )
        ll.addStretch(1)

        # Right card: journal.
        right = _make_card()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(12, 12, 12, 12)
        rl.setSpacing(6)
        log_header = QHBoxLayout()
        log_header.setSpacing(6)
        log_header.addWidget(_make_label("ЖУРНАЛ", sectionTitle=True))
        log_header.addStretch(1)
        clear_log = QPushButton("Очистити")
        clear_log.clicked.connect(lambda *_: self._clear_log())
        log_header.addWidget(clear_log)
        rl.addLayout(log_header)

        self.log_view = _make_text_view("LogView")
        rl.addWidget(self.log_view, 1)

        columns.addWidget(left)
        columns.addWidget(right, 1)
        box.addLayout(columns, 1)
        return page

    def _build_scan_tab(self) -> QWidget:
        """«Сканування» — same card layout as the Windows server GUI:
        state line on top, action buttons with the ProScan status next to them,
        and the monospace profile text filling the rest of the card."""
        page, box = self._page_box()
        card = _make_card()
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 12, 14, 12)
        cl.setSpacing(0)

        self.scan_state_label = _make_label(
            "Сервер зупинено",
            muted=True,
            wrap=True,
            selectable=True,
        )
        self.scan_state_label.setStyleSheet("font-size: 12px;")
        cl.addWidget(self.scan_state_label)
        cl.addSpacing(8)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        import_button = QPushButton("Імпорт ProScan…")
        import_button.setToolTip("Імпорт списку каналів ProScan (CSV або HTML)")
        import_button.clicked.connect(self._import_proscan_clicked)
        export_button = QPushButton("Експорт ProScan…")
        export_button.setToolTip("Експорт профілю у CSV або HTML для ProScan")
        export_button.clicked.connect(self._export_proscan_clicked)
        clear_button = QPushButton("Очистити список")
        clear_button.setProperty("danger", True)
        clear_button.clicked.connect(self._clear_profile_clicked)
        buttons.addWidget(import_button)
        buttons.addWidget(export_button)
        buttons.addWidget(clear_button)
        self.proscan_status_label = _make_label("", muted=True, wrap=True)
        self.proscan_status_label.setStyleSheet("font-size: 11px;")
        buttons.addWidget(self.proscan_status_label, 1)
        cl.addLayout(buttons)
        cl.addSpacing(8)

        self.profile_view = _make_text_view("ProfileView", profile=True)
        cl.addWidget(self.profile_view, 1)

        box.addWidget(card, 1)
        return page

    def _build_devices_tab(self) -> QWidget:
        page, box = self._page_box()
        card = _make_card()
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 12, 12, 12)
        cl.setSpacing(8)
        cl.addWidget(_make_label("ПРИСТРОЇ", sectionTitle=True))

        self.devices_summary = _make_label("Сервер зупинено", accent=True, wrap=True)
        cl.addWidget(self.devices_summary)
        cl.addWidget(
            _make_label(
                "Автоматично виявляються RTL-SDR (через локальний rtl_tcp), SDRplay RSP "
                "(через native API), Fobos SDR rev 2.x/3.x/4.x (напряму через libusb, "
                "потрібна agile-прошивка), HackRF One (через libhackrf/libusb) і USRP B200mini "
                "(in-process UHD-модуль). Запис/сканування працюють лише за наявності "
                "підключеного SDR; демо-режим вмикається тільки вручну.",
                hint=True,
                wrap=True,
            )
        )

        self.devices_scroll = QScrollArea()
        self.devices_scroll.setObjectName("BoxScroll")
        self.devices_scroll.setWidgetResizable(True)
        self.devices_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.devices_scroll.setMinimumHeight(160)
        holder = QWidget()
        holder.setObjectName("DevicesHolder")
        self.devices_box = QVBoxLayout(holder)
        self.devices_box.setContentsMargins(8, 8, 8, 6)
        self.devices_box.setSpacing(6)
        self.devices_scroll.setWidget(holder)
        cl.addWidget(self.devices_scroll, 1)

        box.addWidget(card, 1)
        return page

    def _build_uvd_tab(self) -> QWidget:
        page, box = self._page_box()
        card = _make_card()
        cl = QVBoxLayout(card)
        cl.setContentsMargins(12, 12, 12, 12)
        cl.setSpacing(6)
        cl.addWidget(_make_label("UVD-ДЕКОДЕР · 740 МГц", tinyTitle=True))
        self.uvd_status_label = _make_label(
            "Сканер не вибраний. Декодер не працює.",
            wrap=True,
            selectable=True,
            muted=True,
        )
        cl.addWidget(self.uvd_status_label)
        cl.addWidget(
            _make_label(
                "Щоб увімкнути декодер, у клієнті відкрийте вкладку «Пристрої» і виберіть "
                "для потрібного SDR роль «UVD-декодер (740 МГц)». Без вибраного сканера "
                "декодер не працює. Приймач автоматично настроюється на 740 МГц "
                "(2 MS/s; для Fobos — 8 MS/s із програмною децимацією).",
                muted=True,
                wrap=True,
            )
        )
        box.addWidget(card)

        self.uvd_text = _make_text_view("UvdView")
        box.addWidget(self.uvd_text, 1)
        return page

    def _build_settings_tab(self) -> QScrollArea:
        """«Налаштування» — same layout as the Windows server GUI: centred
        column (max 1000 px), big title, two columns of cards (СЕРВЕР +
        RTL-SDR + Linux SDR cards on the left, ЗБЕРІГАННЯ + АВТОЗАПУСК on the
        right) and the green save button at the bottom."""
        page = QScrollArea()
        page.setObjectName("PageScroll")
        page.setWidgetResizable(True)
        page.setFrameShape(QFrame.Shape.NoFrame)
        page.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        content = QWidget()
        content.setObjectName("SettingsContent")
        outer = QVBoxLayout(content)
        outer.setContentsMargins(12, 12, 12, 16)
        outer.setSpacing(0)

        inner = QWidget()
        inner.setObjectName("SettingsInner")
        inner.setMaximumWidth(1000)
        inner.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        # Scope the rule to this widget only: an unscoped stylesheet on a parent
        # cascades to all children and would wipe their backgrounds (buttons etc.).
        inner.setStyleSheet("QWidget#SettingsInner { background: transparent; }")
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 0, 0, 0)
        il.setSpacing(0)

        centre = QHBoxLayout()
        centre.setContentsMargins(0, 0, 0, 0)
        centre.setSpacing(0)
        centre.addStretch(1)
        centre.addWidget(inner, 1000)
        centre.addStretch(1)
        outer.addLayout(centre)
        outer.addStretch(1)

        cfg = self._loaded_config

        def tiny(text: str, wrap: bool = True) -> QLabel:
            return _make_label(text, tiny=True, wrap=wrap)

        def field_label(text: str, wrap: bool = False, width: int | None = None) -> QLabel:
            label = _make_label(text, muted=True, wrap=wrap)
            if width is not None:
                label.setFixedWidth(width)
            return label

        def entry(value, width: int | None = None) -> QLineEdit:
            widget = QLineEdit("" if value is None else str(value))
            if width is not None:
                widget.setFixedWidth(width)
                widget.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            return widget

        def make_card(title_text: str) -> QFrame:
            card = _make_card()
            lay = QVBoxLayout(card)
            lay.setContentsMargins(14, 12, 14, 12)
            lay.setSpacing(0)
            lay.addWidget(_make_label(title_text, sectionTitle=True))
            lay.addSpacing(8)
            return card

        def add_separator(lay: QVBoxLayout) -> None:
            lay.addSpacing(14)
            sep = QFrame()
            sep.setFixedHeight(1)
            sep.setStyleSheet(f"background-color: {T.LINE}; border: none;")
            lay.addWidget(sep)
            lay.addSpacing(12)

        def labelled(lay: QVBoxLayout, label: str, widget: QWidget, *,
                     wrap: bool = False, label_width: int | None = None) -> None:
            lay.addWidget(field_label(label, wrap=wrap, width=label_width))
            lay.addSpacing(5)
            lay.addWidget(widget)

        # ---- page heading -------------------------------------------------
        title = QLabel("Налаштування сервера")
        title.setProperty("pageTitle", True)
        il.addWidget(title)
        il.addSpacing(3)
        self.version_label = _make_label(f"Версія {APP_VERSION}", muted=True)
        self.version_label.setStyleSheet("font-size: 11px;")
        il.addWidget(self.version_label)
        il.addSpacing(4)
        subtitle = _make_label(
            "Зміни застосовуються після збереження та перезапуску сервера.",
            muted=True,
            wrap=True,
        )
        subtitle.setStyleSheet("font-size: 12px;")
        il.addWidget(subtitle)
        il.addSpacing(16)

        # ---- two columns --------------------------------------------------
        cols = QHBoxLayout()
        cols.setContentsMargins(0, 0, 0, 0)
        cols.setSpacing(14)
        left_col = QVBoxLayout()
        left_col.setContentsMargins(0, 0, 0, 0)
        left_col.setSpacing(12)
        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(12)
        cols.addLayout(left_col, 1)
        cols.addLayout(right_col, 1)
        il.addLayout(cols)

        # ======================= LEFT COLUMN ===============================
        # СЕРВЕР: address + port + demo mode (Windows layout).
        card = make_card("СЕРВЕР")
        cl = card.layout()
        net = QHBoxLayout()
        net.setContentsMargins(0, 0, 0, 0)
        net.setSpacing(12)

        host_col = QVBoxLayout()
        host_col.setContentsMargins(0, 0, 0, 0)
        host_col.setSpacing(0)
        self.host_entry = entry(cfg.get("host", "0.0.0.0"))
        labelled(host_col, "Адреса", self.host_entry)
        host_col.addSpacing(4)
        host_col.addWidget(tiny("0.0.0.0 — слухати всі інтерфейси; 127.0.0.1 — лише локально"))
        net.addLayout(host_col, 1)

        port_col = QVBoxLayout()
        port_col.setContentsMargins(0, 0, 0, 0)
        port_col.setSpacing(0)
        self.port_entry = entry(cfg.get("port", 47391), 130)
        self.port_entry.textChanged.connect(lambda *_: self._refresh_addresses())
        labelled(port_col, "Порт", self.port_entry)
        port_col.addSpacing(4)
        port_col.addWidget(tiny("типово 47391"))
        net.addLayout(port_col, 0)
        cl.addLayout(net)

        add_separator(cl)

        self.demo_check = QCheckBox("Демо-режим (емулятор) — без реальних SDR")
        self.demo_check.setChecked(str(cfg.get("backend") or "").lower() == "mock")
        cl.addWidget(self.demo_check)
        cl.addSpacing(5)
        cl.addWidget(tiny(
            "Автоматичне виявлення SDR працює завжди: RTL-SDR (локальний rtl_tcp), SDRplay RSP "
            "(native API), RigExpert Fobos SDR (libusb), HackRF One (libhackrf) і USRP B200mini "
            "(in-process UHD-модуль sdrscan-uhd.so). Якщо реальний "
            "приймач підключено, але недоступний, сервер не перемикається на демо-режим. "
            "Увімкніть цю галочку, лише щоб примусово працювати без SDR."
        ))
        cl.addSpacing(5)
        cl.addWidget(tiny(
            "У Linux потрібні libusb-1.0-0 (Fobos SDR), libhackrf0 (HackRF One) і udev-правила "
            "99-fobos-sdr.rules / 99-hackrf.rules; SDRplay RSP працює через встановлену SDRplay "
            "API 3.15, RTL-SDR — через пакет rtl-sdr, USRP B200mini — через системний libuhd "
            "і модуль bin/sdrscan-uhd.so."
        ))
        add_separator(cl)
        cl.addWidget(field_label("Ядро сервера"))
        cl.addSpacing(5)
        self.engine_combo = QComboBox()
        self.engine_combo.addItem("Rust — sdrscan-server-rust (типово)", "rust")
        self.engine_combo.addItem("Python — sdrscan-server.exe", "python")
        engine_value = str(cfg.get("server_engine") or "rust").strip().lower()
        self.engine_combo.setCurrentIndex(1 if engine_value == "python" else 0)
        cl.addWidget(self.engine_combo)
        cl.addSpacing(5)
        cl.addWidget(tiny(
            "Rust — типове ядро (швидше, менше RAM); Python — запасне. Якщо Rust-бінарника "
            "немає, вікно автоматично запустить Python-ядро."
        ))
        left_col.addWidget(card)

        # RTL-SDR / rtl_tcp
        card = make_card("RTL-SDR / RTL_TCP")
        cl = card.layout()
        r1 = QHBoxLayout()
        r1.setContentsMargins(0, 0, 0, 0)
        r1.setSpacing(12)
        c1 = QVBoxLayout()
        c1.setContentsMargins(0, 0, 0, 0)
        c1.setSpacing(0)
        self.rtl_port_entry = entry(cfg.get("rtl_tcp_port", 1234), 130)
        labelled(c1, "Базовий порт", self.rtl_port_entry)
        r1.addLayout(c1, 0)
        c2 = QVBoxLayout()
        c2.setContentsMargins(0, 0, 0, 0)
        c2.setSpacing(0)
        self.rtl_gain_entry = entry(cfg.get("rtl_gain", "auto"))
        labelled(c2, "Підсилення, дБ", self.rtl_gain_entry)
        r1.addLayout(c2, 1)
        cl.addLayout(r1)
        cl.addSpacing(10)

        r2 = QHBoxLayout()
        r2.setContentsMargins(0, 0, 0, 0)
        r2.setSpacing(12)
        c3 = QVBoxLayout()
        c3.setContentsMargins(0, 0, 0, 0)
        c3.setSpacing(0)
        self.overlap_entry = entry(cfg.get("multi_overlap_percent", 25), 130)
        ov_label = field_label("Перекриття панорами, %", wrap=True, width=130)
        c3.addWidget(ov_label)
        c3.addSpacing(5)
        c3.addWidget(self.overlap_entry)
        r2.addLayout(c3, 0)
        r2.addWidget(tiny(
            "Для двох приймачів: 0–50 % (типово 25 %). Менше значення — ширша панорама, "
            "але VFO в центрі ближче до краю смуги тюнерів; 0 % дає максимум (2×RTL 2.4 ≈ 4.32 МГц)."
        ), 1, Qt.AlignmentFlag.AlignVCenter)
        cl.addLayout(r2)
        cl.addSpacing(6)
        cl.addWidget(tiny(
            "auto — автоматичне підсилення; інакше число, наприклад 28.0. Кожен знайдений RTL-SDR "
            "отримує власний rtl_tcp на вільному локальному порту (базовий + індекс); якщо процес "
            "завершився — він перезапускається."
        ))
        left_col.addWidget(card)

        # USRP B200mini (in-process UHD module)
        card = make_card("USRP B200MINI (UHD)")
        cl = card.layout()
        r = QHBoxLayout()
        r.setContentsMargins(0, 0, 0, 0)
        r.setSpacing(12)
        c1 = QVBoxLayout()
        c1.setContentsMargins(0, 0, 0, 0)
        c1.setSpacing(0)
        self.b200_serial_entry = entry(cfg.get("b200_serial", ""))
        labelled(c1, "Серійний номер", self.b200_serial_entry)
        r.addLayout(c1, 1)
        c2 = QVBoxLayout()
        c2.setContentsMargins(0, 0, 0, 0)
        c2.setSpacing(0)
        self.b200_rate_entry = entry(cfg.get("b200_sample_rate", 8000000), 130)
        labelled(c2, "Fs, Гц", self.b200_rate_entry)
        r.addLayout(c2, 0)
        cl.addLayout(r)
        cl.addSpacing(8)
        r = QHBoxLayout()
        r.setContentsMargins(0, 0, 0, 0)
        r.setSpacing(12)
        c1 = QVBoxLayout()
        c1.setContentsMargins(0, 0, 0, 0)
        c1.setSpacing(0)
        self.b200_antenna_entry = entry(cfg.get("b200_antenna", ""), 130)
        labelled(c1, "Антена", self.b200_antenna_entry)
        r.addLayout(c1, 0)
        c2 = QVBoxLayout()
        c2.setContentsMargins(0, 0, 0, 0)
        c2.setSpacing(0)
        self.b200_args_entry = entry(cfg.get("b200_args", ""))
        labelled(c2, "UHD-аргументи", self.b200_args_entry)
        r.addLayout(c2, 1)
        cl.addLayout(r)
        cl.addSpacing(5)
        cl.addWidget(tiny(
            "USRP B200mini: 1–56 MS/s, 0–76 дБ; антена порожньо (UHD), TX/RX або RX2. "
            "Потрібні системний libuhd (uhd-host/libuhd-dev) і bin/sdrscan-uhd.so."
        ))
        left_col.addWidget(card)

        # ======================= RIGHT COLUMN ==============================
        # ЗБЕРІГАННЯ
        card = make_card("ЗБЕРІГАННЯ")
        cl = card.layout()
        r = QHBoxLayout()
        r.setContentsMargins(0, 0, 0, 0)
        r.setSpacing(12)
        c1 = QVBoxLayout()
        c1.setContentsMargins(0, 0, 0, 0)
        c1.setSpacing(0)
        self.retention_entry = entry(cfg.get("retention_hours", 72))
        labelled(c1, "Зберігати записи, год", self.retention_entry)
        r.addLayout(c1, 1)
        c2 = QVBoxLayout()
        c2.setContentsMargins(0, 0, 0, 0)
        c2.setSpacing(0)
        self.max_record_entry = entry(cfg.get("max_record_seconds", 300))
        labelled(c2, "Макс. запис, с", self.max_record_entry)
        r.addLayout(c2, 1)
        cl.addLayout(r)
        cl.addSpacing(12)

        cl.addWidget(field_label("Тека даних (порожньо = за замовчуванням)", wrap=True))
        cl.addSpacing(5)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.data_dir_entry = entry(cfg.get("data_dir", ""))
        browse_data = QPushButton("Огляд…")
        browse_data.clicked.connect(
            lambda *_: self._browse_folder(self.data_dir_entry, "Тека даних сервера")
        )
        row.addWidget(self.data_dir_entry, 1)
        row.addWidget(browse_data, 0)
        cl.addLayout(row)
        cl.addSpacing(5)
        cl.addWidget(tiny(
            "База, записи та профіль зберігаються в цій теці (типово server/data)."
        ))
        cl.addSpacing(12)

        cl.addWidget(field_label(
            "Тека IQ-записів спектру (порожньо = data/iq_recordings)", wrap=True
        ))
        cl.addSpacing(5)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.iq_dir_entry = entry(cfg.get("iq_recordings_dir", ""))
        browse_iq = QPushButton("Огляд…")
        browse_iq.clicked.connect(
            lambda *_: self._browse_folder(self.iq_dir_entry, "Тека IQ-записів сервера")
        )
        row.addWidget(self.iq_dir_entry, 1)
        row.addWidget(browse_iq, 0)
        cl.addLayout(row)
        cl.addSpacing(5)
        cl.addWidget(tiny(
            "Сюди зберігаються IQ-записи спектру; змінюється також із клієнта кнопкою «Папка IQ»."
        ))
        right_col.addWidget(card)

        # АВТОЗАПУСК
        card = make_card("АВТОЗАПУСК")
        cl = card.layout()
        self.auto_start_check = QCheckBox("Запускати сервер при відкритті вікна")
        self.auto_start_check.setChecked(bool(self._gui_settings.get("auto_start", True)))
        cl.addWidget(self.auto_start_check)
        cl.addSpacing(5)
        cl.addWidget(tiny("Корисно, якщо вікно відкривається вручну."))
        cl.addSpacing(10)
        self._login_check = QCheckBox("Запускати сервер при вході в систему")
        self._login_check.setChecked(self._login_autostart_enabled())
        self._login_check.toggled.connect(self._on_login_toggled)
        cl.addWidget(self._login_check)
        cl.addSpacing(5)
        cl.addWidget(tiny(
            "Додає запис до автозапуску поточного користувача "
            "(~/.config/autostart/sdrscan-server-gui.desktop)."
        ))
        right_col.addWidget(card)
        right_col.addStretch(1)
        left_col.addStretch(1)

        # ---- bottom buttons -----------------------------------------------
        il.addSpacing(16)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)
        save_button = QPushButton("Зберегти налаштування")
        save_button.setProperty("save", True)
        save_button.setCursor(Qt.CursorShape.PointingHandCursor)
        save_button.clicked.connect(lambda *_: self._save_config_clicked())
        open_folder = QPushButton("📂 Конфіг")
        open_folder.setToolTip("Відкрити теку з config.json")
        open_folder.clicked.connect(lambda *_: self._open_folder(CONFIG_PATH.parent))
        buttons.addWidget(save_button)
        buttons.addWidget(open_folder)
        buttons.addStretch(1)
        il.addLayout(buttons)
        il.addSpacing(16)

        page.setWidget(content)
        return page

    # -- settings actions ------------------------------------------------
    def _on_login_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        self._set_login_autostart(bool(checked))

    def _browse_folder(self, target_entry: QLineEdit, title: str) -> None:
        current = target_entry.text().strip()
        start_dir = ""
        if current:
            candidate = Path(current).expanduser()
            if not candidate.is_absolute():
                candidate = SERVER_DIR / candidate
            if candidate.is_dir():
                start_dir = str(candidate)
        selected = _get_existing_directory(self, title, start_dir)
        if selected:
            target_entry.setText(selected)

    def _form_values(self) -> dict:
        return {
            "host": self.host_entry.text(),
            "port": self.port_entry.text(),
            "server_engine": self.engine_combo.currentData() or "rust",
            "demo": bool(self.demo_check.isChecked()),
            "rtl_tcp_port": self.rtl_port_entry.text(),
            "rtl_gain": self.rtl_gain_entry.text(),
            "multi_overlap_percent": self.overlap_entry.text(),
            "retention_hours": self.retention_entry.text(),
            "max_record_seconds": self.max_record_entry.text(),
            "data_dir": self.data_dir_entry.text(),
            "iq_recordings_dir": self.iq_dir_entry.text(),
            "b200_serial": self.b200_serial_entry.text(),
            "b200_sample_rate": self.b200_rate_entry.text(),
            "b200_antenna": self.b200_antenna_entry.text(),
            "b200_args": self.b200_args_entry.text(),
        }

    def _save_config(self, show_errors: bool = True) -> bool:
        config, errors = logic.build_config(self._loaded_config, self._form_values())
        if errors:
            if show_errors:
                self._message("SDR Scan Server", "\n".join(errors), warn=True)
            return False
        try:
            logic.write_config_atomic(CONFIG_PATH, config)
        except OSError as exc:
            if show_errors:
                self._message(
                    "SDR Scan Server", f"Не вдалося зберегти config.json: {exc}", warn=True
                )
            return False
        self._loaded_config = config
        self._gui_settings["auto_start"] = bool(self.auto_start_check.isChecked())
        self._save_gui_settings()
        if show_errors:
            self._set_status(f"Налаштування збережено: {CONFIG_PATH}")
        return True

    def _save_config_clicked(self) -> None:
        if self._save_config(show_errors=True):
            self._set_status("Налаштування збережено")

    # -- server process --------------------------------------------------
    def _set_running_ui(self, running: bool) -> None:
        self._running = running
        self.start_button.setEnabled(not running)
        self.stop_button.setEnabled(running)
        try:
            self.demo_check.setEnabled(not running)
        except Exception:  # noqa: BLE001
            pass
        self.header_status.setText("працює" if running else "зупинено")
        _set_prop(self.header_status, "ok", running)
        _set_prop(self.header_status, "muted", not running)
        _set_prop(self.header_dot, "ok", running)
        _set_prop(self.header_dot, "err", not running)

    def _log_line(self, text: str) -> None:
        stamp = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
        self._append_log_ui(f"{stamp}  {text}")

    def _queue_log(self, line: str | None) -> None:
        """Append a child-process output line (safe to call from any thread)."""
        if line is None:
            return
        cleaned = logic.strip_log_timestamp(line.rstrip("\r\n"))
        if not cleaned:
            return
        stamp = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
        text = f"{stamp}  {cleaned}"
        self._call_in_gui_thread(lambda: self._append_log_ui(text))

    def _append_log_ui(self, text: str) -> None:
        if not hasattr(self, "log_view"):
            return
        self.log_view.appendPlainText(text)
        bar = self.log_view.verticalScrollBar()
        if bar is not None:
            bar.setValue(bar.maximum())

    def _clear_log(self) -> None:
        self.log_view.clear()

    def _server_python(self) -> str:
        override = os.environ.get("SDRSCAN_SERVER_PYTHON", "").strip()
        if override and Path(override).is_file():
            return override
        candidate = LINUX_DIR / ".venv" / "bin" / "python"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
        return sys.executable

    def _server_rust(self) -> str | None:
        override = os.environ.get("SDRSCAN_RUST_BIN", "").strip()
        candidates: list[Path] = []
        if override:
            candidates.append(Path(override).expanduser())
        candidates.extend([
            SERVER_DIR / "sdrscan-server-rust",
            LINUX_DIR / "sdrscan-server-rust",
            SERVER_DIR.parent / "sdrscan-server-rust",
            SERVER_DIR.parent / "rust-server" / "target" / "release" / "sdrscan-server",
        ])
        for candidate in candidates:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
        return None

    def _server_command(self) -> tuple[list[str], str]:
        configured = str(self._loaded_config.get("server_engine") or "rust").strip().lower()
        if configured != "python":
            rust = self._server_rust()
            if rust:
                return [rust], "rust"
            self._log_line("Rust-бінарник sdrscan-server-rust не знайдено — запускаю Python-ядро")
        return [self._server_python(), "-m", "app.main"], "python"

    def _initial_start(self) -> None:
        if self._auto_start_flag or bool(self._gui_settings.get("auto_start", True)):
            self._start_server()

    def _start_server(self) -> None:
        if self._process is not None and self._process.poll() is None:
            return
        if not self._save_config(show_errors=True):
            return
        command, engine = self._server_command()
        if engine == "python" and not (CORE_DIR / "app" / "main.py").is_file():
            self._message(
                "SDR Scan Server",
                f"Не знайдено ядро сервера: {CORE_DIR / 'app' / 'main.py'}",
                warn=True,
            )
            return
        config = self._loaded_config
        env = os.environ.copy()
        old_pythonpath = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = str(CORE_DIR) + (
            os.pathsep + old_pythonpath if old_pythonpath else ""
        )
        env.setdefault("SDRSCAN_HOME", str(SERVER_DIR))
        env["SDRSCAN_CONFIG"] = str(CONFIG_PATH)
        env["SDRSCAN_STATE"] = str(STATE_PATH)
        env["SDRSCAN_BACKEND"] = str(config.get("backend") or "auto")
        env["SDRSCAN_RTL_TCP_PORT"] = str(config.get("rtl_tcp_port") or 1234)
        env["SDRSCAN_AUTO_RTL"] = "1"
        env["SDRSCAN_GUI_MANAGED"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        popen_kwargs: dict = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["start_new_session"] = True
        cwd = CORE_DIR if engine == "python" else SERVER_DIR
        try:
            process = subprocess.Popen(
                command,
                cwd=str(cwd),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **popen_kwargs,
            )
        except OSError as exc:
            self._message("SDR Scan Server", f"Не вдалося запустити сервер: {exc}", warn=True)
            self._set_running_ui(False)
            return
        self._process = process
        self._started_at = time.time()
        self._profile = None
        self._profile_text_cache = ""
        self._state_text_cache.clear()
        self._set_running_ui(True)
        self._set_status("Сервер запускається…")
        self._log_line(f"config: {CONFIG_PATH}")
        self._log_line(f"Запуск сервера ({engine}): {' '.join(command)}")
        threading.Thread(
            target=self._read_process_output, args=(process,), daemon=True
        ).start()
        threading.Thread(target=self._wait_process, args=(process,), daemon=True).start()
        QTimer.singleShot(600, self._first_run_status)

    def _first_run_status(self) -> None:
        if self._running and self._process is not None and self._process.poll() is None:
            if self.status_label.text() == "Сервер запускається…":
                self._set_status("Сервер працює")

    def _read_process_output(self, process: subprocess.Popen) -> None:
        try:
            stream = process.stdout
            if stream is None:
                return
            for line in stream:
                self._queue_log(line)
        except Exception:  # noqa: BLE001
            pass

    def _wait_process(self, process: subprocess.Popen) -> None:
        try:
            process.wait()
        except Exception:  # noqa: BLE001
            pass
        self._call_in_gui_thread(lambda: self._on_process_exit(process))

    def _on_process_exit(self, process: subprocess.Popen) -> None:
        if self._process is process:
            self._process = None
            restart_version = self._consume_update_restart_flag()
            if restart_version is not None:
                self._set_status(f"Сервер оновлено до {restart_version} — перезапуск…")
                self._queue_log(f"Сервер оновлено до {restart_version}, перезапуск…")
                QTimer.singleShot(500, self._start_server)
                return
            self._set_running_ui(False)
            self._set_status("Сервер зупинено (процес завершився)")
            self._queue_log("Сервер завершив роботу")
            self._refresh_state()

    @staticmethod
    def _consume_update_restart_flag() -> str | None:
        """Return the new version when the core exited for a self-update."""
        flag = STATE_PATH.parent / "update-restart.flag"
        if not flag.is_file():
            return None
        try:
            data = json.loads(flag.read_text("utf-8"))
            version = str(data.get("version") or "").strip()
        except Exception:  # noqa: BLE001
            version = ""
        try:
            flag.unlink(missing_ok=True)
        except OSError:
            pass
        return version or "нової версії"

    @staticmethod
    def _terminate_process(process: subprocess.Popen, wait_seconds: float = 3.0) -> None:
        try:
            if process.poll() is not None:
                return
        except Exception:  # noqa: BLE001
            return
        if os.name == "nt":
            try:
                process.terminate()
            except Exception:  # noqa: BLE001
                pass
            try:
                process.wait(timeout=wait_seconds)
                return
            except Exception:  # noqa: BLE001
                pass
            # taskkill /T also covers grandchildren the core may have spawned.
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception:  # noqa: BLE001
                pass
            try:
                process.kill()
            except Exception:  # noqa: BLE001
                pass
            try:
                process.wait(timeout=2.0)
            except Exception:  # noqa: BLE001
                pass
            return
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except Exception:  # noqa: BLE001
            try:
                process.terminate()
            except Exception:  # noqa: BLE001
                pass
        try:
            process.wait(timeout=wait_seconds)
            return
        except Exception:  # noqa: BLE001
            pass
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except Exception:  # noqa: BLE001
            try:
                process.kill()
            except Exception:  # noqa: BLE001
                pass
        try:
            process.wait(timeout=2.0)
        except Exception:  # noqa: BLE001
            pass

    def _stop_server(self, sync: bool = False) -> None:
        process = self._process
        self._process = None
        if process is not None and process.poll() is None:
            self._log_line("Зупинка сервера…")
            if sync:
                self._terminate_process(process, wait_seconds=2.0)
            else:
                threading.Thread(
                    target=self._terminate_process, args=(process,), daemon=True
                ).start()
        self._set_running_ui(False)
        self._set_status("Сервер зупинено")
        self._refresh_state()

    def _ensure_stopped(self) -> None:
        """Shutdown safety net: never leave the server child running."""
        process = self._process
        if process is None:
            return
        self._process = None
        try:
            alive = process.poll() is None
        except Exception:  # noqa: BLE001
            alive = False
        if alive:
            self._terminate_process(process, wait_seconds=2.0)

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 (Qt override)
        self._state_timer.stop()
        self._address_timer.stop()
        self._stop_server(sync=True)
        self._shutting_down.set()
        event.accept()

    # -- state / devices refresh -----------------------------------------
    def _refresh_addresses(self) -> None:
        try:
            port = int(self.port_entry.text().strip())
        except (ValueError, AttributeError):
            port = 47391
        self.port_text.setText(f"Порт: {port}")
        addresses = ["127.0.0.1"] + [
            addr for _, addr in logic.local_ipv4_addresses()
        ]
        unique: list[str] = []
        for item in addresses:
            if item not in unique:
                unique.append(item)
        text = "\n".join(unique)
        if self.address_label.text() != text:
            self.address_label.setText(text)

    def _tick_addresses(self) -> None:
        self._refresh_addresses()

    def _tick(self) -> None:
        self._refresh_state()
        self._tick_count += 1

    def _show_starting(self) -> None:
        self._set_label(self.server_signal_state, "sig_state", "Сервер запускається…")
        self._set_label(self.server_signal_text, "sig_text", "Сигнал: -")
        self._set_label(self.clients_label, "clients", "Очікування…")
        self._set_label(
            self.scan_state_label, "scan_state", "Сервер запускається — очікування стану…"
        )
        self._set_devices_text_only("Сервер запускається — очікування списку пристроїв…")
        self._render_uvd(
            None, "Сервер запускається — очікування стану UVD-декодера…"
        )

    def _show_stopped(self) -> None:
        self._set_label(self.server_signal_state, "sig_state", "Сервер зупинено")
        self._set_label(self.server_signal_text, "sig_text", "Сигнал: -")
        self._set_label(self.clients_label, "clients", "Сервер зупинено")
        self._set_label(self.scan_state_label, "scan_state", "Сервер зупинено")
        self._set_devices_text_only(logic.discovery_summary({}, [], False))
        self._render_uvd(None)
        profile = logic.read_json_file(
            logic.profile_path_for(self._loaded_config, SERVER_DIR, CORE_DIR)
        )
        self._render_profile(profile if isinstance(profile, dict) else None)

    def _set_devices_text_only(self, summary: str) -> None:
        self._set_label(self.devices_summary, "dev_summary", summary)
        if self._devices_key != ("empty",):
            self._devices_key = ("empty",)
            self._rebuild_devices([])

    def _render_profile(self, profile: dict | None, force: bool = False) -> None:
        text = logic.profile_text(profile)
        if not force and text == self._profile_text_cache:
            return
        self._profile_text_cache = text
        self.profile_view.setPlainText(text)

    def _refresh_state(self) -> None:
        if not self._running or self._process is None or self._process.poll() is not None:
            self._show_stopped()
            return
        fresh = False
        try:
            if STATE_PATH.is_file():
                mtime = STATE_PATH.stat().st_mtime
                fresh = mtime >= self._started_at - 2.0
        except OSError:
            fresh = False
        if not fresh:
            self._show_starting()
            return
        try:
            root = json.loads(STATE_PATH.read_text("utf-8"))
            if not isinstance(root, dict):
                raise ValueError("state is not an object")
        except Exception:  # noqa: BLE001
            self._show_starting()
            return

        state = str(root.get("state") or "?")
        try:
            freq = int(root.get("freq") or 0)
        except (TypeError, ValueError):
            freq = 0
        try:
            snr = float(root.get("snr") or 0.0)
        except (TypeError, ValueError):
            snr = 0.0
        try:
            rssi = float(root.get("rssi") or -100.0)
        except (TypeError, ValueError):
            rssi = -100.0
        mode = str(root.get("mode") or "").upper()

        if freq > 0:
            scan_text = f"Стан: {state}   {freq / 1e6:.4f} MHz   SNR {snr:.1f} dB"
            sig_state = f"{state} · {freq / 1e6:.4f} МГц {mode}".strip()
        else:
            scan_text = f"Стан: {state}"
            sig_state = state
        if state in ("idle", "error"):
            sig_text = "Сигнал: -"
        else:
            sig_text = f"Сигнал: {rssi:.1f} dBFS · SNR {max(0.0, snr):.1f} дБ"
        self._set_label(self.scan_state_label, "scan_state", scan_text)
        self._set_label(self.server_signal_state, "sig_state", sig_state)
        self._set_label(self.server_signal_text, "sig_text", sig_text)

        clients = root.get("clients")
        addresses: list[str] = []
        if isinstance(clients, list):
            for item in clients:
                if isinstance(item, dict) and item.get("address"):
                    addresses.append(str(item["address"]))
        self._set_label(
            self.clients_label,
            "clients",
            "\n".join(addresses) if addresses else "Немає",
        )

        profile = root.get("profile_data")
        if isinstance(profile, dict):
            self._profile = profile
            self._render_profile(profile)
        else:
            stored = logic.read_json_file(
                logic.profile_path_for(self._loaded_config, SERVER_DIR, CORE_DIR)
            )
            self._render_profile(stored if isinstance(stored, dict) else None)

        rows = logic.device_rows(root)
        summary = logic.discovery_summary(root, rows, True)
        key = (
            summary,
            tuple(
                (
                    r["name"],
                    r["id"],
                    r["driver"],
                    r["status"],
                    r["usage"],
                    r["center"],
                    r["span"],
                    r["error"],
                    r["connected"],
                )
                for r in rows
            ),
        )
        if key != self._devices_key:
            self._devices_key = key
            self._rebuild_devices(rows)
        self._set_label(self.devices_summary, "dev_summary", summary)
        uvd = root.get("uvd")
        self._render_uvd(uvd if isinstance(uvd, dict) else None)

        if self.status_label.text() == "Сервер запускається…":
            self._set_status("Сервер працює")

    def _rebuild_devices(self, rows: list[dict]) -> None:
        while self.devices_box.count():
            item = self.devices_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(16)
        grid.setVerticalSpacing(6)
        headers = ["Пристрій", "Драйвер", "Роль", "Що робить зараз", "Центр", "Смуга"]
        for col, text in enumerate(headers):
            grid.addWidget(
                _make_label(text, section=True),
                0,
                col,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            )
        top = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        for index, row in enumerate(rows, start=1):
            name_holder = QWidget()
            name_layout = QVBoxLayout(name_holder)
            name_layout.setContentsMargins(0, 0, 0, 0)
            name_layout.setSpacing(1)
            name_label = _make_label(row["name"], wrap=True)
            name_label.setMaximumWidth(240)
            name_layout.addWidget(name_label)
            if row["id"]:
                id_label = _make_label(row["id"], muted=True, wrap=True)
                id_label.setMaximumWidth(240)
                name_layout.addWidget(id_label)
            if row["error"]:
                err_label = _make_label(row["error"], err=True, wrap=True)
                err_label.setMaximumWidth(240)
                name_layout.addWidget(err_label)
            grid.addWidget(name_holder, index, 0, top)
            grid.addWidget(_make_label(row["driver"]), index, 1, top)
            status_label = _make_label(
                row["status"], ok=bool(row["connected"]), err=not row["connected"]
            )
            grid.addWidget(status_label, index, 2, top)
            # No alignment flag here: the label fills the stretched grid cell so
            # word wrap uses the full column width (text itself is top-left).
            usage_label = _make_label(
                row["usage"],
                wrap=True,
                align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
            )
            usage_label.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
            )
            grid.addWidget(usage_label, index, 3)
            grid.addWidget(_make_label(row["center"]), index, 4, top)
            grid.addWidget(_make_label(row["span"]), index, 5, top)
        grid.setColumnStretch(3, 1)
        # Keep the grid inside a container widget so a later rebuild can remove
        # the whole previous grid with takeAt()/setParent(None).
        grid_host = QWidget()
        grid_host.setObjectName("DevicesGrid")
        grid_host.setLayout(grid)
        self.devices_box.addWidget(grid_host)
        self.devices_box.addStretch(1)

    # -- UVD decoder -----------------------------------------------------
    def _render_uvd(self, uvd: dict | None, message: str | None = None) -> None:
        if not hasattr(self, "uvd_status_label"):
            return
        if not isinstance(uvd, dict):
            self.uvd_status_label.setText(
                message
                or "Сервер зупинено — запустіть сервер, щоб побачити стан UVD-декодера."
            )
            _set_prop(self.uvd_status_label, "muted", True)
            _set_prop(self.uvd_status_label, "accent", False)
            self.uvd_text.setPlainText("")
            self._uvd_ui_key = ""
            return
        selected = bool(uvd.get("selected"))
        running = bool(uvd.get("running"))
        status = str(uvd.get("status") or "—")
        if not selected:
            self.uvd_status_label.setText(
                "Сканер не вибраний. Декодер не працює. У клієнті на вкладці «Пристрої» "
                "виберіть роль «UVD-декодер (740 МГц)» для потрібного SDR."
            )
            _set_prop(self.uvd_status_label, "muted", True)
            _set_prop(self.uvd_status_label, "accent", False)
        else:
            name = str(uvd.get("scanner_name") or uvd.get("scanner_id") or "—")
            try:
                freq = float(uvd.get("freq_hz") or 740_000_000) / 1e6
            except (TypeError, ValueError):
                freq = 740.0
            try:
                rate = int(uvd.get("sample_rate") or 0)
            except (TypeError, ValueError):
                rate = 0
            rate_text = f" · Fs {rate / 1e6:.3g} MS/s" if rate > 0 else ""
            try:
                total = int(uvd.get("messages_total") or 0)
            except (TypeError, ValueError):
                total = 0
            self.uvd_status_label.setText(
                f"Приймач: {name} · {freq:.4f} МГц{rate_text} · {status} · повідомлень: {total}"
            )
            _set_prop(self.uvd_status_label, "accent", running)
            _set_prop(self.uvd_status_label, "muted", not running)
        messages = uvd.get("messages") if isinstance(uvd.get("messages"), list) else []
        first_id = (
            messages[0].get("id") if messages and isinstance(messages[0], dict) else None
        )
        try:
            total_for_key = int(uvd.get("messages_total") or 0)
        except (TypeError, ValueError):
            total_for_key = 0
        key = repr((total_for_key, len(messages), first_id))
        if key == self._uvd_ui_key:
            return
        self._uvd_ui_key = key
        lines = ["ЧАС            ТИП   СИРИЙ КОД     ДАНІ", "-" * 78]
        for item in messages:
            if not isinstance(item, dict):
                continue
            lines.append(
                "{:<14} {:<4} {:<13} {}".format(
                    str(item.get("time") or "")[:12],
                    str(item.get("type") or ""),
                    str(item.get("raw") or ""),
                    str(item.get("details") or ""),
                )
            )
        if len(lines) == 2:
            lines.append("Повідомлень поки немає.")
        self.uvd_text.setPlainText("\n".join(lines))

    # -- profile / ProScan ------------------------------------------------
    def _http_base(self) -> str:
        port = int(self._loaded_config.get("port") or 47391)
        return f"http://127.0.0.1:{port}"

    def _current_profile(self) -> dict | None:
        if self._running and isinstance(self._profile, dict):
            return copy.deepcopy(self._profile)
        stored = logic.read_json_file(
            logic.profile_path_for(self._loaded_config, SERVER_DIR, CORE_DIR)
        )
        if isinstance(stored, dict):
            return copy.deepcopy(stored)
        return None

    def _apply_profile(self, profile: dict, done) -> None:
        """Apply a profile via the running server or save it for the next start.

        ``done(applied: bool, error: str | None)`` is always called on the GUI
        thread (synchronously when the server is stopped, from a worker thread
        after ``POST /api/profile`` when it is running).
        """
        profile = copy.deepcopy(profile)

        def finish(applied: bool, error: str | None) -> None:
            if applied:
                self._profile = profile
                self._render_profile(profile, force=True)
            done(applied, error)

        if not self._running or self._process is None or self._process.poll() is not None:
            try:
                path = logic.profile_path_for(self._loaded_config, SERVER_DIR, CORE_DIR)
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".json.tmp")
                tmp.write_text(
                    json.dumps(profile, indent=2, ensure_ascii=False) + "\n", "utf-8"
                )
                os.replace(tmp, path)
            except OSError as exc:
                finish(False, str(exc))
                return
            finish(True, None)
            return

        url = self._http_base() + "/api/profile"

        def worker() -> None:
            try:
                _http_json("POST", url, profile, timeout=8.0)
            except Exception as exc:  # noqa: BLE001
                error = str(exc)
                self._call_in_gui_thread(lambda: finish(False, error))
                return
            self._call_in_gui_thread(lambda: finish(True, None))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_result_text(self, applied: bool, error: str | None) -> str:
        if applied:
            return "застосовано" if self._running else "збережено; сервер зупинено"
        return f"не вдалося: {error or 'помилка'}"

    def _import_proscan_clicked(self, *_args) -> None:
        path = _get_open_file_name(
            self,
            "Імпорт списку ProScan",
            "",
            "ProScan (*.csv *.html *.htm);;Усі файли (*)",
        )
        if path:
            self._do_import(path)

    def _do_import(self, path: str) -> None:
        try:
            channels = proscan.import_channels(path)
        except Exception as exc:  # noqa: BLE001
            self.proscan_status_label.setText("Помилка читання")
            self._message("Імпорт ProScan", str(exc), warn=True)
            return
        current = self._current_profile()
        if isinstance(current, dict):
            profile = current
            if not profile.get("name"):
                profile["name"] = Path(path).stem
        else:
            profile = {"name": Path(path).stem, "entries": []}
        entries = [
            dict(entry)
            for entry in (profile.get("entries") or [])
            if isinstance(entry, dict)
        ]
        added, added_count, duplicates = proscan.merge_import(entries, channels)
        profile["entries"] = entries + added

        def done(applied: bool, error: str | None) -> None:
            text = (
                f"Додано {added_count}, вже є {duplicates}"
                if duplicates
                else f"Додано {added_count}"
            )
            text += " — " + self._apply_result_text(applied, error)
            self.proscan_status_label.setText(text)
            self._log_line(
                "ProScan: додано "
                f"{added_count} каналів"
                + (f", пропущено дублікатів: {duplicates}" if duplicates else "")
                + (f" ({error})" if error and not applied else "")
            )

        self._apply_profile(profile, done)

    def _export_proscan_clicked(self, *_args) -> None:
        path = _get_save_file_name(
            self,
            "Експорт списку ProScan",
            "sdrscan-proscan.csv",
            "ProScan CSV (*.csv);;ProScan HTML (*.html *.htm)",
        )
        if path:
            if not Path(path).suffix:
                path += ".csv"
            self._do_export(path)

    def _do_export(self, path: str) -> None:
        profile = self._current_profile()
        if profile is None:
            self._message(
                "Експорт ProScan",
                "Профіль не в читабельному стані — запустіть сервер.",
            )
            return
        entries = [
            entry for entry in (profile.get("entries") or []) if isinstance(entry, dict)
        ]
        channels, skipped = proscan.expand(entries)
        try:
            proscan.export_channels(
                path, str(profile.get("name") or "sdrscan"), channels, datetime.now()
            )
        except Exception as exc:  # noqa: BLE001
            self.proscan_status_label.setText("Помилка експорту")
            self._message("Експорт ProScan", str(exc), warn=True)
            return
        text = f"Експортовано {len(channels)}"
        if skipped:
            text += f", пропущено діапазонів: {skipped}"
        self.proscan_status_label.setText(text)
        self._log_line(
            f"ProScan: експортовано {len(channels)} каналів у {Path(path).name}"
        )

    def _clear_profile_clicked(self, *_args) -> None:
        profile = self._current_profile()
        if profile is None:
            self.proscan_status_label.setText("Профіль не завантажено")
            return
        entries = profile.get("entries") if isinstance(profile.get("entries"), list) else []
        if not entries:
            self.proscan_status_label.setText("Профіль уже порожній")
            return

        def confirmed() -> None:
            self._clear_profile_confirmed(profile)

        self._message(
            "Очистити профіль",
            f"Видалити всі записи з профілю ({len(entries)})?",
            warn=True,
            on_yes=confirmed,
        )

    def _clear_profile_confirmed(self, profile: dict) -> None:
        new_profile = copy.deepcopy(profile)
        new_profile["entries"] = []

        def done(applied: bool, error: str | None) -> None:
            self.proscan_status_label.setText(
                "Профіль очищено"
                + ("" if applied else f" — не вдалося: {error or 'помилка'}")
            )
            self._log_line("ProScan: профіль очищено")

        self._apply_profile(new_profile, done)

    # -- updates ----------------------------------------------------------
    def _on_update_clicked(self, *_args) -> None:
        if self._update_info:
            self._open_url(
                self._update_info.get("download") or self._update_info.get("page") or ""
            )
            return
        threading.Thread(target=self._check_updates, args=(False,), daemon=True).start()

    def _check_updates(self, silent: bool) -> None:
        info = check_for_update(UPDATE_ASSET)
        self._call_in_gui_thread(lambda: self._apply_update(info, silent))

    def _apply_update(self, info: dict | None, silent: bool) -> None:
        if info:
            self._update_info = info
            self.update_button.setText(f"⬇ Оновлення {info['version']}")
            self.update_button.setProperty("updateAvailable", True)
            _repolish(self.update_button)
            if not silent:
                text = (
                    f"Доступна нова версія SDR Scan Server {info['version']} "
                    f"(у вас {APP_VERSION})."
                )
                if info.get("notes"):
                    text += "\n\n" + info["notes"]
                text += "\n\nЗавантажити нову версію?"
                self._message(
                    "Оновлення SDR Scan",
                    text,
                    on_yes=lambda: self._open_url(
                        info.get("download") or info.get("page") or ""
                    ),
                )
        elif not silent:
            self._message(
                "Оновлення SDR Scan",
                f"У вас остання версія ({APP_VERSION}) або не вдалося зв'язатися з GitHub.",
            )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    start_flag = "--start" in args
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv[:1])
    if not isinstance(app, QApplication):
        raise SystemExit("QApplication (Qt Widgets) is required")
    app.setApplicationName("SDR Scan Server")
    app.setApplicationDisplayName("SDR Scan Server")
    try:
        app.setDesktopFileName("sdrscan-server-gui")
    except Exception:  # noqa: BLE001
        pass
    if ICON_PATH.is_file():
        app.setWindowIcon(QIcon(str(ICON_PATH)))
    T.apply_theme(app)
    window = ServerWindow(auto_start_flag=start_flag)
    app.aboutToQuit.connect(window._ensure_stopped)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
