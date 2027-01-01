#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""SDR Scan Server - native GTK4 control window for Linux.

Starts and stops the Python server core (core/app/main.py) as a child
process, shows its live state, connected clients, discovered SDR devices and
the server log, and edits config.json.  ProScan import/export works through
the same shared/proscan.py module as the Linux client.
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
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
LINUX_DIR = HERE.parent
SERVER_DIR = LINUX_DIR.parent
CORE_DIR = SERVER_DIR / "core"

for _candidate in (
    HERE,
    SERVER_DIR / "common",
    HERE.parents[1] / "common",
    HERE.parents[2] / "shared" if len(HERE.parents) > 2 else None,
):
    if _candidate is not None and Path(_candidate).is_dir():
        text = str(_candidate)
        if text not in sys.path:
            sys.path.insert(0, text)

try:
    import gi

    gi.require_version("Gtk", "4.0")
    from gi.repository import Gio, GLib, Gtk
except Exception as exc:  # pragma: no cover - shown to the user
    print(
        "GTK4/PyGObject не знайдено. Встановіть:\n"
        "  sudo apt install python3-gi gir1.2-gtk-4.0\n"
        f"({exc})",
        file=sys.stderr,
    )
    raise SystemExit(1)

import logic  # noqa: E402
import proscan  # noqa: E402


def _read_version() -> str:
    for candidate in (HERE.parents[2] / "VERSION" if len(HERE.parents) > 2 else None,
                      SERVER_DIR / "VERSION"):
        try:
            if candidate is not None and candidate.is_file():
                text = candidate.read_text("utf-8").strip()
                if text:
                    return text
        except OSError:
            pass
    return "0.2.5a"


APP_ID = "org.sdrscan.Server"
APP_VERSION = _read_version()
UPDATE_REPO = "freebsdmax/SDRScan"
UPDATE_ASSET = "sdrscan-server-linux.tar.gz"

CONFIG_PATH = Path(os.environ.get("SDRSCAN_CONFIG", str(SERVER_DIR / "config.json"))).expanduser()
STATE_PATH = Path(os.environ.get("SDRSCAN_STATE", str(SERVER_DIR / "state.json"))).expanduser()
GUI_DIR = Path(os.environ.get("SDRSCAN_GUI_HOME", str(Path.home() / ".config" / "sdrscan"))).expanduser()
GUI_SETTINGS_PATH = GUI_DIR / "server-gui.json"
AUTOSTART_PATH = Path.home() / ".config" / "autostart" / "sdrscan-server-gui.desktop"

CSS = """
window { background-color: #0d141c; color: #e6edf5; font-size: 13px; }
headerbar { background: #0d141c; border-bottom: 1px solid #1c2937; min-height: 42px; padding: 0 2px; }
headerbar windowcontrols button { min-height: 22px; padding: 0 5px; background: transparent; border: none; }
.card { background-color: #131c26; border: 1px solid #1f2d3d; border-radius: 12px; padding: 12px; }
.inner-card { background-color: #0f1822; border: 1px solid #1d2b3a; border-radius: 10px; padding: 10px; }
entry { background: #1b2632; color: #e6edf5; border: 1px solid #263547; border-radius: 8px; min-height: 26px; padding: 0 6px; }
entry:focus { border-color: #39d98a; }
button { background: #1b2632; color: #e6edf5; border: 1px solid #263547; border-radius: 8px; min-height: 26px; padding: 0 10px; }
button:hover { background: #243244; }
button:disabled { opacity: 0.45; }
button.primary { background: #39d98a; color: #04110a; border-color: #39d98a; font-weight: bold; }
button.start-btn { background-color: #2e8b62; color: #f0fff7; border-color: #39d98a; font-weight: bold; padding: 0 16px; min-height: 32px; }
button.stop-btn { padding: 0 16px; min-height: 32px; }
button.danger-outline { border-color: #ff5d5d; color: #ffb3b3; }
button.flat { background: transparent; border-color: transparent; }
notebook { background: #0d141c; }
notebook header { background: #0d141c; border-bottom: 1px solid #1c2937; padding: 0 10px; }
notebook tab { padding: 8px 18px; min-height: 24px; margin: 6px 2px 0 2px; color: #b8c7d6; border-radius: 8px 8px 0 0; border: 1px solid transparent; border-bottom: none; }
notebook tab:checked { background: #161f2a; color: #f2f6fa; border-color: #26374a; box-shadow: inset 0 2px #26374a; }
notebook tab:hover { background: #131d28; }
notebook stack { background: #0d141c; }
list, listbox, scrolledwindow, textview, viewport { background: transparent; background-color: transparent; color: #e6edf5; }
listbox > row { padding: 3px 5px; border-radius: 6px; }
.log-view, .profile-view { background-color: #0c141d; color: #dbe5f0; }
.log-scroll { border: 1px solid #1d2b3a; border-radius: 6px; background-color: #0c141d; }
.profile-scroll { border: 1px solid #1d2b3a; border-radius: 8px; background-color: #0f1822; }
.status-bar { border-top: 1px solid #1c2937; padding: 6px 12px; font-size: 12px; color: #7f90a2; background-color: #0b1219; }
.title { font-size: 18px; font-weight: bold; }
.section { font-weight: bold; }
.section-title { color: #93a4b6; font-size: 11px; font-weight: bold; }
.tiny-title { color: #93a4b6; font-size: 10px; font-weight: bold; }
.muted { color: #8b98a5; }
.accent { color: #39d98a; }
.error { color: #ff5d5d; }
.ok { color: #39d98a; }
.mono { font-family: monospace; }
.hint { font-size: 11px; color: #8b98a5; }
.logo { font-size: 18px; font-weight: bold; }
.logo-server { color: #7f90a2; font-size: 11px; font-weight: bold; }
"""


def _label(text: str, *classes: str, wrap: bool = False) -> Gtk.Label:
    widget = Gtk.Label(label=text, xalign=0)
    for name in classes:
        widget.add_css_class(name)
    if wrap:
        widget.set_wrap(True)
    return widget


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
    if headers:
        return json.loads(raw.decode("utf-8"))
    return json.loads(raw.decode("utf-8"))


class Window(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application, auto_start_flag: bool = False) -> None:
        super().__init__(application=app, title="SDR Scan Server")
        try:
            self.set_icon_name("sdrscan-server")
        except Exception:  # noqa: BLE001
            pass
        self.set_default_size(1160, 780)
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

        self._build()
        self.connect("close-request", self._on_close_request)
        GLib.timeout_add(1000, self._tick)
        GLib.timeout_add(5000, self._tick_addresses)
        threading.Thread(target=self._check_updates, args=(True,), daemon=True).start()
        GLib.timeout_add(300, self._initial_start)
        self._refresh_state()
        self._refresh_addresses()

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
            self._login_check.set_active(self._login_autostart_enabled())
            self._loading = False

    # -- small UI helpers ------------------------------------------------
    def _set_status(self, text: str) -> None:
        self.status_label.set_text(text)

    def _set_label(self, label: Gtk.Label, key: str, text: str) -> None:
        if self._state_text_cache.get(key) == text:
            return
        self._state_text_cache[key] = text
        label.set_text(text)

    def _message(self, title: str, text: str, warn: bool = False, on_yes=None) -> None:
        message_type = Gtk.MessageType.WARNING if warn else Gtk.MessageType.INFO
        buttons = Gtk.ButtonsType.YES_NO if on_yes is not None else Gtk.ButtonsType.OK
        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=message_type,
            buttons=buttons,
            text=title,
        )
        try:
            dialog.format_secondary_text(text)
        except Exception:  # noqa: BLE001
            pass

        def on_response(dialog_window, response):
            dialog_window.destroy()
            if on_yes is not None and response == Gtk.ResponseType.YES:
                on_yes()

        dialog.connect("response", on_response)
        dialog.present()

    def _open_folder(self, path: Path) -> None:
        try:
            path.mkdir(parents=True, exist_ok=True)
            Gio.AppInfo.launch_default_for_uri(path.resolve().as_uri(), None)
        except Exception:  # noqa: BLE001
            try:
                subprocess.Popen(["xdg-open", str(path)])
            except Exception:  # noqa: BLE001
                self._set_status(f"Тека: {path}")

    def _open_url(self, url: str) -> None:
        if not url:
            return
        try:
            Gtk.UriLauncher.new(url).launch(self, None, None)
        except Exception:  # noqa: BLE001
            try:
                Gio.AppInfo.launch_default_for_uri(url, None)
            except Exception:  # noqa: BLE001
                pass

    # -- build -----------------------------------------------------------
    def _build(self) -> None:
        header = Gtk.HeaderBar()
        topbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        topbar.set_hexpand(True)

        logo = Gtk.Label()
        logo.set_markup(
            '<span foreground="#39d98a" weight="bold" size="large">⌁ SDR</span>'
            '<span weight="bold" size="large">Scan</span>'
        )
        logo.add_css_class("logo")
        topbar.append(logo)

        server_caption = Gtk.Label(label="SERVER")
        server_caption.add_css_class("logo-server")
        server_caption.set_margin_start(6)
        server_caption.set_valign(Gtk.Align.CENTER)
        topbar.append(server_caption)

        status_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        status_box.set_margin_start(12)
        self.header_dot = Gtk.Label(label="●")
        self.header_dot.add_css_class("error")
        self.header_status = Gtk.Label(label="Зупинено")
        self.header_status.add_css_class("muted")
        status_box.append(self.header_dot)
        status_box.append(self.header_status)
        topbar.append(status_box)

        self.update_button = Gtk.Button(label="⟳ Оновлення")
        self.update_button.set_tooltip_text("Перевірити, чи є нова версія SDR Scan на GitHub")
        self.update_button.connect("clicked", self._on_update_clicked)
        header.set_title_widget(Gtk.Box())
        header.pack_start(topbar)
        header.pack_end(self.update_button)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.notebook = Gtk.Notebook()
        self.notebook.set_vexpand(True)
        self.notebook.append_page(self._build_server_tab(), Gtk.Label(label="Сервер"))
        self.notebook.append_page(self._build_scan_tab(), Gtk.Label(label="Сканування"))
        self.notebook.append_page(self._build_devices_tab(), Gtk.Label(label="Пристрої"))
        self.notebook.append_page(self._build_uvd_tab(), Gtk.Label(label="UVD-декодер"))
        self.notebook.append_page(self._build_settings_tab(), Gtk.Label(label="Налаштування"))
        root.append(self.notebook)

        self.status_label = Gtk.Label(label="Готово", xalign=0)
        self.status_label.add_css_class("status-bar")
        root.append(self.status_label)

        self.set_titlebar(header)
        self.set_child(root)
        self._loading = False
        self._set_running_ui(False)

    def _page_box(self) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(16)
        box.set_margin_end(16)
        return box

    def _build_server_tab(self) -> Gtk.Widget:
        box = self._page_box()
        columns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        columns.set_vexpand(True)
        columns.set_hexpand(True)

        # Left card: controls, current signal, clients and addresses.
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        left.add_css_class("card")
        left.set_size_request(410, -1)
        left.set_vexpand(True)

        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.start_button = Gtk.Button(label="▶ Запустити")
        self.start_button.add_css_class("start-btn")
        self.start_button.connect("clicked", lambda *_: self._start_server())
        self.stop_button = Gtk.Button(label="■ Зупинити")
        self.stop_button.add_css_class("stop-btn")
        self.stop_button.connect("clicked", lambda *_: self._stop_server())
        controls.append(self.start_button)
        controls.append(self.stop_button)
        left.append(controls)

        signal_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        signal_card.add_css_class("inner-card")
        signal_card.append(_label("СИГНАЛ ЗАРАЗ", "tiny-title"))
        self.server_signal_state = Gtk.Label(label="Сервер зупинено", xalign=0)
        self.server_signal_state.set_wrap(True)
        self.server_signal_text = Gtk.Label(label="Сигнал: -", xalign=0)
        self.server_signal_text.add_css_class("accent")
        self.server_signal_text.set_wrap(True)
        signal_card.append(self.server_signal_state)
        signal_card.append(self.server_signal_text)
        left.append(signal_card)

        left.append(_label("ПІДКЛЮЧЕНІ КЛІЄНТИ", "tiny-title"))
        self.clients_label = Gtk.Label(label="Сервер зупинено", xalign=0)
        self.clients_label.add_css_class("muted")
        self.clients_label.add_css_class("mono")
        self.clients_label.set_selectable(True)
        self.clients_label.set_wrap(True)
        left.append(self.clients_label)

        left.append(_label("АДРЕСИ ДЛЯ КЛІЄНТІВ", "tiny-title"))
        self.port_text = Gtk.Label(label="Порт: 47391", xalign=0)
        self.port_text.add_css_class("muted")
        self.address_label = Gtk.Label(label="127.0.0.1", xalign=0)
        self.address_label.add_css_class("mono")
        self.address_label.set_selectable(True)
        left.append(self.port_text)
        left.append(self.address_label)
        hint = Gtk.Label(
            label="У клієнті введіть хост і порт окремими полями.",
            xalign=0,
        )
        hint.add_css_class("hint")
        hint.set_wrap(True)
        left.append(hint)

        note = Gtk.Label(
            label=(
                "Параметри сервера, драйвер і автозапуск — на вкладці "
                "«Налаштування»."
            ),
            xalign=0,
        )
        note.add_css_class("muted")
        note.set_wrap(True)
        note.set_margin_top(4)
        left.append(note)

        # Right card: journal.
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        right.add_css_class("card")
        right.set_hexpand(True)
        right.set_vexpand(True)

        log_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        log_title = Gtk.Label(label="ЖУРНАЛ", xalign=0)
        log_title.add_css_class("section-title")
        log_title.set_hexpand(True)
        clear_log = Gtk.Button(label="Очистити")
        clear_log.connect("clicked", lambda *_: self._clear_log())
        log_header.append(log_title)
        log_header.append(clear_log)
        right.append(log_header)

        self.log_view = Gtk.TextView()
        self.log_view.set_editable(False)
        self.log_view.set_cursor_visible(False)
        self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.log_view.set_monospace(True)
        self.log_view.add_css_class("log-view")
        self.log_view.set_left_margin(6)
        self.log_view.set_right_margin(6)
        self.log_view.set_top_margin(4)
        log_scroller = Gtk.ScrolledWindow()
        log_scroller.add_css_class("log-scroll")
        log_scroller.set_vexpand(True)
        log_scroller.set_hexpand(True)
        log_scroller.set_child(self.log_view)
        right.append(log_scroller)

        columns.append(left)
        columns.append(right)
        box.append(columns)
        return box

    def _build_scan_tab(self) -> Gtk.Widget:
        box = self._page_box()
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("card")
        card.set_vexpand(True)

        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = Gtk.Label(label="СКАНУВАННЯ", xalign=0)
        title.add_css_class("section-title")
        title.set_hexpand(True)
        self.scan_state_label = Gtk.Label(label="Сервер зупинено", xalign=1)
        self.scan_state_label.add_css_class("muted")
        self.scan_state_label.set_wrap(True)
        self.scan_state_label.set_selectable(True)
        title_row.append(title)
        title_row.append(self.scan_state_label)
        card.append(title_row)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        import_button = Gtk.Button(label="📂 Імпорт ProScan…")
        import_button.set_tooltip_text("Імпорт списку каналів ProScan (CSV або HTML)")
        import_button.connect("clicked", self._import_proscan_clicked)
        export_button = Gtk.Button(label="Експорт ProScan…")
        export_button.set_tooltip_text("Експорт профілю у CSV або HTML для ProScan")
        export_button.connect("clicked", self._export_proscan_clicked)
        clear_button = Gtk.Button(label="Очистити список")
        clear_button.add_css_class("danger-outline")
        clear_button.connect("clicked", self._clear_profile_clicked)
        buttons.append(import_button)
        buttons.append(export_button)
        buttons.append(clear_button)
        card.append(buttons)

        self.proscan_status_label = Gtk.Label(label="", xalign=0)
        self.proscan_status_label.add_css_class("muted")
        self.proscan_status_label.set_wrap(True)
        card.append(self.proscan_status_label)

        self.profile_view = Gtk.TextView()
        self.profile_view.set_editable(False)
        self.profile_view.set_cursor_visible(False)
        self.profile_view.set_monospace(True)
        self.profile_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.profile_view.add_css_class("profile-view")
        self.profile_view.set_left_margin(10)
        self.profile_view.set_right_margin(10)
        self.profile_view.set_top_margin(8)
        self.profile_view.set_bottom_margin(8)
        scroller = Gtk.ScrolledWindow()
        scroller.add_css_class("profile-scroll")
        scroller.set_vexpand(True)
        scroller.set_hexpand(True)
        scroller.set_child(self.profile_view)
        card.append(scroller)
        box.append(card)
        return box

    def _build_devices_tab(self) -> Gtk.Widget:
        box = self._page_box()
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("card")
        card.set_vexpand(True)

        title = Gtk.Label(label="ПРИСТРОЇ", xalign=0)
        title.add_css_class("section-title")
        card.append(title)

        self.devices_summary = Gtk.Label(label="Сервер зупинено", xalign=0)
        self.devices_summary.add_css_class("accent")
        self.devices_summary.set_wrap(True)
        card.append(self.devices_summary)
        hint = Gtk.Label(
            label=(
                "Автоматично виявляються RTL-SDR (через локальний rtl_tcp), SDRplay RSP "
                "(через native API), Fobos SDR rev 2.x/3.x/4.x (напряму через libusb, "
                "потрібна agile-прошивка), HackRF One (через libhackrf/libusb) і USRP B200mini "
                "(in-process UHD-модуль). Запис/сканування працюють лише за наявності "
                "підключеного SDR; демо-режим вмикається тільки вручну."
            ),
            xalign=0,
        )
        hint.add_css_class("hint")
        hint.set_wrap(True)
        card.append(hint)

        self.devices_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.devices_box.set_margin_top(8)
        self.devices_box.set_margin_bottom(6)
        self.devices_box.set_margin_start(8)
        self.devices_box.set_margin_end(8)
        scroller = Gtk.ScrolledWindow()
        scroller.add_css_class("profile-scroll")
        scroller.set_vexpand(True)
        scroller.set_hexpand(True)
        scroller.set_child(self.devices_box)
        card.append(scroller)
        box.append(card)
        return box

    def _build_settings_tab(self) -> Gtk.Widget:
        page = Gtk.ScrolledWindow()
        page.set_vexpand(True)
        page.set_hexpand(True)
        box = self._page_box()

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = Gtk.Label(label="НАЛАШТУВАННЯ СЕРВЕРА", xalign=0)
        title.add_css_class("section-title")
        title.set_hexpand(True)
        self.version_label = Gtk.Label(label=f"Версія {APP_VERSION}", xalign=1)
        self.version_label.add_css_class("muted")
        top.append(title)
        top.append(self.version_label)
        box.append(top)

        note = Gtk.Label(
            label=(
                "Ці налаштування зберігаються у config.json і застосовуються після "
                "перезапуску сервера. Кнопка «Зберегти налаштування» також зберігає "
                "поточний стан форми."
            ),
            xalign=0,
        )
        note.set_wrap(True)
        note.add_css_class("hint")
        box.append(note)

        cfg = self._loaded_config

        def entry(value) -> Gtk.Entry:
            widget = Gtk.Entry()
            widget.set_text("" if value is None else str(value))
            widget.set_hexpand(True)
            return widget

        def make_card(title_text: str) -> Gtk.Box:
            card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            card.add_css_class("card")
            card.append(_label(title_text, "section-title"))
            box.append(card)
            return card

        def hint(card: Gtk.Box, text: str) -> None:
            label = Gtk.Label(label=text, xalign=0)
            label.set_wrap(True)
            label.add_css_class("hint")
            card.append(label)

        # Network
        card = make_card("МЕРЕЖА")
        grid = Gtk.Grid(column_spacing=12, row_spacing=8)
        grid.attach(Gtk.Label(label="Хост", xalign=0), 0, 0, 1, 1)
        self.host_entry = entry(cfg.get("host", "0.0.0.0"))
        grid.attach(self.host_entry, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label="Порт", xalign=0), 0, 1, 1, 1)
        self.port_entry = entry(cfg.get("port", 47391))
        self.port_entry.set_width_chars(8)
        self.port_entry.set_hexpand(False)
        self.port_entry.connect("changed", lambda *_: self._refresh_addresses())
        grid.attach(self.port_entry, 1, 1, 1, 1)
        card.append(grid)
        hint(card, "0.0.0.0 — слухати всі мережеві інтерфейси; 127.0.0.1 — лише локально. Типово 47391.")

        # Server engine
        card = make_card("ЯДРО СЕРВЕРА")
        engine_values = ["rust", "python"]
        engine_labels = [
            "Rust — sdrscan-server-rust (типово)",
            "Python — sdrscan-server.exe",
        ]
        self.engine_values = engine_values
        self.engine_dd = Gtk.DropDown.new_from_strings(engine_labels)
        engine_value = str(cfg.get("server_engine") or "rust").strip().lower()
        self.engine_dd.set_selected(1 if engine_value == "python" else 0)
        card.append(self.engine_dd)
        hint(
            card,
            "Rust — типове ядро (швидше, менше RAM); Python — запасне. Якщо Rust-бінарника "
            "немає, вікно автоматично запустить Python-ядро.",
        )

        # Signal source / demo mode
        card = make_card("ДЖЕРЕЛО СИГНАЛУ")
        self.demo_check = Gtk.CheckButton(label="Демо-режим (емулятор) — без реальних SDR")
        self.demo_check.set_active(str(cfg.get("backend") or "").lower() == "mock")
        card.append(self.demo_check)
        hint(
            card,
            "Автовиявлення реальних SDR завжди увімкнене (RTL-SDR, SDRplay RSP, Fobos SDR, HackRF One, USRP B200mini). "
            "Якщо приймач підключено, але недоступний, сервер не перемикається на демо-режим. "
            "Увімкніть цей режим лише для перевірки без SDR.",
        )

        # RTL-SDR / rtl_tcp
        card = make_card("RTL-SDR / RTL_TCP")
        grid = Gtk.Grid(column_spacing=12, row_spacing=8)
        grid.attach(Gtk.Label(label="Базовий порт rtl_tcp", xalign=0), 0, 0, 1, 1)
        self.rtl_port_entry = entry(cfg.get("rtl_tcp_port", 1234))
        self.rtl_port_entry.set_width_chars(8)
        self.rtl_port_entry.set_hexpand(False)
        grid.attach(self.rtl_port_entry, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label="Підсилення, дБ", xalign=0), 0, 1, 1, 1)
        self.rtl_gain_entry = entry(cfg.get("rtl_gain", "auto"))
        self.rtl_gain_entry.set_width_chars(8)
        self.rtl_gain_entry.set_hexpand(False)
        grid.attach(self.rtl_gain_entry, 1, 1, 1, 1)
        grid.attach(Gtk.Label(label="Перекриття панорами, %", xalign=0), 0, 2, 1, 1)
        self.overlap_entry = entry(cfg.get("multi_overlap_percent", 25))
        self.overlap_entry.set_width_chars(8)
        self.overlap_entry.set_hexpand(False)
        grid.attach(self.overlap_entry, 1, 2, 1, 1)
        card.append(grid)
        hint(
            card,
            "auto — автоматичне підсилення; інакше число, наприклад 28.0. Перекриття "
            "стосується лише кількох RTL-SDR (0–50 %, типово 25 %; 0 % — без перекриття). "
            "RTL-SDR відкриваються через локальний rtl_tcp; якщо dongle зайнятий іншою "
            "програмою, він перейде в очікування.",
        )

        # Fobos SDR
        card = make_card("FOBOS SDR (LIBUSB)")
        grid = Gtk.Grid(column_spacing=12, row_spacing=8)
        grid.attach(Gtk.Label(label="Серійний номер (порожньо = перший)", xalign=0), 0, 0, 1, 1)
        self.fobos_serial_entry = entry(cfg.get("fobos_serial", ""))
        grid.attach(self.fobos_serial_entry, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label="Частота дискретизації, Гц", xalign=0), 0, 1, 1, 1)
        self.fobos_rate_entry = entry(cfg.get("fobos_sample_rate", 8000000))
        self.fobos_rate_entry.set_width_chars(10)
        self.fobos_rate_entry.set_hexpand(False)
        grid.attach(self.fobos_rate_entry, 1, 1, 1, 1)
        card.append(grid)
        hint(
            card,
            "Fobos SDR rev 2.x/3.x: 8–50 МГц (8, 10, 12.5, 16, 20, 25, 32, 40, 50 MS/s); "
            "rev 4.x: 8–64 МГц. Потрібна agile-прошивка (bcdDevice 0x0101) і libusb-1.0; "
            "у Linux зазвичай достатньо пакета libusb-1.0-0 і udev-правила Fobos SDR.",
        )

        # HackRF One
        card = make_card("HACKRF ONE (LIBHACKRF)")
        grid = Gtk.Grid(column_spacing=12, row_spacing=8)
        grid.attach(Gtk.Label(label="Серійний номер (порожньо = перший)", xalign=0), 0, 0, 1, 1)
        self.hackrf_serial_entry = entry(cfg.get("hackrf_serial", ""))
        grid.attach(self.hackrf_serial_entry, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label="Частота дискретизації, Гц", xalign=0), 0, 1, 1, 1)
        self.hackrf_rate_entry = entry(cfg.get("hackrf_sample_rate", 8000000))
        self.hackrf_rate_entry.set_width_chars(10)
        self.hackrf_rate_entry.set_hexpand(False)
        grid.attach(self.hackrf_rate_entry, 1, 1, 1, 1)
        card.append(grid)
        hint(
            card,
            "HackRF One (USB 1d50:6089): 1–6000 МГц, 2–20 MS/s (2, 4, 8, 10, 12.5, 16, 20 MS/s); "
            "у Linux потрібен пакет libhackrf0 і udev-правило 99-hackrf.rules, "
            "у Windows — WinUSB-драйвер (Zadig) і libhackrf.dll із комплекту сервера.",
        )

        # USRP B200mini (in-process UHD module)
        card = make_card("USRP B200MINI (UHD)")
        grid = Gtk.Grid(column_spacing=12, row_spacing=8)
        grid.attach(Gtk.Label(label="Серійний номер (порожньо = перший)", xalign=0), 0, 0, 1, 1)
        self.b200_serial_entry = entry(cfg.get("b200_serial", ""))
        grid.attach(self.b200_serial_entry, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label="Частота дискретизації, Гц", xalign=0), 0, 1, 1, 1)
        self.b200_rate_entry = entry(cfg.get("b200_sample_rate", 8000000))
        self.b200_rate_entry.set_width_chars(10)
        self.b200_rate_entry.set_hexpand(False)
        grid.attach(self.b200_rate_entry, 1, 1, 1, 1)
        grid.attach(Gtk.Label(label="Антена (порожньо = UHD, TX/RX, RX2)", xalign=0), 0, 2, 1, 1)
        self.b200_antenna_entry = entry(cfg.get("b200_antenna", ""))
        grid.attach(self.b200_antenna_entry, 1, 2, 1, 1)
        grid.attach(Gtk.Label(label="Додаткові UHD-аргументи", xalign=0), 0, 3, 1, 1)
        self.b200_args_entry = entry(cfg.get("b200_args", ""))
        grid.attach(self.b200_args_entry, 1, 3, 1, 1)
        card.append(grid)
        hint(
            card,
            "USRP B200mini: 1–56 MS/s, gain 0–76 дБ. У Linux потрібні libuhd "
            "(пакет uhd-host/libuhd-dev або системний libuhd) та in-process модуль "
            "bin/sdrscan-uhd.so із комплекту сервера; USB-доступ — через udev-правила UHD.",
        )

        # Recordings
        card = make_card("ЗАПИСИ ТА ТЕКИ")
        grid = Gtk.Grid(column_spacing=12, row_spacing=8)
        grid.attach(Gtk.Label(label="Зберігати записи, год", xalign=0), 0, 0, 1, 1)
        self.retention_entry = entry(cfg.get("retention_hours", 72))
        self.retention_entry.set_width_chars(8)
        self.retention_entry.set_hexpand(False)
        grid.attach(self.retention_entry, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label="Макс. запис, с", xalign=0), 0, 1, 1, 1)
        self.max_record_entry = entry(cfg.get("max_record_seconds", 300))
        self.max_record_entry.set_width_chars(8)
        self.max_record_entry.set_hexpand(False)
        grid.attach(self.max_record_entry, 1, 1, 1, 1)
        card.append(grid)

        card.append(Gtk.Label(label="Тека даних (порожньо = за замовчуванням)", xalign=0))
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.data_dir_entry = entry(cfg.get("data_dir", ""))
        browse_data = Gtk.Button(label="Огляд…")
        browse_data.connect(
            "clicked", lambda *_: self._browse_folder(self.data_dir_entry, "Тека даних сервера")
        )
        row.append(self.data_dir_entry)
        row.append(browse_data)
        card.append(row)
        hint(card, "Профіль, база записів і аудіо зберігаються у цій теці (типово server/data).")

        card.append(Gtk.Label(label="Тека IQ-записів (порожньо = data/iq_recordings)", xalign=0))
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.iq_dir_entry = entry(cfg.get("iq_recordings_dir", ""))
        browse_iq = Gtk.Button(label="Огляд…")
        browse_iq.connect(
            "clicked", lambda *_: self._browse_folder(self.iq_dir_entry, "Тека IQ-записів сервера")
        )
        row.append(self.iq_dir_entry)
        row.append(browse_iq)
        card.append(row)
        hint(card, "Змінюється також із клієнта кнопкою «Папка IQ».")

        # Startup
        card = make_card("ЗАПУСК")
        self.auto_start_check = Gtk.CheckButton(label="Запускати сервер при старті застосунку")
        self.auto_start_check.set_active(bool(self._gui_settings.get("auto_start", True)))
        card.append(self.auto_start_check)
        self._login_check = Gtk.CheckButton(label="Запускати сервер при вході в систему")
        self._login_check.set_active(self._login_autostart_enabled())
        self._login_check.connect("toggled", self._on_login_toggled)
        card.append(self._login_check)
        hint(card, "Створює запис автозапуску в ~/.config/autostart/sdrscan-server-gui.desktop.")

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        buttons.set_margin_top(2)
        save_button = Gtk.Button(label="Зберегти налаштування")
        save_button.add_css_class("primary")
        save_button.connect("clicked", lambda *_: self._save_config_clicked())
        open_folder = Gtk.Button(label="📂 Відкрити теку налаштувань")
        open_folder.connect("clicked", lambda *_: self._open_folder(CONFIG_PATH.parent))
        buttons.append(save_button)
        buttons.append(open_folder)
        box.append(buttons)

        page.set_child(box)
        return page

    # -- settings actions ------------------------------------------------
    def _on_login_toggled(self, check: Gtk.CheckButton) -> None:
        if self._loading:
            return
        self._set_login_autostart(bool(check.get_active()))

    def _browse_folder(self, target_entry: Gtk.Entry, title: str) -> None:
        dialog = Gtk.FileChooserDialog(
            title=title,
            transient_for=self,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        dialog.add_button("Скасувати", Gtk.ResponseType.CANCEL)
        dialog.add_button("Вибрати", Gtk.ResponseType.ACCEPT)
        current = target_entry.get_text().strip()
        if current:
            candidate = Path(current).expanduser()
            if not candidate.is_absolute():
                candidate = SERVER_DIR / candidate
            if candidate.is_dir():
                try:
                    dialog.set_current_folder(Gio.File.new_for_path(str(candidate)))
                except Exception:  # noqa: BLE001
                    pass

        def on_response(dialog_window, response):
            try:
                if response == Gtk.ResponseType.ACCEPT:
                    selected = dialog_window.get_file()
                    path = selected.get_path() if selected is not None else None
                    if path:
                        target_entry.set_text(path)
            finally:
                dialog_window.destroy()

        dialog.connect("response", on_response)
        dialog.present()

    def _form_values(self) -> dict:
        index = self.engine_dd.get_selected()
        engine = self.engine_values[index] if 0 <= index < len(self.engine_values) else "rust"
        return {
            "host": self.host_entry.get_text(),
            "port": self.port_entry.get_text(),
            "server_engine": engine,
            "demo": bool(self.demo_check.get_active()),
            "rtl_tcp_port": self.rtl_port_entry.get_text(),
            "rtl_gain": self.rtl_gain_entry.get_text(),
            "multi_overlap_percent": self.overlap_entry.get_text(),
            "retention_hours": self.retention_entry.get_text(),
            "max_record_seconds": self.max_record_entry.get_text(),
            "data_dir": self.data_dir_entry.get_text(),
            "iq_recordings_dir": self.iq_dir_entry.get_text(),
            "fobos_serial": self.fobos_serial_entry.get_text(),
            "fobos_sample_rate": self.fobos_rate_entry.get_text(),
            "hackrf_serial": self.hackrf_serial_entry.get_text(),
            "hackrf_sample_rate": self.hackrf_rate_entry.get_text(),
            "b200_serial": self.b200_serial_entry.get_text(),
            "b200_sample_rate": self.b200_rate_entry.get_text(),
            "b200_antenna": self.b200_antenna_entry.get_text(),
            "b200_args": self.b200_args_entry.get_text(),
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
                self._message("SDR Scan Server", f"Не вдалося зберегти config.json: {exc}", warn=True)
            return False
        self._loaded_config = config
        self._gui_settings["auto_start"] = bool(self.auto_start_check.get_active())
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
        self.start_button.set_sensitive(not running)
        self.stop_button.set_sensitive(running)
        try:
            self.demo_check.set_sensitive(not running)
        except Exception:  # noqa: BLE001
            pass
        self.header_status.set_text("працює" if running else "зупинено")
        self.header_status.set_css_classes(["ok"] if running else ["muted"])
        self.header_dot.set_css_classes(["ok"] if running else ["error"])

    def _log_line(self, text: str) -> None:
        stamp = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
        self._append_log_ui(f"{stamp}  {text}")

    def _queue_log(self, line: str) -> None:
        """Called from the child-process reader thread."""
        if line is None:
            return
        cleaned = logic.strip_log_timestamp(line.rstrip("\r\n"))
        if not cleaned:
            return
        stamp = datetime.now().strftime("%d.%m.%Y %H:%M:%S")
        GLib.idle_add(self._append_log_ui, f"{stamp}  {cleaned}")

    def _append_log_ui(self, text: str) -> bool:
        if not hasattr(self, "log_view"):
            return False
        buffer = self.log_view.get_buffer()
        buffer.insert(buffer.get_end_iter(), text + "\n")
        try:
            self.log_view.scroll_to_iter(buffer.get_end_iter(), 0.0, False, 0.0, 0.0)
        except Exception:  # noqa: BLE001
            pass
        return False

    def _clear_log(self) -> None:
        self.log_view.get_buffer().set_text("", 0)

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

    def _initial_start(self) -> bool:
        if self._auto_start_flag or bool(self._gui_settings.get("auto_start", True)):
            self._start_server()
        return False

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
        env["PYTHONPATH"] = str(CORE_DIR) + (os.pathsep + old_pythonpath if old_pythonpath else "")
        env.setdefault("SDRSCAN_HOME", str(SERVER_DIR))
        env["SDRSCAN_CONFIG"] = str(CONFIG_PATH)
        env["SDRSCAN_STATE"] = str(STATE_PATH)
        env["SDRSCAN_BACKEND"] = str(config.get("backend") or "auto")
        env["SDRSCAN_RTL_TCP_PORT"] = str(config.get("rtl_tcp_port") or 1234)
        env["SDRSCAN_AUTO_RTL"] = "1"
        env["SDRSCAN_GUI_MANAGED"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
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
                start_new_session=True,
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
        threading.Thread(target=self._read_process_output, args=(process,), daemon=True).start()
        threading.Thread(target=self._wait_process, args=(process,), daemon=True).start()
        GLib.timeout_add(600, self._first_run_status)

    def _first_run_status(self) -> bool:
        if self._running and self._process is not None and self._process.poll() is None:
            if self.status_label.get_text() == "Сервер запускається…":
                self._set_status("Сервер працює")
        return False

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
        GLib.idle_add(self._on_process_exit, process)

    def _on_process_exit(self, process: subprocess.Popen) -> bool:
        if self._process is process:
            self._process = None
            restart_version = self._consume_update_restart_flag()
            if restart_version is not None:
                self._set_status(f"Сервер оновлено до {restart_version} — перезапуск…")
                self._queue_log(f"Сервер оновлено до {restart_version}, перезапуск…")
                GLib.timeout_add(500, self._start_server)
                return False
            self._set_running_ui(False)
            self._set_status("Сервер зупинено (процес завершився)")
            self._queue_log("Сервер завершив роботу")
            self._refresh_state()
        return False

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
            if sync:
                self._log_line("Зупинка сервера…")
                self._terminate_process(process, wait_seconds=2.0)
            else:
                self._log_line("Зупинка сервера…")
                threading.Thread(
                    target=self._terminate_process, args=(process,), daemon=True
                ).start()
        self._set_running_ui(False)
        self._set_status("Сервер зупинено")
        self._refresh_state()

    def _on_close_request(self, *_args) -> bool:
        self._stop_server(sync=True)
        return False

    def _build_uvd_tab(self) -> Gtk.Widget:
        box = self._page_box()
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("card")
        card.append(_label("UVD-ДЕКОДЕР · 740 МГц", "tiny-title"))
        self.uvd_status_label = Gtk.Label(
            label="Сканер не вибраний. Декодер не працює.", xalign=0
        )
        self.uvd_status_label.set_wrap(True)
        self.uvd_status_label.set_selectable(True)
        card.append(self.uvd_status_label)
        hint = Gtk.Label(
            label=(
                "Щоб увімкнути декодер, у клієнті відкрийте вкладку «Пристрої» і виберіть "
                "для потрібного SDR роль «UVD-декодер (740 МГц)». Без вибраного сканера "
                "декодер не працює. Приймач автоматично настроюється на 740 МГц "
                "(2 MS/s; для Fobos — 8 MS/s із програмною децимацією)."
            ),
            xalign=0,
        )
        hint.add_css_class("muted")
        hint.set_wrap(True)
        card.append(hint)
        box.append(card)

        frame = Gtk.Frame()
        frame.set_vexpand(True)
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.uvd_text = Gtk.TextView()
        self.uvd_text.set_editable(False)
        self.uvd_text.set_cursor_visible(False)
        self.uvd_text.set_monospace(True)
        self.uvd_text.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.uvd_text.set_left_margin(10)
        self.uvd_text.set_right_margin(10)
        self.uvd_text.set_top_margin(8)
        self.uvd_text.set_bottom_margin(8)
        scroller.set_child(self.uvd_text)
        frame.set_child(scroller)
        box.append(frame)
        return box

    def _render_uvd(self, uvd: dict | None, message: str | None = None) -> None:
        if not hasattr(self, "uvd_status_label"):
            return
        if not isinstance(uvd, dict):
            self.uvd_status_label.set_text(
                message or "Сервер зупинено — запустіть сервер, щоб побачити стан UVD-декодера."
            )
            self.uvd_status_label.set_css_classes(["muted"])
            self.uvd_text.get_buffer().set_text("")
            self._uvd_ui_key = ""
            return
        selected = bool(uvd.get("selected"))
        running = bool(uvd.get("running"))
        status = str(uvd.get("status") or "—")
        if not selected:
            self.uvd_status_label.set_text(
                "Сканер не вибраний. Декодер не працює. У клієнті на вкладці «Пристрої» "
                "виберіть роль «UVD-декодер (740 МГц)» для потрібного SDR."
            )
            self.uvd_status_label.set_css_classes(["muted"])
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
            total = int(uvd.get("messages_total") or 0)
            self.uvd_status_label.set_text(
                f"Приймач: {name} · {freq:.4f} МГц{rate_text} · {status} · повідомлень: {total}"
            )
            self.uvd_status_label.set_css_classes(["accent"] if running else ["muted"])
        messages = uvd.get("messages") if isinstance(uvd.get("messages"), list) else []
        first_id = messages[0].get("id") if messages and isinstance(messages[0], dict) else None
        key = repr((int(uvd.get("messages_total") or 0), len(messages), first_id))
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
        self.uvd_text.get_buffer().set_text("\n".join(lines))

    # -- state / devices refresh -----------------------------------------
    def _refresh_addresses(self) -> None:
        try:
            port = int(self.port_entry.get_text().strip())
        except (ValueError, AttributeError):
            port = 47391
        self.port_text.set_text(f"Порт: {port}")
        addresses = ["127.0.0.1"] + [addr for _, addr in logic.local_ipv4_addresses()]
        if len(addresses) == 1:
            unique = addresses
        else:
            unique = []
            for item in addresses:
                if item not in unique:
                    unique.append(item)
        text = "\n".join(unique)
        if self.address_label.get_text() != text:
            self.address_label.set_text(text)
        return False

    def _tick_addresses(self) -> bool:
        self._refresh_addresses()
        return True

    def _tick(self) -> bool:
        self._refresh_state()
        self._tick_count += 1
        return True

    def _show_starting(self) -> None:
        self._set_label(self.server_signal_state, "sig_state", "Сервер запускається…")
        self._set_label(self.server_signal_text, "sig_text", "Сигнал: -")
        self._set_label(self.clients_label, "clients", "Очікування…")
        self._set_label(self.scan_state_label, "scan_state", "Сервер запускається — очікування стану…")
        self._set_devices_text_only("Сервер запускається — очікування списку пристроїв…")
        self._render_uvd(None, "Сервер запускається — очікування стану UVD-декодера…")

    def _show_stopped(self) -> None:
        self._set_label(self.server_signal_state, "sig_state", "Сервер зупинено")
        self._set_label(self.server_signal_text, "sig_text", "Сигнал: -")
        self._set_label(self.clients_label, "clients", "Сервер зупинено")
        self._set_label(self.scan_state_label, "scan_state", "Сервер зупинено")
        self._set_devices_text_only(logic.discovery_summary({}, [], False))
        self._render_uvd(None)
        profile = logic.read_json_file(logic.profile_path_for(self._loaded_config, SERVER_DIR, CORE_DIR))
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
        buffer = self.profile_view.get_buffer()
        buffer.set_text(text, -1)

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
                (r["name"], r["id"], r["driver"], r["status"], r["usage"],
                 r["center"], r["span"], r["error"], r["connected"])
                for r in rows
            ),
        )
        if key != self._devices_key:
            self._devices_key = key
            self._rebuild_devices(rows)
        self._set_label(self.devices_summary, "dev_summary", summary)
        uvd = root.get("uvd")
        self._render_uvd(uvd if isinstance(uvd, dict) else None)

        if self.status_label.get_text() == "Сервер запускається…":
            self._set_status("Сервер працює")

    def _rebuild_devices(self, rows: list[dict]) -> None:
        child = self.devices_box.get_first_child()
        while child is not None:
            self.devices_box.remove(child)
            child = self.devices_box.get_first_child()
        grid = Gtk.Grid(column_spacing=16, row_spacing=5)
        headers = ["Пристрій", "Драйвер", "Роль", "Що робить зараз", "Центр", "Смуга"]
        for col, text in enumerate(headers):
            label = Gtk.Label(label=text, xalign=0)
            label.add_css_class("section")
            grid.attach(label, col, 0, 1, 1)
        for index, row in enumerate(rows, start=1):
            name_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            name_label = Gtk.Label(label=row["name"], xalign=0)
            name_label.set_max_width_chars(26)
            name_label.set_wrap(True)
            name_box.append(name_label)
            if row["id"]:
                id_label = Gtk.Label(label=row["id"], xalign=0)
                id_label.add_css_class("muted")
                id_label.set_max_width_chars(26)
                id_label.set_wrap(True)
                name_box.append(id_label)
            if row["error"]:
                err_label = Gtk.Label(label=row["error"], xalign=0)
                err_label.add_css_class("error")
                err_label.set_max_width_chars(26)
                err_label.set_wrap(True)
                name_box.append(err_label)
            grid.attach(name_box, 0, index, 1, 1)
            driver_label = Gtk.Label(label=row["driver"], xalign=0)
            grid.attach(driver_label, 1, index, 1, 1)
            status_label = Gtk.Label(label=row["status"], xalign=0)
            if row["connected"]:
                status_label.add_css_class("ok")
            else:
                status_label.add_css_class("error")
            grid.attach(status_label, 2, index, 1, 1)
            usage_label = Gtk.Label(label=row["usage"], xalign=0)
            usage_label.set_max_width_chars(44)
            usage_label.set_wrap(True)
            grid.attach(usage_label, 3, index, 1, 1)
            grid.attach(Gtk.Label(label=row["center"], xalign=0), 4, index, 1, 1)
            grid.attach(Gtk.Label(label=row["span"], xalign=0), 5, index, 1, 1)
        self.devices_box.append(grid)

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

        ``done(applied: bool, error: str | None)`` is called on the GTK thread.
        """
        profile = copy.deepcopy(profile)

        def finish(applied: bool, error: str | None) -> bool:
            if applied:
                self._profile = profile
                self._render_profile(profile, force=True)
            done(applied, error)
            return False

        if not self._running or self._process is None or self._process.poll() is not None:
            try:
                path = logic.profile_path_for(self._loaded_config, SERVER_DIR, CORE_DIR)
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(profile, indent=2, ensure_ascii=False) + "\n", "utf-8")
                os.replace(tmp, path)
            except OSError as exc:
                GLib.idle_add(finish, False, str(exc))
                return
            GLib.idle_add(finish, True, None)
            return

        url = self._http_base() + "/api/profile"

        def worker() -> None:
            try:
                _http_json("POST", url, profile, timeout=8.0)
            except Exception as exc:  # noqa: BLE001
                GLib.idle_add(finish, False, str(exc))
                return
            GLib.idle_add(finish, True, None)

        threading.Thread(target=worker, daemon=True).start()

    def _apply_result_text(self, applied: bool, error: str | None) -> str:
        if applied:
            return "застосовано" if self._running else "збережено; сервер зупинено"
        return f"не вдалося: {error or 'помилка'}"

    def _import_proscan_clicked(self, *_args) -> None:
        dialog = Gtk.FileChooserDialog(
            title="Імпорт списку ProScan",
            transient_for=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_button("Скасувати", Gtk.ResponseType.CANCEL)
        dialog.add_button("Відкрити", Gtk.ResponseType.ACCEPT)
        file_filter = Gtk.FileFilter()
        file_filter.set_name("ProScan (*.csv, *.html, *.htm)")
        for pattern in ("*.csv", "*.html", "*.htm"):
            file_filter.add_pattern(pattern)
        dialog.add_filter(file_filter)
        all_filter = Gtk.FileFilter()
        all_filter.set_name("Усі файли (*.*)")
        all_filter.add_pattern("*")
        dialog.add_filter(all_filter)

        def on_response(dialog_window, response):
            path = None
            if response == Gtk.ResponseType.ACCEPT:
                selected = dialog_window.get_file()
                path = selected.get_path() if selected is not None else None
            dialog_window.destroy()
            if path:
                self._do_import(path)

        dialog.connect("response", on_response)
        dialog.present()

    def _do_import(self, path: str) -> None:
        try:
            channels = proscan.import_channels(path)
        except Exception as exc:  # noqa: BLE001
            self.proscan_status_label.set_text("Помилка читання")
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
            self.proscan_status_label.set_text(text)
            self._log_line(
                "ProScan: додано "
                f"{added_count} каналів"
                + (f", пропущено дублікатів: {duplicates}" if duplicates else "")
                + (f" ({error})" if error and not applied else "")
            )

        self._apply_profile(profile, done)

    def _export_proscan_clicked(self, *_args) -> None:
        dialog = Gtk.FileChooserDialog(
            title="Експорт списку ProScan",
            transient_for=self,
            action=Gtk.FileChooserAction.SAVE,
        )
        dialog.add_button("Скасувати", Gtk.ResponseType.CANCEL)
        dialog.add_button("Зберегти", Gtk.ResponseType.ACCEPT)
        try:
            dialog.set_do_overwrite_confirmation(True)
        except Exception:  # noqa: BLE001
            pass
        dialog.set_current_name("sdrscan-proscan.csv")
        csv_filter = Gtk.FileFilter()
        csv_filter.set_name("ProScan CSV (*.csv)")
        csv_filter.add_pattern("*.csv")
        dialog.add_filter(csv_filter)
        html_filter = Gtk.FileFilter()
        html_filter.set_name("ProScan HTML (*.html)")
        html_filter.add_pattern("*.html")
        html_filter.add_pattern("*.htm")
        dialog.add_filter(html_filter)

        def on_response(dialog_window, response):
            path = None
            if response == Gtk.ResponseType.ACCEPT:
                selected = dialog_window.get_file()
                path = selected.get_path() if selected is not None else None
            dialog_window.destroy()
            if path:
                if not Path(path).suffix:
                    path += ".csv"
                self._do_export(path)

        dialog.connect("response", on_response)
        dialog.present()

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
            self.proscan_status_label.set_text("Помилка експорту")
            self._message("Експорт ProScan", str(exc), warn=True)
            return
        text = f"Експортовано {len(channels)}"
        if skipped:
            text += f", пропущено діапазонів: {skipped}"
        self.proscan_status_label.set_text(text)
        self._log_line(f"ProScan: експортовано {len(channels)} каналів у {Path(path).name}")

    def _clear_profile_clicked(self, *_args) -> None:
        profile = self._current_profile()
        if profile is None:
            self.proscan_status_label.set_text("Профіль не завантажено")
            return
        entries = profile.get("entries") if isinstance(profile.get("entries"), list) else []
        if not entries:
            self.proscan_status_label.set_text("Профіль уже порожній")
            return

        def confirmed() -> None:
            new_profile = copy.deepcopy(profile)
            new_profile["entries"] = []

            def done(applied: bool, error: str | None) -> None:
                self.proscan_status_label.set_text(
                    "Профіль очищено" + (
                        "" if applied else f" — не вдалося: {error or 'помилка'}"
                    )
                )
                self._log_line("ProScan: профіль очищено")

            self._apply_profile(new_profile, done)

        self._message(
            "Очистити профіль",
            f"Видалити всі записи з профілю ({len(entries)})?",
            warn=True,
            on_yes=confirmed,
        )

    # -- updates ----------------------------------------------------------
    def _on_update_clicked(self, *_args) -> None:
        if self._update_info:
            self._open_url(self._update_info.get("download") or self._update_info.get("page") or "")
            return
        threading.Thread(target=self._check_updates, args=(False,), daemon=True).start()

    def _check_updates(self, silent: bool) -> None:
        info = check_for_update(UPDATE_ASSET)
        GLib.idle_add(self._apply_update, info, silent)

    def _apply_update(self, info: dict | None, silent: bool) -> bool:
        if info:
            self._update_info = info
            self.update_button.set_label(f"⬇ Оновлення {info['version']}")
            try:
                self.update_button.remove_css_class("muted")
                self.update_button.add_css_class("accent")
            except Exception:  # noqa: BLE001
                pass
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
                    on_yes=lambda: self._open_url(info.get("download") or info.get("page") or ""),
                )
        elif not silent:
            self._message(
                "Оновлення SDR Scan",
                f"У вас остання версія ({APP_VERSION}) або не вдалося зв'язатися з GitHub.",
            )
        return False


class Application(Gtk.Application):
    def __init__(self, auto_start: bool = False) -> None:
        super().__init__(application_id=APP_ID)
        self.window: Window | None = None
        self.auto_start = auto_start

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        settings = Gtk.Settings.get_default()
        if settings is not None:
            try:
                scheme = getattr(Gtk, "InterfaceColorScheme", None)
                if scheme is not None and hasattr(scheme, "DARK"):
                    settings.set_property("gtk-interface-color-scheme", scheme.DARK)
                else:
                    settings.set_property("gtk-application-prefer-dark-theme", True)
            except Exception:  # noqa: BLE001
                pass
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS.encode("utf-8"))
        display = Gtk.Widget.get_display(Gtk.Window())
        if display is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def do_activate(self) -> None:
        if self.window is None:
            self.window = Window(self, self.auto_start)
        self.window.present()


if __name__ == "__main__":
    start_flag = "--start" in sys.argv[1:]
    app = Application(auto_start=start_flag)
    raise SystemExit(app.run([sys.argv[0]]))
