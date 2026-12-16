#!/usr/bin/env python3
"""SDR Scan - native GTK4 client for Linux.

Networking runs in a background asyncio thread; every message is marshalled
to the GTK main loop with GLib.idle_add.  Audio playback uses GStreamer and a
plain appsrc pipeline fed with the PCM16 stream from the server.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import struct
import threading
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gst", "1.0")

from gi.repository import Gio, GLib, Gst, Gtk  # noqa: E402

import websockets  # noqa: E402

APP_ID = "org.sdrscan.Client"
APP_VERSION = "0.2.3"
UPDATE_REPO = "freebsdmax/SDRScan"
UPDATE_ASSET = "sdrscan-client-linux.tar.gz"


def _parse_version(text: str) -> list[int]:
    parts = str(text or "").strip().lstrip("vV").split(".")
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
    return out


def check_for_update(asset_name: str = UPDATE_ASSET) -> dict | None:
    """Return info about a newer GitHub release, or None (up to date / offline)."""
    try:
        request = urllib.request.Request(
            f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest",
            headers={
                "User-Agent": "SDR-Scan-Updater",
                "Accept": "application/vnd.github+json",
            },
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
    except Exception:
        return None
DATA_DIR = Path(os.environ.get("SDRSCAN_CLIENT_DATA", Path.home() / ".local/share/sdrscan"))
REC_DIR = DATA_DIR / "recordings"
CONFIG_DIR = Path(os.environ.get("SDRSCAN_CLIENT_CONFIG", Path.home() / ".config/sdrscan"))
CLIENT_CONFIG = CONFIG_DIR / "client.json"

ACCENT = "#39d98a"
MUTED = "#8b98a5"

CSS = """
.title { font-size: 18px; font-weight: bold; }
.big { font-size: 22px; font-weight: bold; }
.muted { color: #8b98a5; }
.accent { color: #39d98a; }
.state { padding: 2px 8px; border-radius: 8px; background: #1b2532; }
.state.recording { background: #ffb020; color: #04110a; }
.state.scanning { color: #39d98a; }
.error { color: #ff5d5d; }
"""


# ---------------------------------------------------------------------------
# audio / storage helpers
# ---------------------------------------------------------------------------
class Player:
    def __init__(self) -> None:
        self.pipeline: Gst.Element | None = None
        self.appsrc: Gst.Element | None = None
        self.playbin: Gst.Element | None = None
        self.pts = 0

    def _ensure_live(self) -> None:
        if self.pipeline is not None:
            return
        self.pipeline = Gst.parse_launch(
            "appsrc name=src is-live=true format=time ! "
            "audio/x-raw,format=S16LE,rate=16000,channels=1 ! "
            "audioconvert ! audioresample ! autoaudiosink"
        )
        self.appsrc = self.pipeline.get_by_name("src")
        self.pipeline.set_state(Gst.State.PLAYING)
        self.pts = 0

    def push(self, pcm: bytes) -> None:
        self._ensure_live()
        assert self.appsrc is not None
        buffer = Gst.Buffer.new_allocate(None, len(pcm), None)
        buffer.fill(0, pcm)
        buffer.pts = self.pts
        buffer.duration = int(len(pcm) / 32 * Gst.SECOND)
        self.pts += buffer.duration
        self.appsrc.emit("push-buffer", buffer)

    def play_file(self, path: str) -> None:
        self.stop()
        self.playbin = Gst.ElementFactory.make("playbin", None)
        self.playbin.set_property("uri", Gst.filename_to_uri(path))
        self.playbin.set_state(Gst.State.PLAYING)

    def stop(self) -> None:
        if self.playbin is not None:
            self.playbin.set_state(Gst.State.NULL)
            self.playbin = None

    def shutdown(self) -> None:
        self.stop()
        if self.pipeline is not None:
            self.pipeline.set_state(Gst.State.NULL)
            self.pipeline = None


class WavWriter:
    def __init__(self, path: Path, sample_rate: int = 16000) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.sample_rate = sample_rate
        self.file = open(path, "wb")
        self.file.write(b"\x00" * 44)
        self.data_bytes = 0

    def write(self, pcm: bytes) -> None:
        self.file.write(pcm)
        self.data_bytes += len(pcm)

    def close(self) -> int:
        self.file.seek(0)
        self.file.write(
            struct.pack(
                "<4sI4s4sIHHIIHH4sI",
                b"RIFF", 36 + self.data_bytes, b"WAVE",
                b"fmt ", 16, 1, 1, self.sample_rate,
                self.sample_rate * 2, 2, 16,
                b"data", self.data_bytes,
            )
        )
        self.file.close()
        return self.data_bytes


class LocalStore:
    def __init__(self, index_path: Path, directory: Path) -> None:
        self.index_path = index_path
        self.dir = directory
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.items: list[dict] = []
        self._load()

    def change_directory(self, directory: Path) -> None:
        self.dir = directory
        self.dir.mkdir(parents=True, exist_ok=True)

    def find(self, rec_id: str) -> dict | None:
        with self.lock:
            return next((i for i in self.items if i.get("id") == rec_id), None)

    def has(self, rec_id: str) -> bool:
        item = self.find(rec_id)
        return bool(item and item.get("path") and Path(item["path"]).exists())

    def new_path(self, started_at: str, freq: int, name: str | None) -> Path:
        try:
            stamp = (
                datetime.fromisoformat(started_at.replace("Z", "+00:00"))
                .astimezone()
                .strftime("%Y-%m-%d_%H-%M-%S")
            )
        except Exception:
            stamp = "rec"

        label = (name or "").strip()
        if label:
            label = re.sub(r"[^\w\-]+", "_", label, flags=re.UNICODE).strip("_")[:40]
        if not label:
            label = f"{freq / 1e6:.4f}MHz"

        day = stamp[:10] if len(stamp) >= 10 and stamp[4] == "-" else datetime.now().strftime("%Y-%m-%d")
        day_dir = self.dir / day
        day_dir.mkdir(parents=True, exist_ok=True)

        path = day_dir / f"{stamp}_{label}.wav"
        counter = 1
        while path.exists():
            path = day_dir / f"{stamp}_{label}_{counter}.wav"
            counter += 1
        return path

    def all(self) -> list[dict]:
        with self.lock:
            missing = [i for i in self.items if not i.get("path") or not Path(i["path"]).exists()]
            if missing:
                self.items = [i for i in self.items if i not in missing]
                self._save()
            return sorted(self.items, key=lambda item: item.get("started_at", ""), reverse=True)

    def reconcile(self) -> None:
        with self.lock:
            changed = False

            missing = [i for i in self.items if not i.get("path") or not Path(i["path"]).exists()]
            if missing:
                self.items = [i for i in self.items if i not in missing]
                changed = True

            if self.dir.exists():
                known = {
                    str(Path(i["path"]).resolve())
                    for i in self.items
                    if i.get("path")
                }
                for file in self.dir.rglob("*.wav"):
                    full = str(file.resolve())
                    if full in known:
                        continue
                    rec = self._from_file(file)
                    if rec is not None:
                        self.items.append(rec)
                        known.add(full)
                        changed = True

            if changed:
                self._save()

    @staticmethod
    def _from_file(file: Path) -> dict | None:
        try:
            size = file.stat().st_size
            if size <= 44:
                return None

            name = file.stem
            started = datetime.fromtimestamp(file.stat().st_mtime).astimezone()
            freq = 0
            label = None

            if len(name) >= 19:
                try:
                    started = datetime.strptime(name[:19], "%Y-%m-%d_%H-%M-%S").astimezone()
                    rest = name[20:] if len(name) > 20 else ""
                    if rest.lower().endswith("mhz"):
                        try:
                            freq = int(float(rest[:-3]) * 1e6)
                        except ValueError:
                            pass
                    elif rest:
                        label = rest.replace("_", " ")
                except ValueError:
                    pass

            return {
                "id": name,
                "freq": freq,
                "mode": "nfm",
                "name": label,
                "started_at": started.isoformat(),
                "duration_ms": int((size - 44) / 32),
                "source": "local",
                "path": str(file),
            }
        except Exception:
            return None

    def add(self, item: dict) -> None:
        with self.lock:
            self.items = [i for i in self.items if i.get("id") != item["id"]]
            self.items.append(item)
            self._save()

    def delete(self, rec_id: str) -> None:
        path = None
        with self.lock:
            path = next((i.get("path") for i in self.items if i.get("id") == rec_id), None)
            self.items = [i for i in self.items if i.get("id") != rec_id]
            self._save()
        if path:
            Path(path).unlink(missing_ok=True)

    def clear_all(self) -> None:
        with self.lock:
            paths = [Path(i["path"]) for i in self.items if i.get("path")]
            self.items = []
            self._save()

        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except Exception:
                pass

        try:
            for child in self.dir.iterdir():
                if child.is_dir():
                    try:
                        if not any(child.iterdir()):
                            child.rmdir()
                    except Exception:
                        pass
        except Exception:
            pass

    def _load(self) -> None:
        try:
            self.items = json.loads(self.index_path.read_text("utf-8"))
        except Exception:
            self.items = []

    def _save(self) -> None:
        try:
            self.index_path.write_text(json.dumps(self.items, indent=2), "utf-8")
        except Exception:
            pass


def _when(iso: str) -> str:
    try:
        return (
            datetime.fromisoformat(iso.replace("Z", "+00:00"))
            .astimezone()
            .strftime("%d.%m.%Y %H:%M:%S")
        )
    except Exception:
        return iso or ""


def _display(rec: dict, suffix: str = "") -> str:
    mhz = f"{rec.get('freq', 0) / 1e6:.4f} MHz"
    name = rec.get("name")
    label = f"{name} ({mhz})" if name else mhz
    duration = rec.get("duration_ms", 0)
    dur = f"{duration / 1000:.1f}s" if duration else "запис…"
    return (
        f"{_when(rec.get('started_at', ''))}   {label}   "
        f"{str(rec.get('mode', '')).upper()}   {dur}{suffix}"
    )


def load_client_settings() -> dict:
    try:
        return json.loads(CLIENT_CONFIG.read_text("utf-8"))
    except Exception:
        return {}


def save_client_settings(data: dict) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        CLIENT_CONFIG.write_text(json.dumps(data, indent=2), "utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------------------
# websocket / REST backend
# ---------------------------------------------------------------------------
class Backend:
    def __init__(self, dispatch) -> None:
        self.dispatch = dispatch          # callable(dict) -> None, any thread
        self.loop: asyncio.AbstractEventLoop | None = None
        self.ws = None
        self.url = ""
        self.pending_rec_id = ""

    def connect(self, url: str) -> None:
        self.disconnect()
        self.url = url if url.startswith("http") else "http://" + url
        self.url = self.url.rstrip("/")
        threading.Thread(target=self._run, daemon=True).start()

    def disconnect(self) -> None:
        if self.loop and self.ws:
            asyncio.run_coroutine_threadsafe(self.ws.close(), self.loop)

    def _run(self) -> None:
        asyncio.run(self._main())

    async def _main(self) -> None:
        self.loop = asyncio.get_running_loop()
        ws_url = self.url.replace("https://", "wss://").replace("http://", "ws://") + "/ws"
        try:
            async with websockets.connect(ws_url, ping_interval=20) as ws:
                self.ws = ws
                async for raw in ws:
                    if isinstance(raw, bytes):
                        self.dispatch({"type": "_audio", "rec_id": self.pending_rec_id, "data": raw})
                        continue
                    try:
                        message = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if message.get("type") == "audio":
                        self.pending_rec_id = message.get("rec_id", "")
                    self.dispatch(message)
        except Exception as exc:  # noqa: BLE001
            self.dispatch({"type": "_error", "message": str(exc)})
        finally:
            self.ws = None
            self.dispatch({"type": "_closed"})

    def send(self, payload: dict) -> None:
        if self.loop and self.ws:
            asyncio.run_coroutine_threadsafe(self.ws.send(json.dumps(payload)), self.loop)

    def fetch_recordings(self, since_ms: int = 0) -> list[dict]:
        url = f"{self.url}/api/recordings?since_ms={since_ms}&limit=500"
        with urllib.request.urlopen(url, timeout=15) as response:
            return json.loads(response.read())

    def download(self, rec_id: str) -> bytes:
        url = f"{self.url}/api/recordings/{rec_id}/audio"
        with urllib.request.urlopen(url, timeout=30) as response:
            return response.read()

    def delete_recording(self, rec_id: str) -> bool:
        request = urllib.request.Request(
            f"{self.url}/api/recordings/{rec_id}", method="DELETE"
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            return response.status == 200


# ---------------------------------------------------------------------------
# profile editor
# ---------------------------------------------------------------------------
class ProfileEditor:
    def __init__(self, on_change=None) -> None:
        self.entries: list[dict] = []
        self.rows: list[dict] = []
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.on_change = on_change

    def set_entries(self, entries: list[dict]) -> None:
        self.entries = [dict(entry) for entry in entries]
        self.rebuild()

    def rebuild(self) -> None:
        child = self.box.get_first_child()
        while child is not None:
            self.box.remove(child)
            child = self.box.get_first_child()

        self.rows = []
        for index, entry in enumerate(self.entries):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
            row.set_margin_top(3)

            enabled = Gtk.CheckButton()
            enabled.set_active(bool(entry.get("enabled", True)))
            row.append(enabled)

            kind = Gtk.DropDown.new_from_strings(["freq", "range"])
            kind.set_selected(0 if entry.get("kind", "freq") == "freq" else 1)
            kind.connect("notify::selected", self._on_kind, index)
            row.append(kind)

            refs: dict = {"enabled": enabled, "kind": kind}

            if entry.get("kind", "freq") == "freq":
                freq = Gtk.Entry()
                freq.set_width_chars(9)
                freq.set_text(str(round(entry.get("freq", 0) / 1e6, 6)) if entry.get("freq") else "145.5")
                row.append(freq)
                refs["freq"] = freq
                row.append(Gtk.Label(label="MHz"))
            else:
                start = Gtk.Entry(); start.set_width_chars(8)
                start.set_text(str(round(entry.get("start", 0) / 1e6, 6)))
                end = Gtk.Entry(); end.set_width_chars(8)
                end.set_text(str(round(entry.get("end", 0) / 1e6, 6)))
                step = Gtk.Entry(); step.set_width_chars(5)
                step.set_text(str(entry.get("step", 12500) / 1000))
                row.append(start)
                row.append(Gtk.Label(label="—"))
                row.append(end)
                row.append(step)
                row.append(Gtk.Label(label="kHz"))
                refs.update(start=start, end=end, step=step)

            mode = Gtk.DropDown.new_from_strings(["nfm", "am", "usb", "lsb", "wfm", "p25", "dmr", "nxdn", "nxdn96"])
            modes = ["nfm", "am", "usb", "lsb", "wfm", "p25", "dmr", "nxdn", "nxdn96"]
            mode.set_selected(modes.index(entry.get("mode", "nfm")) if entry.get("mode") in modes else 0)
            row.append(mode)
            refs["mode"] = mode

            name = Gtk.Entry()
            name.set_hexpand(True)
            name.set_text(entry.get("name") or "")
            name.set_placeholder_text("назва")
            row.append(name)
            refs["name"] = name

            delete = Gtk.Button(label="✕")
            delete.connect("clicked", self._on_delete, index)
            row.append(delete)

            self.rows.append(refs)
            self.box.append(row)

    def _on_kind(self, dropdown, _param, index: int) -> None:
        self._collect()
        self.entries[index]["kind"] = "freq" if dropdown.get_selected() == 0 else "range"
        self.rebuild()

    def _on_delete(self, _button, index: int) -> None:
        self._collect()
        del self.entries[index]
        self.rebuild()

    def add_freq(self) -> None:
        self._collect()
        self.entries.append({"kind": "freq", "freq": 145_500_000, "mode": "nfm"})
        self.rebuild()

    def add_range(self) -> None:
        self._collect()
        self.entries.append({"kind": "range", "start": 144_000_000, "end": 146_000_000,
                             "step": 12_500, "mode": "nfm"})
        self.rebuild()

    def _collect(self) -> None:
        for entry, row in zip(self.entries, self.rows):
            entry["enabled"] = row["enabled"].get_active()
            entry["mode"] = ["nfm", "am", "usb", "lsb", "wfm", "p25", "dmr", "nxdn", "nxdn96"][row["mode"].get_selected()]
            entry["name"] = row["name"].get_text().strip() or None
            if entry.get("kind") == "freq" and "freq" in row:
                entry["freq"] = int(float(row["freq"].get_text() or 0) * 1e6)
            elif entry.get("kind") == "range" and "start" in row:
                entry["start"] = int(float(row["start"].get_text() or 0) * 1e6)
                entry["end"] = int(float(row["end"].get_text() or 0) * 1e6)
                entry["step"] = max(1000, int(float(row["step"].get_text() or 12.5) * 1000))

    def collect(self) -> list[dict]:
        self._collect()
        return [dict(entry) for entry in self.entries]


# ---------------------------------------------------------------------------
# application window
# ---------------------------------------------------------------------------
class Window(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application) -> None:
        super().__init__(application=app, title="SDR Scan")
        try:
            self.set_icon_name("sdrscan")
        except Exception:
            pass
        self.set_default_size(900, 720)

        self.player = Player()
        settings = load_client_settings()

        old_index = REC_DIR / "index.json"
        new_index = DATA_DIR / "index.json"
        if not new_index.exists() and old_index.exists():
            try:
                old_index.replace(new_index)
            except Exception:
                pass

        self.store = LocalStore(
            DATA_DIR / "index.json",
            Path(settings.get("recordings_dir") or REC_DIR),
        )
        self.backend = Backend(self._incoming)
        self.connected = False
        self.live = False
        self.profile: dict = {"name": "default", "entries": []}
        self.signals: list[dict] = []

        self.writer: WavWriter | None = None
        self.writer_path: Path | None = None
        self.writer_info: dict | None = None
        self.writer_lock = threading.Lock()

        self._update_info: dict | None = None
        self._build()

        self.connect("notify::is-active", self._on_active)
        threading.Thread(target=self._check_updates, args=(True,), daemon=True).start()

    def _on_active(self, *args) -> None:
        if self.is_active():
            self._refresh_local()

    # -- updates -------------------------------------------------------
    def _on_update_clicked(self, *args) -> None:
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
            except Exception:
                pass
            if not silent:
                self._status(
                    f"Доступна версія {info['version']} (у вас {APP_VERSION}) — "
                    "натисніть «Оновлення», щоб завантажити"
                )
        elif not silent:
            self._status(
                f"У вас остання версія ({APP_VERSION}) або не вдалося зв'язатися з GitHub"
            )
        return False

    def _open_url(self, url: str) -> None:
        if not url:
            return
        try:
            launcher = Gtk.UriLauncher.new(url)
            launcher.launch(self, None, None)
        except Exception:
            try:
                Gio.AppInfo.launch_default_for_uri(url, None)
            except Exception:
                pass

    # -- UI ------------------------------------------------------------
    def _build(self) -> None:
        header = Gtk.HeaderBar()
        header.set_title_widget(Gtk.Label(label="SDR Scan"))

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        top.set_margin_top(8)
        top.set_margin_start(10)
        top.set_margin_end(10)

        settings = load_client_settings()

        self.host_entry = Gtk.Entry()
        self.host_entry.set_hexpand(True)
        self.host_entry.set_text(str(settings.get("host", "127.0.0.1")))
        self.host_entry.connect("activate", lambda *_: self._on_connect())

        self.port_entry = Gtk.Entry()
        self.port_entry.set_width_chars(6)
        self.port_entry.set_text(str(settings.get("port", 47391)))
        self.port_entry.connect("activate", lambda *_: self._on_connect())

        self.connect_button = Gtk.Button(label="Підключитись")
        self.connect_button.connect("clicked", lambda *_: self._on_connect())
        self.conn_label = Gtk.Label(label="offline")
        self.conn_label.add_css_class("muted")

        self.update_button = Gtk.Button(label="⟳ Оновлення")
        self.update_button.set_tooltip_text("Перевірити, чи є нова версія SDR Scan на GitHub")
        self.update_button.connect("clicked", self._on_update_clicked)

        top.append(Gtk.Label(label="Сервер"))
        top.append(self.host_entry)
        top.append(Gtk.Label(label="Порт"))
        top.append(self.port_entry)
        top.append(self.connect_button)
        top.append(self.conn_label)
        top.append(self.update_button)

        self.notebook = Gtk.Notebook()
        self.notebook.set_vexpand(True)
        self.notebook.append_page(self._build_scanner(), Gtk.Label(label="Сканер"))
        self.notebook.append_page(self._build_profile(), Gtk.Label(label="Профіль"))
        self.notebook.append_page(self._build_recordings(), Gtk.Label(label="Записи"))

        self.status_label = Gtk.Label(label="Готово")
        self.status_label.add_css_class("muted")
        self.status_label.set_margin_start(10)
        self.status_label.set_margin_bottom(6)

        root.append(top)
        root.append(self.notebook)
        root.append(self.status_label)

        self.set_titlebar(header)
        self.set_child(root)

    def _build_scanner(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_start(10)
        box.set_margin_end(10)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.state_label = Gtk.Label(label="idle")
        self.state_label.add_css_class("state")
        self.freq_label = Gtk.Label(label="—")
        self.freq_label.add_css_class("big")
        self.mode_label = Gtk.Label(label="")
        self.mode_label.add_css_class("muted")
        row.append(self.state_label)
        row.append(self.freq_label)
        row.append(self.mode_label)

        self.rssi_label = Gtk.Label(label="RSSI —")
        self.rssi_label.add_css_class("muted")
        self.snr_label = Gtk.Label(label="SNR —")
        self.snr_label.add_css_class("muted")

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        start = Gtk.Button(label="▶ Сканувати")
        start.connect("clicked", lambda *_: self.backend.send({"type": "start"}))
        stop = Gtk.Button(label="■ Стоп")
        stop.connect("clicked", lambda *_: self.backend.send({"type": "stop"}))
        self.live_button = Gtk.Button(label="🔇 Live")
        self.live_button.connect("clicked", lambda *_: self._toggle_live())
        buttons.append(start)
        buttons.append(stop)
        buttons.append(self.live_button)

        tune_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.tune_entry = Gtk.Entry()
        self.tune_entry.set_width_chars(10)
        self.tune_entry.set_text("145.500")
        self.tune_mode = Gtk.DropDown.new_from_strings(["nfm", "am", "usb", "lsb", "wfm", "p25", "dmr", "nxdn", "nxdn96"])
        tune_button = Gtk.Button(label="Налаштувати")
        tune_button.connect("clicked", lambda *_: self._on_tune())
        tune_row.append(Gtk.Label(label="Ручна частота"))
        tune_row.append(self.tune_entry)
        tune_row.append(Gtk.Label(label="MHz"))
        tune_row.append(self.tune_mode)
        tune_row.append(tune_button)

        self.signals_list = Gtk.ListBox()
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_child(self.signals_list)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        play = Gtk.Button(label="▶ Відтворити")
        play.connect("clicked", lambda *_: self._play_server_selected())
        save = Gtk.Button(label="⬇ Зберегти")
        save.connect("clicked", lambda *_: self._save_server_selected())
        actions.append(play)
        actions.append(save)

        box.append(row)
        box.append(self.rssi_label)
        box.append(self.snr_label)
        box.append(buttons)
        box.append(tune_row)
        box.append(Gtk.Label(label="Останні сигнали", xalign=0))
        box.append(scroller)
        box.append(actions)
        return box

    def _build_profile(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_start(10)
        box.set_margin_end(10)

        add_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        add_freq = Gtk.Button(label="＋ Частота")
        add_freq.connect("clicked", lambda *_: self.editor.add_freq())
        add_range = Gtk.Button(label="＋ Діапазон")
        add_range.connect("clicked", lambda *_: self.editor.add_range())
        add_row.append(add_freq)
        add_row.append(add_range)

        self.editor = ProfileEditor()
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_child(self.editor.box)

        params = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.squelch_entry = Gtk.Entry(); self.squelch_entry.set_text("6")
        self.min_entry = Gtk.Entry(); self.min_entry.set_text("400")
        self.hang_entry = Gtk.Entry(); self.hang_entry.set_text("1200")
        params.append(Gtk.Label(label="Поріг, дБ"))
        params.append(self.squelch_entry)
        params.append(Gtk.Label(label="Мін. сигнал, мс"))
        params.append(self.min_entry)
        params.append(Gtk.Label(label="Утримання, мс"))
        params.append(self.hang_entry)

        apply_button = Gtk.Button(label="Застосувати профіль")
        apply_button.connect("clicked", lambda *_: self._apply_profile())

        box.append(add_row)
        box.append(scroller)
        box.append(params)
        box.append(apply_button)
        return box

    def _build_recordings(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_start(10)
        box.set_margin_end(10)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        sync = Gtk.Button(label="⟳ Синхронізувати з сервером")
        sync.connect("clicked", lambda *_: self._sync())
        choose = Gtk.Button(label="📂 Тека записів…")
        choose.connect("clicked", lambda *_: self._choose_folder())
        self.sync_label = Gtk.Label(label="")
        self.sync_label.add_css_class("muted")
        top.append(sync)
        top.append(choose)
        top.append(self.sync_label)

        self.delete_after_check = Gtk.CheckButton(
            label="Видаляти з сервера після синхронізації (вимкнено за замовчуванням)"
        )
        self.delete_after_check.set_active(
            bool(load_client_settings().get("delete_after_sync", False))
        )
        self.delete_after_check.connect("toggled", self._on_delete_after_toggled)
        box_top = box
        box_top.append(self.delete_after_check)

        columns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        columns.set_vexpand(True)

        server_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        server_box.set_hexpand(True)
        server_box.append(Gtk.Label(label="З сервера", xalign=0))
        self.server_list = Gtk.ListBox()
        server_scroller = Gtk.ScrolledWindow()
        server_scroller.set_vexpand(True)
        server_scroller.set_child(self.server_list)
        server_box.append(server_scroller)

        local_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        local_box.set_hexpand(True)
        local_box.append(Gtk.Label(label="Локально", xalign=0))
        self.local_list = Gtk.ListBox()
        local_scroller = Gtk.ScrolledWindow()
        local_scroller.set_vexpand(True)
        local_scroller.set_child(self.local_list)
        local_box.append(local_scroller)

        local_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        play = Gtk.Button(label="▶")
        play.connect("clicked", lambda *_: self._play_local_selected())
        folder = Gtk.Button(label="📂")
        folder.connect("clicked", lambda *_: os.system(f'xdg-open "{self.store.dir}" &'))
        delete = Gtk.Button(label="✕")
        delete.connect("clicked", lambda *_: self._delete_local_selected())
        clear = Gtk.Button(label="🗑")
        clear.connect("clicked", lambda *_: self._clear_local())
        local_buttons.append(play)
        local_buttons.append(folder)
        local_buttons.append(delete)
        local_buttons.append(clear)
        local_box.append(local_buttons)

        columns.append(server_box)
        columns.append(local_box)

        box.append(top)
        box.append(columns)
        return box

    # -- networking ------------------------------------------------------
    def _incoming(self, message: dict) -> None:
        GLib.idle_add(self._dispatch, message)

    def _dispatch(self, message: dict) -> bool:
        kind = message.get("type")

        if kind == "hello":
            self.connected = True
            self._set_connected(True)
            self.profile = message.get("profile", self.profile)
            self.editor.set_entries(self.profile.get("entries", []))
            self._apply_state(message.get("state", {}))
            self._status("підключено")
            threading.Thread(target=self._sync, daemon=True).start()
        elif kind == "state":
            self._apply_state(message)
        elif kind == "profile":
            self.profile = message.get("profile", self.profile)
            self.editor.set_entries(self.profile.get("entries", []))
            self._status("профіль застосовано")
        elif kind == "signal_start":
            self._begin_recording(message.get("recording", {}))
            self._upsert_signal(message.get("recording", {}))
        elif kind == "signal_end":
            self._finish_recording(message.get("recording", {}), partial=False)
            self._upsert_signal(message.get("recording", {}))
        elif kind == "signal_discard":
            self._discard_recording(message.get("rec_id", ""))
        elif kind == "_audio":
            self._on_audio(message.get("rec_id", ""), message.get("data", b""))
        elif kind == "_error":
            self._set_connected(False)
            self._status("помилка: " + message.get("message", ""))
        elif kind == "_closed":
            self._set_connected(False)
            self._finish_recording(None, partial=True)
        elif kind in ("error", "warn"):
            self._status(message.get("message", kind))
        return False

    def _set_connected(self, connected: bool) -> None:
        self.connected = connected
        self.conn_label.set_text("online" if connected else "offline")
        self.conn_label.set_css_classes(["muted"] if not connected else [])
        self.connect_button.set_label("Відключитись" if connected else "Підключитись")

    def _status(self, text: str) -> None:
        self.status_label.set_text(text)

    def _on_connect(self) -> None:
        if self.connected:
            self.backend.disconnect()
            self._set_connected(False)
            return

        host = self.host_entry.get_text().strip()
        if not host:
            self._status("вкажіть IP або ім'я сервера")
            return

        try:
            port = int(self.port_entry.get_text().strip())
        except ValueError:
            self._status("некоректний порт")
            return

        if not 0 < port < 65536:
            self._status("некоректний порт")
            return

        save_client_settings({"host": host, "port": port})
        self._status("підключення…")
        self.backend.connect(f"http://{host}:{port}")

    def _on_tune(self) -> None:
        try:
            hz = int(float(self.tune_entry.get_text()) * 1e6)
        except ValueError:
            return
        mode = ["nfm", "am", "usb", "lsb", "wfm", "p25", "dmr", "nxdn", "nxdn96"][self.tune_mode.get_selected()]
        self.backend.send({"type": "tune", "freq": hz, "mode": mode})

    def _apply_profile(self) -> None:
        payload = {
            "type": "profile",
            "profile": {
                "name": "default",
                "entries": self.editor.collect(),
                "squelch_db": float(self.squelch_entry.get_text() or 6),
                "min_signal_ms": int(self.min_entry.get_text() or 400),
                "hang_ms": int(self.hang_entry.get_text() or 1200),
                "settle_ms": 60,
                "measure_ms": 80,
            },
        }
        self.backend.send(payload)
        self._status("профіль надіслано")

    # -- state -----------------------------------------------------------
    def _apply_state(self, state: dict) -> None:
        if not state:
            return
        name = state.get("state", "idle")
        self.state_label.set_text(name)
        self.state_label.set_css_classes(["state", name])
        freq = state.get("freq", 0) or 0
        self.freq_label.set_text(f"{freq / 1e6:.4f} MHz" if freq else "—")
        self.mode_label.set_text(str(state.get("mode", "")).upper())
        self.rssi_label.set_text(f"RSSI {state.get('rssi', 0):.1f} dB")
        self.snr_label.set_text(f"SNR {state.get('snr', 0):.1f} dB")

    # -- recording -------------------------------------------------------
    def _begin_recording(self, info: dict) -> None:
        with self.writer_lock:
            if self.writer is not None:
                self.writer.close()
            try:
                path = self.store.new_path(
                    info.get("started_at", ""), info.get("freq", 0), info.get("name")
                )
                self.writer = WavWriter(path)
                self.writer_path = path
                self.writer_info = info
            except Exception as exc:  # noqa: BLE001
                self.writer = None
                self.writer_path = None
                self._status(f"запис: {exc}")

    def _on_audio(self, rec_id: str, pcm: bytes) -> None:
        with self.writer_lock:
            if self.writer is not None and self.writer_info and self.writer_info.get("id") == rec_id:
                self.writer.write(pcm)
        if self.live:
            self.player.push(pcm)

    def _finish_recording(self, info: dict | None, partial: bool) -> None:
        entry = None
        with self.writer_lock:
            writer = self.writer
            if writer is None:
                return
            current = info or self.writer_info
            path = self.writer_path
            writer.close()
            self.writer = None
            self.writer_path = None
            self.writer_info = None
            if not current:
                return
            if path is None:
                item = self.store.find(current["id"])
                path = Path(item["path"]) if item and item.get("path") else None
            if path is None or not path.exists():
                return
            size = path.stat().st_size
            if size <= 44:
                path.unlink(missing_ok=True)
                return
            entry = {
                "id": current["id"],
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
            self._refresh_local()

    def _discard_recording(self, rec_id: str) -> None:
        path = None
        with self.writer_lock:
            if self.writer_info and self.writer_info.get("id") == rec_id:
                if self.writer:
                    self.writer.close()
                path = self.writer_path
                self.writer = None
                self.writer_path = None
                self.writer_info = None
        if path:
            path.unlink(missing_ok=True)

    # -- lists -----------------------------------------------------------
    def _upsert_signal(self, rec: dict) -> None:
        self.signals = [r for r in self.signals if r.get("id") != rec.get("id")]
        self.signals.insert(0, rec)
        self.signals = self.signals[:100]
        self._refresh_signals()

    def _refresh_signals(self) -> None:
        self.server_list.remove_all()
        for rec in self.signals:
            row = Gtk.ListBoxRow()
            row.set_child(Gtk.Label(label=_display(rec), xalign=0))
            self.server_list.append(row)

    def _refresh_local(self) -> None:
        self.store.reconcile()
        self.local_list.remove_all()
        for rec in self.store.all():
            row = Gtk.ListBoxRow()
            row.set_child(Gtk.Label(label=_display(rec, f"   {rec.get('source')}"), xalign=0))
            self.local_list.append(row)

    def _selected(self, listbox: Gtk.ListBox) -> int:
        row = listbox.get_selected_row()
        return row.get_index() if row is not None else -1

    def _play_server_selected(self) -> None:
        index = self._selected(self.server_list)
        if 0 <= index < len(self.signals):
            rec = self.signals[index]
            self._play_url(f"{self.backend.url}/api/recordings/{rec['id']}/audio")

    def _save_server_selected(self) -> None:
        index = self._selected(self.server_list)
        if not (0 <= index < len(self.signals)):
            return
        rec = self.signals[index]
        try:
            data = self.backend.download(rec["id"])
            target = Path.home() / f"{rec['id']}.wav"
            target.write_bytes(data)
            self._status(f"збережено: {target}")
        except Exception as exc:  # noqa: BLE001
            self._status(f"помилка: {exc}")

    def _play_local_selected(self) -> None:
        index = self._selected(self.local_list)
        items = self.store.all()
        if 0 <= index < len(items):
            path = items[index].get("path")
            if path:
                self.player.play_file(path)

    def _delete_local_selected(self) -> None:
        index = self._selected(self.local_list)
        items = self.store.all()
        if 0 <= index < len(items):
            self.store.delete(items[index]["id"])
            self._refresh_local()

    def _clear_local(self) -> None:
        items = self.store.all()
        if not items:
            self._status("локальних записів немає")
            return

        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.YES_NO,
            text=f"Видалити всі локальні записи ({len(items)})?",
        )

        def on_response(dialog_window, response):
            if response == Gtk.ResponseType.YES:
                self.store.clear_all()
                self._refresh_local()
                self._status("локальні записи очищено")
            dialog_window.destroy()

        dialog.connect("response", on_response)
        dialog.present()

    def _play_url(self, url: str) -> None:
        def download_and_play() -> None:
            try:
                data = urllib.request.urlopen(url, timeout=30).read()
                path = Path("/tmp") / f"{abs(hash(url))}.wav"
                path.write_bytes(data)
                GLib.idle_add(lambda: (self.player.play_file(str(path)), False)[1])
            except Exception as exc:  # noqa: BLE001
                GLib.idle_add(lambda: (self._status(f"помилка: {exc}"), False)[1])

        threading.Thread(target=download_and_play, daemon=True).start()

    # -- sync ------------------------------------------------------------
    def _on_delete_after_toggled(self, check: Gtk.CheckButton) -> None:
        settings = load_client_settings()
        settings["delete_after_sync"] = bool(check.get_active())
        save_client_settings(settings)

    def _choose_folder(self) -> None:
        dialog = Gtk.FileChooserDialog(
            title="Тека для записів",
            transient_for=self,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        dialog.add_button("Скасувати", Gtk.ResponseType.CANCEL)
        dialog.add_button("Вибрати", Gtk.ResponseType.ACCEPT)
        try:
            dialog.set_current_folder(Gio.File.new_for_path(str(self.store.dir)))
        except Exception:
            pass

        def on_response(dialog_window, response):
            if response == Gtk.ResponseType.ACCEPT:
                selected = dialog_window.get_file()
                if selected is not None and selected.get_path():
                    path = Path(selected.get_path())
                    self.store.change_directory(path)
                    settings = load_client_settings()
                    settings["recordings_dir"] = str(path)
                    save_client_settings(settings)
                    self._refresh_local()
                    self._status(f"Тека записів: {path}")
            dialog_window.destroy()

        dialog.connect("response", on_response)
        dialog.present()

    def _sync(self) -> None:
        try:
            delete_after = bool(load_client_settings().get("delete_after_sync", False))
            items = self.backend.fetch_recordings(0)
            GLib.idle_add(lambda: (self._set_signals(items), False)[1])
            added = 0
            for rec in items:
                if not self.store.has(rec["id"]):
                    data = self.backend.download(rec["id"])
                    path = self.store.new_path(
                        rec.get("started_at", ""), rec.get("freq", 0), rec.get("name")
                    )
                    path.write_bytes(data)
                    self.store.add({
                        "id": rec["id"],
                        "freq": rec.get("freq", 0),
                        "mode": rec.get("mode", "nfm"),
                        "name": rec.get("name"),
                        "started_at": rec.get("started_at", ""),
                        "duration_ms": rec.get("duration_ms", 0),
                        "source": "server",
                        "path": str(path),
                    })
                    added += 1

                # delete on the server only if the user enabled it
                if delete_after:
                    try:
                        self.backend.delete_recording(rec["id"])
                    except Exception:
                        pass
            GLib.idle_add(lambda: (self._refresh_local(), self._status(f"синхронізовано: {added}"), False)[2])
        except Exception as exc:  # noqa: BLE001
            GLib.idle_add(lambda: (self._status(f"синхронізація: {exc}"), False)[1])

    def _set_signals(self, items: list[dict]) -> None:
        self.signals = items
        self._refresh_signals()

    # -- live ------------------------------------------------------------
    def _toggle_live(self) -> None:
        self.live = not self.live
        self.live_button.set_label("🔊 Live" if self.live else "🔇 Live")
        if not self.live:
            self.player.stop()


class Application(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID)
        self.window: Window | None = None

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        Gst.init(None)
        settings = Gtk.Settings.get_default()
        if settings is not None:
            settings.set_property("gtk-application-prefer-dark-theme", True)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS.encode("utf-8"))
        Gtk.StyleContext.add_provider_for_display(
            Gtk.Widget.get_display(Gtk.Window()), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    def do_activate(self) -> None:
        if self.window is None:
            self.window = Window(self)
        self.window.present()


if __name__ == "__main__":
    raise SystemExit(Application().run(None))
