#!/usr/bin/env python3
"""SDR Scan - native GTK4 client for Linux.

Networking runs in a background asyncio thread; every message is marshalled
to the GTK main loop with GLib.idle_add.  Audio playback uses GStreamer and a
plain appsrc pipeline fed with the PCM16 stream from the server.
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import struct
import threading
import urllib.request
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gst", "1.0")

from gi.repository import Gio, GLib, Gst, Gtk  # noqa: E402

import websockets  # noqa: E402

try:
    from .span_menu import SPAN_OPTIONS, build_span_options
except ImportError:
    from span_menu import SPAN_OPTIONS, build_span_options

APP_ID = "org.sdrscan.Client"
APP_VERSION = "0.2.5a"
UPDATE_REPO = "freebsdmax/SDRScan"
UPDATE_ASSET = "sdrscan-client-linux.tar.gz"


def _parse_version(text: str) -> list[int]:
    """Compare versions such as 0.2.5 and 0.2.5a (beta suffix sorts higher)."""
    raw = str(text or "").strip().lstrip("vV")
    core = raw.split("-", 1)[0].split("+", 1)[0]
    parts = core.split(".")
    suffix = ""
    if "-" in raw:
        suffix = raw.split("-", 1)[1].split("+", 1)[0]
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
            rank = 0
            for ch in suffix:
                if ch.isalpha():
                    rank = min(99, ord(ch.lower()) - ord("a") + 1)
                    break
                if ch.isdigit():
                    rank = min(99, int(ch))
                    break
            out.append(rank)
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

# Spectrum / waterfall constants (same visual scale as the Windows client).
WF_W = 240
WF_H = 160
SPEC_MODES = ["nfm", "am", "usb", "lsb", "wfm", "p25", "dmr", "nxdn", "nxdn96"]
FFT_OPTIONS = [256, 512, 1024, 2048]
AVG_OPTIONS = [1, 2, 3, 4, 6, 8, 10, 12]


def _build_palette() -> list[tuple[int, int, int]]:
    stops = [
        (0, (6, 10, 26)), (55, (14, 44, 116)), (105, (0, 132, 205)),
        (150, (30, 200, 160)), (190, (240, 220, 60)), (225, (255, 112, 22)),
        (248, (255, 255, 255)), (255, (255, 255, 255)),
    ]
    out = []
    for v in range(256):
        i = 1
        while i < len(stops) - 1 and stops[i][0] < v:
            i += 1
        pa, ca = stops[i - 1]
        pb, cb = stops[i]
        span = max(1, pb - pa)
        t = min(1.0, max(0.0, (v - pa) / span))
        out.append(tuple(int(round(ca[k] + (cb[k] - ca[k]) * t)) for k in range(3)))
    return out


PALETTE = _build_palette()

CSS = """
.title { font-size: 18px; font-weight: bold; }
.big { font-size: 22px; font-weight: bold; }
.muted { color: #8b98a5; }
.accent { color: #39d98a; }
.state { padding: 2px 8px; border-radius: 8px; background: #1b2532; }
.state.recording { background: #ffb020; color: #04110a; }
.state.scanning { color: #39d98a; }
.error { color: #ff5d5d; }
.ticks { font-size: 8px; color: #8b98a5; }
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
            "appsrc name=src is-live=true format=time "
            "caps=audio/x-raw,format=S16LE,layout=interleaved,rate=16000,channels=1 ! "
            "audioconvert ! audioresample ! queue ! autoaudiosink"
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
        # PCM16LE mono at 16 kHz: 2 bytes per sample => 32000 bytes per second.
        buffer.duration = len(pcm) * (Gst.SECOND // 32000)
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
    RECONNECT_DELAY = 5.0
    CONNECT_TIMEOUT = 5.0
    KEEPALIVE_INTERVAL = 10.0
    KEEPALIVE_TIMEOUT = 5.0

    def __init__(self, dispatch) -> None:
        self.dispatch = dispatch          # callable(dict) -> None, any thread
        self.loop: asyncio.AbstractEventLoop | None = None
        self.ws = None
        self.url = ""
        self.pending_rec_id = ""
        self._generation = 0
        self._manual_disconnect = False
        self._lock = threading.Lock()

    def connect(self, url: str) -> None:
        normalized = url if url.startswith("http") else "http://" + url
        normalized = normalized.rstrip("/")
        with self._lock:
            self._manual_disconnect = False
            self._generation += 1
            generation = self._generation
            old_ws, old_loop = self.ws, self.loop
            self.ws = None
            self.url = normalized
        if old_loop is not None and old_ws is not None:
            try:
                asyncio.run_coroutine_threadsafe(old_ws.close(), old_loop)
            except Exception:
                pass
        threading.Thread(
            target=self._run, args=(generation, normalized), daemon=True
        ).start()

    def disconnect(self) -> None:
        with self._lock:
            self._manual_disconnect = True
            self._generation += 1
            ws, loop = self.ws, self.loop
            self.ws = None
        if loop is not None and ws is not None:
            try:
                asyncio.run_coroutine_threadsafe(ws.close(), loop)
            except Exception:
                pass

    def _active(self, generation: int) -> bool:
        with self._lock:
            return generation == self._generation and not self._manual_disconnect

    def _emit(self, generation: int, message: dict) -> None:
        if self._active(generation):
            self.dispatch(message)

    def _run(self, generation: int, url: str) -> None:
        try:
            asyncio.run(self._main(generation, url))
        except Exception:
            pass

    async def _main(self, generation: int, url: str) -> None:
        loop = asyncio.get_running_loop()
        with self._lock:
            if generation != self._generation or self._manual_disconnect:
                return
            self.loop = loop
        ws_url = url.replace("https://", "wss://").replace("http://", "ws://") + "/ws"
        while self._active(generation):
            ws = None
            failure = ""
            try:
                async with websockets.connect(
                    ws_url,
                    ping_interval=self.KEEPALIVE_INTERVAL,
                    ping_timeout=self.KEEPALIVE_TIMEOUT,
                    open_timeout=self.CONNECT_TIMEOUT,
                ) as ws:
                    if not self._active(generation):
                        break
                    with self._lock:
                        if generation == self._generation and not self._manual_disconnect:
                            self.ws = ws
                    async for raw in ws:
                        if not self._active(generation):
                            break
                        if isinstance(raw, bytes):
                            self.dispatch({
                                "type": "_audio",
                                "rec_id": self.pending_rec_id,
                                "data": raw,
                            })
                            continue
                        try:
                            message = json.loads(raw)
                        except json.JSONDecodeError:
                            continue
                        if message.get("type") == "audio":
                            self.pending_rec_id = message.get("rec_id", "")
                        self.dispatch(message)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                failure = str(exc) or exc.__class__.__name__
            finally:
                with self._lock:
                    if self.ws is ws:
                        self.ws = None
            if not self._active(generation):
                break
            if ws is not None:
                self.dispatch({"type": "_closed"})
            if failure:
                self._emit(generation, {"type": "_error", "message": failure})
            self._emit(generation, {"type": "_reconnecting"})
            await asyncio.sleep(self.RECONNECT_DELAY)

    def send(self, payload: dict) -> None:
        with self._lock:
            loop, ws = self.loop, self.ws
        if loop is not None and ws is not None:
            try:
                asyncio.run_coroutine_threadsafe(ws.send(json.dumps(payload)), loop)
            except Exception:
                pass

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
                row.append(Gtk.Label(label="кГц"))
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
        self.profile: dict = {"name": "default", "entries": [], "squelch_db": 8.5}
        self.signals: list[dict] = []

        # spectrum / waterfall state
        self._spec: dict | None = None
        self._wf_rows: deque[bytes] = deque(maxlen=WF_H)
        self._fft = 1024
        self._span = 2400000
        self._avg = 8
        self._flatten = True
        self._contrast = 2.3428571428571434
        self._offset = 0.2857142857142859
        self._zoom = 1.0
        self._squelch = 8.5
        self._gain: float | None = None
        self._gain_timer = 0
        self._syncing_ui = False
        self._span_syncing = False
        self._hello_device: dict = {}
        self._state_devices: list[dict] = []
        self._state_span_choices: list[dict] = []
        self._state_sample_rate = 0
        self._multi_overlap_percent = 25.0
        self._connected_devices = 0
        self._span_options: list[dict] = []
        self._span_topology_key = ""
        self._status_error = False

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
        self.notebook.append_page(self._build_spectrum(), Gtk.Label(label="Спектр"))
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
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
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

        self.rssi_label = Gtk.Label(label="Сила сигналу: —", xalign=0)
        self.rssi_label.add_css_class("accent")
        self.rssi_bar = Gtk.ProgressBar()
        self.rssi_bar.set_hexpand(True)
        self.rssi_bar.set_valign(Gtk.Align.CENTER)
        ticks = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        ticks.set_homogeneous(True)
        for label in ["-120 dB", "-100", "-80", "-60", "-40", "-20", "0 dB"]:
            tick = Gtk.Label(label=label)
            tick.add_css_class("ticks")
            ticks.append(tick)

        self.snr_label = Gtk.Label(label="SNR: —", xalign=0)
        self.snr_bar = Gtk.ProgressBar()
        self.snr_bar.set_hexpand(True)
        self.snr_bar.set_valign(Gtk.Align.CENTER)
        snr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.snr_label.set_size_request(96, -1)
        snr_row.append(self.snr_label)
        snr_row.append(self.snr_bar)

        self.decoder_label = Gtk.Label(label="", xalign=0)
        self.decoder_label.add_css_class("muted")
        self.decoder_label.set_wrap(True)
        self.decoder_label.set_visible(False)

        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        start = Gtk.Button(label="▶ Сканувати")
        start.connect("clicked", lambda *_: self.backend.send({"type": "start"}))
        stop = Gtk.Button(label="■ Стоп")
        stop.connect("clicked", lambda *_: self.backend.send({"type": "stop"}))
        self.live_button = Gtk.Button(label="🔇 Live")
        self.live_button.connect("clicked", lambda *_: self._toggle_live())
        self.tune_entry = Gtk.Entry()
        self.tune_entry.set_width_chars(9)
        self.tune_entry.set_text("103.8856")
        self.tune_mode = Gtk.DropDown.new_from_strings(SPEC_MODES)
        self.tune_mode.set_selected(4)  # wfm
        tune_button = Gtk.Button(label="Налаштувати")
        tune_button.connect("clicked", lambda *_: self._on_tune())
        controls.append(start)
        controls.append(stop)
        controls.append(self.live_button)
        controls.append(Gtk.Label(label="Частота"))
        controls.append(self.tune_entry)
        controls.append(Gtk.Label(label="MHz"))
        controls.append(self.tune_mode)
        controls.append(tune_button)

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
        box.append(self.rssi_bar)
        box.append(ticks)
        box.append(snr_row)
        box.append(self.decoder_label)
        box.append(controls)
        box.append(Gtk.Label(label="Останні сигнали", xalign=0))
        box.append(scroller)
        box.append(actions)
        return box

    # ---------------------------------------------------------- spectrum
    def _build_spectrum(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        box.set_margin_top(10)
        box.set_margin_start(10)
        box.set_margin_end(10)

        self.spec_info = Gtk.Label(label="Спектр · очікування даних…", xalign=0)
        self.spec_info.add_css_class("muted")
        self.spec_signal = Gtk.Label(
            label="Сигнал: — · SNR — · Поріг SNR: 8.5 дБ", xalign=0
        )
        self.spec_signal.add_css_class("accent")

        self.spec_area = Gtk.DrawingArea()
        self.spec_area.set_vexpand(True)
        self.spec_area.set_size_request(-1, 320)
        self.spec_area.set_draw_func(self._draw_spectrum)
        self.spec_area.set_hexpand(True)

        row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.fft_btn = Gtk.Button(label=f"FFT: {self._fft}")
        self.fft_btn.connect("clicked", lambda *_: self._cycle_option("fft"))
        self.span_dropdown = Gtk.DropDown.new_from_strings(["Огляд: —"])
        self.span_dropdown.set_hexpand(True)
        self.span_dropdown.set_tooltip_text(
            "Ширина панорами: для одного приймача — частота дискретизації, "
            "для двох і більше — перекриття 0/10/25/50 %"
        )
        self.span_dropdown.connect("notify::selected", self._on_span_selected)
        self.avg_btn = Gtk.Button(label=f"Усередн.: {self._avg}")
        self.avg_btn.connect("clicked", lambda *_: self._cycle_option("avg"))
        self.flatten_check = Gtk.CheckButton(label="Рівний шум")
        self.flatten_check.set_active(self._flatten)
        self.flatten_check.connect("toggled", self._on_flatten_toggled)
        row1.append(self.fft_btn)
        row1.append(self.span_dropdown)
        row1.append(self.avg_btn)
        row1.append(self.flatten_check)

        def add_scalar(parent: Gtk.Box, name: str, label: str, lo: float, hi: float,
                       step: float, value: float, digits: int):
            wrap = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            wrap.append(Gtk.Label(label=label))
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, step)
            scale.set_value(value)
            scale.set_size_request(110, -1)
            scale.set_digits(digits)
            scale.set_draw_value(False)
            val_label = Gtk.Label(label="")
            val_label.set_size_request(46, -1)
            scale.connect("value-changed", self._on_spec_scale_changed)
            wrap.append(scale)
            wrap.append(val_label)
            parent.append(wrap)
            setattr(self, name + "_scale", scale)
            setattr(self, name + "_value", val_label)

        row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        add_scalar(row2, "contrast", "Контраст", 0.5, 4.0, 0.05, self._contrast, 2)
        add_scalar(row2, "offset", "Зсув", -0.5, 0.9, 0.02, self._offset, 2)
        add_scalar(row2, "zoom", "Зум", 1.0, 8.0, 0.1, self._zoom, 2)

        row3 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        add_scalar(row3, "gain", "RF gain", 0.0, 50.0, 0.5, 0.0, 1)
        self.rf_auto_button = Gtk.Button(label="Авто")
        self.rf_auto_button.connect("clicked", lambda *_: self._rf_gain_auto())
        row3.append(self.rf_auto_button)
        auto_btn = Gtk.Button(label="Авто вигляд")
        auto_btn.connect("clicked", lambda *_: self._display_auto())
        reset_btn = Gtk.Button(label="Скинути")
        reset_btn.connect("clicked", lambda *_: self._display_reset())
        row3.append(auto_btn)
        row3.append(reset_btn)

        row4 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.threshold_label = Gtk.Label(label="Поріг SNR: 8.5 дБ")
        minus = Gtk.Button(label="−0.5 дБ")
        minus.connect("clicked", lambda *_: self._threshold_step(-0.5))
        plus = Gtk.Button(label="+0.5 дБ")
        plus.connect("clicked", lambda *_: self._threshold_step(0.5))
        row4.append(self.threshold_label)
        row4.append(minus)
        row4.append(plus)
        hint = Gtk.Label(label="Шкала −10…+30 дБ над шумом; 0 дБ = шумова доріжка", xalign=0)
        hint.add_css_class("muted")
        row4.append(hint)

        box.append(self.spec_info)
        box.append(self.spec_signal)
        box.append(self.spec_area)
        box.append(row1)
        box.append(row2)
        box.append(row3)
        box.append(row4)
        self._refresh_spectrum_labels()
        return box

    def _span_label(self) -> str:
        span = self._span
        if span % 1_000_000 == 0:
            return f"{span // 1_000_000}М"
        return f"{span // 1000}к"

    def _refresh_spectrum_labels(self):
        if not hasattr(self, "spec_signal"):
            return
        self.contrast_value.set_text(f"{self._contrast:.2f}")
        self.offset_value.set_text(f"{self._offset:+.2f}")
        self.zoom_value.set_text(f"×{self._zoom:.2f}")
        self.gain_value.set_text("авто" if self._gain is None else f"{self._gain:.1f} дБ")
        self.threshold_label.set_text(f"Поріг SNR: {self._squelch:.1f} дБ")
        state = getattr(self, "last_state", {}) or {}
        self.spec_signal.set_text(
            f"Сигнал: {state.get('rssi', -100):.1f} dBFS · "
            f"SNR {state.get('snr', 0):.1f} дБ · Поріг SNR: {self._squelch:.1f} дБ"
        )
        self.fft_btn.set_label(f"FFT: {self._fft}")
        self.avg_btn.set_label(f"Усередн.: {self._avg}")

    def _update_span_menu(self) -> None:
        if not hasattr(self, "span_dropdown"):
            return
        menu = build_span_options(
            driver=str(getattr(self, "_hello_device", {}).get("driver", "") or ""),
            devices=self._state_devices,
            hello_device=self._hello_device,
            sample_rate=self._state_sample_rate,
            span_choices=self._state_span_choices,
            overlap_percent=self._multi_overlap_percent,
            current_span=self._span,
        )
        options = menu.get("options") or []
        selected = int(menu.get("selected") or 0)
        if not options:
            options = [{
                "hz": int(self._span),
                "label": "—",
                "kind": "waiting",
                "overlap": None,
            }]
            selected = 0
        self._span_options = options
        labels = [f"Огляд: {opt['label']}" for opt in options]
        self._span_syncing = True
        try:
            self.span_dropdown.set_model(Gtk.StringList.new(labels))
            if 0 <= selected < len(options):
                self.span_dropdown.set_selected(selected)
                self._span = int(options[selected]["hz"])
        finally:
            self._span_syncing = False

    def _on_span_selected(self, dropdown, pspec) -> None:
        if self._span_syncing or self._syncing_ui:
            return
        index = self.span_dropdown.get_selected()
        if not (0 <= index < len(self._span_options)):
            return
        option = self._span_options[index]
        kind = str(option.get("kind") or "")
        self._span = int(option.get("hz") or self._span)
        self._refresh_spectrum_labels()
        if not self.connected or kind in ("fixed", "waiting"):
            return
        if kind == "overlap":
            percent = option.get("overlap")
            if percent is not None:
                self.backend.send({"type": "multi_overlap", "percent": float(percent)})
        elif kind == "rate":
            self.backend.send({"type": "sample_rate", "hz": int(option["hz"])})

    def _cycle_option(self, which: str):
        if which == "fft":
            idx = FFT_OPTIONS.index(self._fft) if self._fft in FFT_OPTIONS else -1
            self._fft = FFT_OPTIONS[(idx + 1) % len(FFT_OPTIONS)]
            self._send_spectrum_config()
        elif which == "span":
            if len(self._span_options) > 1:
                index = (self.span_dropdown.get_selected() + 1) % len(self._span_options)
                self.span_dropdown.set_selected(index)
        elif which == "avg":
            idx = AVG_OPTIONS.index(self._avg) if self._avg in AVG_OPTIONS else -1
            self._avg = AVG_OPTIONS[(idx + 1) % len(AVG_OPTIONS)]
            self._send_spectrum_config()
        self._refresh_spectrum_labels()

    def _send_spectrum_config(self):
        self.backend.send({
            "type": "spectrum_config",
            "fft": self._fft,
            "avg": self._avg,
            "flatten": self._flatten,
        })

    def _on_flatten_toggled(self, check: Gtk.CheckButton):
        if self._syncing_ui:
            return
        self._flatten = check.get_active()
        self._send_spectrum_config()
        self.spec_area.queue_draw()

    def _on_spec_scale_changed(self, scale: Gtk.Scale):
        if self._syncing_ui:
            return
        if getattr(self, "gain_scale", None) is scale:
            self._gain = float(self.gain_scale.get_value())
            self._refresh_spectrum_labels()
            self._schedule_gain()
            return
        self._contrast = float(self.contrast_scale.get_value())
        self._offset = float(self.offset_scale.get_value())
        self._zoom = float(self.zoom_scale.get_value())
        self._refresh_spectrum_labels()
        self.spec_area.queue_draw()

    def _schedule_gain(self):
        if getattr(self, "_gain_timer", 0):
            return
        self._gain_timer = GLib.timeout_add(180, self._flush_gain)

    def _flush_gain(self):
        self._gain_timer = 0
        if self._gain is not None and self._connected_for_gain():
            self.backend.send({"type": "gain", "db": round(float(self._gain), 1)})
        return False

    def _connected_for_gain(self) -> bool:
        return bool(getattr(self, "connected", False))

    def _rf_gain_auto(self):
        self._gain = None
        self._syncing_ui = True
        try:
            self.gain_scale.set_value(0.0)
        finally:
            self._syncing_ui = False
        self._refresh_spectrum_labels()
        if self.connected:
            self.backend.send({"type": "gain", "db": "auto"})
        self._status("RF gain: авто")

    def _display_auto(self):
        spec = self._spec
        if not spec or not spec.get("data"):
            return
        values = sorted(spec["data"])
        noise = values[int(len(values) * 0.35)] / 255.0
        peak = values[min(len(values) - 1, int((len(values) - 1) * 0.995))] / 255.0
        if peak - noise > 0.02:
            self._contrast = min(4.0, max(0.5, (0.92 - 0.04) / (peak - noise)))
            self._offset = min(0.9, max(-0.5, noise - 0.04 / self._contrast))
        self._sync_spec_scales()
        self._refresh_spectrum_labels()
        self.spec_area.queue_draw()

    def _display_reset(self):
        self._contrast = 2.3428571428571434
        self._offset = 0.2857142857142859
        self._zoom = 1.0
        self._sync_spec_scales()
        self._refresh_spectrum_labels()
        self.spec_area.queue_draw()

    def _sync_spec_scales(self):
        self._syncing_ui = True
        try:
            self.contrast_scale.set_value(self._contrast)
            self.offset_scale.set_value(self._offset)
            self.zoom_scale.set_value(self._zoom)
            if self._gain is not None:
                self.gain_scale.set_value(self._gain)
        finally:
            self._syncing_ui = False

    def _threshold_step(self, delta: float):
        self._squelch = min(60.0, max(0.0, round((self._squelch + delta) * 2.0) / 2.0))
        self._refresh_spectrum_labels()
        self.spec_area.queue_draw()
        if self.connected:
            payload = {
                "type": "profile",
                "profile": {
                    **self.profile,
                    "name": "default",
                    "entries": self.editor.collect(),
                    "squelch_db": self._squelch,
                    "min_signal_ms": int(self.profile.get("min_signal_ms", 400)),
                    "hang_ms": int(self.profile.get("hang_ms", 1200)),
                    "settle_ms": int(self.profile.get("settle_ms", 60)),
                    "measure_ms": int(self.profile.get("measure_ms", 80)),
                },
            }
            self.backend.send(payload)

    def _on_spectrum(self, message: dict):
        try:
            data = base64.b64decode(message.get("data", "") or "")
        except Exception:
            return
        if not data:
            return
        spec = {
            "freq": message.get("freq", 0),
            "tuned": message.get("tuned", 0),
            "offset": message.get("offset", 0.0),
            "mode": message.get("mode", "nfm"),
            "sr": message.get("sr", 240000.0),
            "bins": message.get("bins", len(data)),
            "lo": message.get("lo", -10.0),
            "hi": message.get("hi", 30.0),
            "data": data,
        }
        self._spec = spec
        lut = [
            max(0, min(255, int(round(max(0.0, min(1.0, (i / 255.0 - self._offset) * self._contrast)) * 255.0))))
            for i in range(256)
        ]
        row = bytearray(WF_W * 4)
        n = len(data)
        for x in range(WF_W):
            pos = x / (WF_W - 1) * (n - 1) if WF_W > 1 and n > 1 else 0.0
            i0 = min(n - 1, max(0, int(pos)))
            i1 = min(n - 1, i0 + 1)
            f = pos - i0
            raw = min(255, max(0, int(round(data[i0] * (1 - f) + data[i1] * f))))
            r, g, b = PALETTE[lut[raw]]
            row[x * 4 + 0] = b
            row[x * 4 + 1] = g
            row[x * 4 + 2] = r
            row[x * 4 + 3] = 0
        self._wf_rows.appendleft(bytes(row))
        if hasattr(self, "spec_area"):
            self.spec_area.queue_draw()

    def _draw_spectrum(self, area, cr, width, height):
        cr.set_source_rgb(0.055, 0.082, 0.113)
        cr.paint()
        spec = self._spec
        if not spec or not spec.get("data"):
            return
        data = spec["data"]
        lo = float(spec.get("lo", -10.0))
        hi = float(spec.get("hi", 30.0))
        if hi <= lo:
            hi = lo + 40.0
        spec_h = int(height * 0.44)
        wf_top = spec_h + 8
        lut = [
            max(0, min(255, int(round(max(0.0, min(1.0, (i / 255.0 - self._offset) * self._contrast)) * 255.0))))
            for i in range(256)
        ]
        # grid
        cr.set_source_rgb(0.12, 0.16, 0.22)
        cr.set_line_width(1)
        for i in range(1, 4):
            x = width * i / 4.0
            cr.move_to(x, 0)
            cr.line_to(x, spec_h)
            cr.stroke()
        for i in range(1, 4):
            y = spec_h * i / 4.0
            cr.move_to(0, y)
            cr.line_to(width, y)
            cr.stroke()
        # spectrum trace (horizontal zoom around centre)
        n = len(data)
        zoom = max(0.1, self._zoom)
        cr.set_source_rgb(0.224, 0.85, 0.54)
        cr.set_line_width(2.0)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        started = False
        for x in range(max(1, int(width))):
            frac = 0.5 + (x / max(1, width - 1) - 0.5) / zoom
            if frac < 0.0 or frac > 1.0:
                if started:
                    started = False
                continue
            pos = frac * (n - 1)
            i0 = min(n - 1, max(0, int(pos)))
            i1 = min(n - 1, i0 + 1)
            f = pos - i0
            raw = min(255, max(0, int(round(data[i0] * (1 - f) + data[i1] * f))))
            y = spec_h * (1.0 - lut[raw] / 255.0)
            if not started:
                cr.move_to(x, y)
                started = True
            else:
                cr.line_to(x, y)
        cr.stroke()
        # threshold line (positioned through the same display LUT)
        raw_frac = max(0.0, min(1.0, (self._squelch - lo) / (hi - lo)))
        idx = min(255, max(0, int(round(raw_frac * 255.0))))
        ty = spec_h * (1.0 - lut[idx] / 255.0)
        cr.set_source_rgb(1.0, 0.82, 0.4)
        cr.set_line_width(1.5)
        cr.set_dash([8, 6])
        cr.move_to(0, ty)
        cr.line_to(width, ty)
        cr.stroke()
        cr.set_dash([])
        # waterfall
        wf_h = height - wf_top
        if wf_h > 2 and self._wf_rows:
            wf_data = bytearray().join(self._wf_rows)
            rows = len(self._wf_rows)
            try:
                surf = cairo.ImageSurface.create_for_data(
                    wf_data, cairo.FORMAT_RGB24, WF_W, rows, WF_W * 4
                )
                cr.save()
                cr.rectangle(0, wf_top, width, wf_h)
                cr.clip()
                cr.translate(0, wf_top)
                cr.scale(width / WF_W, wf_h / WF_H)
                cr.set_source_surface(surf, 0, 0)
                cr.get_source().set_filter(cairo.FILTER_BILINEAR)
                cr.paint()
                cr.restore()
            except Exception:
                pass
        cr.set_source_rgb(0.24, 0.32, 0.42)
        cr.set_line_width(1)
        cr.rectangle(0.5, 0.5, width - 1, height - 1)
        cr.stroke()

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
        self.squelch_entry = Gtk.Entry(); self.squelch_entry.set_text("8.5")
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
            device = message.get("device")
            if isinstance(device, dict):
                self._hello_device = dict(device)
            self.profile = message.get("profile", self.profile)
            self.editor.set_entries(self.profile.get("entries", []))
            self.squelch_entry.set_text(str(self.profile.get("squelch_db", 8.5)))
            self.min_entry.set_text(str(self.profile.get("min_signal_ms", 400)))
            self.hang_entry.set_text(str(self.profile.get("hang_ms", 1200)))
            self._squelch = float(self.profile.get("squelch_db", self._squelch))
            self._apply_state(message.get("state", {}))
            self._status_error = False
            self._status("підключено")
            threading.Thread(target=self._sync, daemon=True).start()
        elif kind == "state":
            self._apply_state(message)
            if self._status_error and message.get("state") != "error":
                self._status_error = False
                self._status("онлайн")
        elif kind == "profile":
            self.profile = message.get("profile", self.profile)
            self.editor.set_entries(self.profile.get("entries", []))
            self.squelch_entry.set_text(str(self.profile.get("squelch_db", 8.5)))
            self.min_entry.set_text(str(self.profile.get("min_signal_ms", 400)))
            self.hang_entry.set_text(str(self.profile.get("hang_ms", 1200)))
            self._squelch = float(self.profile.get("squelch_db", self._squelch))
            self._refresh_spectrum_labels()
            if hasattr(self, "spec_area"):
                self.spec_area.queue_draw()
            self._status("профіль застосовано")
        elif kind == "spectrum":
            self._on_spectrum(message)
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
            self._status("помилка: " + str(message.get("message", "")))
            self._status_error = True
        elif kind == "_reconnecting":
            if not self.connected:
                self._status("перепідключення…")
        elif kind == "_closed":
            self._set_connected(False)
            self._finish_recording(None, partial=True)
            self._status("з'єднання втрачено — перепідключення…")
        elif kind in ("error", "warn"):
            self._status(str(message.get("message", kind)))
            if kind == "error":
                self._status_error = True
        return False

    def _set_connected(self, connected: bool) -> None:
        self.connected = connected
        self.conn_label.set_text("online" if connected else "offline")
        self.conn_label.set_css_classes(["muted"] if not connected else [])
        self.connect_button.set_label("Відключитись" if connected else "Підключитись")

    def _status(self, text: str) -> None:
        if not text.startswith("!"):
            self._status_error = False
        self.status_label.set_text(text)

    def _on_connect(self) -> None:
        if self.connected:
            self.backend.disconnect()
            self._set_connected(False)
            self._finish_recording(None, partial=True)
            self._status("відключено")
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
                "squelch_db": float(self.squelch_entry.get_text() or 8.5),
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
        self.last_state = dict(state)
        name = state.get("state", "idle")
        self.state_label.set_text(name)
        self.state_label.set_css_classes(["state", name])
        freq = state.get("freq", 0) or 0
        self.freq_label.set_text(f"{freq / 1e6:.4f} MHz" if freq else "—")
        self.mode_label.set_text(str(state.get("mode", "")).upper())
        rssi = float(state.get("rssi", -100.0) or -100.0)
        snr = float(state.get("snr", 0.0) or 0.0)
        self.rssi_label.set_text(f"Сила сигналу: {rssi:.1f} dBFS")
        self.snr_label.set_text(f"SNR: {snr:.1f} дБ")
        self.rssi_bar.set_fraction(max(0.0, min(1.0, (rssi + 120.0) / 120.0)))
        self.snr_bar.set_fraction(max(0.0, min(1.0, snr / 30.0)))

        mode = str(state.get("mode", ""))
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
                if decoder.get("trunking"):
                    parts.append("транкинг")
                if decoder.get("nac"):
                    parts.append(f"NAC {decoder['nac']}")
                if decoder.get("ran") is not None:
                    parts.append(f"RAN {decoder['ran']}")
                if decoder.get("cc") is not None:
                    parts.append(f"CC {decoder['cc']}")
                if decoder.get("tg") is not None:
                    parts.append(f"TG {decoder['tg']}")
                if decoder.get("src") is not None:
                    parts.append(f"SRC {decoder['src']}")
                line = " · ".join(parts)
            self.decoder_label.set_text(line)
            self.decoder_label.set_visible(True)
        else:
            self.decoder_label.set_visible(False)

        # Sync shared receiver / waterfall settings coming from the server.
        if hasattr(self, "spec_info"):
            if state.get("fft"):
                self._fft = int(state["fft"])
            if state.get("sample_rate"):
                self._span = int(state["sample_rate"])
            self._state_sample_rate = int(state.get("sample_rate") or 0)
            if isinstance(state.get("devices"), list):
                self._state_devices = [
                    dict(item) for item in state["devices"] if isinstance(item, dict)
                ]
            if state.get("connected_devices") is not None:
                try:
                    self._connected_devices = int(state["connected_devices"])
                except (TypeError, ValueError):
                    pass
            elif self._state_devices:
                self._connected_devices = sum(
                    1 for item in self._state_devices if item.get("connected", True)
                )
            if state.get("multi_overlap_percent") is not None:
                try:
                    self._multi_overlap_percent = float(state["multi_overlap_percent"])
                except (TypeError, ValueError):
                    pass
            if isinstance(state.get("span_choices"), list):
                self._state_span_choices = [
                    dict(item) for item in state["span_choices"] if isinstance(item, dict)
                ]
            if state.get("spectrum_avg"):
                self._avg = int(state["spectrum_avg"])
            if "spectrum_flatten" in state:
                self._flatten = bool(state["spectrum_flatten"])
            if state.get("squelch_db") is not None:
                self._squelch = float(state["squelch_db"])
            gain = None
            device = state.get("device")
            if isinstance(device, dict) and device.get("gain_db") is not None:
                gain = float(device["gain_db"])
            if self._gain_timer == 0:
                self._gain = gain
            self._syncing_ui = True
            try:
                self.flatten_check.set_active(self._flatten)
                self.gain_scale.set_value(0.0 if self._gain is None else self._gain)
            finally:
                self._syncing_ui = False
            topology_key = repr((
                self._hello_device.get("driver"),
                self._hello_device.get("max_sample_rate"),
                self._state_sample_rate,
                self._multi_overlap_percent,
                tuple(
                    (
                        item.get("id"),
                        item.get("driver"),
                        item.get("connected", True),
                        item.get("sample_rate"),
                        item.get("max_sample_rate"),
                    )
                    for item in self._state_devices
                ),
                tuple(
                    (item.get("percent"), item.get("span_hz"))
                    for item in self._state_span_choices
                ),
            ))
            if topology_key != self._span_topology_key:
                self._span_topology_key = topology_key
                self._update_span_menu()
            spec = self._spec
            if spec:
                self.spec_info.set_text(
                    f"Спектр · {str(spec.get('mode', mode)).upper()} · "
                    f"{float(spec.get('freq', state.get('freq', 0))) / 1e6:.4f} MHz"
                )
            self._refresh_spectrum_labels()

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
