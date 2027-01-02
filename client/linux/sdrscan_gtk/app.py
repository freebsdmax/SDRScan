#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""SDR Scan - native GTK4 client for Linux.

Networking runs in a background asyncio thread; every message is marshalled
to the GTK main loop with GLib.idle_add.  Audio playback uses GStreamer and a
plain appsrc pipeline fed with the PCM16 stream from the server.
"""
from __future__ import annotations

import asyncio
import base64
import json
import math
import os
import re
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections import deque
from datetime import datetime
from pathlib import Path

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gst", "1.0")

from gi.repository import Gio, GLib, Gst, Gtk, Pango  # noqa: E402

import websockets  # noqa: E402

try:
    from .span_menu import build_span_options
except ImportError:
    from span_menu import build_span_options

_APP_FILE = Path(__file__).resolve()
for _helper_dir in (
    _APP_FILE.parent,
    _APP_FILE.parent.parent / "common",
    _APP_FILE.parents[3] / "shared" if len(_APP_FILE.parents) > 3 else None,
):
    if _helper_dir is not None and Path(_helper_dir).is_dir():
        if str(_helper_dir) not in sys.path:
            sys.path.insert(0, str(_helper_dir))

import analysis  # noqa: E402
import audio_filter as audio_filters  # noqa: E402
import iq_api  # noqa: E402
import live_filter as live_audio_filter  # noqa: E402
import proscan  # noqa: E402
from analysis_tab import AnalysisPanel  # noqa: E402
from live_filter_dialog import open_live_filter_dialog  # noqa: E402
from players import FilePlayer  # noqa: E402
try:
    from dialogs import IgnoredFreqsDialog, RecordFilterDialog, TaskManagerWindow  # noqa: E402
except ImportError:
    IgnoredFreqsDialog = RecordFilterDialog = TaskManagerWindow = None

APP_ID = "org.sdrscan.Client"
APP_VERSION = "0.2.7"
UPDATE_REPO = "freebsdmax/SDRScan"
UPDATE_ASSET = "sdrscan-client-linux.tar.gz"


def _parse_version(text: str) -> list[int]:
    """Compare versions such as 0.2.5 and 0.2.5a (stable sorts above letter betas)."""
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
# One colour per panorama receiver slice (same palette as Windows/Android).
SPECTRUM_SLICE_COLORS = [
    (0.224, 0.851, 0.541), (0.486, 0.769, 1.000), (1.000, 0.690, 0.125),
    (0.780, 0.573, 0.918), (1.000, 0.420, 0.616), (0.302, 0.816, 0.882),
    (1.000, 0.820, 0.400), (0.949, 0.427, 0.427),
]
DEFAULT_BANDWIDTH_KHZ = {
    "nfm": 12.5, "am": 9.0, "usb": 3.0, "lsb": 3.0, "wfm": 200.0,
    "p25": 12.5, "dmr": 12.5, "nxdn": 8.0, "nxdn96": 12.5,
}
FILTER_WINDOW_CHOICES = [
    ("blackman-harris-4", "Blackman-Harris 4"),
    ("blackman-harris-7", "Blackman-Harris 7"),
    ("blackman", "Blackman"),
    ("hamming", "Hamming"),
    ("hann", "Hann"),
    ("none", "Без вікна"),
]
FILTER_ORDER_CHOICES = [(0, "Авто"), (250, "250"), (500, "500"), (1000, "1000"), (2000, "2000")]
SPECTRUM_FPS_CHOICES = ["Авто", "5", "10", "12", "15", "20", "30"]
RECORD_FILTER_DEFAULTS = {
    "voice_enabled": True, "voice_std_db": 3.2, "voice_jitter_db": 1.8,
    "voice_window_ms": 320, "weak_enabled": True, "weak_min_corr": 0.10,
    "weak_min_share": 0.50, "weak_window_ms": 760, "weak_max_peak": 0.30,
    "weak_min_std_db": 1.2, "weak_wait_ms": 1300, "weak_min_level_dbfs": 0.0,
    "tone_enabled": True, "tone_purity": 0.94, "tone_flatness": 0.025,
    "confirm_percent": 33,
}


def _normalize_filter_window(raw) -> str:
    text = str(raw or "").strip().lower().replace("_", "-").replace(" ", "-")
    aliases = {
        "bh4": "blackman-harris-4", "blackmanharris4": "blackman-harris-4",
        "blackman-harris4": "blackman-harris-4", "blackman-harris-4": "blackman-harris-4",
        "bh7": "blackman-harris-7", "blackmanharris7": "blackman-harris-7",
        "blackman-harris7": "blackman-harris-7", "blackman-harris-7": "blackman-harris-7",
        "blackman": "blackman", "hamming": "hamming",
        "hann": "hann", "hanning": "hann", "hann-poisson": "hann",
        "none": "none", "rectangular": "none",
    }
    return aliases.get(text, "blackman-harris-4")


def _normalize_filter_order(raw) -> int:
    try:
        value = int(float(str(raw).replace(",", ".")))
    except (TypeError, ValueError):
        return 0
    return value if value == 0 or 32 <= value <= 4096 else 0


def _normalize_spectrum_fps(raw) -> str:
    text = str(raw or "").strip().lower()
    if text in ("", "auto", "0", "none", "off"):
        return "auto"
    try:
        value = float(text.replace(",", "."))
    except ValueError:
        return "auto"
    if not math.isfinite(value) or value <= 0:
        return "auto"
    choice = str(int(round(value)))
    return choice if choice in ("5", "10", "12", "15", "20", "30") else "auto"


def _normalize_wideband_tile_percent(raw) -> float:
    text = str(raw).strip().replace(",", ".")
    value = float(text)
    if not math.isfinite(value) or value < 0 or value > 100:
        raise ValueError("tile percent")
    if value < 5:
        return 0.0
    return float(round(value, 1))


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


def _slice_color_hex(index: int) -> str:
    r, g, b = SPECTRUM_SLICE_COLORS[index % len(SPECTRUM_SLICE_COLORS)]
    return "#%02X%02X%02X" % (round(r * 255), round(g * 255), round(b * 255))


def _panorama_slice_short_name(item: dict) -> str:
    name = str(item.get("name") or "").strip()
    at = name.find("@")
    if at > 0:
        name = name[:at].strip()
    name = re.sub(r"\s+[0-9A-Fa-f]{8,}$", "", name).strip()
    if len(name) > 24:
        name = name[:24].rstrip() + "…"
    if not name:
        name = str(item.get("driver") or "SDR").strip().upper() or "SDR"
    return name


def _panorama_slice_label(item: dict, include_id: bool = False) -> str:
    name = _panorama_slice_short_name(item)
    if include_id:
        ident = str(item.get("id") or "").strip()
        suffix = ident if len(ident) <= 10 else ident[-8:]
        if suffix:
            name += f" [{suffix}]"
    lo = min(float(item.get("lo_hz") or 0.0), float(item.get("hi_hz") or 0.0)) / 1e6
    hi = max(float(item.get("lo_hz") or 0.0), float(item.get("hi_hz") or 0.0)) / 1e6
    return f"{name} · {lo:.3f}–{hi:.3f} МГц"


CSS = """
window { background-color: #0e151d; color: #e6edf5; font-size: 13px; }
headerbar { background: #0e151d; border-bottom: 1px solid #1c2937; min-height: 44px; padding: 0 4px; }
headerbar windowcontrols button { min-height: 22px; padding: 0 5px; background: transparent; border: none; }
.card { background-color: #141d27; border: 1px solid #1f2d3d; border-radius: 12px; padding: 12px; }
.panel { background-color: #111a24; border: 1px solid #1f2d3d; border-radius: 12px; padding: 4px; }
entry { background: #1b2632; color: #e6edf5; border: 1px solid #263547; border-radius: 8px; min-height: 26px; padding: 0 6px; }
entry:focus { border-color: #39d98a; }
button { background: #1b2632; color: #e6edf5; border: 1px solid #263547; border-radius: 8px; min-height: 26px; padding: 0 8px; }
button:hover { background: #243244; }
button:disabled { opacity: 0.45; }
button.primary { background: #39d98a; color: #04110a; border-color: #39d98a; font-weight: bold; }
button.primary:hover { background: #4be39a; }
button.danger-outline { border-color: #ff5d5d; color: #ffb3b3; }
button.recording { background: #d94a4a; color: #ffffff; border-color: #ff5d5d; font-weight: bold; }
button.recording-iq { background: #ffb020; color: #04110a; border-color: #ffb020; font-weight: bold; }
button.flat { background: transparent; border-color: transparent; }
.tab-btn { background: transparent; border: none; border-radius: 8px; padding: 4px 14px; min-height: 28px; color: #b8c7d6; font-weight: normal; box-shadow: none; }
.tab-btn:hover { background: #1a2634; }
.tab-btn:checked { background: #1e2c3c; color: #f2f6fa; font-weight: bold; box-shadow: inset 0 -2px #39d98a; }
dropdown > button { background: #1b2632; color: #e6edf5; border: 1px solid #263547; border-radius: 8px; min-height: 26px; padding: 0 6px; }
scale trough { background-color: #cfdae5; min-width: 4px; min-height: 4px; border-radius: 2px; }
scale highlight { background-color: #39d98a; border-radius: 2px; }
scale slider { background-color: #f2f6fa; border: 1px solid #8898a8; border-radius: 3px; }
scrollbar slider { background: #3a4b5e; border-radius: 4px; min-width: 8px; min-height: 8px; }
.section-title { color: #9fb0c2; font-size: 11px; font-weight: bold; }
.muted { color: #8b98a5; }
.accent { color: #39d98a; }
.big { font-size: 26px; font-weight: bold; }
.pill { padding: 2px 9px; border-radius: 8px; background: #1b2a3a; color: #c6d4e2; font-size: 11px; }
.pill.recording { background: #ffb020; color: #04110a; }
.pill.listening, .pill.scanning { color: #39d98a; }
list, listbox, listview, scrolledwindow, textview, viewport { background: transparent; background-color: transparent; color: #e6edf5; }
listbox > row, list > row { padding: 3px 5px; border-radius: 6px; }
listbox > row:selected, list > row:selected { background-color: #1c3350; color: #f2f6fa; }
progressbar { background: transparent; background-color: transparent; }
progressbar > trough { background-color: #1c2836; min-height: 6px; border-radius: 3px; border: none; }
progressbar > trough > progress { background-color: #39d98a; min-height: 6px; border-radius: 3px; }
.error { color: #ff5d5d; }
.ticks { font-size: 8px; color: #62758a; }
.logo { font-size: 19px; font-weight: bold; }
.hint { font-size: 11px; color: #8b98a5; }
button.hdr-btn { font-size: 12px; padding: 2px 7px; min-height: 28px; }
label.hdr-caption { font-size: 11px; color: #8b98a5; }
/* Spectrum right-hand "ВИГЛЯД" card: same compact look as Analysis. */
.spec-display { padding: 6px 2px 8px 2px; }
.spec-display label { font-size: 10px; }
.spec-display .section-title { font-size: 11px; }
.spec-display scale { min-height: 80px; min-width: 24px; padding: 0; margin: 0; }
.spec-display scale > trough { min-width: 4px; min-height: 4px; }
.spec-display scale > trough > slider { min-width: 16px; min-height: 8px; margin: -3px -6px; border-radius: 2px; }
.spec-display dropdown > button { min-height: 22px; padding: 0 4px; font-size: 11px; }
.spec-display dropdown arrow { min-width: 10px; min-height: 10px; }
.spec-display checkbutton { font-size: 10px; min-height: 18px; padding: 0; }
.spec-display checkbutton > check { min-width: 13px; min-height: 13px; margin: 0 5px 0 0; padding: 0; background-color: #1b2632; background-image: none; border: 1px solid #2c3d50; border-radius: 3px; color: #04110a; -gtk-icon-source: none; }
.spec-display checkbutton > check:checked, .spec-display checkbutton > check:indeterminate { background-color: #39d98a; border-color: #39d98a; color: #04110a; -gtk-icon-source: -gtk-icontheme("object-select-symbolic"); }
.spec-display button { min-height: 20px; padding: 0 4px; font-size: 9px; }
.spec-display separator { margin: 2px 0; min-height: 1px; background-color: #24313f; }
.spec-display .hint { font-size: 9px; }
"""


def show_message(parent, title: str, text: str, warn: bool = False,
                 confirm: bool = False, on_yes=None) -> None:
    dialog = Gtk.MessageDialog(
        transient_for=parent,
        modal=True,
        message_type=Gtk.MessageType.WARNING if warn else Gtk.MessageType.INFO,
        buttons=Gtk.ButtonsType.YES_NO if confirm else Gtk.ButtonsType.OK,
        text=title,
    )
    try:
        dialog.format_secondary_text(text)
    except Exception:  # noqa: BLE001
        pass

    def on_response(dialog_window, response):
        dialog_window.destroy()
        if confirm and response == Gtk.ResponseType.YES and on_yes is not None:
            on_yes()

    dialog.connect("response", on_response)
    dialog.present()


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
            "queue max-size-buffers=0 max-size-bytes=0 max-size-time=350000000 leaky=downstream ! "
            "audioconvert ! audioresample ! autoaudiosink"
        )
        self.appsrc = self.pipeline.get_by_name("src")
        self.pipeline.set_state(Gst.State.PLAYING)
        self.pts = 0
        # Pre-fill ~120 ms of silence: the sink consumes samples in real time,
        # so this cushion absorbs small network/processing jitter without
        # underruns (continuous machine-gun crackle when the buffer runs dry).
        self._push_live(bytes(3840))

    def _push_live(self, pcm: bytes) -> None:
        assert self.appsrc is not None
        buffer = Gst.Buffer.new_allocate(None, len(pcm), None)
        buffer.fill(0, pcm)
        buffer.pts = self.pts
        # PCM16LE mono at 16 kHz: 2 bytes per sample => 32000 bytes per second.
        buffer.duration = len(pcm) * (Gst.SECOND // 32000)
        self.pts += buffer.duration
        self.appsrc.emit("push-buffer", buffer)

    def push(self, pcm: bytes) -> None:
        self._ensure_live()
        self._push_live(pcm)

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

    def system_snapshot(self) -> dict | None:
        base = self.url
        if not base:
            return None
        with urllib.request.urlopen(f"{base}/api/system", timeout=4) as response:
            data = json.loads(response.read().decode("utf-8"))
        return data if isinstance(data, dict) else None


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
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            row.set_margin_top(2)

            enabled = Gtk.CheckButton()
            enabled.set_active(bool(entry.get("enabled", True)))
            enabled.set_size_request(24, -1)
            row.append(enabled)

            kind = Gtk.DropDown.new_from_strings(["freq", "range"])
            kind.set_selected(0 if entry.get("kind", "freq") == "freq" else 1)
            kind.set_size_request(108, -1)
            kind.connect("notify::selected", self._on_kind, index)
            row.append(kind)

            refs: dict = {"enabled": enabled, "kind": kind}
            freq_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            freq_box.set_hexpand(True)
            freq_box.set_size_request(360, -1)

            if entry.get("kind", "freq") == "freq":
                freq = Gtk.Entry()
                freq.set_width_chars(8)
                freq.set_size_request(112, -1)
                freq.set_text(str(round(entry.get("freq", 0) / 1e6, 6)) if entry.get("freq") else "145.5")
                freq_box.append(freq)
                refs["freq"] = freq
                unit = Gtk.Label(label="MHz")
                unit.add_css_class("muted")
                freq_box.append(unit)
                band_search = Gtk.CheckButton(label="Пошук по смузі")
                band_search.set_active(bool(entry.get("band_search", False)))
                band_search.set_tooltip_text(
                    "Для частоти: слухати всю поточну смугу приймача навколо цієї "
                    "частоти і записувати будь-який сигнал поруч, навіть якщо на самій "
                    "частоті сигналу немає. Вимкнено — слухати лише цю частоту."
                )
                band_search.set_margin_start(6)
                freq_box.append(band_search)
                refs["band_search"] = band_search
            else:
                start = Gtk.Entry(); start.set_width_chars(8); start.set_size_request(112, -1)
                start.set_text(str(round(entry.get("start", 0) / 1e6, 6)))
                end = Gtk.Entry(); end.set_width_chars(8); end.set_size_request(112, -1)
                end.set_text(str(round(entry.get("end", 0) / 1e6, 6)))
                step = Gtk.Entry(); step.set_width_chars(8); step.set_size_request(112, -1)
                step.set_text(str(entry.get("step", 12500) / 1000))
                dash = Gtk.Label(label="—")
                dash.add_css_class("muted")
                step_unit = Gtk.Label(label="кГц крок")
                step_unit.add_css_class("muted")
                freq_box.append(start)
                freq_box.append(dash)
                freq_box.append(end)
                freq_box.append(step)
                freq_box.append(step_unit)
                refs.update(start=start, end=end, step=step)
            row.append(freq_box)

            mode = Gtk.DropDown.new_from_strings(["nfm", "am", "usb", "lsb", "wfm", "p25", "dmr", "nxdn", "nxdn96"])
            modes = ["nfm", "am", "usb", "lsb", "wfm", "p25", "dmr", "nxdn", "nxdn96"]
            mode.set_selected(modes.index(entry.get("mode", "nfm")) if entry.get("mode") in modes else 0)
            mode.set_size_request(90, -1)
            row.append(mode)
            refs["mode"] = mode

            name = Gtk.Entry()
            name.set_size_request(250, -1)
            name.set_text(entry.get("name") or "")
            name.set_placeholder_text("назва")
            row.append(name)
            refs["name"] = name

            delete = Gtk.Button(label="⋮")
            delete.set_tooltip_text("Видалити рядок")
            delete.set_size_request(34, -1)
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
        self.entries.append({
            "kind": "freq", "freq": 145_500_000, "mode": "nfm",
            "enabled": True, "band_search": False,
        })
        self.rebuild()

    def add_range(self) -> None:
        self._collect()
        self.entries.append({"kind": "range", "start": 144_000_000, "end": 146_000_000,
                             "step": 12_500, "mode": "nfm", "enabled": True,
                             "band_search": False})
        self.rebuild()

    def _collect(self) -> None:
        for entry, row in zip(self.entries, self.rows):
            entry["enabled"] = row["enabled"].get_active()
            entry["mode"] = ["nfm", "am", "usb", "lsb", "wfm", "p25", "dmr", "nxdn", "nxdn96"][row["mode"].get_selected()]
            entry["name"] = row["name"].get_text().strip() or None
            if entry.get("kind") == "freq" and "freq" in row:
                entry["freq"] = int(round(float(row["freq"].get_text() or 0) * 1e6))
                box = row.get("band_search")
                entry["band_search"] = bool(box.get_active()) if box is not None else False
            elif entry.get("kind") == "range" and "start" in row:
                entry["start"] = int(round(float(row["start"].get_text() or 0) * 1e6))
                entry["end"] = int(round(float(row["end"].get_text() or 0) * 1e6))
                entry["step"] = max(1000, int(round(float(row["step"].get_text() or 12.5) * 1000)))
                entry["band_search"] = False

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
        self.set_default_size(1440, 860)

        self.player = Player()
        self.record_player = FilePlayer()
        self._record_source: str | None = None
        self._recording_paused = False
        self._manual_recording = False
        self._bandwidth_by_mode: dict[str, float] = dict(DEFAULT_BANDWIDTH_KHZ)
        self._mode_syncing = False
        self._step_syncing = False
        self._ui_state_syncing = False
        self._pause_label_ready = False
        self._manual_record_btn = None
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
        self._flatten = False
        try:
            self._contrast = max(0.5, min(4.0, float(settings.get("display_contrast", 2.3428571428571434))))
        except (TypeError, ValueError):
            self._contrast = 2.3428571428571434
        try:
            self._offset = max(-0.5, min(0.9, float(settings.get("display_offset", 0.2857142857142859))))
        except (TypeError, ValueError):
            self._offset = 0.2857142857142859
        try:
            self._zoom = max(1.0, min(8.0, float(settings.get("display_zoom", 1.0))))
        except (TypeError, ValueError):
            self._zoom = 1.0
        self._display_save_timer = 0
        self._squelch = 8.5
        self._gain: float | None = None
        self._gain_max = 50.0
        self._gain_timer = 0
        self._syncing_ui = False
        self._span_syncing = False
        self._hello_device: dict = {}
        self._state_devices: list[dict] = []
        self._uvd_state: dict | None = None
        self._uvd_ui_key = ""
        self._state_span_choices: list[dict] = []
        self._panorama_slices: list[dict] = []
        self._slice_legend_key = ""
        self._state_sample_rate = 0
        self._multi_overlap_percent = 25.0
        self._connected_devices = 0
        self._span_options: list[dict] = []
        self._span_topology_key = ""
        self._status_error = False
        self._spec_hover: tuple[float, float] | None = None
        self._spec_drag_start: tuple[float, float] | None = None
        self._spec_mode = "wfm"
        self._syncing = False
        self.live_filter_mode = live_audio_filter.normalize_live_mode(settings.get("live_filter", "off"))
        self.live_custom_settings = live_audio_filter.normalize_live_custom_settings(
            settings.get("live_filter_custom")
        )
        self.live_filter = live_audio_filter.create_live_filter(
            self.live_filter_mode, self.live_custom_settings
        )
        self._live_filter_lock = threading.Lock()
        self._live_custom_save_timer = 0
        self._spec_filter_syncing = False
        self._syncing_records = False
        self._iq_recording_active = False
        self._iq_record_started = 0.0
        self._last_offset_send = 0.0
        self._pending_offset: float | None = None
        self._offset_timer = 0
        self._tab_syncing = False
        self._settings_open = False
        self._channel_filter_window = _normalize_filter_window(
            settings.get("channel_filter_window", "blackman-harris-4")
        )
        self._channel_filter_order = _normalize_filter_order(
            settings.get("channel_filter_order", 0)
        )
        self._filter_audio = bool(settings.get("filter_audio", True))
        self._spectrum_fps = _normalize_spectrum_fps(settings.get("spectrum_fps", "30"))
        self._spec_split = max(0.12, min(0.72, float(settings.get("spectrum_split", 0.28))))
        self._spec_drag_mode: str | None = None
        self._spec_drag_start: tuple[float, float] | None = None
        self._bw_drag_base: tuple[float, float, float] | None = None
        self._split_drag_base: tuple[float, float] | None = None
        self._threshold_commit_timer = 0
        self._pending_threshold_commit = False
        self._scan_tile: dict | None = None
        self._active_channels: list[dict] = []
        self._ignored_freqs: set[int] = set()
        self._record_filter: dict = dict(RECORD_FILTER_DEFAULTS)
        self._record_filter_builtins: dict[str, dict] = {}
        self._record_filter_presets: dict[str, dict] = {}
        self._ignored_dialog = None
        self._record_filter_dialog = None
        self._task_manager_window = None
        self._sys_poll_busy = False
        self._sys_poll_generation = 0
        self._sys_snapshot: dict | None = None
        self._wb_dirty = False
        self._syncing_wideband = False

        self.writer: WavWriter | None = None
        self.writer_path: Path | None = None
        self.writer_info: dict | None = None
        self.writer_lock = threading.Lock()
        self._auto_downloading: set[str] = set()
        self._auto_download_lock = threading.Lock()

        self._update_info: dict | None = None
        self._build()
        self.connect("close-request", self._on_close_request)
        GLib.timeout_add(200, self._record_tick)
        GLib.timeout_add(2000, self._system_poll_tick)

        self.connect("notify::is-active", self._on_active)
        threading.Thread(target=self._check_updates, args=(True,), daemon=True).start()

    def _on_close_request(self, *_args) -> bool:
        try:
            self.analysis_tab.cleanup()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.record_player.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.player.shutdown()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self.writer is not None:
                self._finish_recording(None, partial=True)
        except Exception:  # noqa: BLE001
            pass
        return False

    def _on_switch_page(self, _notebook, _page, page_num: int) -> None:
        self._tab_syncing = True
        try:
            for index, button in enumerate(getattr(self, "tab_buttons", [])):
                if button.get_active() != (index == page_num):
                    button.set_active(index == page_num)
        finally:
            self._tab_syncing = False
        if hasattr(self, "analysis_tab"):
            if page_num == 4:
                self.analysis_tab.refresh_local_combo()
                if self.connected:
                    self.analysis_tab.iq_refresh_recordings()
            elif page_num == 3:
                self._apply_uvd(self._uvd_state)
            elif page_num == 2:
                self._render_devices_tab()
            elif page_num == 0:
                self._refresh_local()
        self._send_spectrum_subscription(page_num == 1)

    def _send_spectrum_subscription(self, on: bool | None = None) -> None:
        # Pause live spectrum frames on the server while another tab is shown.
        if not getattr(self, "connected", False):
            return
        if on is None:
            notebook = getattr(self, "notebook", None)
            on = notebook is not None and notebook.get_current_page() == 1
        self.send({"type": "spectrum_subscribe", "on": bool(on)})

    def _on_tab_toggled(self, button: Gtk.ToggleButton, index: int) -> None:
        if self._tab_syncing:
            return
        if not button.get_active():
            # Keep the selected tab active (radio behaviour).
            self._tab_syncing = True
            try:
                button.set_active(True)
            finally:
                self._tab_syncing = False
            return
        self.notebook.set_current_page(index)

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
        header.add_css_class("app-header")
        topbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        topbar.set_hexpand(True)

        logo = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        logo.add_css_class("logo")
        try:
            logo_icon = Gtk.Image.new_from_file(str(_APP_FILE.with_name("sdrscan.png")))
            logo_icon.set_pixel_size(20)
            logo.append(logo_icon)
        except Exception:  # noqa: BLE001
            pass
        logo_sdr = Gtk.Label()
        logo_sdr.set_markup('<span foreground="#39d98a" weight="bold" size="large">SDR</span>')
        logo_scan = Gtk.Label()
        logo_scan.set_markup('<span foreground="#f2f6fa" weight="bold" size="large">Scan</span>')
        logo.append(logo_sdr)
        logo.append(logo_scan)
        topbar.append(logo)

        tabs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self.tab_buttons: list[Gtk.ToggleButton] = []
        for index, title in enumerate(["Сканер", "Спектр", "Пристрої", "UVD-декодер", "Аналіз записів"]):
            button = Gtk.ToggleButton(label=title)
            button.add_css_class("tab-btn")
            button.connect("toggled", self._on_tab_toggled, index)
            tabs.append(button)
            self.tab_buttons.append(button)
        self._tab_syncing = True
        self.tab_buttons[0].set_active(True)
        self._tab_syncing = False
        topbar.append(tabs)

        settings = load_client_settings()
        rightbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)

        server_caption = Gtk.Label(label="Сервер")
        server_caption.add_css_class("hdr-caption")
        rightbar.append(server_caption)
        self.host_entry = Gtk.Entry()
        self.host_entry.set_width_chars(9)
        self.host_entry.set_max_width_chars(14)
        self.host_entry.set_text(str(settings.get("host", "127.0.0.1")))
        self.host_entry.connect("activate", lambda *_: self._on_connect())
        rightbar.append(self.host_entry)

        port_caption = Gtk.Label(label="Порт")
        port_caption.add_css_class("hdr-caption")
        rightbar.append(port_caption)
        self.port_entry = Gtk.Entry()
        self.port_entry.set_width_chars(4)
        self.port_entry.set_max_width_chars(5)
        self.port_entry.set_text(str(settings.get("port", 47391)))
        self.port_entry.connect("activate", lambda *_: self._on_connect())
        rightbar.append(self.port_entry)

        self.connect_button = Gtk.Button(label="Підключитись")
        self.connect_button.add_css_class("hdr-btn")
        self.connect_button.connect("clicked", lambda *_: self._on_connect())
        rightbar.append(self.connect_button)

        self.conn_dot = Gtk.Label(label="●")
        self.conn_dot.add_css_class("error")
        self.conn_label = Gtk.Label(label="offline")
        self.conn_label.add_css_class("muted")
        self.conn_label.add_css_class("hdr-caption")
        rightbar.append(self.conn_dot)
        rightbar.append(self.conn_label)

        self.sys_monitor_button = Gtk.Button(label="CPU — · RAM — · ↓— ↑—")
        self.sys_monitor_button.add_css_class("hdr-btn")
        self.sys_monitor_button.set_sensitive(False)
        self.sys_monitor_button.set_tooltip_text("Диспетчер задач сервера — натисніть, щоб відкрити")
        self.sys_monitor_button.connect("clicked", lambda *_: self._open_task_manager())
        rightbar.append(self.sys_monitor_button)

        self.update_button = Gtk.Button(label="⟳ Оновлення")
        self.update_button.add_css_class("hdr-btn")
        self.update_button.set_tooltip_text("Перевірити, чи є нова версія SDR Scan на GitHub")
        self.update_button.connect("clicked", self._on_update_clicked)
        rightbar.append(self.update_button)
        header.set_title_widget(Gtk.Box())
        header.pack_start(topbar)
        header.pack_end(rightbar)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.notebook = Gtk.Notebook()
        self.notebook.set_show_tabs(False)
        self.notebook.set_vexpand(True)
        self.notebook.append_page(self._build_scanner(), Gtk.Label(label="Сканер"))
        self.notebook.append_page(self._build_spectrum(), Gtk.Label(label="Спектр"))
        self.notebook.append_page(self._build_devices(), Gtk.Label(label="Пристрої"))
        self.notebook.append_page(self._build_uvd(), Gtk.Label(label="UVD-декодер"))
        self.analysis_tab = AnalysisPanel(self)
        self.notebook.append_page(self.analysis_tab.widget, Gtk.Label(label="Аналіз записів"))
        self.notebook.connect("switch-page", self._on_switch_page)

        self.status_label = Gtk.Label(label="Готово", xalign=0)
        self.status_label.add_css_class("muted")
        self.status_label.set_margin_start(12)
        self.status_label.set_margin_end(12)
        self.status_label.set_margin_bottom(6)
        self.status_label.set_margin_top(4)

        root.append(self.notebook)
        root.append(self.status_label)
        self.set_titlebar(header)
        self.set_child(root)

    def _build_uvd(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        page.set_margin_top(10)
        page.set_margin_start(10)
        page.set_margin_end(10)
        page.set_margin_bottom(8)

        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        title = Gtk.Label(label="UVD-декодер · 740 МГц", xalign=0)
        title.add_css_class("section-title")
        header.append(title)
        self.uvd_status_label = Gtk.Label(
            label="Сканер не вибраний. Декодер не працює.", xalign=0
        )
        self.uvd_status_label.add_css_class("muted")
        self.uvd_status_label.set_wrap(True)
        self.uvd_status_label.set_selectable(True)
        header.append(self.uvd_status_label)
        hint = Gtk.Label(
            label=(
                "Щоб увімкнути декодер, відкрийте вкладку «Пристрої» і виберіть для "
                "потрібного SDR роль «UVD-декодер (740 МГц)». Без вибраного сканера декодер "
                "не працює. Приймач автоматично настроюється на 740 МГц (2 MS/s; для Fobos — "
                "8 MS/s із програмною децимацією)."
            ),
            xalign=0,
        )
        hint.add_css_class("muted")
        hint.set_wrap(True)
        header.append(hint)
        page.append(header)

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
        page.append(frame)
        return page

    def _apply_uvd(self, uvd: dict | None) -> None:
        if not hasattr(self, "uvd_status_label"):
            return
        self._uvd_state = dict(uvd) if isinstance(uvd, dict) else None
        if not isinstance(uvd, dict):
            self.uvd_status_label.set_text("UVD-декодер: немає даних від сервера.")
            self.uvd_status_label.set_css_classes(["muted"])
            self.uvd_text.get_buffer().set_text("")
            self._uvd_ui_key = ""
            return
        selected = bool(uvd.get("selected"))
        running = bool(uvd.get("running"))
        status = str(uvd.get("status") or "—")
        if not selected:
            self.uvd_status_label.set_text(
                "Сканер не вибраний. Декодер не працює. У вкладці «Пристрої» виберіть "
                "роль «UVD-декодер (740 МГц)» для потрібного SDR."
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

    def _build_devices(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        page.set_margin_top(10)
        page.set_margin_start(10)
        page.set_margin_end(10)
        page.set_margin_bottom(8)

        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        title = Gtk.Label(label="Пристрої та розподіл роботи", xalign=0)
        title.add_css_class("section-title")
        header.append(title)
        self.devices_summary_label = Gtk.Label(label="Підключені SDR і їхні ролі у мульти-SDR.", xalign=0)
        self.devices_summary_label.add_css_class("muted")
        self.devices_summary_label.set_wrap(True)
        header.append(self.devices_summary_label)
        hint = Gtk.Label(
            label=(
                "Роль визначає, чим займається приймач: «Спектр» тримає панораму й ручне "
                "прослуховування, «Сканер» ходить по частотах профілю та записує сигнали, "
                "«Універсальний» може і те, і те. Смуга (Fs) задається окремо для кожного приймача."
            ),
            xalign=0,
        )
        hint.add_css_class("muted")
        hint.set_wrap(True)
        header.append(hint)
        page.append(header)

        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._devices_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        scroller.set_child(self._devices_box)
        page.append(scroller)

        self._devices_rows: dict[str, dict] = {}
        self._devices_ui_key = ""
        self._devices_syncing = False
        return page

    def _device_activity_text(self, device: dict) -> str:
        if device.get("connected") is False:
            error = str(device.get("error") or "").strip()
            return f"очікування: {error}" if error else "очікування підключення"
        activity = str(device.get("activity") or "")
        return {
            "scanning": "сканерить частоти профілю",
            "recording": "знайшов сигнал — записує",
            "listening": "ручне прослуховування (VFO)",
            "spectrum": "показує спектр / панораму",
            "uvd": "UVD-декодер: приймає 740 МГц",
            "scan_ready": "готовий сканувати частоти",
            "standby": "у резерві",
        }.get(activity, "підключено")

    @staticmethod
    def _device_center_text(device: dict) -> str:
        parts: list[str] = []
        try:
            center = float(device.get("center_hz") or 0)
        except (TypeError, ValueError):
            center = 0.0
        try:
            span = float(device.get("span_hz") or device.get("desired_rate") or 0)
        except (TypeError, ValueError):
            span = 0.0
        try:
            fs = float(device.get("desired_rate") or device.get("sample_rate") or 0)
        except (TypeError, ValueError):
            fs = 0.0
        if center > 0:
            parts.append(f"центр {center / 1e6:.4f} МГц")
        if span > 0:
            parts.append(f"смуга {span / 1e6:.3g} МГц")
        if fs > 0:
            parts.append(f"Fs {fs / 1e6:.3g} MS/s")
        return " · ".join(parts)

    def _send_device_config(self, dev_id: str, **fields) -> None:
        if getattr(self, "_devices_syncing", False):
            return
        if not self.connected:
            return
        payload = {"type": "device_config", "id": dev_id}
        payload.update(fields)
        self.backend.send(payload)

    def _render_devices_tab(self) -> None:
        box = getattr(self, "_devices_box", None)
        if box is None:
            return
        devices = list(getattr(self, "_state_devices", []) or [])
        multi = len(devices) > 1 or bool(getattr(self, "_hello_device", {}).get("driver") == "multi")
        key = repr((multi, [
            (
                item.get("id"), item.get("connected", True), item.get("work_role", "both"),
                item.get("desired_rate"), tuple(item.get("rate_choices") or []),
                item.get("driver"), item.get("name"), item.get("tuner"),
                item.get("lna_db"), item.get("vga_db"), item.get("amp"),
                item.get("bias_tee"), item.get("baseband_filter_hz"),
                item.get("antenna"), item.get("wire_format"),
                item.get("num_recv_frames"), item.get("recv_frame_size"),
                item.get("master_clock_rate"), item.get("clock_source"), item.get("time_source"),
                item.get("ppm"), item.get("offset_tuning"),
                item.get("direct_sampling"), item.get("digital_agc"),
            )
            for item in devices
        ]))
        if key != getattr(self, "_devices_ui_key", ""):
            self._devices_ui_key = key
            self._rebuild_devices_tab(devices, multi)
        if hasattr(self, "devices_summary_label"):
            connected = sum(1 for d in devices if d.get("connected", True))
            if not devices:
                summary = "Пристрої не знайдені. Підключіть SDR до сервера."
            elif multi:
                summary = (
                    f"{connected} з {len(devices)} підключено · мульти-SDR: ролі, смуга й "
                    "параметри приймачів налаштовуються окремо."
                )
            else:
                summary = (
                    "1 приймач: можна призначити роль «UVD-декодер (740 МГц)» "
                    "або користуватись як універсальним."
                )
            self.devices_summary_label.set_text(summary)
        rows = getattr(self, "_devices_rows", {})
        for device in devices:
            row = rows.get(str(device.get("id") or ""))
            if not row:
                continue
            try:
                row["activity"].set_text(self._device_activity_text(device))
                row["center"].set_text(self._device_center_text(device))
            except Exception:  # noqa: BLE001
                pass

    def _rebuild_devices_tab(self, devices: list[dict], multi: bool) -> None:
        box = getattr(self, "_devices_box", None)
        if box is None:
            return
        self._devices_syncing = True
        try:
            child = box.get_first_child()
            while child is not None:
                nxt = child.get_next_sibling()
                box.remove(child)
                child = nxt
            self._devices_rows = {}
            if not devices:
                empty = Gtk.Label(label="Немає підключених пристроїв.", xalign=0)
                empty.add_css_class("muted")
                box.append(empty)
                return
            role_values = ["both", "spectrum", "scan", "uvd"]
            role_labels = [
                "Універсальний (спектр + скан)",
                "Тільки спектр / панорама",
                "Тільки сканер частот",
                "UVD-декодер (740 МГц)",
            ]

            def nearest_index(values: list[float], current: object) -> int:
                try:
                    target = float(current)
                except (TypeError, ValueError):
                    target = 0.0
                return min(range(len(values)), key=lambda i: abs(values[i] - target))

            for device in devices:
                dev_id = str(device.get("id") or "")
                connected = device.get("connected", True) is not False
                card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
                card.add_css_class("card")
                card.set_margin_top(2)
                card.set_margin_bottom(2)

                top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
                info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                info.set_hexpand(True)
                name = Gtk.Label(label=str(device.get("name") or dev_id), xalign=0)
                name.add_css_class("bold")
                info.append(name)
                sub_parts = [str(device.get("driver") or ""), dev_id]
                tuner = str(device.get("tuner") or "").strip()
                if tuner and tuner != device.get("driver"):
                    sub_parts.append(tuner)
                sub = Gtk.Label(label=" · ".join(p for p in sub_parts if p), xalign=0)
                sub.add_css_class("muted")
                info.append(sub)
                activity = Gtk.Label(label=self._device_activity_text(device), xalign=0)
                activity.add_css_class("accent")
                activity.set_wrap(True)
                info.append(activity)
                center = Gtk.Label(label=self._device_center_text(device), xalign=0)
                center.add_css_class("muted")
                center.set_wrap(True)
                info.append(center)
                top.append(info)

                role_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                role_box.set_size_request(240, -1)
                role_cap = Gtk.Label(label="Роль у мульти-SDR", xalign=0)
                role_cap.add_css_class("muted")
                role_box.append(role_cap)
                role_dd = Gtk.DropDown.new_from_strings(role_labels)
                work_role = str(device.get("work_role") or "both").lower()
                role_dd.set_selected(role_values.index(work_role) if work_role in role_values else 0)
                role_dd.set_sensitive(connected)
                role_dd.connect(
                    "notify::selected",
                    lambda dd, _pspec, did=dev_id, old=work_role: self._on_device_role_changed(dd, did, old),
                )
                role_box.append(role_dd)
                top.append(role_box)

                rate_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                rate_box.set_size_request(140, -1)
                rate_cap = Gtk.Label(label="Смуга (Fs), MS/s", xalign=0)
                rate_cap.add_css_class("muted")
                rate_box.append(rate_cap)
                rates = []
                for value in list(device.get("rate_choices") or []):
                    try:
                        hz = int(value)
                    except (TypeError, ValueError):
                        continue
                    if hz > 0 and hz not in rates:
                        rates.append(hz)
                try:
                    desired = int(device.get("desired_rate") or device.get("sample_rate") or 0)
                except (TypeError, ValueError):
                    desired = 0
                if desired > 0 and desired not in rates:
                    rates.append(desired)
                rates.sort()
                rate_labels = [f"{hz / 1e6:.3g} MS/s" for hz in rates]
                rate_dd = Gtk.DropDown.new_from_strings(rate_labels or ["—"])
                if rates and desired in rates:
                    rate_dd.set_selected(rates.index(desired))
                rate_dd.set_sensitive(
                    len(rates) > 1
                    and work_role != "uvd"
                    and connected
                )
                rate_dd.set_tooltip_text(
                    "Для UVD-декодера смуга фіксована: 2 MS/s (Fobos — 8 MS/s із децимацією до 2 MS/s)."
                    if work_role == "uvd"
                    else "Ширина IQ-смуги (частота дискретизації) цього приймача в мульти-SDR."
                )
                rate_dd.connect(
                    "notify::selected",
                    lambda dd, _pspec, did=dev_id, values=rates, old=desired: self._on_device_rate_changed(
                        dd, did, values, old
                    ),
                )
                rate_box.append(rate_dd)
                top.append(rate_box)
                card.append(top)

                # ---- hardware settings: caption left, control right ----------
                lna_choices = list(device.get("lna_choices") or [])
                has_options = any(
                    bool(device.get(flag))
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
                if lna_choices or has_options:
                    is_uhd = str(device.get("driver") or "").lower() in ("b200", "uhd")
                    cells: list[Gtk.Widget] = []

                    def add_setting(control: Gtk.Widget, caption: str) -> None:
                        cell = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                        cap = Gtk.Label(label=caption, xalign=0)
                        cap.add_css_class("muted")
                        cap.set_size_request(125, -1)
                        cap.set_line_wrap(True)
                        cap.set_valign(Gtk.Align.CENTER)
                        cell.append(cap)
                        if isinstance(control, Gtk.CheckButton):
                            control.set_halign(Gtk.Align.START)
                        else:
                            control.set_hexpand(True)
                            control.set_halign(Gtk.Align.FILL)
                        cell.append(control)
                        cells.append(cell)

                    def make_dropdown(
                        items: list[tuple[str, object]],
                        active: int,
                        on_pick,
                    ) -> Gtk.DropDown:
                        labels = [label for label, _value in items] or ["—"]
                        dd = Gtk.DropDown.new_from_strings(labels)
                        if 0 <= active < len(labels):
                            dd.set_selected(active)
                        dd.set_sensitive(connected)
                        dd.connect(
                            "notify::selected",
                            lambda widget, _pspec, cb=on_pick: cb(widget.get_selected()),
                        )
                        return dd

                    if lna_choices:
                        lna_values = [float(x) for x in lna_choices]
                        lna_items = [(f"{value:g} дБ", value) for value in lna_values]
                        lna_active = nearest_index(lna_values, device.get("lna_db"))
                        lna_dd = make_dropdown(
                            lna_items,
                            lna_active,
                            lambda idx, d=dev_id, vals=lna_values: self._send_device_config(
                                d, lna_gain=vals[idx]
                            ) if 0 <= idx < len(vals) else None,
                        )
                        lna_dd.set_tooltip_text(
                            "Підсилення приймача USRP B200mini (0–76 дБ, крок 1 дБ)."
                            if is_uhd
                            else "LNA — підсилювач радіочастотного входу (чутливість до слабких сигналів)."
                        )
                        add_setting(lna_dd, "Підсилення RX" if is_uhd else "LNA")

                        if device.get("vga_supported", True) is not False:
                            try:
                                vga_min = float(device.get("vga_min") or 0.0)
                                vga_max = float(device.get("vga_max") if device.get("vga_max") is not None else 62.0)
                                vga_step = float(device.get("vga_step") or 2.0)
                            except (TypeError, ValueError):
                                vga_min, vga_max, vga_step = 0.0, 62.0, 2.0
                            if vga_step <= 0:
                                vga_step = 2.0
                            vga_values: list[float] = []
                            value = vga_min
                            while value <= vga_max + 1e-6:
                                vga_values.append(round(value, 1))
                                value += vga_step
                            vga_items = [(f"VGA {value:g} дБ", value) for value in vga_values]
                            vga_active = nearest_index(vga_values, device.get("vga_db")) if vga_values else 0
                            vga_dd = make_dropdown(
                                vga_items,
                                vga_active,
                                lambda idx, d=dev_id, vals=vga_values: self._send_device_config(
                                    d, vga_gain=vals[idx]
                                ) if 0 <= idx < len(vals) else None,
                            )
                            vga_dd.set_tooltip_text(
                                "VGA — підсилення базової смуги перед АЦП (рівень без кліпінгу)."
                            )
                            add_setting(vga_dd, "VGA")

                        if bool(device.get("amp_supported")):
                            amp_check = Gtk.CheckButton(label="AMP +14 дБ")
                            amp_check.set_active(bool(device.get("amp")))
                            amp_check.set_sensitive(connected)
                            amp_check.set_tooltip_text(
                                "Додатковий підсилювач HackRF +14 дБ (для потужних станцій краще вимкнути)."
                            )
                            amp_check.connect(
                                "toggled",
                                lambda cb, d=dev_id: self._send_device_config(d, amp=bool(cb.get_active())),
                            )
                            add_setting(amp_check, "Підсилювач")

                    if has_options:
                        if bool(device.get("antenna_supported")):
                            names = [
                                str(item) for item in (device.get("antenna_options") or ["TX/RX", "RX2"])
                                if str(item).strip()
                            ]
                            current = str(device.get("antenna") or "")
                            items = [(name, name) for name in names]
                            active = names.index(current) if current in names else 0
                            dd = make_dropdown(
                                items,
                                active,
                                lambda idx, d=dev_id, vals=names: self._send_device_config(
                                    d, antenna=vals[idx]
                                ) if 0 <= idx < len(vals) else None,
                            )
                            dd.set_tooltip_text(
                                "Вхід антени USRP B200mini: TX/RX (основний) або RX2 (тільки прийом)."
                            )
                            add_setting(dd, "Антена")

                        if bool(device.get("wire_format_supported")):
                            wire_options = [
                                str(item).lower()
                                for item in (device.get("wire_format_options") or ["sc16", "sc12", "sc8"])
                                if str(item).strip()
                            ]
                            wire_labels = {"sc16": "sc16 (16 біт)", "sc12": "sc12 (12 біт)", "sc8": "sc8 (8 біт)"}
                            items = [(wire_labels.get(name, name), name) for name in wire_options]
                            current = str(device.get("wire_format") or "sc16").lower()
                            active = wire_options.index(current) if current in wire_options else 0
                            dd = make_dropdown(
                                items,
                                active,
                                lambda idx, d=dev_id, vals=wire_options: self._send_device_config(
                                    d, wire_format=vals[idx]
                                ) if 0 <= idx < len(vals) else None,
                            )
                            dd.set_tooltip_text(
                                "Формат IQ на USB (otw_format): sc16 — 16 біт, sc12 — 12 біт (-25% трафіку), sc8 — 8 біт (-50% трафіку)."
                            )
                            add_setting(dd, "Формат IQ (USB)")

                        if bool(device.get("num_recv_frames_supported")):
                            frame_options = [
                                int(x) for x in (device.get("num_recv_frames_options") or [16, 32, 64, 128, 256, 512, 1024])
                                if int(x) > 0
                            ]
                            items: list[tuple[str, object]] = [("Авто", None)]
                            items.extend((str(value), value) for value in frame_options)
                            current = device.get("num_recv_frames")
                            active = 0
                            if current not in (None, ""):
                                try:
                                    target = int(current)
                                    if target in frame_options:
                                        active = frame_options.index(target) + 1
                                except (TypeError, ValueError):
                                    active = 0
                            dd = make_dropdown(
                                items,
                                active,
                                lambda idx, d=dev_id, opts=items: self._send_device_config(
                                    d, num_recv_frames=opts[idx][1]
                                ) if 0 <= idx < len(opts) else None,
                            )
                            dd.set_tooltip_text(
                                "Кількість USB-буферів прийому (num_recv_frames). Авто: Windows 64, Linux 256. На Windows 64×12280 дозволяє 50 MS/s sc12 на Rust-ядрі."
                            )
                            add_setting(dd, "USB-буфери, кадрів")

                        if bool(device.get("recv_frame_size_supported")):
                            size_options = [
                                int(x) for x in (device.get("recv_frame_size_options") or [8176, 16360])
                                if int(x) > 0
                            ]
                            items = [("Авто", None)]
                            items.extend((f"{value} Б", value) for value in size_options)
                            current = device.get("recv_frame_size")
                            active = 0
                            if current not in (None, ""):
                                try:
                                    target = int(current)
                                    if target in size_options:
                                        active = size_options.index(target) + 1
                                except (TypeError, ValueError):
                                    active = 0
                            dd = make_dropdown(
                                items,
                                active,
                                lambda idx, d=dev_id, opts=items: self._send_device_config(
                                    d, recv_frame_size=opts[idx][1]
                                ) if 0 <= idx < len(opts) else None,
                            )
                            dd.set_tooltip_text(
                                "Розмір одного USB-буфера прийому (recv_frame_size). Авто: Windows 12280 Б, Linux 16384 Б."
                            )
                            add_setting(dd, "USB-буфер, байт")

                        if bool(device.get("master_clock_rate_supported")):
                            mclk_values = sorted({
                                int(hz) for hz in (device.get("master_clock_rate_choices") or [])
                                if int(hz) > 0
                            })
                            current = device.get("master_clock_rate")
                            if current not in (None, "", 0) and int(current) not in mclk_values:
                                mclk_values.append(int(current))
                                mclk_values.sort()
                            items = [("Авто", None)]
                            items.extend((f"{hz / 1e6:g} МГц", hz) for hz in mclk_values)
                            active = 0
                            if current not in (None, "", 0):
                                try:
                                    target = int(current)
                                    if target in mclk_values:
                                        active = mclk_values.index(target) + 1
                                except (TypeError, ValueError):
                                    active = 0
                            dd = make_dropdown(
                                items,
                                active,
                                lambda idx, d=dev_id, opts=items: self._send_device_config(
                                    d, master_clock_rate=opts[idx][1]
                                ) if 0 <= idx < len(opts) else None,
                            )
                            dd.set_tooltip_text(
                                "master_clock_rate — внутрішня частота АЦП/ЦАП B200mini (5–56 МГц); Авто — UHD підбирає під Fs."
                            )
                            add_setting(dd, "Master clock")

                        if bool(device.get("clock_source_supported")):
                            options = [
                                str(x) for x in (device.get("clock_source_options") or ["internal", "external"])
                                if str(x).strip()
                            ]
                            current = str(device.get("clock_source") or "internal")
                            items = [(name, name) for name in options]
                            active = options.index(current) if current in options else 0
                            dd = make_dropdown(
                                items,
                                active,
                                lambda idx, d=dev_id, vals=options: self._send_device_config(
                                    d, clock_source=vals[idx]
                                ) if 0 <= idx < len(vals) else None,
                            )
                            dd.set_tooltip_text(
                                "clock_source: internal — внутрішній кварц; external — зовнішні 10 МГц на REF IN."
                            )
                            add_setting(dd, "Джерело такту (REF)")

                        if bool(device.get("time_source_supported")):
                            options = [
                                str(x) for x in (device.get("time_source_options") or ["internal", "external"])
                                if str(x).strip()
                            ]
                            current = str(device.get("time_source") or "internal")
                            items = [(name, name) for name in options]
                            active = options.index(current) if current in options else 0
                            dd = make_dropdown(
                                items,
                                active,
                                lambda idx, d=dev_id, vals=options: self._send_device_config(
                                    d, time_source=vals[idx]
                                ) if 0 <= idx < len(vals) else None,
                            )
                            dd.set_tooltip_text("time_source: internal або external (зовнішній 1 PPS).")
                            add_setting(dd, "Джерело часу (PPS)")

                        if bool(device.get("bias_tee_supported")):
                            check = Gtk.CheckButton(label="Bias tee 3.3 В")
                            check.set_active(bool(device.get("bias_tee")))
                            check.set_sensitive(connected)
                            check.set_tooltip_text(
                                "Живлення активної антени / LNA (3.3 В на антенному роз'ємі)."
                            )
                            check.connect(
                                "toggled",
                                lambda cb, d=dev_id: self._send_device_config(d, bias_tee=bool(cb.get_active())),
                            )
                            add_setting(check, "Живлення антени")

                        if bool(device.get("baseband_filter_supported")):
                            filter_values = sorted({
                                float(hz) for hz in (device.get("baseband_filter_choices") or [])
                                if hz is not None and float(hz) > 0
                            })
                            items = [("Авто", None)]
                            items.extend((f"{hz / 1e6:g} МГц", hz) for hz in filter_values)
                            active = 0
                            current = device.get("baseband_filter_hz")
                            if current not in (None, "", 0, 0.0) and filter_values:
                                try:
                                    target = float(current)
                                    best = nearest_index(filter_values, target)
                                    active = best + 1
                                except (TypeError, ValueError):
                                    active = 0
                            dd = make_dropdown(
                                items,
                                active,
                                lambda idx, d=dev_id, opts=items: self._send_device_config(
                                    d, baseband_filter_hz=opts[idx][1]
                                ) if 0 <= idx < len(opts) else None,
                            )
                            dd.set_tooltip_text("Апаратний фільтр НЧ baseband: Авто або фіксована смуга в МГц.")
                            add_setting(dd, "Апаратний фільтр")

                        if bool(device.get("ppm_supported")):
                            try:
                                old_ppm = int(round(float(device.get("ppm") or 0)))
                            except (TypeError, ValueError):
                                old_ppm = 0
                            ppm_entry = Gtk.Entry()
                            ppm_entry.set_text(str(old_ppm))
                            ppm_entry.set_width_chars(8)
                            ppm_entry.set_hexpand(False)
                            ppm_entry.set_sensitive(connected)
                            ppm_entry.set_tooltip_text("Корекція частоти RTL-SDR у ppm (-1000…1000).")

                            def apply_ppm(*_args, d=dev_id, entry=ppm_entry, old=old_ppm):
                                if self._devices_syncing:
                                    return
                                try:
                                    value = int(round(float(entry.get_text().strip().replace(",", "."))))
                                except (TypeError, ValueError):
                                    entry.set_text(str(old))
                                    return
                                if not (-1000 <= value <= 1000):
                                    entry.set_text(str(old))
                                    return
                                if value != old:
                                    self._send_device_config(d, ppm=value)

                            ppm_entry.connect("activate", apply_ppm)
                            focus = Gtk.EventControllerFocus()
                            focus.connect("leave", apply_ppm)
                            ppm_entry.add_controller(focus)
                            add_setting(ppm_entry, "PPM-корекція")

                        if bool(device.get("offset_tuning_supported")):
                            check = Gtk.CheckButton(label="Увімк.")
                            check.set_active(bool(device.get("offset_tuning")))
                            check.set_sensitive(connected)
                            check.set_tooltip_text(
                                "Налаштування R820T (offset tuning): уникає DC-піку в центрі смуги RTL-SDR."
                            )
                            check.connect(
                                "toggled",
                                lambda cb, d=dev_id: self._send_device_config(
                                    d, offset_tuning=bool(cb.get_active())
                                ),
                            )
                            add_setting(check, "Налаштування R820T")

                        if bool(device.get("direct_sampling_supported")):
                            items = [("Вимк", 0), ("I", 1), ("Q (HF)", 2)]
                            try:
                                current = int(device.get("direct_sampling") or 0)
                            except (TypeError, ValueError):
                                current = 0
                            active = next((i for i, (_l, v) in enumerate(items) if v == current), 0)
                            dd = make_dropdown(
                                items,
                                active,
                                lambda idx, d=dev_id, opts=items: self._send_device_config(
                                    d, direct_sampling=int(opts[idx][1])
                                ) if 0 <= idx < len(opts) else None,
                            )
                            dd.set_tooltip_text(
                                "Direct sampling RTL-SDR: Вимк — антенний вхід; I/Q (HF) — пряма вибірка КХ."
                            )
                            add_setting(dd, "Direct sampling")

                        if bool(device.get("digital_agc_supported")):
                            check = Gtk.CheckButton(label="Увімк.")
                            check.set_active(bool(device.get("digital_agc")))
                            check.set_sensitive(connected)
                            check.set_tooltip_text(
                                "Цифровий AGC демодулятора RTL2832U (для слабких сигналів можна вимкнути)."
                            )
                            check.connect(
                                "toggled",
                                lambda cb, d=dev_id: self._send_device_config(
                                    d, digital_agc=bool(cb.get_active())
                                ),
                            )
                            add_setting(check, "AGC RTL2832U")

                    if cells:
                        settings_grid = Gtk.Grid(column_spacing=18, row_spacing=8)
                        settings_grid.set_column_homogeneous(True)
                        for index, cell in enumerate(cells):
                            settings_grid.attach(cell, index % 2, index // 2, 1, 1)
                        card.append(settings_grid)

                box.append(card)
                self._devices_rows[dev_id] = {
                    "activity": activity,
                    "center": center,
                    "role": role_dd,
                    "rate": rate_dd,
                }
        finally:
            self._devices_syncing = False

    def _on_device_role_changed(self, dropdown, dev_id: str, old_role: str) -> None:
        if getattr(self, "_devices_syncing", False):
            return
        values = ["both", "spectrum", "scan", "uvd"]
        index = dropdown.get_selected()
        if not (0 <= index < len(values)):
            return
        role = values[index]
        if role == old_role:
            return
        if self.connected:
            self.backend.send({"type": "device_config", "id": dev_id, "role": role})
            label = {
                "uvd": "UVD-декодер (740 МГц)",
                "spectrum": "Тільки спектр / панорама",
                "scan": "Тільки сканер частот",
                "both": "Універсальний",
            }.get(role, role)
            self._status(f"Роль приймача змінено: {label}")

    def _on_device_rate_changed(self, dropdown, dev_id: str, rates: list[int], old_rate: int) -> None:
        if getattr(self, "_devices_syncing", False):
            return
        index = dropdown.get_selected()
        if not (0 <= index < len(rates)):
            return
        hz = rates[index]
        if hz == old_rate:
            return
        if self.connected:
            self.backend.send({"type": "device_config", "id": dev_id, "sample_rate": hz})
            self._status(f"Смугу приймача змінено: {hz / 1e6:.3g} MS/s")

    def _build_scanner(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        page.set_margin_top(10)
        page.set_margin_start(10)
        page.set_margin_end(10)
        page.set_margin_bottom(8)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("card")
        card.set_margin_top(0)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.state_label = Gtk.Label(label="idle")
        self.state_label.add_css_class("pill")
        self.freq_label = Gtk.Label(label="—")
        self.freq_label.add_css_class("big")
        self.mode_label = Gtk.Label(label="")
        self.mode_label.add_css_class("muted")
        row.append(self.state_label)
        row.append(self.freq_label)
        row.append(self.mode_label)

        grid = Gtk.Grid(column_spacing=12, row_spacing=2)
        left0 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        left0.set_size_request(175, -1)
        capt0 = Gtk.Label(label="Сила сигналу")
        capt0.add_css_class("muted")
        self.rssi_label = Gtk.Label(label="—", xalign=0)
        self.rssi_label.add_css_class("accent")
        left0.append(capt0)
        left0.append(self.rssi_label)

        self.rssi_bar = Gtk.ProgressBar()
        self.rssi_bar.set_hexpand(True)
        self.rssi_bar.set_valign(Gtk.Align.CENTER)
        ticks = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        ticks.set_homogeneous(True)
        for label in ["-120 dB", "-100", "-80", "-60", "-40", "-20", "0 dB"]:
            tick = Gtk.Label(label=label)
            tick.add_css_class("ticks")
            ticks.append(tick)
        bars0 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        bars0.append(self.rssi_bar)
        bars0.append(ticks)
        grid.attach(left0, 0, 0, 1, 1)
        grid.attach(bars0, 1, 0, 1, 1)

        left1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        left1.set_size_request(175, -1)
        capt1 = Gtk.Label(label="SNR")
        capt1.add_css_class("muted")
        self.snr_label = Gtk.Label(label="—", xalign=0)
        self.snr_label.add_css_class("accent")
        left1.append(capt1)
        left1.append(self.snr_label)
        self.snr_bar = Gtk.ProgressBar()
        self.snr_bar.set_hexpand(True)
        self.snr_bar.set_valign(Gtk.Align.CENTER)
        grid.attach(left1, 0, 1, 1, 1)
        grid.attach(self.snr_bar, 1, 1, 1, 1)

        self.decoder_label = Gtk.Label(label="", xalign=0)
        self.decoder_label.add_css_class("muted")
        self.decoder_label.set_wrap(True)
        self.decoder_label.set_visible(False)

        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        start = Gtk.Button(label="▶ Сканувати")
        start.add_css_class("primary")
        start.connect("clicked", lambda *_: self.backend.send({"type": "start"}))
        stop = Gtk.Button(label="■ Стоп")
        stop.connect("clicked", lambda *_: self._stop_scanning())
        self.live_button = Gtk.Button(label="🔇 Live")
        self.live_button.connect("clicked", lambda *_: self._toggle_live())
        self.tune_entry = Gtk.Entry()
        self.tune_entry.set_width_chars(8)
        self.tune_entry.set_text("103.8856")
        self.tune_entry.connect("activate", lambda *_: self._on_tune())
        tune_up = Gtk.Button(label="▲")
        tune_up.set_tooltip_text("Крок вгору")
        tune_up.connect("clicked", lambda *_: self._step_tune(self.tune_entry, +1, "tune"))
        tune_down = Gtk.Button(label="▼")
        tune_down.set_tooltip_text("Крок вниз")
        tune_down.connect("clicked", lambda *_: self._step_tune(self.tune_entry, -1, "tune"))
        self.step_entry = Gtk.Entry()
        self.step_entry.set_width_chars(4)
        self.step_entry.set_text(str(load_client_settings().get("step_khz", 5.0)))
        self.step_entry.connect("changed", self._on_step_changed)
        self.tune_mode = Gtk.DropDown.new_from_strings(SPEC_MODES)
        self.tune_mode.set_selected(4)  # wfm
        self.tune_mode.connect("notify::selected", self._on_tune_mode_changed)
        tune_button = Gtk.Button(label="Налаштувати")
        tune_button.connect("clicked", lambda *_: self._on_tune())
        self._manual_record_btn = Gtk.Button(label="● Запис")
        self._manual_record_btn.add_css_class("danger-outline")
        self._manual_record_btn.set_tooltip_text("Ручний запис поточного сигналу")
        self._manual_record_btn.connect("clicked", lambda *_: self._toggle_manual_record())

        def caption(text: str) -> Gtk.Label:
            label = Gtk.Label(label=text)
            label.add_css_class("muted")
            return label

        controls.append(start)
        controls.append(stop)
        controls.append(self.live_button)
        controls.append(caption("Ручна частота"))
        controls.append(self.tune_entry)
        controls.append(caption("MHz"))
        controls.append(tune_up)
        controls.append(tune_down)
        controls.append(caption("Крок"))
        controls.append(self.step_entry)
        controls.append(caption("кГц"))
        controls.append(caption("Режим"))
        controls.append(self.tune_mode)
        controls.append(tune_button)
        controls.append(self._manual_record_btn)

        card.append(row)
        card.append(grid)
        card.append(self.decoder_label)
        card.append(controls)

        self._settings_toggle_btn = Gtk.Button(label="▸  Налаштування частот")
        self._settings_toggle_btn.connect("clicked", lambda *_: self._toggle_settings_panel())
        self._ignored_freqs_btn = Gtk.Button(label="Пропущені частоти…")
        self._ignored_freqs_btn.set_tooltip_text(
            "Редагувати список частот, які сканер бачить, але не записує"
        )
        self._ignored_freqs_btn.connect("clicked", lambda *_: self._open_ignored_freqs())
        self._record_filter_btn = Gtk.Button(label="Фільтр запису…")
        self._record_filter_btn.set_tooltip_text(
            "Що саме записувати: голос/музику, слабкий голос у шумі, тон/несучу — "
            "та пороги кожного детектора"
        )
        self._record_filter_btn.connect("clicked", lambda *_: self._open_record_filter())
        top_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        top_btns.append(self._settings_toggle_btn)
        top_btns.append(self._ignored_freqs_btn)
        top_btns.append(self._record_filter_btn)

        self.settings_panel = self._build_profile()
        self.recordings_panel = self._build_recordings()
        self.scan_stack = Gtk.Stack()
        self.scan_stack.set_vexpand(True)
        self.scan_stack.set_hexpand(True)
        self.scan_stack.add_named(self.settings_panel, "settings")
        self.scan_stack.add_named(self.recordings_panel, "recordings")
        self.scan_stack.set_visible_child_name("recordings")

        page.append(card)
        page.append(top_btns)
        page.append(self.scan_stack)
        return page

    def _toggle_settings_panel(self) -> None:
        self._settings_open = not self._settings_open
        self.scan_stack.set_visible_child_name("settings" if self._settings_open else "recordings")
        self._settings_toggle_btn.set_label(
            "▾  Налаштування частот" if self._settings_open else "▸  Налаштування частот"
        )

    def _update_ignored_freqs_btn(self) -> None:
        if not hasattr(self, "_ignored_freqs_btn"):
            return
        count = len(self._ignored_freqs)
        self._ignored_freqs_btn.set_label(
            f"Пропущені частоти ({count})…" if count else "Пропущені частоти…"
        )

    def _open_ignored_freqs(self) -> None:
        if IgnoredFreqsDialog is None:
            self._message("Пропущені частоти", "Модуль діалогів недоступний.", warn=True)
            return

        def on_apply(freqs: list[int]) -> None:
            new = {int(f) for f in freqs if int(f) > 0}
            old = set(self._ignored_freqs)
            for freq in sorted(new - old):
                self.backend.send({"type": "ignore_freq", "freq": freq, "ignored": True})
            for freq in sorted(old - new):
                self.backend.send({"type": "ignore_freq", "freq": freq, "ignored": False})
            self._ignored_freqs = new
            self._update_ignored_freqs_btn()
            self._status(f"Пропущені частоти: {len(new)}")

        dialog = IgnoredFreqsDialog(self, sorted(self._ignored_freqs), on_apply)
        self._ignored_dialog = dialog
        dialog.connect("destroy", lambda *_: setattr(self, "_ignored_dialog", None))
        dialog.present()

    def _apply_record_filter_config(self, message: dict) -> None:
        cfg = message.get("record_filter")
        if isinstance(cfg, dict):
            merged = dict(RECORD_FILTER_DEFAULTS)
            merged.update({k: v for k, v in cfg.items() if k in RECORD_FILTER_DEFAULTS})
            self._record_filter = merged
        builtins = message.get("record_filter_builtins")
        if isinstance(builtins, dict):
            self._record_filter_builtins = {
                str(k): dict(v) for k, v in builtins.items() if isinstance(v, dict)
            }
        presets = message.get("record_filter_presets")
        if isinstance(presets, dict):
            self._record_filter_presets = {
                str(k): dict(v) for k, v in presets.items() if isinstance(v, dict)
            }

    def _open_record_filter(self) -> None:
        if RecordFilterDialog is None:
            self._message("Фільтр запису", "Модуль діалогів недоступний.", warn=True)
            return

        def on_apply(filter_data: dict) -> None:
            self._record_filter = dict(filter_data)
            self.backend.send({"type": "record_filter", "filter": dict(filter_data)})
            self._status("фільтр запису збережено")

        def on_save_preset(name: str, filter_data: dict) -> None:
            self._record_filter_presets[str(name)] = dict(filter_data)
            self.backend.send({
                "type": "record_filter_preset", "name": str(name),
                "filter": dict(filter_data),
            })

        def on_delete_preset(name: str) -> None:
            self._record_filter_presets.pop(str(name), None)
            self.backend.send({"type": "record_filter_preset_delete", "name": str(name)})

        dialog = RecordFilterDialog(
            self, self._record_filter, self._record_filter_builtins,
            self._record_filter_presets, on_apply, on_save_preset, on_delete_preset,
        )
        self._record_filter_dialog = dialog
        dialog.connect("destroy", lambda *_: setattr(self, "_record_filter_dialog", None))
        dialog.present()

    def _on_wideband_controls_changed(self, _widget=None) -> None:
        if self._syncing_wideband:
            return
        self._wb_dirty = True

    def _send_wideband_config(self, show_errors: bool = False) -> bool:
        if not hasattr(self, "wb_channels_entry"):
            return True
        try:
            channels = int(float(self.wb_channels_entry.get_text().strip().replace(",", ".")))
        except (TypeError, ValueError):
            channels = 3
        channels = max(1, min(32, channels))
        self.wb_channels_entry.set_text(str(channels))
        try:
            tile_percent = _normalize_wideband_tile_percent(self.wb_tile_entry.get_text().strip() or "0")
        except (TypeError, ValueError):
            if show_errors:
                self._status("Некоректна ширина плитки: потрібно 0 або 5…100 %")
            return False
        self.wb_tile_entry.set_text("0" if tile_percent == 0 else f"{tile_percent:g}")
        nearest = bool(self.wb_nearest_peak_check.get_active())
        self._wb_dirty = False
        if self.connected:
            self.backend.send({
                "type": "wideband_config", "channels": channels,
                "tile_percent": tile_percent, "nearest_peak": nearest,
            })
        return True

    # ---------------------------------------------------------- spectrum
    def _build_spectrum(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        page.set_margin_top(8)
        page.set_margin_start(10)
        page.set_margin_end(10)
        page.set_margin_bottom(6)

        self.spec_signal = Gtk.Label(label="")
        self.spec_signal_value = "—"

        # Toolbar in the Windows style: small captions above compact controls,
        # horizontally scrollable so no field is ever clipped on narrow windows.
        toolbar_scroll = Gtk.ScrolledWindow()
        toolbar_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        toolbar_scroll.set_overlay_scrolling(True)
        toolbar_scroll.set_min_content_height(58)
        toolbar_scroll.set_hexpand(True)
        row0 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row0.set_valign(Gtk.Align.START)
        row0.set_margin_start(2)
        row0.set_margin_end(2)
        row0.set_margin_bottom(2)

        def tool(caption: str, widget: Gtk.Widget, width: int = -1, tooltip: str = "") -> Gtk.Box:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            lab = Gtk.Label(label=caption, xalign=0)
            lab.add_css_class("hint")
            box.append(lab)
            if width > 0:
                widget.set_size_request(width, -1)
            widget.set_valign(Gtk.Align.CENTER)
            if tooltip:
                widget.set_tooltip_text(tooltip)
            box.append(widget)
            return box

        def button_slot(widget: Gtk.Widget) -> Gtk.Box:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            spacer = Gtk.Label(label=" ")
            spacer.add_css_class("hint")
            box.append(spacer)
            widget.set_valign(Gtk.Align.CENTER)
            box.append(widget)
            return box

        freq_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
        self.spec_tune_entry = Gtk.Entry()
        self.spec_tune_entry.set_width_chars(8)
        self.spec_tune_entry.set_size_request(94, -1)
        self.spec_tune_entry.set_text("103.8856")
        self.spec_tune_entry.set_tooltip_text(
            "Центральна частота панорами, MHz (Enter — застосувати, ↑/↓ — крок підстройки)"
        )
        self.spec_tune_entry.connect("activate", lambda *_: self._on_spec_tune_clicked())
        freq_row.append(self.spec_tune_entry)
        spec_up = Gtk.Button(label="▲")
        spec_up.set_tooltip_text("На крок вгору")
        spec_up.set_size_request(24, -1)
        spec_up.connect("clicked", lambda *_: self._step_tune(self.spec_tune_entry, +1, "spec"))
        spec_down = Gtk.Button(label="▼")
        spec_down.set_tooltip_text("На крок вниз")
        spec_down.set_size_request(24, -1)
        spec_down.connect("clicked", lambda *_: self._step_tune(self.spec_tune_entry, -1, "spec"))
        freq_row.append(spec_up)
        freq_row.append(spec_down)
        row0.append(tool("Частота, MHz", freq_row))

        self.spec_step_entry = Gtk.Entry()
        self.spec_step_entry.set_width_chars(4)
        self.spec_step_entry.set_text(self.step_entry.get_text())
        self.spec_step_entry.set_tooltip_text("Крок підстройки, кГц (спільний зі вкладкою «Сканер»)")
        self.spec_step_entry.connect("changed", self._on_step_changed)
        row0.append(tool("Крок, кГц", self.spec_step_entry, 56))

        self.spec_mode_dd = Gtk.DropDown.new_from_strings(SPEC_MODES)
        self.spec_mode_dd.set_selected(4)
        self.spec_mode_dd.connect("notify::selected", self._on_spec_mode_changed)
        row0.append(tool("Режим", self.spec_mode_dd, 64))

        self.spec_bw_entry = Gtk.Entry()
        self.spec_bw_entry.set_width_chars(4)
        self.spec_bw_entry.set_text("200")
        self.spec_bw_entry.set_tooltip_text(
            "Ширина каналу демодулятора, кГц. Можна також тягнути помаранчеві лінії на графіку."
        )
        self.spec_bw_entry.connect("activate", lambda *_: self._on_spec_bw_committed())
        bw_focus = Gtk.EventControllerFocus()
        bw_focus.connect("leave", lambda *_: self._on_spec_bw_committed())
        self.spec_bw_entry.add_controller(bw_focus)
        row0.append(tool("Смуга, кГц", self.spec_bw_entry, 58))

        self.spec_channel_filter_dd = Gtk.DropDown.new_from_strings(
            [label for _key, label in FILTER_WINDOW_CHOICES]
        )
        filter_keys = [key for key, _label in FILTER_WINDOW_CHOICES]
        if self._channel_filter_window in filter_keys:
            self.spec_channel_filter_dd.set_selected(filter_keys.index(self._channel_filter_window))
        self.spec_channel_filter_dd.connect("notify::selected", self._on_channel_filter_changed)
        row0.append(tool(
            "Фільтр", self.spec_channel_filter_dd, 148,
            "Вікно цифрового фільтра каналу (як у SDR#). Blackman-Harris 4 дає "
            "найвище придушення сусідніх станцій і шумів.",
        ))

        order_labels = [label for _value, label in FILTER_ORDER_CHOICES]
        self.spec_order_dd = Gtk.DropDown.new_from_strings(order_labels)
        order_values = [value for value, _label in FILTER_ORDER_CHOICES]
        if self._channel_filter_order in order_values:
            self.spec_order_dd.set_selected(order_values.index(self._channel_filter_order))
        self.spec_order_dd.connect("notify::selected", self._on_filter_order_changed)
        row0.append(tool(
            "Порядок", self.spec_order_dd, 68,
            "Порядок (кількість відліків) фільтра каналу. Авто = 250 для WFM і "
            "1000 для інших режимів (як у SDR#).",
        ))

        spec_tune = Gtk.Button(label="Налаштувати")
        spec_tune.connect("clicked", lambda *_: self._on_spec_tune_clicked())
        row0.append(button_slot(spec_tune))
        self.spec_live_button = Gtk.Button(label="🔇 Live")
        self.spec_live_button.connect("clicked", lambda *_: self._toggle_live())
        self.spec_live_button.set_tooltip_text("Увімкнути / вимкнути прослуховування звуку")
        row0.append(button_slot(self.spec_live_button))

        self.spec_filter_dd = Gtk.DropDown.new_from_strings(live_audio_filter.LIVE_MODE_LABELS)
        self.spec_filter_dd.set_tooltip_text(
            "Обробка живого звуку на клієнті (типово вимкнено): очищення мовлення як в аналізі, "
            "смуги голос/авіа/FM/широкий. Записи на сервері не змінюються."
        )
        self._spec_filter_syncing = True
        try:
            if self.live_filter_mode in live_audio_filter.LIVE_MODE_KEYS:
                self.spec_filter_dd.set_selected(
                    live_audio_filter.LIVE_MODE_KEYS.index(self.live_filter_mode)
                )
        finally:
            self._spec_filter_syncing = False
        self.spec_filter_dd.connect("notify::selected", self._on_live_filter_changed)
        row0.append(tool("Фільтр звуку", self.spec_filter_dd, 196))

        self.iq_record_button = Gtk.Button(label="⏺ IQ")
        self.iq_record_button.set_tooltip_text("Записати сирий IQ-потік із донгла (cu8) для аналізу")
        self.iq_record_button.connect("clicked", lambda *_: self._toggle_iq_record())
        row0.append(button_slot(self.iq_record_button))

        self.spec_fft_dd = Gtk.DropDown.new_from_strings([str(v) for v in FFT_OPTIONS])
        if self._fft in FFT_OPTIONS:
            self.spec_fft_dd.set_selected(FFT_OPTIONS.index(self._fft))
        self.spec_fft_dd.connect("notify::selected", self._on_spec_fft_changed)
        row0.append(tool("FFT", self.spec_fft_dd, 68, "Розмір FFT для спектра/водоспаду"))

        self.span_dropdown = Gtk.DropDown.new_from_strings(["—"])
        self.span_dropdown.set_tooltip_text(
            "Ширина панорами: для одного приймача — частота дискретизації, "
            "для двох і більше — перекриття 0/10/25/50 %"
        )
        self.span_dropdown.connect("notify::selected", self._on_span_selected)
        row0.append(tool("Огляд", self.span_dropdown, 132))

        toolbar_scroll.set_child(row0)

        # Colour-coded legend of which receiver feeds each panorama slice.
        self.spec_slice_legend = Gtk.FlowBox()
        self.spec_slice_legend.set_selection_mode(Gtk.SelectionMode.NONE)
        self.spec_slice_legend.set_max_children_per_line(8)
        self.spec_slice_legend.set_column_spacing(14)
        self.spec_slice_legend.set_row_spacing(2)
        self.spec_slice_legend.set_valign(Gtk.Align.START)
        self.spec_slice_legend.set_visible(False)

        self.spec_area = Gtk.DrawingArea()
        self.spec_area.set_vexpand(True)
        self.spec_area.set_hexpand(True)
        self.spec_area.set_size_request(420, 340)
        self.spec_area.set_draw_func(self._draw_spectrum)
        spec_click = Gtk.GestureClick()
        spec_click.connect("pressed", self._on_spec_click)
        self.spec_area.add_controller(spec_click)
        spec_drag = Gtk.GestureDrag()
        spec_drag.connect("drag-begin", self._on_spec_drag_begin)
        spec_drag.connect("drag-update", self._on_spec_drag_update)
        spec_drag.connect("drag-end", self._on_spec_drag_end)
        self.spec_area.add_controller(spec_drag)
        spec_motion = Gtk.EventControllerMotion()
        spec_motion.connect("motion", self._on_spec_motion)
        spec_motion.connect("leave", self._on_spec_leave)
        self.spec_area.add_controller(spec_motion)
        spec_scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL)
        spec_scroll.connect("scroll", self._on_spec_scroll)
        self.spec_area.add_controller(spec_scroll)

        # Right-hand "ВИГЛЯД" card, matching the Analysis tab display card:
        # same 118 px width, 24×80 vertical sliders, full-height card.
        panel_scroller = Gtk.ScrolledWindow()
        panel_scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        panel_scroller.set_size_request(118, -1)
        panel_scroller.set_hexpand(False)
        panel_scroller.set_vexpand(True)
        panel_scroller.set_valign(Gtk.Align.FILL)
        panel_scroller.set_halign(Gtk.Align.FILL)
        panel_scroller.add_css_class("panel")
        panel_scroller.add_css_class("spec-display")
        try:
            panel_scroller.set_propagate_natural_width(False)
            panel_scroller.set_propagate_natural_height(False)
            panel_scroller.set_overlay_scrolling(False)
        except Exception:  # noqa: BLE001
            pass
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        panel.set_halign(Gtk.Align.FILL)
        panel.set_valign(Gtk.Align.START)
        title = Gtk.Label(label="ВИГЛЯД")
        title.add_css_class("section-title")
        title.set_halign(Gtk.Align.CENTER)
        panel.append(title)

        def add_vscale(name: str, caption: str, lo: float, hi: float, step: float,
                       value: float, digits: int, tooltip: str = "") -> None:
            block = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            block.set_halign(Gtk.Align.CENTER)
            block.set_valign(Gtk.Align.CENTER)
            block.set_margin_top(4)
            val_label = Gtk.Label(label="")
            val_label.add_css_class("accent")
            val_label.set_halign(Gtk.Align.CENTER)
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.VERTICAL, lo, hi, step)
            scale.set_value(value)
            scale.set_digits(digits)
            scale.set_draw_value(False)
            scale.set_inverted(True)  # Windows-style: maximum at the top
            scale.set_hexpand(False)
            scale.set_vexpand(False)
            scale.set_halign(Gtk.Align.CENTER)
            scale.set_valign(Gtk.Align.CENTER)
            scale.set_size_request(24, 80)
            scale.set_tooltip_text(tooltip)
            scale.connect("value-changed", self._on_spec_scale_changed)
            cap = Gtk.Label(label=caption)
            cap.add_css_class("hint")
            cap.set_halign(Gtk.Align.CENTER)
            block.append(val_label)
            block.append(scale)
            block.append(cap)
            panel.append(block)
            setattr(self, name + "_scale", scale)
            setattr(self, name + "_value", val_label)

        add_vscale(
            "zoom", "Зум", 1.0, 8.0, 0.25, self._zoom, 2,
            "Зум панорами навколо центру (1×…8×). Колесо миші над водоспадом також змінює зум.",
        )
        add_vscale(
            "contrast", "Контраст", 0.5, 4.0, 0.1, self._contrast, 2,
            "Контраст кольорів водоспаду та кривої спектра",
        )
        add_vscale(
            "offset", "Зсув", -0.5, 0.9, 0.02, self._offset, 2,
            "Зміщення (offset) рівня кольорів: більше — темніше, менше — яскравіше",
        )

        gain_block = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        gain_block.set_halign(Gtk.Align.CENTER)
        gain_block.set_valign(Gtk.Align.CENTER)
        gain_block.set_margin_top(4)
        gain_val_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
        gain_val_row.set_halign(Gtk.Align.CENTER)
        self.gain_value = Gtk.Label(label="")
        self.gain_value.add_css_class("accent")
        self.rf_auto_button = Gtk.Button(label="Авто")
        self.rf_auto_button.set_tooltip_text("Скинути RF gain на автоматичний (AGC донгла)")
        self.rf_auto_button.connect("clicked", lambda *_: self._rf_gain_auto())
        gain_val_row.append(self.gain_value)
        gain_val_row.append(self.rf_auto_button)
        gain_block.append(gain_val_row)
        self.gain_scale = Gtk.Scale.new_with_range(Gtk.Orientation.VERTICAL, 0.0, 50.0, 0.5)
        self.gain_scale.set_value(0.0)
        self.gain_scale.set_digits(1)
        self.gain_scale.set_draw_value(False)
        self.gain_scale.set_inverted(True)
        self.gain_scale.set_hexpand(False)
        self.gain_scale.set_vexpand(False)
        self.gain_scale.set_halign(Gtk.Align.CENTER)
        self.gain_scale.set_valign(Gtk.Align.CENTER)
        self.gain_scale.set_size_request(24, 80)
        self.gain_scale.set_tooltip_text(
            "RF gain (підсилення приймача), дБ: 0…50. У мульти-SDR — до меншого максимуму "
            "серед підключених приймачів. Більше — сильніший сигнал, менше — менше шуму"
        )
        self.gain_scale.connect("value-changed", self._on_spec_scale_changed)
        gain_block.append(self.gain_scale)
        gain_cap = Gtk.Label(label="RF gain")
        gain_cap.add_css_class("hint")
        gain_cap.set_halign(Gtk.Align.CENTER)
        gain_block.append(gain_cap)
        panel.append(gain_block)

        sep = Gtk.Separator()
        sep.set_margin_top(6)
        panel.append(sep)
        avg_cap = Gtk.Label(label="Усередн.")
        avg_cap.add_css_class("hint")
        avg_cap.set_halign(Gtk.Align.CENTER)
        avg_cap.set_margin_top(4)
        panel.append(avg_cap)
        self.avg_dd = Gtk.DropDown.new_from_strings([str(v) for v in AVG_OPTIONS])
        if self._avg in AVG_OPTIONS:
            self.avg_dd.set_selected(AVG_OPTIONS.index(self._avg))
        self.avg_dd.set_halign(Gtk.Align.CENTER)
        self.avg_dd.set_size_request(62, -1)
        self.avg_dd.set_tooltip_text(
            "Усереднення кадрів спектра (1…12): більше — чистіша картинка й плавніше "
            "згасання шуму, менше — швидша реакція"
        )
        self.avg_dd.connect("notify::selected", self._on_avg_selected)
        panel.append(self.avg_dd)
        self.flatten_check = Gtk.CheckButton(label="Рівний шум")
        self.flatten_check.set_active(self._flatten)
        self.flatten_check.set_halign(Gtk.Align.CENTER)
        self.flatten_check.set_margin_top(4)
        self.flatten_check.set_tooltip_text(
            "Вирівнювати шумову доріжку по кожному біну (прибирає нахил/гірки АЧХ тракту)"
        )
        self.flatten_check.connect("toggled", self._on_flatten_toggled)
        panel.append(self.flatten_check)
        self.spec_audio_filter_check = Gtk.CheckButton(label="Фільтр аудіо")
        self.spec_audio_filter_check.set_active(self._filter_audio)
        self.spec_audio_filter_check.set_halign(Gtk.Align.CENTER)
        self.spec_audio_filter_check.set_margin_top(2)
        self.spec_audio_filter_check.set_tooltip_text(
            "Фільтр низьких частот після демодулятора (як Filter Audio у SDR#): "
            "прибирає шипіння й аліаси перед 16 кГц виходом"
        )
        self.spec_audio_filter_check.connect("toggled", self._on_filter_audio_toggled)
        panel.append(self.spec_audio_filter_check)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
        buttons.set_halign(Gtk.Align.CENTER)
        buttons.set_margin_top(4)
        auto_btn = Gtk.Button(label="Авто")
        auto_btn.connect("clicked", lambda *_: self._display_auto())
        reset_btn = Gtk.Button(label="Скинути")
        reset_btn.connect("clicked", lambda *_: self._display_reset())
        buttons.append(auto_btn)
        buttons.append(reset_btn)
        panel.append(buttons)

        sep2 = Gtk.Separator()
        sep2.set_margin_top(6)
        panel.append(sep2)
        fps_cap = Gtk.Label(label="Кадри/с")
        fps_cap.add_css_class("hint")
        fps_cap.set_halign(Gtk.Align.CENTER)
        fps_cap.set_margin_top(4)
        panel.append(fps_cap)
        self.spec_fps_dd = Gtk.DropDown.new_from_strings(SPECTRUM_FPS_CHOICES)
        fps_index = 0
        if self._spectrum_fps != "auto" and self._spectrum_fps in SPECTRUM_FPS_CHOICES:
            fps_index = SPECTRUM_FPS_CHOICES.index(self._spectrum_fps)
        self.spec_fps_dd.set_selected(fps_index)
        self.spec_fps_dd.set_halign(Gtk.Align.CENTER)
        self.spec_fps_dd.set_size_request(72, -1)
        self.spec_fps_dd.set_tooltip_text(
            "Частота оновлення водоспаду. «Авто» тримає ~15 кадр/с; 5–30 — стабільні "
            "сталі значення (30 кадр/с потребує потужнішого CPU)."
        )
        self.spec_fps_dd.connect("notify::selected", self._on_spectrum_fps_changed)
        panel.append(self.spec_fps_dd)

        panel_scroller.set_child(panel)

        self.scan_info = Gtk.Label(label="", xalign=0)
        self.scan_info.add_css_class("hint")
        self.scan_info.set_wrap(True)
        self.scan_info.set_visible(False)
        self.scan_info.set_margin_top(2)

        info_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.spec_info = Gtk.Label(label="Спектр · очікування даних…", xalign=0)
        self.spec_info.add_css_class("muted")
        self.spec_info.set_hexpand(True)
        self.spec_info.set_wrap(True)
        self.iq_record_label = Gtk.Label(label="", xalign=1)
        self.iq_record_label.add_css_class("accent")
        info_row.append(self.spec_info)
        info_row.append(self.iq_record_label)

        thr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.threshold_label = Gtk.Label(label="Поріг SNR: 8.5 дБ")
        minus = Gtk.Button(label="−0.5 дБ")
        minus.connect("clicked", lambda *_: self._threshold_step(-0.5))
        plus = Gtk.Button(label="+0.5 дБ")
        plus.connect("clicked", lambda *_: self._threshold_step(0.5))
        hint = Gtk.Label(
            label="Клік — VFO; тягніть білу лінію VFO, помаранчеві межі смуги або жовту "
                  "лінію порогу; тягніть роздільник між спектром і водоспадом; колесо над "
                  "водоспадом — зум, над спектром — поріг SNR.",
            xalign=0,
        )
        hint.add_css_class("hint")
        hint.set_hexpand(True)
        hint.set_wrap(True)
        thr_row.append(self.threshold_label)
        thr_row.append(minus)
        thr_row.append(plus)
        thr_row.append(hint)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        left.set_hexpand(True)
        left.set_vexpand(True)
        left.append(toolbar_scroll)
        left.append(self.spec_slice_legend)
        left.append(self.spec_area)
        left.append(self.scan_info)
        left.append(info_row)
        left.append(thr_row)

        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        outer.set_vexpand(True)
        outer.set_hexpand(True)
        outer.append(left)
        outer.append(panel_scroller)
        page.append(outer)
        self._refresh_spectrum_labels()
        return page

    def _span_label(self) -> str:
        span = self._span
        if span % 1_000_000 == 0:
            return f"{span // 1_000_000}М"
        return f"{span // 1000}к"

    def _update_panorama_slice_legend(self) -> None:
        if not hasattr(self, "spec_slice_legend"):
            return
        driver = str(getattr(self, "_hello_device", {}).get("driver", "") or "").lower()
        slices = [
            item for item in self._panorama_slices
            if isinstance(item, dict)
            and float(item.get("hi_hz") or 0.0) > float(item.get("lo_hz") or 0.0)
        ] if driver == "multi" else []
        if not slices:
            if self.spec_slice_legend.get_visible():
                self.spec_slice_legend.set_visible(False)
            self._slice_legend_key = ""
            return
        key = repr((
            driver,
            tuple(
                (item.get("id"), item.get("name"), item.get("lo_hz"), item.get("hi_hz"))
                for item in slices
            ),
        ))
        if key == self._slice_legend_key and self.spec_slice_legend.get_visible():
            return
        self._slice_legend_key = key
        child = self.spec_slice_legend.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.spec_slice_legend.remove(child)
            child = nxt
        name_counts: dict[str, int] = {}
        for item in slices:
            short = _panorama_slice_short_name(item)
            name_counts[short] = name_counts.get(short, 0) + 1
        for index, item in enumerate(slices):
            label = Gtk.Label()
            label.set_xalign(0.0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            label.set_max_width_chars(34)
            accent = _slice_color_hex(index)
            text = _panorama_slice_label(item, name_counts[_panorama_slice_short_name(item)] > 1)
            esc = GLib.markup_escape_text
            label.set_markup(f'<span foreground="{accent}" weight="600">{esc(text)}</span>')
            self.spec_slice_legend.append(label)
        self.spec_slice_legend.set_visible(True)

    def _draw_spectrum_slices(self, cr, width: float, spec_h: float,
                              center_hz: float, visible_hz: float) -> None:
        if not self._panorama_slices or center_hz <= 0 or visible_hz <= 0:
            return
        driver = str(getattr(self, "_hello_device", {}).get("driver", "") or "").lower()
        if driver != "multi":
            return
        view_lo = center_hz - visible_hz / 2.0
        view_hi = center_hz + visible_hz / 2.0
        for index, item in enumerate(self._panorama_slices):
            try:
                slo = float(item.get("lo_hz") or 0.0)
                shi = float(item.get("hi_hz") or 0.0)
            except (TypeError, ValueError):
                continue
            if not (slo > 0 and shi > slo):
                continue
            lo = max(slo, view_lo)
            hi = min(shi, view_hi)
            if hi <= lo:
                continue
            x1 = (lo - view_lo) / visible_hz * width
            x2 = (hi - view_lo) / visible_hz * width
            if x2 - x1 < 2.0:
                x2 = min(width, x1 + 2.0)
            x1 = max(0.0, min(width, x1))
            x2 = max(0.0, min(width, x2))
            if x2 <= x1:
                continue
            r, g, b = SPECTRUM_SLICE_COLORS[index % len(SPECTRUM_SLICE_COLORS)]
            cr.set_source_rgba(r, g, b, 0.075)
            cr.rectangle(x1, 0, x2 - x1, spec_h)
            cr.fill()
            cr.set_source_rgba(r, g, b, 0.62)
            cr.set_line_width(1.0)
            cr.rectangle(x1 + 0.5, 0.5, max(0.5, x2 - x1 - 1.0), spec_h - 1.0)
            cr.stroke()
            cr.set_source_rgba(r, g, b, 0.90)
            cr.rectangle(x1, 0, max(1.0, x2 - x1), 3.0)
            cr.fill()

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
            f"SNR {state.get('snr', 0):.1f} дБ"
        )
        spec = self._spec
        if spec and spec.get("data"):
            sr = float(spec.get("sr") or self._state_sample_rate or 240000.0)
            zoom = max(0.1, self._zoom)
            visible = sr / zoom
            lo = float(spec.get("freq") or 0.0)
            offset = float(spec.get("offset") or 0.0)
            tuned = float(spec.get("tuned") or 0.0) or lo + offset
            mode = str(spec.get("mode") or self._spec_mode or "nfm").lower()
            bw_khz = self._current_bandwidth_khz(mode)
            zoom_suffix = f" · зум ×{zoom:.2f}" if zoom > 1.001 else ""
            self.spec_info.set_text(
                f"VFO {tuned / 1e6:.4f} МГц · LO {lo / 1e6:.4f} МГц · "
                f"видима ±{visible / 2000:.2f} кГц{zoom_suffix} · "
                f"{len(spec['data'])} FFT · {bw_khz:g} кГц · {mode.upper()}"
            )
        self._refresh_iq_record_labels()

    def _refresh_iq_record_labels(self) -> None:
        if not hasattr(self, "iq_record_button"):
            return
        if self._iq_recording_active:
            elapsed = max(0.0, time.monotonic() - self._iq_record_started)
            self.iq_record_label.set_text(f"IQ: запис {elapsed:.1f} с")
        else:
            self.iq_record_label.set_text("")
        try:
            self.iq_record_button.set_label(
                "■ Зупинити IQ" if self._iq_recording_active else "● Записати IQ"
            )
            if self._iq_recording_active:
                self.iq_record_button.add_css_class("recording-iq")
            else:
                self.iq_record_button.remove_css_class("recording-iq")
        except Exception:  # noqa: BLE001
            pass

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
        labels = [str(opt["label"]) for opt in options]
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

    def _on_spec_fft_changed(self, dropdown, _pspec) -> None:
        if self._syncing_ui:
            return
        index = dropdown.get_selected()
        if 0 <= index < len(FFT_OPTIONS):
            self._fft = FFT_OPTIONS[index]
            self._save_client_setting(spectrum_fft=self._fft)
            self._send_spectrum_config()
            self._refresh_spectrum_labels()

    def _on_avg_selected(self, dropdown, _pspec) -> None:
        if self._syncing_ui:
            return
        index = dropdown.get_selected()
        if 0 <= index < len(AVG_OPTIONS):
            self._avg = AVG_OPTIONS[index]
            self._save_client_setting(waterfall_avg=self._avg)
            self._send_spectrum_config()
            self._refresh_spectrum_labels()

    def _send_spectrum_config(self):
        self.backend.send({
            "type": "spectrum_config",
            "fft": self._fft,
            "avg": self._avg,
            "flatten": self._flatten,
            "fps": self._spectrum_fps,
            "window": self._channel_filter_window,
            "order": self._channel_filter_order,
            "audio": self._filter_audio,
        })

    def _save_client_setting(self, **values) -> None:
        settings = load_client_settings()
        settings.update(values)
        save_client_settings(settings)

    def _on_channel_filter_changed(self, dropdown, _pspec) -> None:
        if self._syncing_ui:
            return
        index = dropdown.get_selected()
        if not (0 <= index < len(FILTER_WINDOW_CHOICES)):
            return
        value = FILTER_WINDOW_CHOICES[index][0]
        if value == self._channel_filter_window:
            return
        self._channel_filter_window = value
        self._save_client_setting(channel_filter_window=value)
        self._send_spectrum_config()

    def _on_filter_order_changed(self, dropdown, _pspec) -> None:
        if self._syncing_ui:
            return
        index = dropdown.get_selected()
        if not (0 <= index < len(FILTER_ORDER_CHOICES)):
            return
        value = FILTER_ORDER_CHOICES[index][0]
        if value == self._channel_filter_order:
            return
        self._channel_filter_order = value
        self._save_client_setting(channel_filter_order=value)
        self._send_spectrum_config()

    def _on_filter_audio_toggled(self, check: Gtk.CheckButton) -> None:
        if self._syncing_ui:
            return
        enabled = bool(check.get_active())
        if enabled == self._filter_audio:
            return
        self._filter_audio = enabled
        self._save_client_setting(filter_audio=enabled)
        self._send_spectrum_config()

    def _on_spectrum_fps_changed(self, dropdown, _pspec) -> None:
        if self._syncing_ui:
            return
        index = dropdown.get_selected()
        if not (0 <= index < len(SPECTRUM_FPS_CHOICES)):
            return
        label = SPECTRUM_FPS_CHOICES[index]
        value = "auto" if label == "Авто" else _normalize_spectrum_fps(label)
        if value == self._spectrum_fps:
            return
        self._spectrum_fps = value
        self._save_client_setting(spectrum_fps=value)
        self._send_spectrum_config()

    def _on_flatten_toggled(self, check: Gtk.CheckButton):
        if self._syncing_ui:
            return
        self._flatten = check.get_active()
        self._save_client_setting(waterfall_flatten=self._flatten)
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
        self._schedule_display_save()

    def _schedule_display_save(self) -> None:
        if self._display_save_timer == 0:
            self._display_save_timer = GLib.timeout_add(450, self._flush_display_save)

    def _flush_display_save(self) -> bool:
        self._display_save_timer = 0
        self._save_client_setting(
            display_zoom=round(self._zoom, 4),
            display_contrast=round(self._contrast, 4),
            display_offset=round(self._offset, 4),
        )
        return False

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
            devices = state.get("devices") or getattr(self, "_state_devices", []) or []
            for dev in devices:
                if not isinstance(dev, dict) or dev.get("connected") is False:
                    continue
                try:
                    value = float(dev.get("gain_max_db") or 50.0)
                except (TypeError, ValueError):
                    value = 50.0
                if math.isfinite(value) and value > 0.0:
                    values.append(value)
            max_gain = min(values) if values else 50.0
        max_gain = max(1.0, min(100.0, float(max_gain)))
        if abs(getattr(self, "_gain_max", 50.0) - max_gain) < 0.01:
            return
        self._gain_max = max_gain
        self._syncing_ui = True
        try:
            adjustment = self.gain_scale.get_adjustment()
            adjustment.set_lower(0.0)
            adjustment.set_upper(max_gain)
            adjustment.set_step_increment(0.5)
            adjustment.set_page_increment(1.0)
            if self._gain is not None and self._gain > max_gain:
                self._gain = max_gain
            self.gain_scale.set_value(0.0 if self._gain is None else self._gain)
        finally:
            self._syncing_ui = False
        self.gain_scale.set_tooltip_text(
            f"RF gain (підсилення приймача), дБ: 0…{max_gain:g}. У мульти-SDR — до меншого "
            "максимуму серед підключених приймачів. Більше — сильніший сигнал, менше — менше шуму"
        )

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
        self._schedule_display_save()

    def _display_reset(self):
        self._contrast = 2.3428571428571434
        self._offset = 0.2857142857142859
        self._zoom = 1.0
        self._sync_spec_scales()
        self._refresh_spectrum_labels()
        self.spec_area.queue_draw()
        self._schedule_display_save()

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

    # -- tuning / modulation / bandwidth ---------------------------------
    def _entry_has_focus(self, entry) -> bool:
        try:
            return self.get_focus() is entry
        except Exception:  # noqa: BLE001
            return False

    def _current_bandwidth_khz(self, mode: str) -> float:
        value = self._bandwidth_by_mode.get(str(mode).lower())
        return float(value) if value and value > 0 else DEFAULT_BANDWIDTH_KHZ.get(str(mode).lower(), 12.5)

    def _spec_span_hz(self) -> float:
        spec = self._spec
        if spec:
            try:
                sr = float(spec.get("sr") or 0.0)
                if sr > 0:
                    return sr
            except (TypeError, ValueError):
                pass
        return float(self._state_sample_rate or self._span or 240000.0)

    def _visible_span_hz(self) -> float:
        return self._spec_span_hz() / max(0.1, self._zoom)

    def _update_spec_bw_entry(self) -> None:
        if not hasattr(self, "spec_bw_entry"):
            return
        if self._entry_has_focus(self.spec_bw_entry):
            return
        text = f"{self._current_bandwidth_khz(self._spec_mode):g}"
        if self.spec_bw_entry.get_text() != text:
            self.spec_bw_entry.set_text(text)

    def _sync_mode_dropdowns(self, mode: str) -> None:
        if mode not in SPEC_MODES:
            return
        self._mode_syncing = True
        try:
            index = SPEC_MODES.index(mode)
            if self.tune_mode.get_selected() != index:
                self.tune_mode.set_selected(index)
            if self.spec_mode_dd.get_selected() != index:
                self.spec_mode_dd.set_selected(index)
        finally:
            self._mode_syncing = False
        self._spec_mode = mode
        self._update_spec_bw_entry()

    def _current_spec_mode(self) -> str:
        index = self.spec_mode_dd.get_selected()
        if 0 <= index < len(SPEC_MODES):
            return SPEC_MODES[index]
        return self._spec_mode

    def _current_tune_mode(self) -> str:
        index = self.tune_mode.get_selected()
        if 0 <= index < len(SPEC_MODES):
            return SPEC_MODES[index]
        return "nfm"

    def _send_bandwidth_for_mode(self, mode: str) -> None:
        if not self.connected:
            return
        hz = int(round(self._current_bandwidth_khz(mode) * 1000.0))
        self.backend.send({"type": "bandwidth", "hz": max(500, min(250000, hz)), "mode": mode})

    def _send_all_bandwidths(self) -> None:
        if not self.connected:
            return
        active = self._spec_mode
        order = [mode for mode in SPEC_MODES if mode != active] + [active]
        for mode in order:
            self._send_bandwidth_for_mode(mode)

    def _sync_bandwidth_fields(self) -> None:
        if not hasattr(self, "bw_entries"):
            return
        for mode, entry in self.bw_entries.items():
            if self._entry_has_focus(entry):
                continue
            text = f"{self._current_bandwidth_khz(mode):g}"
            if entry.get_text() != text:
                entry.set_text(text)
        self._update_spec_bw_entry()

    def _read_bandwidth_fields(self) -> bool:
        if not hasattr(self, "bw_entries"):
            return True
        for mode, entry in self.bw_entries.items():
            try:
                bw = float(entry.get_text().strip().replace(",", "."))
            except Exception:  # noqa: BLE001
                bw = -1.0
            if not math.isfinite(bw) or not (0.5 <= bw <= 250.0):
                label = mode.upper()
                self.profile_status_label.set_text(f"Некоректна смуга {label}: 0.5–250 кГц")
                self._status(f"Некоректна смуга для {label} (0.5–250 кГц)")
                try:
                    entry.grab_focus()
                except Exception:  # noqa: BLE001
                    pass
                return False
            self._bandwidth_by_mode[mode] = bw
        self._update_spec_bw_entry()
        return True

    def _apply_bandwidth_fields_only(self) -> None:
        if not self._read_bandwidth_fields():
            return
        self._send_all_bandwidths()
        self._sync_bandwidth_fields()
        self._refresh_spectrum_labels()
        self.profile_status_label.set_text("Смуги застосовано")
        self._status("Смуги демодулятора надіслано")

    def _on_tune_mode_changed(self, dropdown, _pspec) -> None:
        if self._mode_syncing:
            return
        index = dropdown.get_selected()
        if not (0 <= index < len(SPEC_MODES)):
            return
        mode = SPEC_MODES[index]
        self._sync_mode_dropdowns(mode)
        self._send_bandwidth_for_mode(mode)
        if self.connected:
            self.backend.send({"type": "mode", "mode": mode})
        self._refresh_spectrum_labels()

    def _on_spec_mode_changed(self, dropdown, _pspec) -> None:
        if self._mode_syncing:
            return
        index = dropdown.get_selected()
        if not (0 <= index < len(SPEC_MODES)):
            return
        mode = SPEC_MODES[index]
        self._sync_mode_dropdowns(mode)
        self._send_bandwidth_for_mode(mode)
        if self.connected:
            self.backend.send({"type": "mode", "mode": mode})
        self._refresh_spectrum_labels()
        self.spec_area.queue_draw()

    def _on_spec_bw_committed(self) -> None:
        if not hasattr(self, "spec_bw_entry"):
            return
        mode = self._current_spec_mode()
        try:
            bw = float(self.spec_bw_entry.get_text().strip().replace(",", "."))
        except Exception:  # noqa: BLE001
            bw = -1.0
        if not math.isfinite(bw) or not (0.5 <= bw <= 250.0):
            self.spec_bw_entry.set_text(f"{self._current_bandwidth_khz(mode):g}")
            self._status("Некоректна смуга демодулятора (0.5–250 кГц)")
            return
        self._bandwidth_by_mode[mode] = bw
        self._sync_bandwidth_fields()
        self._send_bandwidth_for_mode(mode)
        self._refresh_spectrum_labels()
        self.spec_area.queue_draw()

    def _current_step_khz(self) -> float:
        for entry in (getattr(self, "step_entry", None), getattr(self, "spec_step_entry", None)):
            if entry is None:
                continue
            try:
                value = float(entry.get_text().strip().replace(",", "."))
            except Exception:  # noqa: BLE001
                continue
            if value > 0 and math.isfinite(value):
                return value
        return 5.0

    def _on_step_changed(self, entry) -> None:
        if self._step_syncing:
            return
        text = entry.get_text()
        other = self.spec_step_entry if entry is self.step_entry else self.step_entry
        self._step_syncing = True
        try:
            if other.get_text() != text:
                other.set_text(text)
        finally:
            self._step_syncing = False
        try:
            value = float(text.strip().replace(",", "."))
        except Exception:  # noqa: BLE001
            return
        if value > 0 and math.isfinite(value):
            settings = load_client_settings()
            settings["step_khz"] = value
            save_client_settings(settings)

    def _step_tune(self, entry, direction: int, source: str) -> None:
        mhz = None
        fallback_entry = self.spec_tune_entry if entry is self.tune_entry else self.tune_entry
        for candidate in (entry, fallback_entry):
            try:
                value = float(candidate.get_text().strip().replace(",", "."))
            except Exception:  # noqa: BLE001
                continue
            if value > 0:
                mhz = value
                break
        if mhz is None:
            self._status("Некоректна частота")
            return
        mhz = max(0.1, min(9000.0, mhz + direction * self._current_step_khz() / 1000.0))
        mode = self._current_spec_mode() if source == "spec" else self._current_tune_mode()
        self._tune_manual(mhz, mode)

    def _tune_manual(self, mhz: float, mode: str) -> None:
        if mode not in SPEC_MODES:
            mode = "nfm"
        mhz = max(0.1, min(9000.0, float(mhz)))
        text = f"{mhz:.4f}"
        self.tune_entry.set_text(text)
        self.spec_tune_entry.set_text(text)
        self._sync_mode_dropdowns(mode)
        self._manual_recording = False
        self._update_manual_record_button()
        if self.connected:
            self.backend.send({"type": "tune", "freq": int(round(mhz * 1e6)), "mode": mode})
            self._send_bandwidth_for_mode(mode)
        self._refresh_spectrum_labels()
        self.spec_area.queue_draw()
        self._status(f"Налаштовано {mhz:.4f} МГц")

    def _on_spec_tune_clicked(self) -> None:
        try:
            mhz = float(self.spec_tune_entry.get_text().strip().replace(",", "."))
        except Exception:  # noqa: BLE001
            self._status("Некоректна частота")
            return
        self._tune_manual(mhz, self._current_spec_mode())

    # -- spectrum pointer / VFO interaction ------------------------------
    # -- spectrum pointer / VFO / splitter / wheel interaction ------------
    def _spec_geometry(self) -> tuple[int, int, int, int]:
        width = int(self.spec_area.get_width())
        height = int(self.spec_area.get_height())
        if width <= 2 or height <= 2:
            return 0, 0, 0, 0
        gap = 8
        usable = max(120, height - gap)
        spec_h = int(round(usable * self._spec_split))
        spec_h = max(60, min(usable - 40, spec_h))
        return width, height, spec_h, spec_h + gap

    def _spec_time_geometry(self):
        spec = self._spec
        if not spec or not spec.get("data"):
            return None
        try:
            sr = float(spec.get("sr") or self._state_sample_rate or 240000.0)
            lo_freq = float(spec.get("freq") or 0.0)
            offset = float(spec.get("offset") or 0.0)
            zoom = max(0.1, float(self._zoom))
            visible = sr / zoom
            if visible <= 0:
                return None
            mode = str(spec.get("mode") or self._spec_mode or "nfm").lower()
            half_bw = self._current_bandwidth_khz(mode) * 500.0
            return lo_freq, visible, offset, half_bw, mode
        except (TypeError, ValueError):
            return None

    def _spec_threshold_y(self, spec_h: int) -> float | None:
        spec = self._spec
        if not spec or spec_h <= 1:
            return None
        try:
            lo = float(spec.get("lo", -10.0))
            hi = float(spec.get("hi", 30.0))
        except (TypeError, ValueError):
            return None
        if hi <= lo:
            hi = lo + 40.0
        raw_frac = max(0.0, min(1.0, (self._squelch - lo) / (hi - lo)))
        idx = min(255, max(0, int(round(raw_frac * 255.0))))
        lut = analysis.build_lut(self._contrast, self._offset)
        return spec_h * (1.0 - lut[idx] / 255.0)

    def _spec_hit_test(self, x: float, y: float) -> str | None:
        width, height, spec_h, wf_top = self._spec_geometry()
        if width <= 2 or height <= 2:
            return None
        if spec_h - 5 <= y <= wf_top + 5:
            return "split"
        geo = self._spec_time_geometry()
        if not geo:
            return None
        _lo, visible, offset, half_bw, _mode = geo
        candidates: list[tuple[float, str]] = []
        if y <= spec_h:
            ty = self._spec_threshold_y(spec_h)
            if ty is not None:
                dist = abs(y - ty)
                if dist <= 7.0:
                    candidates.append((dist, "threshold"))
        for name, delta in (
            ("vfo", 0.0),
            ("bw_left", -half_bw),
            ("bw_right", half_bw),
        ):
            frac = 0.5 + (offset + delta) / visible
            line_x = frac * width
            dist = abs(x - line_x)
            if dist <= 7.0:
                candidates.append((dist, name))
        if not candidates:
            return None
        # Prefer horizontal line grab (threshold) slightly on the spectrum pane,
        # otherwise the nearest vertical line.
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1]

    def _update_spec_cursor(self, x: float, y: float) -> None:
        mode = self._spec_hit_test(x, y)
        name = None
        if mode in ("split", "threshold"):
            name = "ns-resize"
        elif mode in ("vfo", "bw_left", "bw_right"):
            name = "ew-resize"
        else:
            name = "crosshair"
        try:
            self.spec_area.set_cursor_from_name(name)
        except Exception:  # noqa: BLE001
            pass

    def _set_squelch_from_y(self, y: float, spec_h: int, commit: bool = False) -> None:
        spec = self._spec
        if not spec or spec_h <= 1:
            return
        try:
            lo = float(spec.get("lo", -10.0))
            hi = float(spec.get("hi", 30.0))
        except (TypeError, ValueError):
            return
        if hi <= lo:
            hi = lo + 40.0
        display_frac = max(0.0, min(1.0, 1.0 - float(y) / float(spec_h)))
        raw_frac = self._offset + display_frac / max(0.01, self._contrast)
        raw_frac = max(0.0, min(1.0, raw_frac))
        rel = lo + raw_frac * (hi - lo)
        self._squelch = min(60.0, max(0.0, round(rel * 2.0) / 2.0))
        if hasattr(self, "squelch_entry") and not self._entry_has_focus(self.squelch_entry):
            self.squelch_entry.set_text(f"{self._squelch:.1f}")
        self._refresh_spectrum_labels()
        self.spec_area.queue_draw()
        if commit:
            self._commit_threshold_now()
        else:
            self._queue_threshold_commit()

    def _queue_threshold_commit(self) -> None:
        self._pending_threshold_commit = True
        if self._threshold_commit_timer == 0:
            self._threshold_commit_timer = GLib.timeout_add(250, self._flush_threshold_commit)

    def _flush_threshold_commit(self) -> bool:
        self._threshold_commit_timer = 0
        if self._pending_threshold_commit:
            self._pending_threshold_commit = False
            self._commit_threshold_now()
        return False

    def _commit_threshold_now(self) -> None:
        self._pending_threshold_commit = False
        if hasattr(self, "squelch_entry") and not self._entry_has_focus(self.squelch_entry):
            self.squelch_entry.set_text(f"{self._squelch:.1f}")
        self._status(f"поріг SNR {self._squelch:.1f} дБ над шумом")
        if not self.connected:
            return
        profile = self._profile_payload()
        profile["squelch_db"] = self._squelch
        self.backend.send({"type": "profile", "profile": profile})

    def _on_spec_click(self, _gesture, _n_press, x: float, y: float) -> None:
        mode = self._spec_hit_test(x, y)
        if mode == "threshold":
            width, height, spec_h, _wf_top = self._spec_geometry()
            self._set_squelch_from_y(y, spec_h, commit=True)
            return
        if mode in ("split", "bw_left", "bw_right"):
            return
        width = self.spec_area.get_width()
        self._tune_from_spectrum_x(x, width)

    def _on_spec_drag_begin(self, _gesture, start_x: float, start_y: float) -> None:
        self._spec_drag_start = (float(start_x), float(start_y))
        self._spec_drag_mode = self._spec_hit_test(start_x, start_y)
        width, height, spec_h, _wf_top = self._spec_geometry()
        mode = self._spec_drag_mode
        if mode == "split":
            usable = max(120.0, float(height - 8))
            self._split_drag_base = (float(start_y), float(self._spec_split), usable)
            return
        if mode == "threshold":
            self._set_squelch_from_y(start_y, spec_h, commit=False)
            return
        if mode in ("bw_left", "bw_right"):
            geo = self._spec_time_geometry()
            if geo:
                _lo, visible, offset, half_bw, _mode_name = geo
                self._bw_drag_base = (float(offset), float(half_bw), float(visible))
            return
        # Default drag tunes the VFO (same as Windows click/drag on panorama).
        self._spec_drag_mode = "vfo"
        self._tune_from_spectrum_x(start_x, width)

    def _on_spec_drag_update(self, _gesture, offset_x: float, offset_y: float) -> None:
        if self._spec_drag_start is None:
            return
        width, height, spec_h, _wf_top = self._spec_geometry()
        start_x, start_y = self._spec_drag_start
        mode = self._spec_drag_mode
        if mode == "split" and self._split_drag_base is not None:
            base_y, base_ratio, usable = self._split_drag_base
            ratio = base_ratio + (start_y + offset_y - base_y) / max(1.0, usable)
            self._spec_split = max(0.12, min(0.72, ratio))
            self.spec_area.queue_draw()
            return
        if mode == "threshold" and spec_h > 1:
            self._set_squelch_from_y(start_y + offset_y, spec_h, commit=False)
            return
        if mode in ("bw_left", "bw_right") and self._bw_drag_base is not None and self._spec:
            _offset0, half0, visible = self._bw_drag_base
            dx_hz = (offset_x / max(1.0, float(width))) * visible
            new_half = half0 + dx_hz if mode == "bw_right" else half0 - dx_hz
            bw_khz = max(0.5, min(250.0, 2.0 * new_half / 1000.0))
            mode_name = str(self._spec.get("mode") or self._spec_mode or "nfm").lower()
            if mode_name not in SPEC_MODES:
                mode_name = "nfm"
            self._bandwidth_by_mode[mode_name] = bw_khz
            self._update_spec_bw_entry()
            self._refresh_spectrum_labels()
            self.spec_area.queue_draw()
            now = time.monotonic()
            if now - getattr(self, "_last_bw_drag_send", 0.0) >= 0.07:
                self._last_bw_drag_send = now
                self._send_bandwidth_for_mode(mode_name)
            return
        if mode == "vfo":
            self._tune_from_spectrum_x(start_x + offset_x, width)

    def _on_spec_drag_end(self, _gesture, _offset_x: float, _offset_y: float) -> None:
        mode = self._spec_drag_mode
        if mode == "split":
            self._save_client_setting(spectrum_split=round(self._spec_split, 4))
        elif mode == "threshold":
            self._commit_threshold_now()
        elif mode in ("bw_left", "bw_right") and self._spec:
            mode_name = str(self._spec.get("mode") or self._spec_mode or "nfm").lower()
            if mode_name not in SPEC_MODES:
                mode_name = "nfm"
            self._send_bandwidth_for_mode(mode_name)
            self._refresh_spectrum_labels()
        elif mode == "vfo":
            self._flush_offset()
        self._spec_drag_mode = None
        self._spec_drag_start = None
        self._bw_drag_base = None
        self._split_drag_base = None
        self.spec_area.queue_draw()

    def _on_spec_motion(self, _controller, x: float, y: float) -> None:
        self._spec_hover = (float(x), float(y))
        self._update_spec_cursor(x, y)
        self.spec_area.queue_draw()

    def _on_spec_leave(self, _controller) -> None:
        self._spec_hover = None
        try:
            self.spec_area.set_cursor_from_name("crosshair")
        except Exception:  # noqa: BLE001
            pass
        self.spec_area.queue_draw()

    def _on_spec_scroll(self, _controller, _dx: float, dy: float) -> bool:
        if not self._spec or dy == 0:
            return False
        _width, _height, spec_h, wf_top = self._spec_geometry()
        hover = self._spec_hover
        y = hover[1] if hover is not None else wf_top
        if y <= spec_h:
            # Mouse wheel over the top spectrum changes the SNR threshold (0.5 dB).
            self._threshold_step(0.5 if dy < 0 else -0.5, commit=False)
        else:
            # Mouse wheel over the waterfall zooms the display (1x ... 8x).
            step = 0.25 if dy < 0 else -0.25
            self._zoom = max(1.0, min(8.0, round((self._zoom + step) * 100.0) / 100.0))
            self._sync_spec_scales()
            self._refresh_spectrum_labels()
            self.spec_area.queue_draw()
            self._save_client_setting(display_zoom=self._zoom)
        return True

    def _tune_from_spectrum_x(self, x: float, width: int) -> None:
        spec = self._spec
        if not spec or width <= 0 or not self.connected:
            return
        try:
            lo_freq = float(spec.get("freq") or 0.0)
            total_span = float(spec.get("sr") or 0.0)
        except (TypeError, ValueError):
            return
        if lo_freq <= 0.0 or total_span <= 0.0:
            return
        visible = total_span / max(0.1, self._zoom)
        frac = max(0.0, min(1.0, float(x) / float(width)))
        offset = (frac - 0.5) * visible
        limit = visible * 0.47
        offset = max(-limit, min(limit, offset))
        target = max(100_000, int(round((lo_freq + offset) / 100.0)) * 100)
        off = target - lo_freq
        # Optimistically update the overlay; the server confirms via state.
        spec["offset"] = float(off)
        spec["tuned"] = target
        self._manual_recording = False
        self._update_manual_record_button()
        text = f"{target / 1e6:.4f}"
        if not self._entry_has_focus(self.tune_entry):
            self.tune_entry.set_text(text)
        if not self._entry_has_focus(self.spec_tune_entry):
            self.spec_tune_entry.set_text(text)
        now = time.monotonic()
        self._pending_offset = float(off)
        if now - self._last_offset_send >= 0.045:
            self._flush_offset()
        elif not self._offset_timer:
            self._offset_timer = GLib.timeout_add(50, self._flush_offset_timer)
        self._refresh_spectrum_labels()
        self.spec_area.queue_draw()
        self._status(f"Налаштовано {target / 1e6:.4f} МГц")

    def _flush_offset(self) -> None:
        if self._pending_offset is None:
            return
        value = self._pending_offset
        self._pending_offset = None
        self._last_offset_send = time.monotonic()
        if self.connected:
            self.backend.send({"type": "offset", "hz": int(round(value))})

    def _flush_offset_timer(self) -> bool:
        self._offset_timer = 0
        self._flush_offset()
        return False

    def _threshold_step(self, delta: float, commit: bool = True):
        self._squelch = min(60.0, max(0.0, round((self._squelch + delta) * 2.0) / 2.0))
        if hasattr(self, "squelch_entry") and not self._entry_has_focus(self.squelch_entry):
            self.squelch_entry.set_text(f"{self._squelch:.1f}")
        self._refresh_spectrum_labels()
        if hasattr(self, "spec_area"):
            self.spec_area.queue_draw()
        if commit:
            self._commit_threshold_now()
        else:
            self._queue_threshold_commit()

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
        lut = analysis.build_lut(self._contrast, self._offset)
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
            self._refresh_spectrum_labels()
            self.spec_area.queue_draw()

    # -- cairo helpers ---------------------------------------------------
    @staticmethod
    def _draw_canvas_text(cr, text: str, x: float, y: float, size: float = 10.0,
                          color=(0.66, 0.72, 0.78), align: str = "left") -> None:
        try:
            cr.select_font_face("Sans")
            cr.set_font_size(size)
            ext = cr.text_extents(text)
            width = ext[2] if len(ext) > 2 else 0.0
            if align == "center":
                x -= width / 2.0
            elif align == "right":
                x -= width
            cr.set_source_rgb(*color)
            cr.move_to(x, y)
            cr.show_text(text)
        except Exception:  # noqa: BLE001
            pass

    def _draw_spectrum(self, area, cr, width, height):
        cr.set_source_rgb(0.055, 0.082, 0.113)
        cr.paint()
        if width <= 2 or height <= 2:
            return
        spec = self._spec
        if not spec or not spec.get("data"):
            self._draw_canvas_text(
                cr, "Очікування даних спектра…", width / 2.0, height / 2.0,
                12.0, (0.55, 0.6, 0.66), "center",
            )
            return
        data = spec["data"]
        n = len(data)
        lo = float(spec.get("lo", -10.0))
        hi = float(spec.get("hi", 30.0))
        if hi <= lo:
            hi = lo + 40.0
        gap = 8
        usable = max(120.0, float(height) - gap)
        spec_h = int(round(usable * self._spec_split))
        spec_h = max(60, min(int(usable) - 40, spec_h))
        wf_top = spec_h + gap
        wf_h = max(0, height - wf_top)
        lut = analysis.build_lut(self._contrast, self._offset)
        zoom = max(0.1, self._zoom)
        sr = float(spec.get("sr") or self._state_sample_rate or 240000.0)
        visible = sr / zoom
        lo_freq = float(spec.get("freq") or 0.0)
        offset_hz = float(spec.get("offset") or 0.0)
        mode = str(spec.get("mode") or self._spec_mode or "nfm").lower()

        # spectrum plot grid
        cr.set_source_rgb(0.12, 0.16, 0.22)
        cr.set_line_width(1)
        for i in range(1, 4):
            x = width * i / 4.0
            cr.move_to(x, 0)
            cr.line_to(x, spec_h)
        for i in range(1, 4):
            y = spec_h * i / 4.0
            cr.move_to(0, y)
            cr.line_to(width, y)
        cr.stroke()
        # centre marker (dashed)
        cr.set_source_rgb(0.74, 0.78, 0.82)
        cr.set_dash([3, 5])
        cr.move_to(width / 2.0, 0)
        cr.line_to(width / 2.0, spec_h)
        cr.stroke()
        cr.set_dash([])
        self._draw_spectrum_slices(cr, width, spec_h, lo_freq, visible)

        # scan tile range highlight (cyan) from server state
        tile = self._scan_tile
        if isinstance(tile, dict) and lo_freq > 0 and visible > 0:
            try:
                t_lo = float(tile.get("low_hz") or 0.0)
                t_hi = float(tile.get("high_hz") or 0.0)
            except (TypeError, ValueError):
                t_lo = t_hi = 0.0
            if t_hi > t_lo > 0:
                view_lo = lo_freq - visible / 2.0
                x1 = (t_lo - view_lo) / visible * width
                x2 = (t_hi - view_lo) / visible * width
                if x2 > 0 and x1 < width:
                    x1c = max(0.0, min(width, x1))
                    x2c = max(0.0, min(width, x2))
                    cr.set_source_rgba(0.38, 0.75, 1.0, 0.10)
                    cr.rectangle(x1c, 0, max(1.0, x2c - x1c), spec_h)
                    cr.fill()
                    cr.set_source_rgba(0.62, 0.86, 1.0, 0.75)
                    cr.set_line_width(1.0)
                    for bx in (x1c, x2c):
                        cr.move_to(bx, 0)
                        cr.line_to(bx, spec_h)
                        cr.move_to(bx, wf_top)
                        cr.line_to(bx, height)
                    cr.stroke()
                    cr.set_source_rgba(0.38, 0.75, 1.0, 0.85)
                    cr.rectangle(x1c, 0, max(1.0, x2c - x1c), 2.5)
                    cr.fill()

        # spectrum trace with horizontal zoom around centre
        points: list[tuple[float, float]] = []
        for x in range(max(1, int(width))):
            frac = 0.5 + (x / max(1, width - 1) - 0.5) / zoom
            if frac < 0.0 or frac > 1.0:
                continue
            pos = frac * (n - 1)
            i0 = min(n - 1, max(0, int(pos)))
            i1 = min(n - 1, i0 + 1)
            f = pos - i0
            raw = min(255, max(0, int(round(data[i0] * (1 - f) + data[i1] * f))))
            y = spec_h * (1.0 - lut[raw] / 255.0)
            y = max(1.0, min(spec_h - 1.0, y))
            points.append((x + 0.5, y))
        if points:
            cr.set_source_rgb(0.063, 0.243, 0.188)
            cr.move_to(points[0][0], spec_h)
            for x, y in points:
                cr.line_to(x, y)
            cr.line_to(points[-1][0], spec_h)
            cr.close_path()
            cr.fill()
            cr.set_source_rgb(0.224, 0.851, 0.541)
            cr.set_line_width(2.0)
            cr.set_line_join(cairo.LINE_JOIN_ROUND)
            cr.move_to(points[0][0], points[0][1])
            for x, y in points[1:]:
                cr.line_to(x, y)
            cr.stroke()

        # threshold line (placed through the same display LUT)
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
        self._draw_canvas_text(
            cr, f"Поріг SNR {self._squelch:.1f} дБ", 8, max(38.0, min(spec_h - 26.0, ty - 4)),
            10.0, (1.0, 0.82, 0.4),
        )

        # waterfall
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
                src_span = WF_W / zoom
                src_left = (WF_W - src_span) / 2.0
                scale_x = width / src_span
                cr.translate(-src_left * scale_x, 0)
                cr.scale(scale_x, wf_h / WF_H)
                cr.set_source_surface(surf, 0, 0)
                cr.get_source().set_filter(cairo.FILTER_BILINEAR)
                cr.paint()
                cr.restore()
            except Exception:  # noqa: BLE001
                pass

        # active channels overlay (candidate/recording markers)
        labels_drawn: list[float] = []
        for item in self._active_channels or []:
            try:
                freq = float(item.get("freq") or 0.0)
            except (TypeError, ValueError):
                continue
            if freq <= 0 or lo_freq <= 0 or visible <= 0:
                continue
            frac = 0.5 + (freq - lo_freq) / visible
            if not (-0.01 <= frac <= 1.01):
                continue
            x = max(0.0, min(width, frac * width))
            recording = str(item.get("state") or "").lower() == "recording"
            color = (1.0, 0.62, 0.62) if recording else (1.0, 0.85, 0.54)
            cr.set_source_rgba(color[0], color[1], color[2], 0.9)
            cr.set_line_width(1.3 if recording else 1.0)
            cr.set_dash([4, 3] if not recording else [])
            cr.move_to(x, 0)
            cr.line_to(x, spec_h)
            cr.move_to(x, wf_top)
            cr.line_to(x, max(wf_top, height))
            cr.stroke()
            cr.set_dash([])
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
                lx = max(4.0, min(width - 110.0, x + 4.0))
                self._draw_canvas_text(cr, label[:24], lx, 42, 9.0, color)
                labels_drawn.append(x)

        # VFO / pass-band overlay (white VFO, orange bandwidth edges)
        half_bw = self._current_bandwidth_khz(mode) * 500.0
        for delta, color, line_w in (
            (-half_bw, (1.0, 0.69, 0.125), 1.2),
            (half_bw, (1.0, 0.69, 0.125), 1.2),
            (0.0, (0.95, 0.96, 0.98), 1.5),
        ):
            frac = 0.5 + (offset_hz + delta) / visible if visible > 0 else -1.0
            if 0.0 <= frac <= 1.0:
                x = frac * width
                cr.set_source_rgb(*color)
                cr.set_line_width(line_w)
                if delta != 0.0:
                    cr.set_dash([4, 3])
                else:
                    cr.set_dash([])
                cr.move_to(x, 0)
                cr.line_to(x, spec_h)
                cr.move_to(x, wf_top)
                cr.line_to(x, height)
                cr.stroke()
        cr.set_dash([])

        # splitter handle between spectrum and waterfall
        cr.set_source_rgba(0.03, 0.045, 0.07, 0.95)
        cr.rectangle(0, spec_h, width, gap)
        cr.fill()
        cr.set_source_rgb(0.14, 0.20, 0.27)
        cr.rectangle(0, wf_top - 2, width, 2)
        cr.fill()
        grip_w = 46.0
        cr.set_source_rgb(0.24, 0.32, 0.42)
        cr.rectangle((width - grip_w) / 2.0, spec_h + gap / 2.0 - 1.0, grip_w, 2.0)
        cr.fill()

        # dB labels, signal readout + bar, centre marker (Windows-style)
        self._draw_canvas_text(cr, "+30 дБ", 8, 13, 9.0, (0.72, 0.78, 0.84))
        self._draw_canvas_text(cr, "−10…+30 дБ над шумом", 8, 26, 9.0, (0.72, 0.78, 0.84))
        signal_text = self.spec_signal.get_text() if hasattr(self, "spec_signal") else ""
        if signal_text:
            self._draw_canvas_text(cr, signal_text, width - 8, 14, 10, (0.224, 0.851, 0.541), "right")
            state = getattr(self, "last_state", {}) or {}
            try:
                rssi_val = max(-120.0, min(0.0, float(state.get("rssi", -100.0))))
            except (TypeError, ValueError):
                rssi_val = -100.0
            bar_w = min(170.0, max(80.0, width * 0.16))
            bx = width - 8 - bar_w
            cr.set_source_rgba(0.11, 0.16, 0.22, 0.95)
            cr.rectangle(bx, 19, bar_w, 5)
            cr.fill()
            cr.set_source_rgb(0.224, 0.851, 0.541)
            cr.rectangle(bx, 19, bar_w * (rssi_val + 120.0) / 120.0, 5)
            cr.fill()
        if lo_freq > 0:
            self._draw_canvas_text(
                cr, f"центр (LO) {lo_freq / 1e6:.4f} МГц", width / 2.0, spec_h - 26,
                10, (0.72, 0.78, 0.84), "center",
            )

        # waterfall span text and hover readout
        if wf_h > 8:
            if visible > 0:
                self._draw_canvas_text(
                    cr, f"-{visible / 2000.0:.1f} кГц ... +{visible / 2000.0:.1f} кГц",
                    8, wf_top + 14, 10, (0.72, 0.78, 0.84),
                )
            if lo_freq > 0 or visible > 0:
                self._draw_canvas_text(
                    cr, f"Панорама · {mode.upper()} · BW {self._current_bandwidth_khz(mode):g} кГц",
                    8, max(spec_h - 30, 36), 9, (0.5, 0.58, 0.66),
                )
        hover = self._spec_hover
        if hover is not None and width > 0:
            hx, hy = hover
            frac = max(0.0, min(1.0, hx / float(width)))
            offset = (frac - 0.5) * visible
            if lo_freq > 0:
                text = f"{(lo_freq + offset) / 1e6:.4f} МГц"
            else:
                text = f"{offset / 1000.0:+.1f} кГц"
            self._draw_canvas_text(
                cr, text, width - 8, wf_top + 14, 10, (0.224, 0.851, 0.541), "right",
            )
            cr.set_source_rgba(0.66, 0.72, 0.78, 0.35)
            cr.set_line_width(1)
            cr.move_to(hx, 0)
            cr.line_to(hx, height)
            cr.stroke()

        # frequency scale inside the bottom of the spectrum pane, so it sits
        # between the spectrum and the waterfall (same as WPF SpecScaleCanvas).
        if spec_h > 28 and visible > 0:
            scale_h = 22
            sy = spec_h - scale_h
            cr.set_source_rgba(0.03, 0.045, 0.07, 0.90)
            cr.rectangle(0, sy, width, scale_h)
            cr.fill()
            cr.set_source_rgb(0.14, 0.20, 0.27)
            cr.set_line_width(1)
            cr.move_to(0, sy + 0.5)
            cr.line_to(width, sy + 0.5)
            cr.stroke()
            ticks = 8
            decimals = 3 if visible >= 1_000_000 else 4
            for i in range(ticks + 1):
                frac = i / float(ticks)
                x = frac * width
                cr.set_source_rgb(0.36, 0.42, 0.49)
                cr.set_line_width(1)
                cr.move_to(x, sy + 3)
                cr.line_to(x, sy + 8)
                cr.stroke()
                offset = (frac - 0.5) * visible
                if lo_freq > 0:
                    text = f"{(lo_freq + offset) / 1e6:.{decimals}f}"
                else:
                    text = f"{offset / 1000.0:+.1f} кГц"
                if i == 0:
                    self._draw_canvas_text(cr, text, 4, spec_h - 5, 9, (0.66, 0.72, 0.78), "left")
                elif i == ticks:
                    self._draw_canvas_text(cr, text, width - 4, spec_h - 5, 9, (0.66, 0.72, 0.78), "right")
                else:
                    self._draw_canvas_text(cr, text, x, spec_h - 5, 9, (0.66, 0.72, 0.78), "center")

        cr.set_source_rgb(0.24, 0.32, 0.42)
        cr.set_line_width(1)
        cr.rectangle(0.5, 0.5, width - 1, height - 1)
        cr.stroke()

    def _build_profile(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        card.add_css_class("card")
        card.set_vexpand(True)

        title = Gtk.Label(label="ПРОФІЛЬ СКАНУВАННЯ", xalign=0)
        title.add_css_class("section-title")
        card.append(title)

        headers = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        chk_spacer = Gtk.Label(label="")
        chk_spacer.set_size_request(24, -1)
        kind_head = Gtk.Label(label="Тип")
        kind_head.add_css_class("hint")
        kind_head.set_size_request(108, -1)
        freq_head = Gtk.Label(label="Частота, MHz   /   діапазон: від — до, крок кГц", xalign=0)
        freq_head.add_css_class("hint")
        freq_head.set_hexpand(True)
        mode_head = Gtk.Label(label="Режим")
        mode_head.add_css_class("hint")
        mode_head.set_size_request(90, -1)
        name_head = Gtk.Label(label="Назва", xalign=0)
        name_head.add_css_class("hint")
        name_head.set_size_request(250, -1)
        del_head = Gtk.Label(label="")
        del_head.set_size_request(34, -1)
        headers.append(chk_spacer)
        headers.append(kind_head)
        headers.append(freq_head)
        headers.append(mode_head)
        headers.append(name_head)
        headers.append(del_head)
        card.append(headers)

        subhint = Gtk.Label(
            label="Назва з колонки «Назва» потрапляє в ім'я файлу запису та в список записів.",
            xalign=0,
        )
        subhint.add_css_class("hint")
        card.append(subhint)

        self.editor = ProfileEditor()
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_hexpand(True)
        scroller.set_child(self.editor.box)
        card.append(scroller)

        add_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        add_freq = Gtk.Button(label="＋ Частота")
        add_freq.connect("clicked", lambda *_: self.editor.add_freq())
        add_range = Gtk.Button(label="＋ Діапазон")
        add_range.connect("clicked", lambda *_: self.editor.add_range())
        import_btn = Gtk.Button(label="Імпорт ProScan…")
        import_btn.set_tooltip_text("Імпорт списку каналів ProScan (CSV або HTML)")
        import_btn.connect("clicked", lambda *_: self._import_proscan())
        export_btn = Gtk.Button(label="Експорт ProScan…")
        export_btn.set_tooltip_text("Експорт профілю у CSV або HTML для ProScan")
        export_btn.connect("clicked", lambda *_: self._export_proscan())
        clear_btn = Gtk.Button(label="Очистити список")
        clear_btn.add_css_class("danger-outline")
        clear_btn.connect("clicked", lambda *_: self._clear_profile())
        add_row.append(add_freq)
        add_row.append(add_range)
        add_row.append(import_btn)
        add_row.append(export_btn)
        add_row.append(clear_btn)

        self.proscan_status_label = Gtk.Label(label="", xalign=0)
        self.proscan_status_label.add_css_class("hint")
        self.proscan_status_label.set_wrap(True)

        bw_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        bw_caption = Gtk.Label(label="Смуги, кГц")
        bw_caption.add_css_class("muted")
        bw_row.append(bw_caption)
        self.bw_entries: dict[str, Gtk.Entry] = {}
        for mode in SPEC_MODES:
            bw_row.append(Gtk.Label(label=mode.upper()))
            entry = Gtk.Entry()
            entry.set_width_chars(4)
            entry.set_max_width_chars(5)
            entry.set_tooltip_text(f"Смуга демодулятора {mode.upper()}, кГц (0.5–250)")
            entry.set_text(f"{DEFAULT_BANDWIDTH_KHZ.get(mode, 12.5):g}")
            entry.connect("activate", lambda *_: self._apply_bandwidth_fields_only())
            bw_row.append(entry)
            self.bw_entries[mode] = entry

        wb_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        wb_caption = Gtk.Label(label="Широкосмуговий скан:")
        wb_caption.add_css_class("muted")
        wb_row.append(wb_caption)
        wb_row.append(Gtk.Label(label="Каналів"))
        self.wb_channels_entry = Gtk.Entry()
        self.wb_channels_entry.set_width_chars(3)
        self.wb_channels_entry.set_max_width_chars(4)
        self.wb_channels_entry.set_text("3")
        self.wb_channels_entry.set_tooltip_text(
            "Скільки частот одночасно записувати в одній смузі приймача (1–32). "
            "Для Fobos SDR на 50 МГц можна ставити 10 і більше."
        )
        wb_row.append(self.wb_channels_entry)
        wb_row.append(Gtk.Label(label="Ширина плитки, %"))
        self.wb_tile_entry = Gtk.Entry()
        self.wb_tile_entry.set_width_chars(4)
        self.wb_tile_entry.set_max_width_chars(5)
        self.wb_tile_entry.set_text("0")
        self.wb_tile_entry.set_tooltip_text(
            "Ширина однієї плитки широкосмугового сканування у відсотках від поточної "
            "смуги приймача. 0 — авто (84 % смуги, але не більше 16.8 МГц); 5–100 — "
            "відсоток смуги. Застосовується кнопкою «Застосувати»."
        )
        wb_row.append(self.wb_tile_entry)
        self.wb_tile_hint = Gtk.Label(label="")
        self.wb_tile_hint.add_css_class("hint")
        wb_row.append(self.wb_tile_hint)
        self.wb_nearest_peak_check = Gtk.CheckButton(label="Частота найближче до піка")
        self.wb_nearest_peak_check.set_tooltip_text(
            "Увімкнено — з кількох точок профілю на одному видимому піку брати "
            "найближчу до центру піка; вимкнено — найнижчу частоту плато (як було)."
        )
        self.wb_nearest_peak_check.connect("toggled", self._on_wideband_controls_changed)
        wb_row.append(self.wb_nearest_peak_check)

        params = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.squelch_entry = Gtk.Entry(); self.squelch_entry.set_width_chars(4)
        self.squelch_entry.set_text("8.5")
        self.min_entry = Gtk.Entry(); self.min_entry.set_width_chars(5)
        self.min_entry.set_text("400")
        self.hang_entry = Gtk.Entry(); self.hang_entry.set_width_chars(5)
        self.hang_entry.set_text("1200")
        self.max_record_entry = Gtk.Entry(); self.max_record_entry.set_width_chars(4)
        self.max_record_entry.set_text("0")
        self.max_record_entry.set_tooltip_text("0 — використовувати значення з налаштувань сервера")

        def param(label: str, widget: Gtk.Widget) -> None:
            lab = Gtk.Label(label=label)
            lab.add_css_class("muted")
            params.append(lab)
            params.append(widget)

        param("Поріг SNR, дБ", self.squelch_entry)
        param("Мін. сигнал, мс", self.min_entry)
        param("Утримання, мс", self.hang_entry)
        param("Макс. запис, с", self.max_record_entry)
        hint = Gtk.Label(label="(0 — як на сервері)")
        hint.add_css_class("hint")
        params.append(hint)

        apply_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        apply_button = Gtk.Button(label="Застосувати")
        apply_button.add_css_class("primary")
        apply_button.connect("clicked", lambda *_: self._apply_profile())
        self.profile_status_label = Gtk.Label(label="", xalign=0)
        self.profile_status_label.add_css_class("hint")
        apply_row.append(apply_button)
        apply_row.append(self.profile_status_label)

        card.append(add_row)
        card.append(self.proscan_status_label)
        card.append(bw_row)
        card.append(wb_row)
        card.append(params)
        card.append(apply_row)
        return card

    def _build_recordings(self) -> Gtk.Widget:
        columns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        columns.set_vexpand(True)
        columns.set_hexpand(True)

        # Left card: server recordings.
        server_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        server_card.add_css_class("card")
        server_card.set_hexpand(True)
        server_card.set_vexpand(True)
        server_title = Gtk.Label(label="ЗАПИСИ (СЕРВЕР)", xalign=0)
        server_title.add_css_class("section-title")
        server_card.append(server_title)
        self.server_list = Gtk.ListBox()
        self.server_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.signals_list = self.server_list
        server_scroller = Gtk.ScrolledWindow()
        server_scroller.set_vexpand(True)
        server_scroller.set_hexpand(True)
        server_scroller.set_child(self.server_list)
        server_card.append(server_scroller)
        server_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        play_server = Gtk.Button(label="▶ Відтворити")
        play_server.connect("clicked", lambda *_: self._play_server_selected())
        self._pause_signal_btn = Gtk.Button(label="⏸ Пауза")
        self._pause_signal_btn.set_tooltip_text("Пауза / продовжити відтворення запису")
        self._pause_signal_btn.connect("clicked", lambda *_: self._toggle_pause_playback("server"))
        save_server = Gtk.Button(label="⬇ Зберегти як…")
        save_server.connect("clicked", lambda *_: self._save_server_selected())
        server_buttons.append(play_server)
        server_buttons.append(self._pause_signal_btn)
        server_buttons.append(save_server)
        server_card.append(server_buttons)

        # Right card: local recordings.
        local_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        local_card.add_css_class("card")
        local_card.set_hexpand(True)
        local_card.set_vexpand(True)
        local_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        local_title = Gtk.Label(label="ЛОКАЛЬНІ ЗАПИСИ", xalign=0)
        local_title.add_css_class("section-title")
        local_title.set_hexpand(True)
        sync = Gtk.Button(label="⟳ Синхронізувати")
        sync.connect("clicked", lambda *_: self._start_sync())
        local_header.append(local_title)
        local_header.append(sync)
        local_card.append(local_header)

        self.sync_label = Gtk.Label(label="додано: 0", xalign=0)
        self.sync_label.add_css_class("hint")
        local_card.append(self.sync_label)

        self.delete_after_check = Gtk.CheckButton(
            label="Видаляти з сервера після синхронізації"
        )
        self.delete_after_check.set_active(
            bool(load_client_settings().get("delete_after_sync", False))
        )
        self.delete_after_check.connect("toggled", self._on_delete_after_toggled)
        local_card.append(self.delete_after_check)

        folder_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        folder_caption = Gtk.Label(label="Тека:")
        folder_caption.add_css_class("muted")
        self.folder_label = Gtk.Label(label=str(self.store.dir), xalign=0)
        self.folder_label.add_css_class("muted")
        self.folder_label.set_hexpand(True)
        self.folder_label.set_ellipsize(Pango.EllipsizeMode.END)
        change_folder = Gtk.Button(label="Змінити")
        change_folder.connect("clicked", lambda *_: self._choose_folder())
        folder_row.append(folder_caption)
        folder_row.append(self.folder_label)
        folder_row.append(change_folder)
        local_card.append(folder_row)

        self.local_list = Gtk.ListBox()
        self.local_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        local_scroller = Gtk.ScrolledWindow()
        local_scroller.set_vexpand(True)
        local_scroller.set_hexpand(True)
        local_scroller.set_child(self.local_list)
        local_card.append(local_scroller)

        local_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        play = Gtk.Button(label="▶ Відтворити")
        play.connect("clicked", lambda *_: self._play_local_selected())
        self._pause_local_btn = Gtk.Button(label="⏸ Пауза")
        self._pause_local_btn.connect("clicked", lambda *_: self._toggle_pause_playback("local"))
        folder = Gtk.Button(label="📂 Тека")
        folder.connect("clicked", lambda *_: self._open_recordings_folder())
        delete = Gtk.Button(label="✕ Видалити")
        delete.connect("clicked", lambda *_: self._delete_local_selected())
        clear = Gtk.Button(label="🗑 Очистити")
        clear.connect("clicked", lambda *_: self._clear_local())
        local_buttons.append(play)
        local_buttons.append(self._pause_local_btn)
        local_buttons.append(folder)
        local_buttons.append(delete)
        local_buttons.append(clear)
        local_card.append(local_buttons)

        columns.append(server_card)
        columns.append(local_card)
        return columns

    # -- profile form / ProScan ------------------------------------------
    def _message(self, title: str, text: str, warn: bool = False,
                 confirm: bool = False, on_yes=None) -> None:
        show_message(self, title, text, warn=warn, confirm=confirm, on_yes=on_yes)

    def _apply_profile_form(self, profile: dict) -> None:
        if not isinstance(profile, dict):
            return
        self.profile = profile
        entries = profile.get("entries") if isinstance(profile.get("entries"), list) else []
        self.editor.set_entries(entries)
        self.squelch_entry.set_text(str(profile.get("squelch_db", 8.5)))
        self.min_entry.set_text(str(profile.get("min_signal_ms", 400)))
        self.hang_entry.set_text(str(profile.get("hang_ms", 1200)))
        self.max_record_entry.set_text(str(profile.get("max_record_seconds", 0)))
        ignored_raw = profile.get("ignored_freqs")
        if isinstance(ignored_raw, list):
            self._ignored_freqs = {
                int(x) for x in ignored_raw if str(x).lstrip("-").isdigit() and int(x) > 0
            }
            self._update_ignored_freqs_btn()
        try:
            self._squelch = float(profile.get("squelch_db", self._squelch))
        except (TypeError, ValueError):
            pass
        self.profile_status_label.set_text(
            f"Профіль <{profile.get('name') or 'default'}>, записів: {len(entries)}"
        )
        self._refresh_spectrum_labels()
        if hasattr(self, "spec_area"):
            self.spec_area.queue_draw()

    def _profile_payload(self) -> dict:
        fallback_squelch = float(self.profile.get("squelch_db", 8.5) or 8.5)
        squelch = max(0.0, min(60.0, self._read_float_entry(self.squelch_entry, fallback_squelch)))
        min_signal = int(max(0.0, min(60_000.0, self._read_float_entry(
            self.min_entry, float(self.profile.get("min_signal_ms", 400) or 400)))))
        hang = int(max(0.0, min(60_000.0, self._read_float_entry(
            self.hang_entry, float(self.profile.get("hang_ms", 1200) or 1200)))))
        max_record = int(max(0.0, min(3600.0, self._read_float_entry(
            self.max_record_entry, float(self.profile.get("max_record_seconds", 0) or 0)))))
        try:
            settle = int(self.profile.get("settle_ms", 60))
            measure = int(self.profile.get("measure_ms", 80))
        except (TypeError, ValueError):
            settle, measure = 60, 80
        return {
            "name": str(self.profile.get("name") or "default"),
            "entries": self.editor.collect(),
            "ignored_freqs": sorted(int(x) for x in self._ignored_freqs if int(x) > 0),
            "squelch_db": squelch,
            "min_signal_ms": min_signal,
            "hang_ms": hang,
            "settle_ms": settle,
            "measure_ms": measure,
            "max_record_seconds": max_record,
        }

    @staticmethod
    def _read_float_entry(entry, fallback: float) -> float:
        try:
            value = float(entry.get_text().strip().replace(",", "."))
            if math.isfinite(value):
                return value
        except Exception:  # noqa: BLE001
            pass
        return fallback

    def _import_proscan(self) -> None:
        dialog = Gtk.FileChooserDialog(
            title="Імпорт списку ProScan",
            transient_for=self,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_button("Скасувати", Gtk.ResponseType.CANCEL)
        dialog.add_button("Відкрити", Gtk.ResponseType.ACCEPT)
        flt = Gtk.FileFilter()
        flt.set_name("ProScan (*.csv, *.html, *.htm)")
        for pattern in ("*.csv", "*.html", "*.htm"):
            flt.add_pattern(pattern)
        dialog.add_filter(flt)
        allf = Gtk.FileFilter()
        allf.set_name("Усі файли (*.*)")
        allf.add_pattern("*")
        dialog.add_filter(allf)

        def on_response(dialog_window, response):
            path = None
            if response == Gtk.ResponseType.ACCEPT:
                selected = dialog_window.get_file()
                path = selected.get_path() if selected is not None else None
            dialog_window.destroy()
            if path:
                self._do_import_proscan(path)

        dialog.connect("response", on_response)
        dialog.present()

    def _do_import_proscan(self, path: str) -> None:
        try:
            channels = proscan.import_channels(path)
        except Exception as exc:  # noqa: BLE001
            self._message("Імпорт ProScan", str(exc), warn=True)
            return
        entries = self.editor.collect()
        added, count, duplicates = proscan.merge_import(entries, channels)
        if count:
            self.editor.set_entries(entries + added)
        text = f"Додано {count}" + (f", вже є {duplicates}" if duplicates else "")
        self.proscan_status_label.set_text(text)
        self._status(f"ProScan: {text} — натисніть «Застосувати профіль»")

    def _export_proscan(self) -> None:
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
                self._do_export_proscan(path)

        dialog.connect("response", on_response)
        dialog.present()

    def _do_export_proscan(self, path: str) -> None:
        entries = self.editor.collect()
        channels, skipped = proscan.expand(entries)
        try:
            proscan.export_channels(
                path, str(self.profile.get("name") or "sdrscan"), channels, datetime.now()
            )
        except Exception as exc:  # noqa: BLE001
            self._message("Експорт ProScan", str(exc), warn=True)
            return
        text = f"Експортовано {len(channels)}"
        if skipped:
            text += f", пропущено діапазонів: {skipped}"
        self.proscan_status_label.set_text(text)
        self._status("ProScan: " + text)

    def _clear_profile(self) -> None:
        entries = self.editor.collect()
        if not entries:
            self.proscan_status_label.set_text("Список уже порожній")
            return

        def confirmed() -> None:
            self.editor.set_entries([])
            self.proscan_status_label.set_text(
                "Список очищено — натисніть «Застосувати профіль»"
            )
            self._status("Список профілю очищено")

        self._message(
            "Очистити список",
            f"Очистити всі записи із списку ({len(entries)})?",
            warn=True,
            confirm=True,
            on_yes=confirmed,
        )

    # -- scanner controls / manual recording ------------------------------
    def _update_manual_record_button(self) -> None:
        if self._manual_record_btn is None:
            return
        try:
            self._manual_record_btn.set_label(
                "■ Стоп запису" if self._manual_recording else "● Запис"
            )
            if self._manual_recording:
                self._manual_record_btn.add_css_class("recording")
            else:
                self._manual_record_btn.remove_css_class("recording")
        except Exception:  # noqa: BLE001
            pass

    def _toggle_manual_record(self) -> None:
        if not self.connected:
            self._status("немає з'єднання")
            return
        self._manual_recording = not self._manual_recording
        self._update_manual_record_button()
        self.backend.send({"type": "record", "on": bool(self._manual_recording)})
        self._status(
            "Ручний запис: увімкнено" if self._manual_recording else "Ручний запис: вимкнено"
        )

    def _stop_scanning(self) -> None:
        # Only stop the frequency scanner; the server keeps streaming
        # spectrum for the waterfall and leaves manual listening untouched.
        self.backend.send({"type": "stop_scan"})

    def _sync_tuning_from_state(self, state: dict) -> None:
        try:
            freq = int(state.get("freq") or 0)
        except (TypeError, ValueError):
            freq = 0
        if freq <= 0:
            return
        mode = str(state.get("mode") or "").strip().lower()
        if mode not in SPEC_MODES:
            mode = "nfm"
        changed_mode = mode != self._spec_mode
        self._sync_mode_dropdowns(mode)
        text = f"{freq / 1e6:.4f}"
        if not self._entry_has_focus(self.tune_entry) and not self._entry_has_focus(self.spec_tune_entry):
            if self.tune_entry.get_text() != text:
                self.tune_entry.set_text(text)
            if self.spec_tune_entry.get_text() != text:
                self.spec_tune_entry.set_text(text)
        if isinstance(state.get("bandwidth_by_mode"), dict):
            for key, value in state["bandwidth_by_mode"].items():
                key_l = str(key).lower()
                if key_l in SPEC_MODES:
                    try:
                        khz = float(value) / 1000.0
                    except (TypeError, ValueError):
                        continue
                    if 0.5 <= khz <= 250.0:
                        self._bandwidth_by_mode[key_l] = khz
        try:
            active_bw_hz = float(state.get("bandwidth_hz") or 0.0)
        except (TypeError, ValueError):
            active_bw_hz = 0.0
        if active_bw_hz > 0:
            self._bandwidth_by_mode[mode] = active_bw_hz / 1000.0
        self._sync_bandwidth_fields()
        if changed_mode:
            self._refresh_spectrum_labels()
            if hasattr(self, "spec_area"):
                self.spec_area.queue_draw()

    # -- IQ recording button (spectrum tab) --------------------------------
    def _iq_api(self) -> iq_api.IqApi | None:
        if not self.connected or not self.backend.url:
            return None
        return iq_api.IqApi(self.backend.url)

    def _bg_iq_ok(self, callback, result) -> bool:
        try:
            callback(result)
        except Exception as exc:  # noqa: BLE001
            self._status(f"Помилка: {exc}")
        return False

    def _bg_iq_error(self, callback, exc) -> bool:
        try:
            if callback is not None:
                callback(exc)
            else:
                self._status(f"Помилка: {exc}")
        except Exception:  # noqa: BLE001
            pass
        return False

    def _bg_iq(self, work, on_ok, on_error=None) -> None:
        def worker() -> None:
            try:
                result = work()
            except Exception as exc:  # noqa: BLE001
                GLib.idle_add(self._bg_iq_error, on_error, exc)
            else:
                GLib.idle_add(self._bg_iq_ok, on_ok, result)

        threading.Thread(target=worker, daemon=True).start()

    def _set_iq_recording_ui(self, active: bool) -> None:
        changed = bool(active) != bool(self._iq_recording_active)
        self._iq_recording_active = bool(active)
        if active and (changed or not self._iq_record_started):
            self._iq_record_started = time.monotonic()
        if not active:
            self._iq_record_started = 0.0
        if hasattr(self, "iq_record_button"):
            try:
                self.iq_record_button.set_sensitive(self.connected)
            except Exception:  # noqa: BLE001
                pass
        self._refresh_iq_record_labels()

    def _sync_iq_record_status(self) -> None:
        api = self._iq_api()
        if api is None:
            return

        def done(status) -> None:
            if not self.connected or not isinstance(status, dict):
                return
            active = bool(status.get("active"))
            if active and not self._iq_recording_active:
                self._iq_record_started = time.monotonic()
                self._iq_recording_active = True
                if self.status_label.get_text() in ("підключено", "онлайн", ""):
                    self._status("Запис IQ активний на сервері")
            elif not active:
                self._iq_recording_active = False
                self._iq_record_started = 0.0
            self._refresh_iq_record_labels()

        self._bg_iq(api.record_status, done, lambda exc: None)

    def _iq_started_ok(self, info) -> None:
        if hasattr(self, "iq_record_button"):
            self.iq_record_button.set_sensitive(self.connected)
        active = bool(info.get("active", True)) if isinstance(info, dict) else False
        if not active:
            self._status("Сервер не почав запис IQ")
            self._set_iq_recording_ui(False)
            return
        self._set_iq_recording_ui(True)
        recs = info.get("recordings") if isinstance(info, dict) else None
        if not isinstance(recs, list):
            recs = []
        if not recs and isinstance(info, dict) and isinstance(info.get("recording"), dict):
            recs = [info["recording"]]
        names = [
            str(r.get("device_name") or r.get("device_id") or "").strip()
            for r in recs if isinstance(r, dict)
        ]
        names = [name for name in names if name]
        if len(names) > 1:
            suffix = f" ({len(names)} приймачі: {', '.join(names)})"
        elif names:
            suffix = f" ({names[0]})"
        else:
            suffix = " (сирий потік приймача)"
        self._status("Запис IQ розпочато" + suffix)

    def _iq_start_failed(self, exc) -> None:
        if hasattr(self, "iq_record_button"):
            self.iq_record_button.set_sensitive(self.connected)
        self._status(f"IQ запис: {exc}")
        self._sync_iq_record_status()

    def _start_iq_record_with_ids(self, api: iq_api.IqApi, ids: list[str] | None) -> None:
        self._status("Запуск запису IQ…")
        if ids:
            work = lambda: api.start_record(device_ids=ids)
        else:
            work = api.start_record
        self._bg_iq(work, self._iq_started_ok, self._iq_start_failed)

    def _after_iq_choice(self, api: iq_api.IqApi, chosen: list[str]) -> None:
        if not chosen:
            if hasattr(self, "iq_record_button"):
                self.iq_record_button.set_sensitive(self.connected)
            self._status("Запис IQ скасовано")
            return
        self._start_iq_record_with_ids(api, chosen)

    def _choose_iq_devices_dialog(self, devices: list[dict], on_done) -> None:
        dialog = Gtk.Window(transient_for=self, modal=True, title="Вибір приймачів для запису IQ")
        dialog.set_default_size(560, 300)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        hint = Gtk.Label(
            label=(
                "Позначте один або кілька приймачів — кожен писатиме власний "
                "сирий IQ (cu8) у файл із діапазоном частот у назві:"
            ),
            xalign=0,
        )
        hint.set_wrap(True)
        hint.add_css_class("muted")
        box.append(hint)
        rows: list[tuple[Gtk.CheckButton, str]] = []
        for index, dev in enumerate(devices):
            did = str(dev.get("id") or "")
            check = Gtk.CheckButton(label=iq_api.format_iq_device(dev))
            check.set_active(index == 0)
            check.set_tooltip_text(did)
            rows.append((check, did))
            box.append(check)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        all_button = Gtk.Button(label="Усі приймачі")
        cancel = Gtk.Button(label="Скасувати")
        ok = Gtk.Button(label="Почати запис IQ")
        buttons.append(all_button)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        buttons.append(spacer)
        buttons.append(cancel)
        buttons.append(ok)
        box.append(buttons)
        dialog.set_child(box)
        finished = {"done": False}

        def close(result: list[str]) -> None:
            if finished["done"]:
                return
            finished["done"] = True
            try:
                dialog.destroy()
            except Exception:  # noqa: BLE001
                pass
            on_done(result)

        def check_all(*_args) -> None:
            for check, _did in rows:
                check.set_active(True)

        def submit(*_args) -> None:
            chosen = [did for check, did in rows if check.get_active() and did]
            if chosen:
                close(chosen)

        all_button.connect("clicked", check_all)
        cancel.connect("clicked", lambda *_: close([]))
        ok.connect("clicked", submit)
        dialog.connect("close-request", lambda *_: (close([]), True)[1])
        dialog.present()

    def _on_iq_devices(self, api: iq_api.IqApi, devices) -> None:
        if devices is None:
            # Older server without /api/iq/record/devices: plain start.
            self._start_iq_record_with_ids(api, None)
            return
        clean = [item for item in devices if isinstance(item, dict)] if isinstance(devices, list) else []
        if len(clean) <= 1:
            ids = None
            if clean:
                dev_id = str(clean[0].get("id") or "")
                ids = [dev_id] if dev_id else None
            self._start_iq_record_with_ids(api, ids)
            return
        self._choose_iq_devices_dialog(
            clean,
            lambda chosen: self._after_iq_choice(api, chosen),
        )

    def _toggle_iq_record(self) -> None:
        api = self._iq_api()
        if api is None:
            self._status("немає з'єднання")
            return
        if hasattr(self, "iq_record_button"):
            self.iq_record_button.set_sensitive(False)
        if not self._iq_recording_active:
            self._status("Отримання списку приймачів…")

            def fetch():
                try:
                    return api.record_devices()
                except Exception:  # noqa: BLE001 - older server: fall back to plain start
                    return None

            self._bg_iq(fetch, lambda devices: self._on_iq_devices(api, devices), self._iq_start_failed)
        else:
            def ok(result) -> None:
                if hasattr(self, "iq_record_button"):
                    self.iq_record_button.set_sensitive(self.connected)
                self._set_iq_recording_ui(False)
                recs = result.get("recordings") if isinstance(result, dict) else None
                if not isinstance(recs, list):
                    recs = []
                if not recs and isinstance(result, dict) and isinstance(result.get("recording"), dict):
                    recs = [result["recording"]]
                recs = [r for r in recs if isinstance(r, dict) and r.get("id")]
                if recs:
                    first = recs[0]
                    rec_id = str(first["id"])
                    if len(recs) == 1:
                        self._status("IQ-запис збережено: " + str(first.get("name") or rec_id))
                    else:
                        self._status(
                            f"IQ-записів збережено: {len(recs)} — "
                            + "; ".join(str(r.get("name") or r["id"]) for r in recs)
                        )
                    if hasattr(self, "analysis_tab"):
                        self.analysis_tab.iq_refresh_recordings(select_id=rec_id)
                        self.analysis_tab._open_iq_recording(rec_id)
                else:
                    self._status("Запис IQ зупинено (файл порожній)")

            def fail(exc) -> None:
                if hasattr(self, "iq_record_button"):
                    self.iq_record_button.set_sensitive(self.connected)
                self._status(f"IQ запис: {exc}")
                self._sync_iq_record_status()

            self._status("Зупинка запису IQ…")
            self._bg_iq(api.stop_record, ok, fail)

    # -- recording playback (server + local WAV) ---------------------------
    def _play_record_file(self, path: str, source: str) -> None:
        try:
            self.record_player.set_volume(1.0)
            self.record_player.play(path)
        except Exception as exc:  # noqa: BLE001
            self._status(f"Відтворення: {exc}")
            return
        self._record_source = source
        self._recording_paused = False
        self._update_pause_buttons()
        self._status(f"Відтворення: {Path(path).name}")

    def _play_local_selected(self) -> None:
        index = self._selected(self.local_list)
        items = self.store.all()
        if 0 <= index < len(items):
            path = items[index].get("path")
            if path and Path(str(path)).exists():
                self._play_record_file(str(path), "local")
            else:
                self._status("файл запису не знайдено")

    def _play_server_selected(self) -> None:
        index = self._selected(self.server_list)
        if not (0 <= index < len(self.signals)):
            return
        rec = self.signals[index]
        rec_id = str(rec.get("id") or "")
        if not rec_id:
            return
        folder = Path(tempfile.gettempdir()) / "sdrscan"
        folder.mkdir(parents=True, exist_ok=True)
        safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", rec_id)
        path = folder / f"{safe_id}.wav"
        try:
            if path.exists() and path.stat().st_size > 1024:
                self._play_record_file(str(path), "server")
                return
        except OSError:
            pass
        url = f"{self.backend.url}/api/recordings/{rec_id}/audio"
        self._status("Завантаження запису…")

        def worker() -> None:
            try:
                data = urllib.request.urlopen(url, timeout=30).read()
                if not data:
                    raise RuntimeError("порожній файл")
                path.write_bytes(data)
            except Exception as exc:  # noqa: BLE001
                GLib.idle_add(lambda err=exc: (self._status(f"помилка: {err}"), False)[1])
                return
            GLib.idle_add(lambda p=path: (self._play_record_file(str(p), "server"), False)[1])

        threading.Thread(target=worker, daemon=True).start()

    def _toggle_pause_playback(self, source: str) -> None:
        if not self.record_player.playing or self._record_source != source:
            self._status("Спочатку відтворіть запис")
            return
        if self._recording_paused:
            self.record_player.resume()
            self._recording_paused = False
            self._status("Відтворення продовжено")
        else:
            self.record_player.pause()
            self._recording_paused = True
            self._status("Пауза")
        self._update_pause_buttons()

    def _update_pause_buttons(self) -> None:
        label = (
            "▶ Продовжити"
            if self.record_player.playing and self._recording_paused
            else "⏸ Пауза"
        )
        for attr in ("_pause_signal_btn", "_pause_local_btn"):
            button = getattr(self, attr, None)
            if button is not None:
                try:
                    button.set_label(label)
                except Exception:  # noqa: BLE001
                    pass

    def _record_tick(self) -> bool:
        try:
            if self.record_player.playing and self.record_player.poll_eos():
                self.record_player.stop()
                self._record_source = None
                self._recording_paused = False
                self._update_pause_buttons()
                self._status("Відтворення завершено")
            if self._iq_recording_active:
                self._refresh_iq_record_labels()
        except Exception:  # noqa: BLE001
            pass
        return True

    def _open_recordings_folder(self) -> None:
        try:
            self.store.dir.mkdir(parents=True, exist_ok=True)
            Gio.AppInfo.launch_default_for_uri(self.store.dir.resolve().as_uri(), None)
        except Exception:  # noqa: BLE001
            try:
                subprocess.Popen(["xdg-open", str(self.store.dir)])
            except Exception as exc:  # noqa: BLE001
                self._status(f"Не вдалося відкрити теку: {exc}")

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
            self._apply_profile_form(message.get("profile", self.profile))
            self._apply_record_filter_config(message)
            self._apply_state(message.get("state", {}))
            self._status_error = False
            self._status("підключено")
            if hasattr(self, "analysis_tab"):
                self.analysis_tab.on_connected()
            self._send_spectrum_subscription()
            threading.Thread(target=self._sync_iq_record_status, daemon=True).start()
            threading.Thread(target=self._sync, daemon=True).start()
        elif kind == "state":
            self._apply_state(message)
            if self._status_error and message.get("state") != "error":
                self._status_error = False
                self._status("онлайн")
        elif kind == "profile":
            self._apply_profile_form(message.get("profile", self.profile))
            self._status("профіль застосовано")
        elif kind == "record_filter":
            self._apply_record_filter_config(message)
        elif kind == "spectrum":
            self._on_spectrum(message)
        elif kind == "uvd":
            self._apply_uvd(message.get("uvd"))
        elif kind == "signal_start":
            rec = message.get("recording", {})
            if not rec.get("wideband"):
                self._begin_recording(rec)
            self._upsert_signal(rec)
        elif kind == "signal_end":
            rec = message.get("recording", {})
            if not rec.get("wideband"):
                self._finish_recording(rec, partial=False)
            self._upsert_signal(rec)
            self._auto_download(rec)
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
        if hasattr(self, "conn_dot"):
            self.conn_dot.set_css_classes(["accent"] if connected else ["error"])
        self.connect_button.set_label("Відключитись" if connected else "Підключитись")
        self._sys_poll_generation += 1
        self._sys_poll_busy = False
        if connected:
            self._poll_system_async()
        else:
            self._apply_system_snapshot(None)
        if not connected:
            self._manual_recording = False
            self._update_manual_record_button()
            self._iq_recording_active = False
            self._iq_record_started = 0.0
            self._apply_uvd(None)
            self._scan_tile = None
            self._active_channels = []
            self._update_scan_info()
            if hasattr(self, "spec_area"):
                self.spec_area.queue_draw()
        if hasattr(self, "iq_record_button"):
            try:
                self.iq_record_button.set_sensitive(connected)
            except Exception:  # noqa: BLE001
                pass
        if self._manual_record_btn is not None:
            try:
                self._manual_record_btn.set_sensitive(connected)
            except Exception:  # noqa: BLE001
                pass
        if not connected and hasattr(self, "analysis_tab"):
            self.analysis_tab.on_disconnected()
        if hasattr(self, "spec_signal"):
            self._refresh_spectrum_labels()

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

        settings = load_client_settings()
        settings["host"] = host
        settings["port"] = port
        save_client_settings(settings)
        self._status("підключення…")
        self.backend.connect(f"http://{host}:{port}")

    def _on_tune(self) -> None:
        try:
            mhz = float(self.tune_entry.get_text().strip().replace(",", "."))
        except ValueError:
            self._status("Некоректна частота")
            return
        self._tune_manual(mhz, self._current_tune_mode())

    def _apply_profile(self) -> None:
        if not self._read_bandwidth_fields():
            return
        profile = self._profile_payload()
        self._squelch = float(profile["squelch_db"])
        if not self.connected:
            self._status("немає з'єднання")
            return
        if not self._send_wideband_config(show_errors=True):
            return
        self.backend.send({"type": "profile", "profile": profile})
        self._send_all_bandwidths()
        self.profile_status_label.set_text("Профіль застосовано")
        self._refresh_spectrum_labels()
        if hasattr(self, "spec_area"):
            self.spec_area.queue_draw()
        self._status("профіль надіслано")

    # -- server CPU/RAM/traffic indicator + task manager -----------------
    def _system_poll_tick(self) -> bool:
        if self.connected and not self._sys_poll_busy:
            self._poll_system_async()
        elif not self.connected:
            self._apply_system_snapshot(None)
        return True

    def _poll_system_async(self) -> None:
        if self._sys_poll_busy:
            return
        self._sys_poll_busy = True
        generation = self._sys_poll_generation

        def worker() -> None:
            snapshot = None
            try:
                snapshot = self.backend.system_snapshot()
            except Exception:  # noqa: BLE001
                snapshot = None
            GLib.idle_add(self._finish_system_poll, generation, snapshot)

        threading.Thread(target=worker, daemon=True).start()

    def _finish_system_poll(self, generation: int, snapshot) -> bool:
        if generation != self._sys_poll_generation:
            return False
        self._sys_poll_busy = False
        if self.connected:
            self._apply_system_snapshot(snapshot if isinstance(snapshot, dict) else None)
        return False

    def _apply_system_snapshot(self, snapshot: dict | None) -> None:
        if not hasattr(self, "sys_monitor_button"):
            return
        self._sys_snapshot = snapshot
        if not self.connected or not isinstance(snapshot, dict):
            self.sys_monitor_button.set_label("CPU — · RAM — · ↓— ↑—")
            self.sys_monitor_button.set_sensitive(False)
            self.sys_monitor_button.set_tooltip_text(
                "Диспетчер задач сервера — натисніть, щоб відкрити"
            )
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
        self.sys_monitor_button.set_label(f"CPU {cpu:.0f}% · RAM {mem:.0f}% · {traffic}")
        self.sys_monitor_button.set_sensitive(True)
        host = str(snapshot.get("hostname") or "сервер").strip() or "сервер"
        tip = (
            "Диспетчер задач сервера — натисніть, щоб відкрити\n"
            f"{host}: CPU {cpu:.1f}% · RAM {mem:.1f}%"
        )
        if has_traffic:
            tip += f"\nТрафік SDR Scan Server: ↓ {rx:.2f} · ↑ {tx:.2f} Мбіт/с"
        else:
            tip += "\nТрафік SDR Scan Server: —"
        self.sys_monitor_button.set_tooltip_text(tip)

    def _open_task_manager(self) -> None:
        if not self.connected:
            self._status("немає з'єднання")
            return
        if TaskManagerWindow is None:
            self._message("Диспетчер задач", "Модуль діалогів недоступний.", warn=True)
            return
        if self._task_manager_window is not None:
            try:
                self._task_manager_window.present()
                return
            except Exception:  # noqa: BLE001
                self._task_manager_window = None
        window = TaskManagerWindow(self, self.backend.url)
        self._task_manager_window = window
        window.connect("destroy", lambda *_: setattr(self, "_task_manager_window", None))
        window.present()

    # -- state -----------------------------------------------------------
    def _update_scan_info(self) -> None:
        if not hasattr(self, "scan_info"):
            return
        tile = self._scan_tile if isinstance(self._scan_tile, dict) else None
        channels = [c for c in (self._active_channels or []) if isinstance(c, dict)]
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
                parts.append(f"{kind} {tlo / 1e6:.3f}–{thi / 1e6:.3f} МГц{tag}")
            elif tile.get("center_hz"):
                try:
                    parts.append(f"Плитка {float(tile['center_hz']) / 1e6:.3f} МГц{tag}")
                except (TypeError, ValueError):
                    pass
        recording = [c for c in channels if str(c.get("state") or "") == "recording"]
        candidates = [c for c in channels if str(c.get("state") or "") != "recording"]
        if candidates:
            names = []
            for c in candidates[:4]:
                try:
                    freq = float(c.get("freq") or 0.0) / 1e6
                except (TypeError, ValueError):
                    freq = 0.0
                label = str(c.get("name") or f"{freq:.4f}")
                snr = c.get("spectral_snr")
                if snr is None:
                    snr = c.get("snr")
                if snr is not None:
                    try:
                        label += f" {float(snr):.1f} дБ"
                    except (TypeError, ValueError):
                        pass
                names.append(label)
            more = f" +{len(candidates) - 4}" if len(candidates) > 4 else ""
            parts.append("Кандидати: " + ", ".join(names) + more)
        if recording:
            names = []
            for c in recording[:4]:
                try:
                    freq = float(c.get("freq") or 0.0) / 1e6
                except (TypeError, ValueError):
                    freq = 0.0
                names.append(str(c.get("name") or f"{freq:.4f}"))
            parts.append("Запис: " + ", ".join(names))
        self.scan_info.set_text("   •   ".join(parts))
        self.scan_info.set_visible(bool(parts))

    def _sync_wideband_from_state(self, state: dict) -> None:
        if not hasattr(self, "wb_channels_entry"):
            return
        self._syncing_wideband = True
        try:
            channels = state.get("wideband_scan_channels")
            if isinstance(channels, (int, float)) and not self._entry_has_focus(self.wb_channels_entry):
                value = max(1, min(32, int(channels)))
                if self.wb_channels_entry.get_text() != str(value):
                    self.wb_channels_entry.set_text(str(value))
            tile = state.get("wideband_tile_percent")
            if isinstance(tile, (int, float)) and not self._entry_has_focus(self.wb_tile_entry):
                value = float(tile)
                text = "0" if value < 5 else f"{round(value, 1):g}"
                if self.wb_tile_entry.get_text() != text:
                    self.wb_tile_entry.set_text(text)
            nearest = state.get("wideband_nearest_peak")
            if isinstance(nearest, bool) and not self._wb_dirty:
                if self.wb_nearest_peak_check.get_active() != nearest:
                    self.wb_nearest_peak_check.set_active(nearest)
            tile_hz = state.get("wideband_tile_hz")
            if isinstance(tile_hz, (int, float)) and tile_hz > 0:
                self.wb_tile_hint.set_text(f"≈ {float(tile_hz) / 1e6:.2f} МГц")
            else:
                self.wb_tile_hint.set_text("")
        finally:
            self._syncing_wideband = False

    def _sync_spectrum_controls_from_state(self, state: dict) -> None:
        if "channel_filter_window" in state:
            value = _normalize_filter_window(state.get("channel_filter_window"))
            if value != self._channel_filter_window:
                self._channel_filter_window = value
            keys = [key for key, _label in FILTER_WINDOW_CHOICES]
            if hasattr(self, "spec_channel_filter_dd") and value in keys:
                idx = keys.index(value)
                if self.spec_channel_filter_dd.get_selected() != idx:
                    self.spec_channel_filter_dd.set_selected(idx)
        if "channel_filter_order" in state:
            value = _normalize_filter_order(state.get("channel_filter_order"))
            if value != self._channel_filter_order:
                self._channel_filter_order = value
            values = [item for item, _label in FILTER_ORDER_CHOICES]
            if hasattr(self, "spec_order_dd") and value in values:
                idx = values.index(value)
                if self.spec_order_dd.get_selected() != idx:
                    self.spec_order_dd.set_selected(idx)
        if "filter_audio" in state:
            value = bool(state.get("filter_audio"))
            self._filter_audio = value
            if hasattr(self, "spec_audio_filter_check") and self.spec_audio_filter_check.get_active() != value:
                self.spec_audio_filter_check.set_active(value)
        if "spectrum_fps" in state:
            value = _normalize_spectrum_fps(state.get("spectrum_fps"))
            self._spectrum_fps = value
            if hasattr(self, "spec_fps_dd"):
                label = "Авто" if value == "auto" else value
                if label in SPECTRUM_FPS_CHOICES:
                    idx = SPECTRUM_FPS_CHOICES.index(label)
                    if self.spec_fps_dd.get_selected() != idx:
                        self.spec_fps_dd.set_selected(idx)

    def _apply_state(self, state: dict) -> None:
        if not state:
            return
        self.last_state = dict(state)
        name = state.get("state", "idle")
        self.state_label.set_text(name)
        self.state_label.set_css_classes(["pill", name])
        tile = state.get("scan_tile")
        self._scan_tile = dict(tile) if isinstance(tile, dict) else None
        channels = state.get("active_channels")
        self._active_channels = (
            [dict(item) for item in channels if isinstance(item, dict)]
            if isinstance(channels, list) else []
        )
        self._update_scan_info()
        freq = state.get("freq", 0) or 0
        self.freq_label.set_text(f"{freq / 1e6:.4f} MHz" if freq else "—")
        self.mode_label.set_text(str(state.get("mode", "")).upper())
        rssi = float(state.get("rssi", -100.0) or -100.0)
        snr = float(state.get("snr", 0.0) or 0.0)
        self.rssi_label.set_text(f"{rssi:.1f} dBFS")
        self.snr_label.set_text(f"{snr:.1f} дБ")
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
            if isinstance(state.get("uvd"), dict):
                self._apply_uvd(state["uvd"])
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
            if isinstance(state.get("panorama_slices"), list):
                self._panorama_slices = [
                    dict(item) for item in state["panorama_slices"] if isinstance(item, dict)
                ]
                self._update_panorama_slice_legend()
                if hasattr(self, "spec_area"):
                    self.spec_area.queue_draw()
            if state.get("spectrum_avg"):
                self._avg = int(state["spectrum_avg"])
            if "spectrum_flatten" in state:
                self._flatten = bool(state["spectrum_flatten"])
            if state.get("squelch_db") is not None:
                self._squelch = float(state["squelch_db"])
                if hasattr(self, "squelch_entry") and not self._entry_has_focus(self.squelch_entry):
                    self.squelch_entry.set_text(f"{self._squelch:.1f}")
            self._sync_wideband_from_state(state)
            self._apply_gain_range(state)
            gain = None
            device = state.get("device")
            if isinstance(device, dict) and device.get("gain_db") is not None:
                gain = float(device["gain_db"])
            if gain is not None and gain > self._gain_max:
                gain = self._gain_max
            if self._gain_timer == 0:
                self._gain = gain
            self._syncing_ui = True
            try:
                self.flatten_check.set_active(self._flatten)
                self.gain_scale.set_value(0.0 if self._gain is None else self._gain)
                if self._fft in FFT_OPTIONS and self.spec_fft_dd.get_selected() != FFT_OPTIONS.index(self._fft):
                    self.spec_fft_dd.set_selected(FFT_OPTIONS.index(self._fft))
                if self._avg in AVG_OPTIONS and self.avg_dd.get_selected() != AVG_OPTIONS.index(self._avg):
                    self.avg_dd.set_selected(AVG_OPTIONS.index(self._avg))
                self._sync_spectrum_controls_from_state(state)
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
                        item.get("work_role", "both"),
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
            self._render_devices_tab()
            spec = self._spec
            if spec:
                self.spec_info.set_text(
                    f"Спектр · {str(spec.get('mode', mode)).upper()} · "
                    f"{float(spec.get('freq', state.get('freq', 0))) / 1e6:.4f} MHz"
                )
            self._sync_tuning_from_state(state)
            if isinstance(state.get("manual_record"), bool):
                if bool(state["manual_record"]) != self._manual_recording:
                    self._manual_recording = bool(state["manual_record"])
                    self._update_manual_record_button()
            self._refresh_spectrum_labels()
            if hasattr(self, "spec_area"):
                self.spec_area.queue_draw()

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

    def _save_live_filter_settings(self) -> None:
        client_settings = load_client_settings()
        client_settings["live_filter"] = self.live_filter_mode
        client_settings["live_filter_custom"] = live_audio_filter.normalize_live_custom_settings(
            self.live_custom_settings
        )
        save_client_settings(client_settings)

    def _set_live_filter_mode(self, mode: str, save: bool = True) -> None:
        mode = live_audio_filter.normalize_live_mode(mode)
        self.live_filter_mode = mode
        with self._live_filter_lock:
            if mode == "custom":
                self.live_filter.set_mode("custom", self.live_custom_settings)
            else:
                self.live_filter.set_mode(mode)
        keys = live_audio_filter.LIVE_MODE_KEYS
        self._spec_filter_syncing = True
        try:
            if hasattr(self, "spec_filter_dd") and mode in keys:
                idx = keys.index(mode)
                if self.spec_filter_dd.get_selected() != idx:
                    self.spec_filter_dd.set_selected(idx)
        finally:
            self._spec_filter_syncing = False
        if save:
            self._save_live_filter_settings()

    def _schedule_live_filter_save(self) -> None:
        if self._live_custom_save_timer:
            try:
                GLib.source_remove(self._live_custom_save_timer)
            except Exception:  # noqa: BLE001
                pass
        self._live_custom_save_timer = GLib.timeout_add(300, self._flush_live_filter_save_cb)

    def _flush_live_filter_save_cb(self) -> bool:
        self._live_custom_save_timer = 0
        self._save_live_filter_settings()
        return False

    def _on_live_filter_changed(self, dropdown, _pspec) -> None:
        if getattr(self, "_spec_filter_syncing", False):
            return
        index = dropdown.get_selected()
        keys = live_audio_filter.LIVE_MODE_KEYS
        mode = keys[index] if 0 <= index < len(keys) else "off"
        if mode == self.live_filter_mode:
            return
        if mode == "custom":
            self._set_live_filter_mode("custom", save=False)
            self._save_live_filter_settings()

            def on_change(settings: dict) -> None:
                self.live_custom_settings = live_audio_filter.normalize_live_custom_settings(settings)
                with self._live_filter_lock:
                    self.live_filter.set_mode("custom", self.live_custom_settings)
                self._schedule_live_filter_save()

            def on_close() -> None:
                if self._live_custom_save_timer:
                    try:
                        GLib.source_remove(self._live_custom_save_timer)
                    except Exception:  # noqa: BLE001
                        pass
                    self._live_custom_save_timer = 0
                self._save_live_filter_settings()
                self._status("Фільтр звуку (Спектр): Користувацький")

            open_live_filter_dialog(self, self.live_custom_settings, on_change, on_close)
            return
        self._set_live_filter_mode(mode, save=True)
        labels = live_audio_filter.LIVE_MODE_LABELS
        label = labels[index] if 0 <= index < len(labels) else mode
        self._status(f"Фільтр звуку (Спектр): {label}")

    def _on_audio(self, rec_id: str, pcm: bytes) -> None:
        with self.writer_lock:
            if self.writer is not None and self.writer_info and self.writer_info.get("id") == rec_id:
                self.writer.write(pcm)
        if self.live:
            out_pcm = pcm
            if self.live_filter_mode != "off" and pcm:
                with self._live_filter_lock:
                    out_pcm = self.live_filter.process_pcm16(pcm)
            if out_pcm:
                self.player.push(out_pcm)

    def _finish_recording(self, info: dict | None, partial: bool) -> None:
        entry = None
        with self.writer_lock:
            writer = self.writer
            if writer is None:
                return
            # A late signal_end for another channel (for example a wideband
            # channel that is not mirrored locally) must not close the active
            # local recording.
            if (info is not None and self.writer_info is not None
                    and self.writer_info.get("id") != info.get("id")):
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
        if hasattr(self, "folder_label"):
            self.folder_label.set_text(str(self.store.dir))
        if hasattr(self, "analysis_tab"):
            self.analysis_tab.refresh_local_combo()

    def _selected(self, listbox: Gtk.ListBox) -> int:
        row = listbox.get_selected_row()
        return row.get_index() if row is not None else -1

    def _save_server_selected(self) -> None:
        index = self._selected(self.server_list)
        if not (0 <= index < len(self.signals)):
            return
        rec = self.signals[index]
        rec_id = str(rec.get("id") or "")
        if not rec_id:
            return
        dialog = Gtk.FileChooserDialog(
            title="Зберегти запис",
            transient_for=self,
            action=Gtk.FileChooserAction.SAVE,
        )
        dialog.add_button("Скасувати", Gtk.ResponseType.CANCEL)
        dialog.add_button("Зберегти", Gtk.ResponseType.ACCEPT)
        try:
            dialog.set_do_overwrite_confirmation(True)
        except Exception:  # noqa: BLE001
            pass
        try:
            freq = float(rec.get("freq") or 0) / 1e6
            dialog.set_current_name(f"{freq:.4f}MHz_{rec_id}.wav")
        except Exception:  # noqa: BLE001
            dialog.set_current_name(f"{rec_id}.wav")

        def on_response(dialog_window, response):
            selected = dialog_window.get_file() if response == Gtk.ResponseType.ACCEPT else None
            path = selected.get_path() if selected is not None else None
            dialog_window.destroy()
            if not path:
                return
            self._status("Збереження запису…")

            def worker() -> None:
                try:
                    data = self.backend.download(rec_id)
                    Path(path).write_bytes(data)
                except Exception as exc:  # noqa: BLE001
                    GLib.idle_add(lambda err=exc: (self._status(f"помилка: {err}"), False)[1])
                    return
                GLib.idle_add(lambda p=path: (self._status(f"збережено: {p}"), False)[1])

            threading.Thread(target=worker, daemon=True).start()

        dialog.connect("response", on_response)
        dialog.present()

    def _delete_local_selected(self) -> None:
        index = self._selected(self.local_list)
        items = self.store.all()
        if 0 <= index < len(items):
            rec = items[index]
            if self._record_source == "local" and self.record_player.playing:
                self.record_player.stop()
                self._record_source = None
                self._recording_paused = False
                self._update_pause_buttons()
            self.store.delete(rec["id"])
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

    def _auto_download(self, rec: dict) -> None:
        """Fetch a finished server recording that was not mirrored live."""
        if not isinstance(rec, dict):
            return
        rec_id = str(rec.get("id") or "")
        if not rec_id or not self.connected or self.store.has(rec_id):
            return
        with self._auto_download_lock:
            if rec_id in self._auto_downloading or self.store.has(rec_id):
                return
            self._auto_downloading.add(rec_id)
        threading.Thread(
            target=self._auto_download_worker, args=(dict(rec),), daemon=True
        ).start()

    def _auto_download_worker(self, rec: dict) -> None:
        rec_id = str(rec.get("id") or "")
        try:
            if self.store.has(rec_id):
                return
            data = self.backend.download(rec_id)
            if not data or len(data) <= 44 or self.store.has(rec_id):
                return
            path = self.store.new_path(
                str(rec.get("started_at") or ""),
                int(rec.get("freq") or 0),
                rec.get("name"),
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            self.store.add({
                "id": rec_id,
                "freq": rec.get("freq", 0),
                "mode": rec.get("mode", "nfm"),
                "name": rec.get("name"),
                "started_at": rec.get("started_at", ""),
                "duration_ms": rec.get("duration_ms", 0),
                "source": "server",
                "path": str(path),
            })
            GLib.idle_add(self._refresh_local)
        except Exception:  # noqa: BLE001
            pass
        finally:
            with self._auto_download_lock:
                self._auto_downloading.discard(rec_id)

    def _start_sync(self) -> None:
        if not self.connected:
            self._status("немає з'єднання")
            return
        self.sync_label.set_text("Синхронізація…")
        threading.Thread(target=self._sync, daemon=True).start()

    def _sync(self) -> None:
        if getattr(self, "_syncing_records", False):
            return
        self._syncing_records = True
        try:
            delete_after = bool(load_client_settings().get("delete_after_sync", False))
            items = self.backend.fetch_recordings(0)
            added = 0
            removed = 0
            remaining: list[dict] = []
            for rec in items:
                if not isinstance(rec, dict) or not rec.get("id"):
                    continue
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
                        removed += 1
                        continue
                    except Exception:  # noqa: BLE001
                        pass
                remaining.append(rec)
            GLib.idle_add(self._after_sync, remaining, added, removed)
        except Exception as exc:  # noqa: BLE001
            GLib.idle_add(lambda err=exc: (self._status(f"синхронізація: {err}"), False)[1])
        finally:
            self._syncing_records = False

    def _after_sync(self, remaining: list[dict], added: int, removed: int) -> bool:
        self.signals = remaining
        self._refresh_signals()
        self._refresh_local()
        text = f"синхронізовано: {added}"
        if removed:
            text += f", видалено з сервера: {removed}"
        self.sync_label.set_text(f"додано: {added}" + (f", видалено з сервера: {removed}" if removed else ""))
        self._status(text)
        return False

    def _set_signals(self, items: list[dict]) -> None:
        self.signals = items
        self._refresh_signals()

    # -- live ------------------------------------------------------------
    def _toggle_live(self) -> None:
        self.live = not self.live
        self.live_button.set_label("🔊 Live" if self.live else "🔇 Live")
        if hasattr(self, "spec_live_button"):
            try:
                self.spec_live_button.set_label("🔊 Live" if self.live else "🔇 Live")
                if self.live:
                    self.spec_live_button.add_css_class("accent")
                else:
                    self.spec_live_button.remove_css_class("accent")
            except Exception:  # noqa: BLE001
                pass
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
        Gtk.StyleContext.add_provider_for_display(
            Gtk.Widget.get_display(Gtk.Window()), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    def do_activate(self) -> None:
        if self.window is None:
            self.window = Window(self)
        self.window.present()


if __name__ == "__main__":
    raise SystemExit(Application().run(None))
