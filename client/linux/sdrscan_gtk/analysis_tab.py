# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline analysis tab: local WAV files (waveform/spectrogram/playback) and
server-backed IQ files/recordings (panorama/waterfall/demod/scan).

Used by the GTK4 Linux client (app.py).  All network/DSP work runs in worker
threads and results are delivered back on the GTK main loop.
"""
from __future__ import annotations

import base64
import json
import os
import tempfile
import threading
import time
import wave
from array import array
from pathlib import Path

import cairo
import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

import analysis  # noqa: E402
import audio_filter as af  # noqa: E402
import iq_api  # noqa: E402

try:
    import local_iq  # noqa: E402
except Exception:  # noqa: BLE001  (NumPy not installed -> server-backed IQ only)
    local_iq = None

from iq_api import IqApi  # noqa: E402
from players import FilePlayer, StreamPlayer  # noqa: E402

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

BG_DARK = (0.039, 0.059, 0.090)
PANEL_BG = (0.055, 0.082, 0.113)
SPEC_BG = (0.039, 0.059, 0.090)
GRID = (0.23, 0.30, 0.38)
TEXT_MUTED = (0.66, 0.72, 0.78)
ACCENT = (0.224, 0.851, 0.541)
YELLOW = (1.0, 0.82, 0.4)
ORANGE = (1.0, 0.69, 0.125)


def _format_khz(hz: float) -> str:
    return f"{hz / 1000.0:+.1f} кГц"


FILTER_SPEC_POINTS = 320
SPLITTER_GAP = 6
WAVE_MIN_H = 70
SPEC_MIN_H = 100
WAVE_DEFAULT_H = 120
WAVE_MAX_H = 2000
FILTER_PANEL_W = 268
DISPLAY_PANEL_W = 118

# Tab-local styles: mimic the compact WPF "ВИГЛЯД" / "ФІЛЬТРИ ЗВУКУ" cards.
ANALYSIS_CSS = """
.analysis-display {
    padding: 6px 2px 8px 2px;
}
.analysis-display label {
    font-size: 10px;
}
.analysis-display .section-title {
    font-size: 11px;
}
.analysis-display scale {
    min-height: 80px;
    min-width: 24px;
    padding: 0;
    margin: 0;
}
.analysis-display scale > trough {
    min-width: 4px;
    min-height: 4px;
}
.analysis-display scale > trough > slider {
    min-width: 16px;
    min-height: 8px;
    margin: -3px -6px;
    border-radius: 2px;
}
.analysis-display dropdown > button {
    min-height: 22px;
    padding: 0 4px;
    font-size: 11px;
}
.analysis-display dropdown arrow {
    min-width: 10px;
    min-height: 10px;
}
.analysis-display checkbutton {
    font-size: 10px;
    min-height: 18px;
    padding: 0;
}
.analysis-display checkbutton > check,
.analysis-filter checkbutton > check {
    min-width: 13px;
    min-height: 13px;
    margin: 0 5px 0 0;
    padding: 0;
    background-color: #1b2632;
    background-image: none;
    border: 1px solid #2c3d50;
    border-radius: 3px;
    color: #04110a;
    -gtk-icon-source: none;
}
.analysis-display checkbutton > check:checked,
.analysis-display checkbutton > check:indeterminate,
.analysis-filter checkbutton > check:checked,
.analysis-filter checkbutton > check:indeterminate {
    background-color: #39d98a;
    border-color: #39d98a;
    color: #04110a;
    -gtk-icon-source: -gtk-icontheme("object-select-symbolic");
}
.analysis-display button {
    min-height: 20px;
    padding: 0 4px;
    font-size: 9px;
}
.analysis-display separator {
    margin: 2px 0;
    min-height: 1px;
    background-color: #24313f;
}
.analysis-display .hint {
    font-size: 9px;
}
.analysis-filter {
    padding: 0;
}
.analysis-filter label {
    font-size: 11px;
}
.analysis-filter .section-title {
    font-size: 11px;
    padding: 2px 0 2px 0;
}
.analysis-filter .hint {
    font-size: 10px;
}
.analysis-filter checkbutton {
    font-size: 11px;
    min-height: 20px;
    padding: 0;
}
.analysis-filter entry {
    min-height: 22px;
    padding: 0 4px;
    font-size: 11px;
}
.analysis-filter dropdown > button {
    min-height: 22px;
    padding: 0 4px;
    font-size: 11px;
}
.analysis-filter button {
    min-height: 22px;
    padding: 0 6px;
    font-size: 11px;
}
.analysis-filter scale {
    min-height: 16px;
    padding: 0;
    margin: 0;
}
.analysis-filter scale > trough {
    min-height: 4px;
}
.analysis-filter scale > trough > slider {
    min-width: 10px;
    min-height: 10px;
    margin: -4px;
}
.analysis-filter separator {
    margin: 2px 0;
    min-height: 1px;
    background-color: #24313f;
}
.analysis-warn {
    color: #ffb020;
}
.analysis-ok {
    color: #8b98a5;
}
"""


def _client_config_path() -> Path:
    base = Path(os.environ.get("SDRSCAN_CLIENT_CONFIG", str(Path.home() / ".config/sdrscan")))
    return base / "client.json"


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
        data = json.loads(_client_config_path().read_text("utf-8"))
        if isinstance(data, dict):
            raw = data.get("audio_filter")
            if isinstance(raw, dict) and _is_legacy_default_filter(raw):
                # one-time migration from the first defaults to the speech-cleanup preset
                return af.default_settings()
            return af.normalize_settings(raw)
    except Exception:  # noqa: BLE001
        pass
    return af.default_settings()


def _set_client_setting(key: str, value) -> None:
    path = _client_config_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            data = json.loads(path.read_text("utf-8")) if path.exists() else {}
        except Exception:  # noqa: BLE001
            data = {}
        if not isinstance(data, dict):
            data = {}
        data[key] = value
        path.write_text(json.dumps(data, indent=2), "utf-8")
    except Exception:  # noqa: BLE001
        pass


def _load_client_setting(key: str, default=None):
    try:
        data = json.loads(_client_config_path().read_text("utf-8"))
        if isinstance(data, dict):
            return data.get(key, default)
    except Exception:  # noqa: BLE001
        pass
    return default


def _save_audio_filter_settings(settings: dict) -> None:
    path = _client_config_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            data = json.loads(path.read_text("utf-8")) if path.exists() else {}
        except Exception:  # noqa: BLE001
            data = {}
        if not isinstance(data, dict):
            data = {}
        data["audio_filter"] = af.normalize_settings(settings)
        path.write_text(json.dumps(data, indent=2), "utf-8")
    except Exception:  # noqa: BLE001
        pass


def _write_wav_pcm16(path: str, sample_rate: int, samples) -> None:
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(int(sample_rate))
        writer.writeframes(samples.tobytes())


def _parse_filter_number(text: str, fallback: float) -> float:
    try:
        value = float(str(text).strip().replace(",", "."))
    except (TypeError, ValueError):
        return fallback
    return value if value == value and abs(value) != float("inf") else fallback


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


class AnalysisPanel:
    def __init__(self, window) -> None:
        self.window = window
        self.wav_loop = bool(_load_client_setting("analysis_loop", False))
        # Waveform/panorama pane height in px (like WPF AnalysisWaveHeight; 120 default).
        try:
            self.wave_height = float(_load_client_setting("analysis_wave_height", WAVE_DEFAULT_H))
        except (TypeError, ValueError):
            self.wave_height = float(WAVE_DEFAULT_H)
        if self.wave_height != self.wave_height:  # NaN
            self.wave_height = float(WAVE_DEFAULT_H)
        self.wave_height = max(float(WAVE_MIN_H), min(float(WAVE_MAX_H), self.wave_height))
        self._splitter_active = False
        self._splitter_start_h = self.wave_height
        self._splitter_hover = False
        self._analysis_css_attached = False
        self._analysis_css_provider = None
        self.widget = self._build()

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
        self._wav_surface = None
        self._wav_surface_key = None
        self._wav_surface_buf = None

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
        self._filter_syncing = False
        self._filter_rebuild_timer = 0
        self._filter_save_timer = 0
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
        self._wf_cache_buf = None
        self._wf_surface = None
        self._iq_spectrum_timer = 0

        # shared display state
        self.zoom = 1.0
        self.contrast = DEFAULT_ANALYSIS_CONTRAST
        self.offset = DEFAULT_ANALYSIS_OFFSET
        self.volume = 1.0
        self.analysis_fft = 512
        self.iq_avg = 8
        self.iq_flatten = False
        self._syncing = False
        self._combo_busy = False
        self._hover: tuple[float, float] | None = None
        self._drag_start: tuple[float, float] | None = None
        self._local_items: list[dict] = []
        self._local_rows_ref = -1
        self._manage_dialog = None

        self._sync_filter_controls_to_state()
        self._sync_controls_to_state()
        self._update_info()
        GLib.timeout_add(100, self._playback_tick)

    # -- UI construction --------------------------------------------------
    def _install_analysis_css(self, widget) -> None:
        provider = Gtk.CssProvider()
        try:
            provider.load_from_data(ANALYSIS_CSS.encode("utf-8"))
        except Exception:  # noqa: BLE001
            return
        self._analysis_css_provider = provider
        display = None
        try:
            display = widget.get_display()
        except Exception:  # noqa: BLE001
            display = None
        if display is None:
            try:
                display = Gtk.Widget.get_display(widget)
            except Exception:  # noqa: BLE001
                display = None
        if display is not None:
            self._attach_analysis_css(display)

    def _attach_analysis_css(self, display) -> None:
        if self._analysis_css_attached or self._analysis_css_provider is None:
            return
        self._analysis_css_attached = True
        try:
            Gtk.StyleContext.add_provider_for_display(
                display, self._analysis_css_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1,
            )
        except Exception:  # noqa: BLE001
            self._analysis_css_attached = False

    def _status(self, text: str) -> None:
        self.window._status(text)

    def _connected(self) -> bool:
        return bool(getattr(self.window, "connected", False) and self.window.backend.url)

    def _api(self) -> IqApi | None:
        if not self._connected():
            return None
        return IqApi(self.window.backend.url)

    def _build(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.set_margin_top(8)
        box.set_margin_start(10)
        box.set_margin_end(10)
        box.set_margin_bottom(6)
        box.set_hexpand(True)
        box.set_vexpand(True)
        box.set_valign(Gtk.Align.FILL)
        box.add_css_class("analysis-root")
        self._install_analysis_css(box)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left.set_hexpand(True)
        left.set_vexpand(True)
        left.set_valign(Gtk.Align.FILL)

        # Row 1: open WAV / recent local recording (same order as Windows).
        row0 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        open_wav = Gtk.Button(label="📂 Відкрити WAV…")
        open_wav.connect("clicked", lambda *_: self._wav_open_clicked())
        row0.append(open_wav)
        label = Gtk.Label(label="або локальний запис")
        label.add_css_class("muted")
        row0.append(label)
        self.wav_combo = Gtk.DropDown.new_from_strings(["—"])
        self.wav_combo.set_hexpand(True)
        self.wav_combo.connect("notify::selected", self._wav_combo_changed)
        row0.append(self.wav_combo)
        left.append(row0)

        # Row 2: open IQ / saved IQ recordings / manager / server folder.
        row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.iq_open_btn = Gtk.Button(label="📂 Відкрити IQ…")
        self.iq_open_btn.connect("clicked", lambda *_: self._iq_open_clicked())
        row1.append(self.iq_open_btn)
        label = Gtk.Label(label="або IQ-запис")
        label.add_css_class("muted")
        row1.append(label)
        self.iq_combo = Gtk.DropDown.new_from_strings(["—"])
        self.iq_combo.set_hexpand(True)
        self.iq_combo.connect("notify::selected", self._iq_combo_changed)
        row1.append(self.iq_combo)
        self.manage_iq_btn = Gtk.Button(label="Керувати…")
        self.manage_iq_btn.set_tooltip_text(
            "Керування IQ-записами: сервер і клієнт, синхронізація та видалення"
        )
        self.manage_iq_btn.connect("clicked", lambda *_: self._manage_iq_clicked())
        self.iq_client_dir_btn = Gtk.Button(label="📁 Тека клієнта…")
        self.iq_client_dir_btn.set_tooltip_text(
            "Локальна тека IQ-записів клієнта (синхронізація та локальний аналіз)"
        )
        self.iq_client_dir_btn.connect("clicked", lambda *_: self._iq_client_dir_clicked())
        self.iq_dir_btn = Gtk.Button(label="📁 Тека сервера…")
        self.iq_dir_btn.set_tooltip_text("Тека, куди сервер зберігає IQ-записи")
        self.iq_dir_btn.set_sensitive(False)
        self.iq_dir_btn.connect("clicked", lambda *_: self._iq_dir_clicked())
        row1.append(self.manage_iq_btn)
        row1.append(self.iq_client_dir_btn)
        row1.append(self.iq_dir_btn)
        left.append(row1)

        # Row 3: IQ file parameters / scan / demodulation.
        row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        row2.append(Gtk.Label(label="Формат"))
        self.iq_format_dd = Gtk.DropDown.new_from_strings(IQ_FORMATS)
        row2.append(self.iq_format_dd)
        row2.append(Gtk.Label(label="Fs, МГц"))
        self.iq_rate_entry = Gtk.Entry()
        self.iq_rate_entry.set_width_chars(5)
        self.iq_rate_entry.set_text("2.4")
        row2.append(self.iq_rate_entry)
        row2.append(Gtk.Label(label="Центр, МГц"))
        self.iq_center_entry = Gtk.Entry()
        self.iq_center_entry.set_width_chars(6)
        self.iq_center_entry.set_text("0")
        row2.append(self.iq_center_entry)
        self.iq_scan_btn = Gtk.Button(label="🔍 Сканувати файл")
        self.iq_scan_btn.set_sensitive(False)
        self.iq_scan_btn.connect("clicked", lambda *_: self._iq_scan_clicked())
        row2.append(self.iq_scan_btn)
        self.iq_scan_combo = Gtk.DropDown.new_from_strings(["—"])
        self.iq_scan_combo.set_size_request(230, -1)
        self.iq_scan_combo.connect("notify::selected", self._iq_scan_selected)
        self.iq_scan_combo.set_visible(False)
        row2.append(self.iq_scan_combo)

        self.iq_demod_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.iq_demod_box.append(Gtk.Label(label="Демодуляція"))
        self.iq_mode_dd = Gtk.DropDown.new_from_strings(IQ_MODES)
        self.iq_mode_dd.set_selected(1)
        self.iq_mode_dd.connect("notify::selected", self._iq_mode_changed)
        self.iq_demod_box.append(self.iq_mode_dd)
        self.iq_demod_box.append(Gtk.Label(label="Смуга, кГц"))
        self.iq_bw_entry = Gtk.Entry()
        self.iq_bw_entry.set_width_chars(5)
        self.iq_bw_entry.set_text("12.5")
        self.iq_bw_entry.connect("activate", lambda *_: self._apply_iq_params())
        self.iq_demod_box.append(self.iq_bw_entry)
        self.iq_demod_box.append(Gtk.Label(label="VFO"))
        self.iq_vfo_entry = Gtk.Entry()
        self.iq_vfo_entry.set_width_chars(9)
        self.iq_vfo_entry.set_text("0.0")
        self.iq_vfo_entry.connect("activate", lambda *_: self._apply_iq_params())
        self.iq_demod_box.append(self.iq_vfo_entry)
        self.iq_vfo_unit = Gtk.Label(label="кГц від центру")
        self.iq_vfo_unit.add_css_class("muted")
        self.iq_demod_box.append(self.iq_vfo_unit)
        self.iq_demod_box.set_visible(False)
        row2.append(self.iq_demod_box)
        left.append(row2)

        # focus leave handlers for IQ entries
        for entry in (self.iq_bw_entry, self.iq_vfo_entry):
            focus = Gtk.EventControllerFocus()
            focus.connect("leave", lambda *_: self._apply_iq_params())
            entry.add_controller(focus)

        self.info_label = Gtk.Label(label="", xalign=0)
        self.info_label.add_css_class("muted")
        self.info_label.set_wrap(True)
        self.info_label.set_max_width_chars(140)
        left.append(self.info_label)

        # main drawing area + right "ВИГЛЯД" panel with vertical sliders
        self.area = Gtk.DrawingArea()
        self.area.set_hexpand(True)
        self.area.set_vexpand(True)
        self.area.set_valign(Gtk.Align.FILL)
        self.area.set_size_request(-1, 300)
        self.area.add_css_class("analysis-canvas")
        self.area.set_draw_func(self._draw)
        click = Gtk.GestureClick()
        click.connect("pressed", self._on_click)
        self.area.add_controller(click)
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        self.area.add_controller(drag)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._on_motion)
        motion.connect("leave", self._on_leave)
        self.area.add_controller(motion)
        left.append(self.area)

        self.filter_spec_area = Gtk.DrawingArea()
        self.filter_spec_area.set_content_height(94)
        self.filter_spec_area.set_size_request(-1, 94)
        self.filter_spec_area.set_hexpand(True)
        self.filter_spec_area.set_valign(Gtk.Align.FILL)
        self.filter_spec_area.set_draw_func(self._draw_filter_spectrum)
        left.append(self.filter_spec_area)

        # Right "ВИГЛЯД" card: full-height rounded panel with its own vertical scroller.
        display_scrolled = Gtk.ScrolledWindow()
        display_scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        display_scrolled.set_size_request(DISPLAY_PANEL_W, -1)
        display_scrolled.set_hexpand(False)
        display_scrolled.set_vexpand(True)
        display_scrolled.set_valign(Gtk.Align.FILL)
        display_scrolled.set_halign(Gtk.Align.FILL)
        display_scrolled.add_css_class("panel")
        display_scrolled.add_css_class("analysis-display")
        try:
            display_scrolled.set_propagate_natural_width(False)
            display_scrolled.set_propagate_natural_height(False)
            display_scrolled.set_overlay_scrolling(False)
        except Exception:  # noqa: BLE001
            pass
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        panel.set_halign(Gtk.Align.FILL)
        panel.set_valign(Gtk.Align.START)
        panel_title = Gtk.Label(label="ВИГЛЯД")
        panel_title.add_css_class("section-title")
        panel_title.set_halign(Gtk.Align.CENTER)
        panel.append(panel_title)

        def add_vscale(name: str, caption: str, lo: float, hi: float, step: float,
                       value: float, digits: int) -> None:
            val = Gtk.Label(label="")
            val.add_css_class("accent")
            val.set_halign(Gtk.Align.CENTER)
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.VERTICAL, lo, hi, step)
            scale.set_value(value)
            scale.set_digits(digits)
            scale.set_draw_value(False)
            scale.set_inverted(True)  # Windows-style vertical slider: maximum at the top
            scale.set_hexpand(False)
            scale.set_vexpand(False)
            scale.set_halign(Gtk.Align.CENTER)
            scale.set_valign(Gtk.Align.CENTER)
            scale.set_size_request(24, 80)  # WPF vertical sliders are 24×80
            scale.connect("value-changed", self._display_slider_changed)
            block = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            block.set_halign(Gtk.Align.CENTER)
            block.set_valign(Gtk.Align.CENTER)
            block.set_margin_top(4)
            cap = Gtk.Label(label=caption)
            cap.add_css_class("hint")
            cap.set_halign(Gtk.Align.CENTER)
            block.append(val)
            block.append(scale)
            block.append(cap)
            panel.append(block)
            setattr(self, name + "_scale", scale)
            setattr(self, name + "_value", val)

        add_vscale("zoom", "Зум", 1.0, 8.0, 0.1, 1.0, 2)
        add_vscale("contrast", "Контраст", 0.5, 4.0, 0.05, 1.0, 2)
        add_vscale("offset", "Зсув", -0.5, 0.9, 0.02, 0.0, 2)
        add_vscale("volume", "Гучність", 0.0, 1.0, 0.05, 1.0, 2)

        sep = Gtk.Separator()
        sep.set_margin_top(4)
        panel.append(sep)
        self.avg_dd = Gtk.DropDown.new_from_strings([str(v) for v in IQ_AVG_OPTIONS])
        self.avg_dd.set_selected(IQ_AVG_OPTIONS.index(8))
        self.avg_dd.set_halign(Gtk.Align.CENTER)
        self.avg_dd.set_size_request(62, -1)
        self.avg_dd.set_margin_top(4)
        self.avg_dd.set_tooltip_text(
            "Усереднення кадрів IQ-водоспаду (1…12): більше — чистіша картинка")
        self.avg_dd.connect("notify::selected", self._iq_wf_opt_changed)
        panel.append(self.avg_dd)
        self.flatten_check = Gtk.CheckButton(label="Рівний шум")
        self.flatten_check.set_active(False)
        self.flatten_check.set_halign(Gtk.Align.CENTER)
        self.flatten_check.set_margin_top(4)
        self.flatten_check.set_tooltip_text("Вирівнювати шумову доріжку IQ-водоспаду по кожному біну")
        self.flatten_check.connect("toggled", self._iq_wf_opt_changed)
        panel.append(self.flatten_check)
        opts_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
        opts_buttons.set_halign(Gtk.Align.CENTER)
        opts_buttons.set_margin_top(4)
        self.auto_btn = Gtk.Button(label="Авто")
        self.auto_btn.set_tooltip_text("Автоматично підібрати контраст і зсув під поточний спектр")
        self.auto_btn.connect("clicked", lambda *_: self._auto_display())
        reset_btn = Gtk.Button(label="Скинути")
        reset_btn.set_tooltip_text("Скинути зум, контраст, зсув і гучність до типових значень")
        reset_btn.connect("clicked", lambda *_: self._reset_display())
        opts_buttons.append(self.auto_btn)
        opts_buttons.append(reset_btn)
        panel.append(opts_buttons)
        hint = Gtk.Label(
            label="Зум — час; контраст, зсув, усередн. і шум — IQ-водоспад; гучність — звук."
        )
        hint.add_css_class("hint")
        hint.set_wrap(True)
        hint.set_justify(Gtk.Justification.CENTER)
        hint.set_max_width_chars(16)
        hint.set_halign(Gtk.Align.CENTER)
        hint.set_margin_top(4)
        hint.set_margin_start(2)
        hint.set_margin_end(2)
        panel.append(hint)
        display_scrolled.set_child(panel)
        self.display_scrolled = display_scrolled

        # Text values kept for drawing overlays / info; not separate widgets now.
        self.range_label = Gtk.Label(label="")
        self.peak_label = Gtk.Label(label="")

        # playback / seek row
        row3 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.play_btn = Gtk.Button(label="▶ Відтворити")
        self.play_btn.connect("clicked", lambda *_: self._play_toggle())
        self.stop_btn = Gtk.Button(label="■ Стоп")
        self.stop_btn.connect("clicked", lambda *_: self._stop_clicked())
        self.loop_btn = Gtk.Button(label="🔁 По колу")
        self.loop_btn.set_tooltip_text("Повторювати запис по колу")
        self.loop_btn.connect("clicked", lambda *_: self._loop_toggled())
        if self.wav_loop:
            self.loop_btn.set_label("🔁 По колу ✓")
        self.time_label = Gtk.Label(label="0:00.0 / 0:00.0")
        self.time_label.add_css_class("muted")
        row3.append(self.play_btn)
        row3.append(self.stop_btn)
        row3.append(self.loop_btn)
        row3.append(self.time_label)
        fft_label = Gtk.Label(label="FFT")
        fft_label.add_css_class("muted")
        row3.append(fft_label)
        self.fft_dd = Gtk.DropDown.new_from_strings([str(v) for v in ANALYSIS_FFTS])
        self.fft_dd.set_selected(ANALYSIS_FFTS.index(512))
        self.fft_dd.connect("notify::selected", self._fft_changed)
        row3.append(self.fft_dd)
        self.seek_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.01)
        self.seek_scale.set_hexpand(True)
        self.seek_scale.set_draw_value(False)
        self.seek_scale.set_sensitive(False)
        self.seek_scale.connect("value-changed", self._seek_changed)
        row3.append(self.seek_scale)
        left.append(row3)
        box.append(left)
        box.append(display_scrolled)
        box.append(self._build_filter_panel())
        self._set_iq_controls_enabled(False)
        return box

    def _build_filter_panel(self) -> Gtk.Widget:
        scrolled = Gtk.ScrolledWindow()
        scrolled.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scrolled.set_size_request(FILTER_PANEL_W, -1)
        scrolled.set_hexpand(False)
        scrolled.set_vexpand(True)
        scrolled.set_valign(Gtk.Align.FILL)
        scrolled.set_halign(Gtk.Align.FILL)
        scrolled.add_css_class("panel")
        scrolled.add_css_class("analysis-filter")
        try:
            scrolled.set_propagate_natural_width(False)
            scrolled.set_propagate_natural_height(False)
            scrolled.set_overlay_scrolling(False)
        except Exception:  # noqa: BLE001
            pass
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        panel.set_halign(Gtk.Align.FILL)
        panel.set_valign(Gtk.Align.START)
        panel.set_margin_top(6)
        panel.set_margin_bottom(8)
        panel.set_margin_start(10)
        panel.set_margin_end(12)

        title = Gtk.Label(label="ФІЛЬТРИ ЗВУКУ")
        title.add_css_class("section-title")
        title.set_halign(Gtk.Align.CENTER)
        panel.append(title)

        self.bypass_check = Gtk.CheckButton(label="Обхід (без фільтрів)")
        self.bypass_check.set_tooltip_text(
            "A/B: вимкнути всі фільтри й почути оригінал (файл не змінюється)")
        self.bypass_check.connect("toggled", self._filter_control_changed)
        panel.append(self.bypass_check)

        preset_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        cap = Gtk.Label(label="Пресет", xalign=0)
        cap.add_css_class("hint")
        cap.set_size_request(44, -1)
        preset_row.append(cap)
        self.preset_dd = Gtk.DropDown.new_from_strings([p[1] for p in af.PRESETS])
        self.preset_dd.set_hexpand(True)
        self.preset_dd.set_tooltip_text("Готові смуги для мови, авіації та FM-мовлення")
        self.preset_dd.connect("notify::selected", self._preset_changed)
        preset_row.append(self.preset_dd)
        panel.append(preset_row)

        band_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        cap = Gtk.Label(label="HP, Гц", xalign=0)
        cap.add_css_class("hint")
        cap.set_size_request(44, -1)
        band_row.append(cap)
        self.hp_entry = Gtk.Entry()
        self.hp_entry.set_width_chars(4)
        self.hp_entry.set_max_width_chars(5)
        self.hp_entry.set_size_request(46, 23)
        self.hp_entry.set_tooltip_text("Зріз знизу (high-pass), Гц; 0 — вимкнути")
        band_row.append(self.hp_entry)
        cap = Gtk.Label(label="LP, Гц", xalign=1)
        cap.add_css_class("hint")
        cap.set_size_request(38, -1)
        cap.set_margin_start(6)
        band_row.append(cap)
        self.lp_entry = Gtk.Entry()
        self.lp_entry.set_width_chars(4)
        self.lp_entry.set_max_width_chars(5)
        self.lp_entry.set_size_request(46, 23)
        self.lp_entry.set_tooltip_text("Зріз зверху (low-pass), Гц; 0 — вимкнути")
        band_row.append(self.lp_entry)
        panel.append(band_row)

        self.notch50_check = Gtk.CheckButton(label="Notch 50 Гц + гармоніки")
        self.notch50_check.set_tooltip_text("Придушити наведення 50/100/150/200 Гц")
        self.notch50_check.connect("toggled", self._filter_control_changed)
        panel.append(self.notch50_check)
        self.notch60_check = Gtk.CheckButton(label="Notch 60 Гц + гармоніки")
        self.notch60_check.set_tooltip_text("Придушити наведення 60/120/180/240 Гц")
        self.notch60_check.connect("toggled", self._filter_control_changed)
        panel.append(self.notch60_check)
        self.declick_check = Gtk.CheckButton(label="Видалення тріскоту (de-click)")
        self.declick_check.set_tooltip_text(
            "Прибрати поодинокі імпульсні клацання лінійною інтерполяцією")
        self.declick_check.connect("toggled", self._filter_control_changed)
        panel.append(self.declick_check)

        tone_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.tone_check = Gtk.CheckButton(label="Вузький notch")
        self.tone_check.set_tooltip_text("Режекторний фільтр для постійного тону / писку")
        self.tone_check.set_size_request(98, -1)
        self.tone_check.connect("toggled", self._filter_control_changed)
        tone_row.append(self.tone_check)
        self.tone_hz_entry = Gtk.Entry()
        self.tone_hz_entry.set_width_chars(4)
        self.tone_hz_entry.set_max_width_chars(5)
        self.tone_hz_entry.set_size_request(48, 23)
        self.tone_hz_entry.set_tooltip_text("Частота тону, Гц")
        tone_row.append(self.tone_hz_entry)
        cap = Gtk.Label(label="Гц  Q")
        cap.add_css_class("hint")
        tone_row.append(cap)
        self.tone_q_entry = Gtk.Entry()
        self.tone_q_entry.set_width_chars(3)
        self.tone_q_entry.set_max_width_chars(4)
        self.tone_q_entry.set_size_request(34, 23)
        self.tone_q_entry.set_tooltip_text("Добротність notch (10…60; більше — вужче)")
        tone_row.append(self.tone_q_entry)
        panel.append(tone_row)

        for entry, is_band in ((self.hp_entry, True), (self.lp_entry, True),
                               (self.tone_hz_entry, False), (self.tone_q_entry, False)):
            entry.connect("activate", lambda e, band=is_band: self._filter_entry_committed(e, band))
            focus = Gtk.EventControllerFocus()
            focus.connect("leave", lambda _c, e=entry, band=is_band: self._filter_entry_committed(e, band))
            entry.add_controller(focus)

        panel.append(Gtk.Separator())

        self.denoise_check = Gtk.CheckButton(label="Шумозаглушення (STFT-гейт)")
        self.denoise_check.set_tooltip_text("Спектральний гейт за профілем шуму")
        self.denoise_check.connect("toggled", self._filter_control_changed)
        panel.append(self.denoise_check)
        self.denoise_value_label = Gtk.Label(label="сила: середньо (60%)", xalign=0)
        self.denoise_value_label.add_css_class("accent")
        panel.append(self.denoise_value_label)
        self.denoise_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.05)
        self.denoise_scale.set_draw_value(False)
        self.denoise_scale.set_hexpand(True)
        self.denoise_scale.set_tooltip_text("Сила шумозаглушення: м’яко → середньо → сильно")
        self.denoise_scale.connect("value-changed", self._filter_slider_changed)
        panel.append(self.denoise_scale)
        scale_caps = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, homogeneous=True)
        for text in ("м’яко", "середньо", "сильно"):
            lab = Gtk.Label(label=text)
            lab.add_css_class("hint")
            scale_caps.append(lab)
        panel.append(scale_caps)
        noise_buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.noise_capture_btn = Gtk.Button(label="Запам’ятати шум")
        self.noise_capture_btn.set_tooltip_text(
            "Зняти профіль шуму з виділеного фрагмента (або поточного вікна; без виділення — з найтемніших кадрів)")
        self.noise_capture_btn.connect("clicked", lambda *_: self._noise_capture_clicked())
        noise_buttons.append(self.noise_capture_btn)
        noise_auto_btn = Gtk.Button(label="Авто")
        noise_auto_btn.set_tooltip_text("Автоматичний профіль шуму з найтемніших ділянок")
        noise_auto_btn.connect("clicked", lambda *_: self._noise_auto_clicked())
        noise_buttons.append(noise_auto_btn)
        panel.append(noise_buttons)
        self.noise_profile_label = Gtk.Label(label="профіль шуму: авто (тихі кадри)", xalign=0)
        self.noise_profile_label.add_css_class("hint")
        self.noise_profile_label.set_wrap(True)
        self.noise_profile_label.set_max_width_chars(36)
        panel.append(self.noise_profile_label)
        self.selection_label = Gtk.Label(label="Виділіть мишею фрагмент шуму на графіку", xalign=0)
        self.selection_label.add_css_class("hint")
        self.selection_label.set_wrap(True)
        self.selection_label.set_max_width_chars(36)
        panel.append(self.selection_label)

        panel.append(Gtk.Separator())

        self.agc_check = Gtk.CheckButton(label="AGC / нормалізатор гучності")
        self.agc_check.set_tooltip_text(
            "Вирівнює гучність тихих і гучних ділянок; піки обмежуються м’яким лімітером")
        self.agc_check.connect("toggled", self._filter_control_changed)
        panel.append(self.agc_check)
        agc_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        cap = Gtk.Label(label="Ціль, dBFS", xalign=0)
        cap.add_css_class("hint")
        cap.set_size_request(78, -1)
        agc_row.append(cap)
        self.agc_target_entry = Gtk.Entry()
        self.agc_target_entry.set_width_chars(4)
        self.agc_target_entry.set_max_width_chars(5)
        self.agc_target_entry.set_size_request(46, 23)
        self.agc_target_entry.set_tooltip_text("Цільовий RMS, −40…−3 dBFS")
        agc_row.append(self.agc_target_entry)
        panel.append(agc_row)
        # connect focus handlers now that all entries exist
        for entry, is_band in ((self.agc_target_entry, False),):
            entry.connect("activate", lambda e, band=is_band: self._filter_entry_committed(e, band))
            focus = Gtk.EventControllerFocus()
            focus.connect("leave", lambda _c, e=entry, band=is_band: self._filter_entry_committed(e, band))
            entry.add_controller(focus)
        self.normalize_check = Gtk.CheckButton(label="Пік до −1 dBFS")
        self.normalize_check.set_tooltip_text("Нормалізувати пік обробленого сигналу до −1 dBFS")
        self.normalize_check.connect("toggled", self._filter_control_changed)
        panel.append(self.normalize_check)

        panel.append(Gtk.Separator())

        eq_title = Gtk.Label(label="Еквалайзер, ±12 дБ", xalign=0)
        eq_title.add_css_class("hint")
        panel.append(eq_title)
        self._eq_scales = []
        self._eq_value_labels = []
        for label_text in af.EQ_LABELS:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
            row.set_valign(Gtk.Align.CENTER)
            lab = Gtk.Label(label=label_text, xalign=0)
            lab.add_css_class("hint")
            lab.set_size_request(30, -1)
            row.append(lab)
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -12.0, 12.0, 1.0)
            scale.set_draw_value(False)
            scale.set_hexpand(True)
            scale.set_valign(Gtk.Align.CENTER)
            scale.connect("value-changed", self._eq_scale_changed)
            row.append(scale)
            val = Gtk.Label(label="0", xalign=1)
            val.add_css_class("accent")
            val.set_size_request(32, -1)
            val.set_valign(Gtk.Align.CENTER)
            row.append(val)
            self._eq_scales.append(scale)
            self._eq_value_labels.append(val)
            panel.append(row)
        eq_reset = Gtk.Button(label="Рівний EQ")
        eq_reset.set_halign(Gtk.Align.START)
        eq_reset.set_margin_top(2)
        eq_reset.connect("clicked", lambda *_: self._eq_reset_clicked())
        panel.append(eq_reset)

        panel.append(Gtk.Separator())

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.export_btn = Gtk.Button(label="💾 Експорт копії…")
        self.export_btn.set_tooltip_text(
            "Зберегти оброблену копію в новий WAV; оригінал не змінюється")
        self.export_btn.connect("clicked", lambda *_: self._export_clicked())
        self.export_btn.set_sensitive(False)
        buttons.append(self.export_btn)
        reset_btn = Gtk.Button(label="Скинути фільтри")
        reset_btn.set_tooltip_text("Скинути всі фільтри до типових значень")
        reset_btn.connect("clicked", lambda *_: self._reset_filters_clicked())
        buttons.append(reset_btn)
        panel.append(buttons)

        self.clip_label = Gtk.Label(label="", xalign=0)
        self.clip_label.add_css_class("hint")
        self.clip_label.set_wrap(True)
        self.clip_label.set_max_width_chars(36)
        self.clip_label.set_margin_top(2)
        panel.append(self.clip_label)
        self.filter_info_label = Gtk.Label(label="Фільтри: відкрийте WAV-файл", xalign=0)
        self.filter_info_label.add_css_class("hint")
        self.filter_info_label.set_wrap(True)
        self.filter_info_label.set_max_width_chars(36)
        panel.append(self.filter_info_label)

        scrolled.set_child(panel)
        self.filter_scrolled = scrolled
        return scrolled

    # -- generic background helpers --------------------------------------
    def _bg_ok(self, callback, result) -> bool:
        try:
            callback(result)
        except Exception as exc:  # noqa: BLE001
            self._status(f"Помилка: {exc}")
        return False

    def _bg_error(self, callback, exc) -> bool:
        try:
            if callback is not None:
                callback(exc)
            else:
                self._status(f"Помилка: {exc}")
        except Exception:  # noqa: BLE001
            pass
        return False

    def _run_bg(self, work, on_ok, on_error=None) -> None:
        def worker() -> None:
            try:
                result = work()
            except Exception as exc:  # noqa: BLE001
                GLib.idle_add(self._bg_error, on_error, exc)
            else:
                GLib.idle_add(self._bg_ok, on_ok, result)

        threading.Thread(target=worker, daemon=True).start()

    # -- connection / lifecycle ------------------------------------------
    def on_connected(self) -> None:
        self.manage_iq_btn.set_sensitive(True)
        self.iq_dir_btn.set_sensitive(True)
        self.refresh_local_combo()
        self.iq_refresh_recordings()

    def on_disconnected(self) -> None:
        self.manage_iq_btn.set_sensitive(True)
        self.iq_dir_btn.set_sensitive(False)
        self.iq_refresh_recordings()

    def cleanup(self) -> None:
        for timer_name in ("_filter_rebuild_timer", "_filter_save_timer"):
            timer = getattr(self, timer_name, 0)
            if timer:
                try:
                    GLib.source_remove(timer)
                except Exception:  # noqa: BLE001
                    pass
                setattr(self, timer_name, 0)
        if self._filter_save_timer == 0 and hasattr(self, "filter_settings"):
            _save_audio_filter_settings(self.filter_settings)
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

    def _close_manage_dialog(self) -> None:
        dialog = self._manage_dialog
        self._manage_dialog = None
        if dialog is not None:
            try:
                dialog.destroy()
            except Exception:  # noqa: BLE001
                pass

    def _on_manage_destroyed(self, dialog) -> None:
        if self._manage_dialog is dialog:
            self._manage_dialog = None

    # -- local recordings combo ------------------------------------------
    def refresh_local_combo(self) -> None:
        try:
            items = self.window.store.all()
        except Exception:  # noqa: BLE001
            items = []
        self._local_items = [dict(item) for item in items if item.get("path") and Path(str(item["path"])).exists()]
        labels = ["—"] + [self._local_label(item) for item in self._local_items]
        current = self.wav_combo.get_selected()
        self._combo_busy = True
        try:
            self.wav_combo.set_model(Gtk.StringList.new(labels))
            if self.wav_path:
                match = -1
                for idx, item in enumerate(self._local_items):
                    if str(item.get("path")) == self.wav_path:
                        match = idx
                        break
                self.wav_combo.set_selected(match + 1 if match >= 0 else 0)
            elif 1 <= current <= len(self._local_items):
                self.wav_combo.set_selected(current)
            else:
                self.wav_combo.set_selected(0)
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

    def _wav_combo_changed(self, dropdown, _pspec) -> None:
        if self._combo_busy:
            return
        index = dropdown.get_selected()
        if index <= 0 or index - 1 >= len(self._local_items):
            return
        path = str(self._local_items[index - 1].get("path") or "")
        if not path or not Path(path).exists():
            self._status("Файл запису не знайдено: " + path)
            return
        self.load_wav(path)

    # -- WAV playback filters ---------------------------------------------
    def _update_filter_labels(self) -> None:
        if not hasattr(self, "filter_info_label"):
            return
        self.noise_profile_label.set_text("профіль шуму: " + self.filter_noise_label)

        def set_clip(text: str, *classes: str) -> None:
            self.clip_label.set_text(text)
            try:
                self.clip_label.set_css_classes(list(classes))
            except Exception:  # noqa: BLE001
                pass

        wav = self.wav_data
        if wav is None or self.iq_info is not None:
            self.filter_info_label.set_text("Фільтри: відкрийте WAV-файл")
            set_clip("", "hint")
            if self.export_btn is not None:
                self.export_btn.set_sensitive(False)
            return
        if self.export_btn is not None:
            self.export_btn.set_sensitive(True)
        metrics = self.filter_metrics
        if metrics is None:
            self.filter_info_label.set_text("Фільтри: обробка…")
            set_clip("обробка фільтрів…", "hint")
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
        self.filter_info_label.set_text(info)
        warnings = []
        if metrics.get("clip_in", 0) > 0:
            warnings.append(f"⚠ Кліпінг входу: {metrics['clip_in']} семп.")
        if metrics.get("limited", 0) > 0:
            warnings.append(f"⚠ Лімітер: {metrics['limited']} семп.")
        if metrics.get("clipped_out", 0) > 0:
            warnings.append(f"⚠ Кліпінг виходу: {metrics['clipped_out']} семп.")
        if warnings:
            set_clip("\n".join(warnings), "hint",
                     "error" if metrics.get("clipped_out", 0) > 0 else "analysis-warn")
        else:
            set_clip("✓ Перевантаження немає", "hint", "analysis-ok")

    def _update_selection_label(self) -> None:
        if not hasattr(self, "selection_label"):
            return
        if self.wav_sel and self.wav_sel[1] - self.wav_sel[0] >= 0.01:
            self.selection_label.set_text(
                f"Виділено {self.wav_sel[0]:.2f}–{self.wav_sel[1]:.2f} с — можна «Запам’ятати шум»"
            )
        else:
            self.selection_label.set_text("Виділіть мишею фрагмент шуму на графіку")

    def _sync_filter_controls_to_state(self) -> None:
        if not hasattr(self, "bypass_check"):
            return
        s = af.normalize_settings(self.filter_settings)
        self.filter_settings = s
        self._filter_syncing = True
        try:
            self.bypass_check.set_active(bool(s["bypass"]))
            preset_index = af.PRESET_KEYS.index(s["preset"]) if s["preset"] in af.PRESET_KEYS else 0
            self.preset_dd.set_selected(preset_index)
            self.hp_entry.set_text(_format_filter_number(s["highpass_hz"]))
            self.lp_entry.set_text(_format_filter_number(s["lowpass_hz"]))
            self.notch50_check.set_active(bool(s["notch50"]))
            self.notch60_check.set_active(bool(s["notch60"]))
            self.declick_check.set_active(bool(s["declick"]))
            self.tone_check.set_active(bool(s["tone_notch"]))
            self.tone_hz_entry.set_text(_format_filter_number(s["tone_notch_hz"]))
            self.tone_q_entry.set_text(_format_filter_number(s["tone_notch_q"]))
            self.denoise_check.set_active(bool(s["denoise"]))
            self.denoise_scale.set_value(float(s["denoise_strength"]))
            self.agc_check.set_active(bool(s["agc"]))
            self.agc_target_entry.set_text(_format_filter_number(s["agc_target_db"]))
            self.normalize_check.set_active(bool(s["normalize"]))
            for i, scale in enumerate(self._eq_scales):
                value = float(s["eq"][i]) if i < len(s["eq"]) else 0.0
                scale.set_value(value)
                self._eq_value_labels[i].set_text(_format_eq_value(value))
        finally:
            self._filter_syncing = False
        self.denoise_value_label.set_text(_denoise_strength_label(float(s["denoise_strength"])))
        self._update_filter_labels()

    def _read_filter_controls(self, preset_key: str | None = None,
                              band_edited: bool = False) -> None:
        cur = self.filter_settings
        index = self.preset_dd.get_selected()
        key = preset_key or (af.PRESET_KEYS[index] if 0 <= index < len(af.PRESET_KEYS) else "wide")
        hp = _parse_filter_number(self.hp_entry.get_text(), float(cur["highpass_hz"]))
        lp = _parse_filter_number(self.lp_entry.get_text(), float(cur["lowpass_hz"]))
        if preset_key is None and band_edited and key != "custom":
            band = af.preset_band(key)
            if band is not None and (abs(hp - band[0]) > 0.01 or abs(lp - band[1]) > 0.01):
                key = "custom"
        eq_values = [float(scale.get_value()) for scale in self._eq_scales]
        new_settings = af.normalize_settings({
            "bypass": self.bypass_check.get_active(),
            "preset": key,
            "highpass_hz": hp,
            "lowpass_hz": lp,
            "notch50": self.notch50_check.get_active(),
            "notch60": self.notch60_check.get_active(),
            "declick": self.declick_check.get_active(),
            "tone_notch": self.tone_check.get_active(),
            "tone_notch_hz": _parse_filter_number(self.tone_hz_entry.get_text(), float(cur["tone_notch_hz"])),
            "tone_notch_q": _parse_filter_number(self.tone_q_entry.get_text(), float(cur["tone_notch_q"])),
            "denoise": self.denoise_check.get_active(),
            "denoise_strength": float(self.denoise_scale.get_value()),
            "agc": self.agc_check.get_active(),
            "agc_target_db": _parse_filter_number(self.agc_target_entry.get_text(), float(cur["agc_target_db"])),
            "normalize": self.normalize_check.get_active(),
            "eq": eq_values,
        })
        self.filter_settings = new_settings
        self._filter_syncing = True
        try:
            preset_index = af.PRESET_KEYS.index(new_settings["preset"])
            self.preset_dd.set_selected(preset_index)
            self.hp_entry.set_text(_format_filter_number(new_settings["highpass_hz"]))
            self.lp_entry.set_text(_format_filter_number(new_settings["lowpass_hz"]))
            self.tone_hz_entry.set_text(_format_filter_number(new_settings["tone_notch_hz"]))
            self.tone_q_entry.set_text(_format_filter_number(new_settings["tone_notch_q"]))
            self.agc_target_entry.set_text(_format_filter_number(new_settings["agc_target_db"]))
        finally:
            self._filter_syncing = False
        self.denoise_value_label.set_text(_denoise_strength_label(new_settings["denoise_strength"]))
        self._update_filter_labels()

    def _filter_control_changed(self, *_args) -> None:
        if self._filter_syncing:
            return
        self._read_filter_controls()
        self._schedule_filter_rebuild()
        self._schedule_filter_save()

    def _preset_changed(self, dropdown, _pspec) -> None:
        if self._filter_syncing:
            return
        index = dropdown.get_selected()
        key = af.PRESET_KEYS[index] if 0 <= index < len(af.PRESET_KEYS) else "wide"
        band = af.preset_band(key)
        if band is not None:
            self._filter_syncing = True
            try:
                self.hp_entry.set_text(_format_filter_number(band[0]))
                self.lp_entry.set_text(_format_filter_number(band[1]))
            finally:
                self._filter_syncing = False
        self._read_filter_controls(preset_key=key)
        self._schedule_filter_rebuild()
        self._schedule_filter_save()

    def _filter_entry_committed(self, entry, band_edited: bool) -> None:
        if self._filter_syncing:
            return
        self._read_filter_controls(band_edited=band_edited)
        self._schedule_filter_rebuild()
        self._schedule_filter_save()

    def _filter_slider_changed(self, scale) -> None:
        if self._filter_syncing:
            return
        value = max(0.0, min(1.0, float(scale.get_value())))
        self.filter_settings["denoise_strength"] = value
        self.denoise_value_label.set_text(_denoise_strength_label(value))
        self._schedule_filter_rebuild()
        self._schedule_filter_save()

    def _eq_scale_changed(self, scale) -> None:
        try:
            idx = self._eq_scales.index(scale)
        except ValueError:
            return
        value = float(scale.get_value())
        self._eq_value_labels[idx].set_text(_format_eq_value(value))
        if self._filter_syncing:
            return
        self.filter_settings["eq"][idx] = value
        self._schedule_filter_rebuild()
        self._schedule_filter_save()

    def _schedule_filter_save(self) -> None:
        if self._filter_save_timer:
            try:
                GLib.source_remove(self._filter_save_timer)
            except Exception:  # noqa: BLE001
                pass
        self._filter_save_timer = GLib.timeout_add(500, self._save_filter_settings_cb)

    def _save_filter_settings_cb(self) -> bool:
        self._filter_save_timer = 0
        _save_audio_filter_settings(self.filter_settings)
        return False

    def _schedule_filter_rebuild(self) -> None:
        if self._filter_rebuild_timer:
            try:
                GLib.source_remove(self._filter_rebuild_timer)
            except Exception:  # noqa: BLE001
                pass
        self._filter_rebuild_timer = GLib.timeout_add(140, self._filter_rebuild_cb)

    def _filter_rebuild_cb(self) -> bool:
        self._filter_rebuild_timer = 0
        if self.wav_data is None or self.iq_info is not None:
            return False
        was_playing = self.wav_playing
        pos = self.wav_pos
        if was_playing:
            current = self.wav_player.position()
            if current is not None:
                pos = current
            self._save_stop_wav()
        self._start_filter_rebuild(restart_playback=was_playing, restart_pos=pos)
        return False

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
            if old_path and old_path != path:
                try:
                    Path(old_path).unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
            self._update_filter_labels()
            self._update_info()
            if self.filter_spec_area is not None:
                self.filter_spec_area.queue_draw()
            self.schedule_wav_render()
            if self.wav_data is wav:
                want_play = self.wav_playing or restart_playback
                pos = float(restart_pos)
                if self.wav_playing:
                    current = self.wav_player.position()
                    pos = current if current is not None else self.wav_pos
                    self._save_stop_wav()
                if want_play and not self.wav_playing:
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
        self.noise_capture_btn.set_sensitive(False)

        def work():
            return af.capture_noise_profile_pcm16(wav.samples, wav.sample_rate, start, end)

        def done(profile) -> None:
            self.noise_capture_btn.set_sensitive(True)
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
            self.noise_capture_btn.set_sensitive(True)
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
                scale.set_value(0.0)
                self._eq_value_labels[i].set_text("0")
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
        dialog = Gtk.FileChooserDialog(
            title="Експорт обробленої копії",
            transient_for=self.window,
            action=Gtk.FileChooserAction.SAVE,
        )
        dialog.add_button("Скасувати", Gtk.ResponseType.CANCEL)
        dialog.add_button("Зберегти", Gtk.ResponseType.ACCEPT)
        dialog.set_do_overwrite_confirmation(True)
        stem = Path(self.wav_path).stem
        dialog.set_current_name(f"{stem}_filtered.wav")
        try:
            parent = Path(self.wav_path).parent
            if parent.is_dir():
                dialog.set_current_folder(Gio.File.new_for_path(str(parent)))
        except Exception:  # noqa: BLE001
            pass

        def on_response(dialog_window, response):
            target = None
            if response == Gtk.ResponseType.ACCEPT:
                selected = dialog_window.get_file()
                target = selected.get_path() if selected is not None else None
            dialog_window.destroy()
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

        dialog.connect("response", on_response)
        dialog.present()

    # -- WAV opening / analysis ------------------------------------------
    def _wav_open_clicked(self) -> None:
        dialog = Gtk.FileChooserDialog(
            title="Відкрити файл WAV",
            transient_for=self.window,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_button("Скасувати", Gtk.ResponseType.CANCEL)
        dialog.add_button("Відкрити", Gtk.ResponseType.ACCEPT)
        flt = Gtk.FileFilter()
        flt.set_name("WAV-файли (*.wav)")
        flt.add_pattern("*.wav")
        flt.add_pattern("*.WAV")
        dialog.add_filter(flt)
        allf = Gtk.FileFilter()
        allf.set_name("Усі файли (*.*)")
        allf.add_pattern("*")
        dialog.add_filter(allf)
        if self.wav_path and Path(self.wav_path).parent.is_dir():
            try:
                dialog.set_current_folder(Gio.File.new_for_path(str(Path(self.wav_path).parent)))
            except Exception:  # noqa: BLE001
                pass

        def on_response(dialog_window, response):
            path = None
            if response == Gtk.ResponseType.ACCEPT:
                selected = dialog_window.get_file()
                path = selected.get_path() if selected is not None else None
            dialog_window.destroy()
            if path:
                self.load_wav(path)

        dialog.connect("response", on_response)
        dialog.present()

    def load_wav(self, path: str) -> None:
        self._save_stop_wav()
        self._stop_iq_audio(keep_position=False)
        self._close_iq_session(delete_remote=True)
        self.wav_generation += 1
        self.wav_render_gen += 1
        self.filter_generation += 1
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
        self.wav_path = path
        self.wav_name = Path(path).name
        self.wav_pos = 0.0
        self.wav_view_start = 0.0
        self._wav_render_pending = False
        self.seek_scale.set_sensitive(False)
        self._update_selection_label()
        self._update_filter_labels()
        if self.filter_spec_area is not None:
            self.filter_spec_area.queue_draw()
        self.area.queue_draw()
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
            self.seek_scale.set_sensitive(True)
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
        GLib.timeout_add(120, self._start_wav_render)

    def _start_wav_render(self) -> bool:
        self._wav_render_pending = False
        wav = self.wav_data
        if wav is None or self.iq_info is not None:
            return False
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
            self._wav_surface_key = None
            self._update_info()
            self._update_range_label()
            self.area.queue_draw()

        self._run_bg(work, done, lambda exc: self._status(f"Рендер: {exc}"))
        return False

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
        self.area.queue_draw()

    def _save_stop_wav(self) -> None:
        self.wav_player.stop()
        self.wav_playing = False
        self.play_btn.set_label("▶ Відтворити")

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
            self.play_btn.set_label("▶ Відтворити")
            self._update_time_ui()
            self.area.queue_draw()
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
            self.play_btn.set_label("⏸ Пауза")
            self._status(f"Відтворення: {self.wav_name}")
        except Exception as exc:  # noqa: BLE001
            self.wav_playing = False
            self._status(f"Відтворення: {exc}")

    def _stop_clicked(self) -> None:
        if self.iq_info is not None:
            self._stop_iq_audio(keep_position=False)
            self.iq_pos = 0.0
            self._update_iq_time_ui()
            self._update_info()
            self._request_iq_spectrum(0.0, force=True)
            self.area.queue_draw()
            return
        if self.wav_data is None:
            return
        self.wav_player.stop()
        self.wav_playing = False
        self.play_btn.set_label("▶ Відтворити")
        self.wav_pos = 0.0
        self.wav_view_start = 0.0
        self._update_time_ui()
        self._update_info()
        if self.zoom > 1.001:
            self.schedule_wav_render()
        self.area.queue_draw()

    def _seek_changed(self, scale: Gtk.Scale) -> None:
        if self._syncing:
            return
        value = float(scale.get_value())
        if self.iq_info is not None:
            self._iq_seek_to(value)
        elif self.wav_data is not None:
            self._seek_wav_to(value)

    def _playback_tick(self) -> bool:
        try:
            if self.iq_info is not None:
                self._tick_iq()
            elif self.wav_playing and self.wav_data is not None:
                self._tick_wav()
        except Exception:  # noqa: BLE001
            pass
        return True

    def _loop_toggled(self) -> None:
        self.wav_loop = not self.wav_loop
        self.loop_btn.set_label("🔁 По колу ✓" if self.wav_loop else "🔁 По колу")
        _set_client_setting("analysis_loop", self.wav_loop)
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
            self.play_btn.set_label("▶ Відтворити")
            self._update_time_ui()
            self._update_range_label()
            self._status("Відтворення завершено")
            self.area.queue_draw()
            return
        pos = self.wav_player.position()
        if pos is not None:
            self.wav_pos = max(0.0, min(wav.duration_s, pos))
        else:
            self.wav_pos = min(wav.duration_s, self.wav_pos + 0.1)
            if self.wav_pos >= wav.duration_s:
                self.wav_player.stop()
                self.wav_playing = False
                self.play_btn.set_label("▶ Відтворити")
                self._update_time_ui()
                self._update_range_label()
                self._status("Відтворення завершено")
                self.area.queue_draw()
                return
        zoomed = self.zoom > 1.001
        if zoomed:
            view = self._wav_view_duration()
            if self.wav_pos < self.wav_view_start or self.wav_pos > self.wav_view_start + view:
                self._center_wav_view_on_pos()
                self.schedule_wav_render()
        self._update_time_ui()
        self.area.queue_draw()

    def _update_time_ui(self) -> None:
        if self.iq_info is not None:
            self._update_iq_time_ui()
            return
        if self.wav_data is None:
            self.time_label.set_text("0:00.0 / 0:00.0")
            return
        self.time_label.set_text(
            f"{analysis.format_time(self.wav_pos)} / {analysis.format_time(self.wav_data.duration_s)}"
        )
        self._syncing = True
        try:
            self.seek_scale.set_range(0.0, max(0.05, self.wav_data.duration_s))
            if abs(self.seek_scale.get_value() - self.wav_pos) > 0.002:
                self.seek_scale.set_value(self.wav_pos)
        finally:
            self._syncing = False

    # -- WAV playback via the shared FilePlayer? separate instance above ---

    # -- IQ: combo, open, close ------------------------------------------
    def _client_iq_dir(self) -> Path:
        raw = str(_load_client_setting("iq_dir", "") or "").strip()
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
                self.iq_combo.set_model(Gtk.StringList.new(labels))
                self.iq_combo.set_selected(keep_index if rows else 0)
            finally:
                self._combo_busy = False

        self._run_bg(load, done, None)

    def _iq_combo_changed(self, dropdown, _pspec) -> None:
        if self._combo_busy:
            return
        index = dropdown.get_selected()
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
                self.iq_combo.set_selected(0)
                return
            for idx, item in enumerate(self.iq_recording_items):
                if str(item.get("id")) == str(rec_id):
                    self.iq_combo.set_selected(idx)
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
            rate_mhz = float(self.iq_rate_entry.get_text().strip().replace(",", "."))
        except ValueError:
            rate_mhz = -1.0
        if not (0.008 <= rate_mhz <= 100.0):
            self._status("Некоректна частота дискретизації IQ у МГц (0.008–100)")
            return
        center_text = self.iq_center_entry.get_text().strip().replace(",", ".")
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
        fmt = IQ_FORMATS[self.iq_format_dd.get_selected()] if self.iq_format_dd.get_selected() >= 0 else "auto"

        dialog = Gtk.FileChooserDialog(
            title="Відкрити IQ-файл",
            transient_for=self.window,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_button("Скасувати", Gtk.ResponseType.CANCEL)
        dialog.add_button("Відкрити", Gtk.ResponseType.ACCEPT)
        flt = Gtk.FileFilter()
        flt.set_name("IQ-файли (*.wav;*.cu8;*.cs16;*.cf32;*.raw;*.iq;*.bin)")
        for pattern in ("*.wav", "*.cu8", "*.cs16", "*.cf32", "*.raw", "*.iq", "*.bin",
                        "*.WAV", "*.u8", "*.c16", "*.c32"):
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
                self._upload_iq_file(path, fmt, rate_mhz * 1e6, center_mhz * 1e6)

        dialog.connect("response", on_response)
        dialog.present()

    def _upload_iq_file(self, path: str, fmt: str, rate_hz: float, center_hz: float) -> None:
        api = self._api()
        self._save_stop_wav()
        self.iq_open_btn.set_sensitive(False)
        # A picked file already lives on this computer: analyse it locally
        # (no upload / no channel load). Server recordings are opened via the
        # IQ-recordings list and analysed on the server in place.
        if local_iq is not None or api is None:
            if local_iq is None:
                self.iq_open_btn.set_sensitive(True)
                self._status(
                    "Немає з'єднання із сервером; для локального IQ-аналізу "
                    "потрібен numpy (python3-numpy)"
                )
                return
            self._status("Відкриття IQ локально: " + Path(path).name)

            def work_local():
                return local_iq.open_local_iq(path, fmt, rate_hz, center_hz)

            def done_local(sess) -> None:
                self.iq_open_btn.set_sensitive(True)
                self._apply_opened_iq(sess.to_json(), source_id=None, local_sess=sess)
                self._status("IQ-файл відкрито локально: " + Path(path).name)

            def failed_local(exc) -> None:
                self.iq_open_btn.set_sensitive(True)
                self._status("IQ: " + str(exc))

            self._run_bg(work_local, done_local, failed_local)
            return
        self._status("Завантаження IQ: " + Path(path).name)

        def work():
            return api.upload(path, fmt, rate_hz, center_hz)

        def done(info) -> None:
            self.iq_open_btn.set_sensitive(True)
            self._apply_opened_iq(info, source_id=None)
            self._status("IQ-файл відкрито: " + Path(path).name)

        def failed(exc) -> None:
            self.iq_open_btn.set_sensitive(True)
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
        self._wf_surface = None
        self._wf_cache_buf = None
        self.iq_scan_signals = []
        self._syncing = True
        try:
            self.iq_scan_combo.set_visible(False)
            self.iq_scan_combo.set_model(Gtk.StringList.new(["—"]))
            self.iq_scan_combo.set_selected(0)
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
        self.area.queue_draw()
        self._request_iq_waterfall()
        self._request_iq_spectrum(0.0, force=True)

    def _set_iq_controls_enabled(self, enabled: bool) -> None:
        self.iq_demod_box.set_visible(enabled)
        self.iq_scan_btn.set_sensitive(enabled)
        self.avg_dd.set_sensitive(enabled)
        self.flatten_check.set_sensitive(enabled)
        self.seek_scale.set_sensitive(bool(enabled) or getattr(self, "wav_data", None) is not None)
        if not enabled:
            self.iq_scan_combo.set_visible(False)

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
        self._wf_surface = None
        self._wf_cache_buf = None
        self.iq_scan_signals = []
        self._syncing = True
        try:
            self.iq_scan_combo.set_model(Gtk.StringList.new(["—"]))
            self.iq_scan_combo.set_selected(0)
            self.iq_scan_combo.set_visible(False)
        finally:
            self._syncing = False
        self._set_iq_controls_enabled(False)
        self._update_info()
        self._update_time_ui()
        self.area.queue_draw()

    @staticmethod
    def _ignore_errors(fn) -> None:
        try:
            fn()
        except Exception:  # noqa: BLE001
            pass

    # -- IQ UI sync ------------------------------------------------------
    def _sync_iq_entries(self, update_vfo: bool = False) -> None:
        info = self.iq_info
        if info is None:
            return
        self._syncing = True
        try:
            if self.iq_mode in IQ_MODES:
                self.iq_mode_dd.set_selected(IQ_MODES.index(self.iq_mode))
            self.iq_bw_entry.set_text(f"{self.iq_bw_khz:g}")
            if update_vfo:
                center = float(info.get("center_freq") or 0.0)
                if center > 0:
                    self.iq_vfo_unit.set_text("МГц")
                    self.iq_vfo_entry.set_text(f"{(center + self.iq_vfo) / 1e6:.4f}")
                else:
                    self.iq_vfo_unit.set_text("кГц від центру")
                    self.iq_vfo_entry.set_text(f"{self.iq_vfo / 1000.0:+.1f}")
        finally:
            self._syncing = False

    def _sync_controls_to_state(self) -> None:
        self._syncing = True
        try:
            self.zoom_scale.set_value(self.zoom)
            self.contrast_scale.set_value(self.contrast)
            self.offset_scale.set_value(self.offset)
            self.volume_scale.set_value(self.volume)
            if self.analysis_fft in ANALYSIS_FFTS:
                self.fft_dd.set_selected(ANALYSIS_FFTS.index(self.analysis_fft))
            if self.iq_avg in IQ_AVG_OPTIONS:
                self.avg_dd.set_selected(IQ_AVG_OPTIONS.index(self.iq_avg))
            self.flatten_check.set_active(self.iq_flatten)
        finally:
            self._syncing = False
        self.zoom_value.set_text(_format_zoom_value(self.zoom))
        self.contrast_value.set_text(f"{self.contrast:.2f}")
        self.offset_value.set_text(_format_offset_value(self.offset))
        self.volume_value.set_text(f"{int(round(self.volume * 100))}%")
        self.wav_player.set_volume(self.volume)
        self.stream_player.set_volume(self.volume)

    def _display_slider_changed(self, scale: Gtk.Scale) -> None:
        if self._syncing:
            return
        self.zoom = max(1.0, min(8.0, float(self.zoom_scale.get_value())))
        self.contrast = max(0.5, min(4.0, float(self.contrast_scale.get_value())))
        self.offset = max(-0.5, min(0.9, float(self.offset_scale.get_value())))
        self.volume = max(0.0, min(1.0, float(self.volume_scale.get_value())))
        self.zoom_value.set_text(_format_zoom_value(self.zoom))
        self.contrast_value.set_text(f"{self.contrast:.2f}")
        self.offset_value.set_text(_format_offset_value(self.offset))
        self.volume_value.set_text(f"{int(round(self.volume * 100))}%")
        self.wav_player.set_volume(self.volume)
        self.stream_player.set_volume(self.volume)
        if self.iq_info is not None:
            if scale is self.zoom_scale:
                self.iq_view_center = self.iq_vfo
                self._wf_cache_key = None
            self._update_info()
            self.area.queue_draw()
            return
        if self.wav_data is not None:
            if scale is self.zoom_scale:
                self._center_wav_view_on_pos()
                self.schedule_wav_render()
            else:
                self.area.queue_draw()
            self._update_info()

    def _fft_changed(self, dropdown, _pspec) -> None:
        if self._syncing:
            return
        index = dropdown.get_selected()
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
        index = self.avg_dd.get_selected()
        if 0 <= index < len(IQ_AVG_OPTIONS):
            self.iq_avg = IQ_AVG_OPTIONS[index]
        self.iq_flatten = bool(self.flatten_check.get_active())
        if self.iq_info is not None:
            self._request_iq_waterfall()
            self._request_iq_spectrum(self.iq_pos, force=True)

    def _iq_mode_changed(self, dropdown, _pspec) -> None:
        if self._syncing or self.iq_info is None:
            return
        index = dropdown.get_selected()
        if not (0 <= index < len(IQ_MODES)):
            return
        mode = IQ_MODES[index]
        if mode == self.iq_mode:
            return
        self.iq_mode = mode
        self.iq_bw_khz = DEFAULT_IQ_BW_KHZ.get(mode, 12.5)
        self._sync_iq_entries(update_vfo=False)
        self._update_info()
        self.area.queue_draw()
        if self.iq_playing:
            self._restart_iq_audio()

    def _apply_iq_params(self) -> None:
        if self._syncing or self.iq_info is None:
            return
        changed = False
        try:
            bw = float(self.iq_bw_entry.get_text().strip().replace(",", "."))
        except ValueError:
            bw = -1.0
        if 0.1 <= bw <= 250.0:
            if abs(bw - self.iq_bw_khz) > 1e-6:
                self.iq_bw_khz = bw
                changed = True
        else:
            self.iq_bw_entry.set_text(f"{self.iq_bw_khz:g}")
        center = float(self.iq_info.get("center_freq") or 0.0)
        sr = float(self.iq_info.get("sample_rate") or 0.0)
        limit = max(0.0, sr * 0.48)
        try:
            value = float(self.iq_vfo_entry.get_text().strip().replace(",", "."))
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
        self.area.queue_draw()
        if self.iq_playing:
            self._restart_iq_audio()

    # -- IQ requests -----------------------------------------------------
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
            self._wf_surface = None
            self._wf_cache_buf = None
            self.area.queue_draw()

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
                self.area.queue_draw()
            finish()

        def failed(exc) -> None:
            finish()
            if generation == self.iq_generation:
                self._status(f"IQ спектр: {exc}")

        self._run_bg(work, done, failed)

    def _schedule_iq_spectrum(self) -> None:
        if self._iq_spectrum_timer:
            return
        self._iq_spectrum_timer = GLib.timeout_add(90, self._debounced_iq_spectrum)

    def _debounced_iq_spectrum(self) -> bool:
        self._iq_spectrum_timer = 0
        if self.iq_info is not None:
            self._request_iq_spectrum(self.iq_pos, force=True)
        return False

    # -- IQ seek / playback ----------------------------------------------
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
        self.area.queue_draw()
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
            return
        self.play_btn.set_label("⏸ Пауза")
        iq_id = str(info.get("iq_id") or "")
        start_pos = self.iq_pos
        vfo = self.iq_vfo
        mode = self.iq_mode
        bw_hz = self.iq_bw_khz * 1000.0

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
                            GLib.idle_add(self._iq_audio_failed, generation, str(exc))
                        break
                    if event.is_set() or generation != self.iq_audio_generation:
                        break
                    GLib.idle_add(self._iq_audio_push, generation, pcm)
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

    def _iq_audio_push(self, generation: int, pcm: bytes) -> bool:
        if generation == self.iq_audio_generation and self.iq_playing:
            self.stream_player.push(pcm)
        return False

    def _iq_audio_failed(self, generation: int, message: str) -> bool:
        if generation == self.iq_audio_generation:
            self._status("IQ аудіо: " + message)
            self._stop_iq_audio(keep_position=True)
        return False

    def _stop_iq_audio(self, keep_position: bool = True) -> None:
        self.iq_audio_generation += 1
        self.iq_playing = False
        event = self.iq_audio_event
        self.iq_audio_event = None
        if event is not None:
            event.set()
        self.stream_player.stop()
        if not keep_position:
            self.iq_pos = 0.0
        try:
            self.play_btn.set_label("▶ Відтворити")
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
            self.area.queue_draw()
            # give the sink a moment to play the buffered tail
            if elapsed - (duration - self.iq_play_start_pos) > 0.25:
                self._stop_iq_audio(keep_position=True)
            return
        self.iq_pos = max(0.0, min(duration, pos))
        self._update_iq_time_ui()
        self.area.queue_draw()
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
        self.time_label.set_text(
            f"{analysis.format_time(self.iq_pos)} / {analysis.format_time(duration)}"
        )
        self._syncing = True
        try:
            self.seek_scale.set_range(0.0, max(0.05, duration))
            target = max(0.0, min(duration, self.iq_pos))
            if abs(self.seek_scale.get_value() - target) > 0.002:
                self.seek_scale.set_value(target)
        finally:
            self._syncing = False

    # -- IQ scanning -----------------------------------------------------
    def _iq_scan_clicked(self) -> None:
        info = self.iq_info
        local_sess = self.iq_local
        api = None if local_sess is not None else self._api()
        if info is None or (local_sess is None and api is None):
            return
        iq_id = str(info.get("iq_id") or "")
        generation = self.iq_generation
        self.iq_scan_btn.set_sensitive(False)
        self._status("Сканування IQ-файлу…")

        def work():
            if local_sess is not None:
                return local_iq.scan_file(local_sess, fft=4096, threshold_db=10.0)
            return api.scan(iq_id, fft=4096, threshold_db=10.0)

        def done(resp) -> None:
            self.iq_scan_btn.set_sensitive(self.iq_info is not None)
            if generation != self.iq_generation:
                return
            signals = resp.get("signals") if isinstance(resp, dict) else None
            signals = [s for s in signals if isinstance(s, dict)] if isinstance(signals, list) else []
            self.iq_scan_signals = signals
            center = float((self.iq_info or {}).get("center_freq") or 0.0)
            labels = [iq_api.format_iq_scan_signal(sig, center) for sig in signals]
            self._syncing = True
            try:
                if labels:
                    self.iq_scan_combo.set_model(Gtk.StringList.new(["—"] + labels))
                    self.iq_scan_combo.set_selected(0)
                    self.iq_scan_combo.set_visible(True)
                else:
                    self.iq_scan_combo.set_model(Gtk.StringList.new(["—"]))
                    self.iq_scan_combo.set_selected(0)
                    self.iq_scan_combo.set_visible(False)
            finally:
                self._syncing = False
            self._status(f"IQ: знайдено сигналів {len(signals)}")

        def failed(exc) -> None:
            self.iq_scan_btn.set_sensitive(self.iq_info is not None)
            self._status(f"IQ сканування: {exc}")

        self._run_bg(work, done, failed)

    def _iq_scan_selected(self, dropdown, _pspec) -> None:
        if self._syncing or self.iq_info is None:
            return
        index = dropdown.get_selected() - 1
        if index < 0 or index >= len(self.iq_scan_signals):
            return
        sig = self.iq_scan_signals[index]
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
        self.area.queue_draw()
        if self.iq_playing:
            self._restart_iq_audio()

    # -- IQ recording manager / folders ----------------------------------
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

    def _show_manage_dialog(self, items, server_dir: str = "", api: IqApi | None = None) -> None:
        api = api if api is not None else self._api()
        self._close_manage_dialog()
        client_dir = str(self._client_iq_dir())
        rows = iq_api.build_iq_rows(items if isinstance(items, list) else [], client_dir)
        dialog = _IqManageDialog(
            self.window,
            api,
            rows,
            client_dir,
            server_dir,
            on_changed=self._after_manage_changed,
            on_delete_requested=self._delete_iq_selected,
        )
        self._manage_dialog = dialog
        dialog.connect("destroy", lambda *_: self._on_manage_destroyed(dialog))
        dialog.present()
        self._status(
            f"IQ-записів: {len(rows)} · сервер: {server_dir or '—'} · клієнт: {client_dir}"
        )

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
        current = self._client_iq_dir()
        dialog = Gtk.FileChooserDialog(
            title="Тека IQ-записів клієнта",
            transient_for=self.window,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        dialog.add_button("Скасувати", Gtk.ResponseType.CANCEL)
        dialog.add_button("Вибрати", Gtk.ResponseType.ACCEPT)
        try:
            dialog.set_current_folder(Gio.File.new_for_path(str(current)))
        except Exception:  # noqa: BLE001
            pass

        def on_response(dialog_window, response):
            selected = dialog_window.get_file()
            path = selected.get_path() if (
                response == Gtk.ResponseType.ACCEPT and selected is not None
            ) else None
            dialog_window.destroy()
            if path:
                self._save_client_iq_dir(path)

        dialog.connect("response", on_response)
        dialog.present()

    def _save_client_iq_dir(self, path: str) -> None:
        folder = Path(path).expanduser()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._status(f"Тека клієнта: {exc}")
            return
        _set_client_setting("iq_dir", str(folder))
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
        dialog = Gtk.Window(transient_for=self.window, modal=True, title="Тека IQ-записів сервера")
        dialog.set_default_size(560, 150)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(12)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.append(Gtk.Label(label="Тека на сервері, куди зберігаються IQ-записи:", xalign=0))
        entry = Gtk.Entry()
        entry.set_text(current)
        entry.set_hexpand(True)
        box.append(entry)
        hint = Gtk.Label(
            label="Порожнє поле повертає типову теку data/iq_recordings. "
                  "Не можна змінювати під час активного запису IQ.",
            xalign=0,
        )
        hint.add_css_class("muted")
        hint.set_wrap(True)
        box.append(hint)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        cancel = Gtk.Button(label="Скасувати")
        ok = Gtk.Button(label="Зберегти")
        buttons.append(cancel)
        buttons.append(ok)
        box.append(buttons)
        dialog.set_child(box)

        def close(*_args):
            try:
                dialog.destroy()
            except Exception:  # noqa: BLE001
                pass

        cancel.connect("clicked", close)
        ok.connect("clicked", lambda *_: self._save_iq_dir(api, entry.get_text().strip(), dialog))
        dialog.connect("close-request", lambda *_: (close(), False)[1])
        dialog.present()

    def _save_iq_dir(self, api: IqApi, path: str, dialog) -> None:
        try:
            dialog.destroy()
        except Exception:  # noqa: BLE001
            pass
        self._status("Збереження теки IQ…")

        def done(result) -> None:
            new_path = str((result or {}).get("path") or path)
            self._status("Теку IQ-записів змінено: " + new_path)
            self.iq_refresh_recordings()

        def failed(exc) -> None:
            self._status(f"Тека IQ: {exc}")

        self._run_bg(lambda: api.set_recordings_dir(path), done, failed)

    # -- auto / reset display --------------------------------------------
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
        self.area.queue_draw()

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
        self.area.queue_draw()

    # -- info labels -----------------------------------------------------
    def _update_range_label(self) -> None:
        if self.iq_info is not None:
            left, span = self._iq_view()
            self.range_label.set_text(
                f"{self._format_iq_freq(left)} : {self._format_iq_freq(left + span)}"
            )
        elif self.wav_data is not None:
            view = self._wav_view_duration()
            left = self.wav_view_start
            right = min(self.wav_data.duration_s, left + view)
            if self.zoom > 1.001:
                self.range_label.set_text(
                    f"Вікно {analysis.format_time(left)} – {analysis.format_time(right)} "
                    f"(×{self.zoom:.2f})"
                )
            else:
                self.range_label.set_text(
                    f"Тривалість {analysis.format_time(self.wav_data.duration_s)}"
                )
        else:
            self.range_label.set_text("")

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
            self.info_label.set_text(
                f"{local_prefix}{info.get('name') or 'IQ'} · {str(info.get('format') or '').upper()} · "
                f"{sr / 1e6:.3f} МГц/с · {analysis.format_time(duration)} · центр {center_text} · "
                f"FFT {fft} · {self.iq_mode.upper()} {self.iq_bw_khz:g} кГц"
            )
            self.peak_label.set_text(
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
            self.info_label.set_text(
                f"{self.wav_name} · {wav.sample_rate} Гц · {wav.duration_s:.1f} с · {channels} · "
                f"FFT {self.analysis_fft} · пік {wav.peak_db:.1f} dBFS · RMS {wav.rms_db:.1f} dBFS"
                f"{zoom_text}"
                + (" · фільтри: обхід" if self.filter_settings.get("bypass") else " · фільтри: увімкнено")
            )
            self.peak_label.set_text(f"смуга 0…{wav.sample_rate / 2000.0:.1f} кГц")
            self._update_range_label()
            self._update_time_ui()
            return
        self.info_label.set_text("Відкрийте WAV-файл або IQ-файл/запис для аналізу.")
        self.peak_label.set_text("")
        self.range_label.set_text("")
        self.time_label.set_text("0:00.0 / 0:00.0")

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

    # -- pointer input ---------------------------------------------------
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
            try:
                height = self.area.get_height()
            except Exception:  # noqa: BLE001
                height = 0
        if height <= 0:
            return False
        wave_h, spec_top, _spec_h = self._panel_geometry(height)
        return (wave_h - 1.0) <= float(y) <= (spec_top + 1.0)

    def _set_splitter_cursor(self, active: bool) -> None:
        if active == self._splitter_hover:
            return
        self._splitter_hover = active
        try:
            self.area.set_cursor_from_name("ns-resize" if active else None)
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
            _set_client_setting("analysis_wave_height", int(round(float(self.wave_height))))
        except Exception:  # noqa: BLE001
            pass

    def _on_motion(self, _controller, x: float, y: float) -> None:
        self._hover = (x, y)
        if not self._splitter_active:
            self._set_splitter_cursor(self._near_splitter(y))
        self.area.queue_draw()

    def _on_leave(self, _controller) -> None:
        self._hover = None
        if not self._splitter_active:
            self._set_splitter_cursor(False)
        self.area.queue_draw()

    def _pointer_at(self, x: float, y: float) -> None:
        width = self.area.get_width()
        height = self.area.get_height()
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
                    self.area.queue_draw()
                    if self.iq_playing:
                        self._restart_iq_audio()
            return
        if self.wav_data is not None:
            view = self._wav_view_duration()
            if view > 0:
                target = self.wav_view_start + (x / width) * view
                self._seek_wav_to(target)

    def _on_click(self, _gesture, _n_press, x: float, y: float) -> None:
        height = self.area.get_height()
        if height > 0 and self._near_splitter(y, height):
            return  # splitter press: never seek/select
        if self.iq_info is None and self.wav_data is not None:
            width = self.area.get_width()
            if width > 0:
                frac = max(0.0, min(1.0, float(x) / width))
                self._wav_selection_anchor = self.wav_view_start + frac * self._wav_view_duration()
                self._wav_selection_drag = True
                if self.wav_sel is not None:
                    self.wav_sel = None
                    self._update_selection_label()
                    self.area.queue_draw()
        self._pointer_at(x, y)

    def _on_drag_begin(self, _gesture, start_x: float, start_y: float) -> None:
        self._drag_start = (float(start_x), float(start_y))
        height = self.area.get_height()
        if height > 0 and self._near_splitter(start_y, height):
            # Dragging the waveform/spectrogram divider (WPF AnalysisSplitter).
            self._splitter_active = True
            self._splitter_start_h = float(self._panel_geometry(height)[0])
            self._wav_selection_drag = False
            self._set_splitter_cursor(True)
            self.area.queue_draw()
            return
        self._pointer_at(start_x, start_y)

    def _on_drag_update(self, _gesture, offset_x: float, offset_y: float) -> None:
        if self._splitter_active:
            height = self.area.get_height()
            if height > 0 and self._set_wave_height(self._splitter_start_h + float(offset_y), height):
                self.area.queue_draw()
            return
        if self._drag_start is None:
            return
        x = self._drag_start[0] + offset_x
        y = self._drag_start[1] + offset_y
        if self.iq_info is None:
            if (self.wav_data is None or not self._wav_selection_drag
                    or self.area is None):
                return
            width = self.area.get_width()
            if width <= 0:
                return
            frac = max(0.0, min(1.0, x / width))
            t = self.wav_view_start + frac * self._wav_view_duration()
            anchor = self._wav_selection_anchor
            if abs(t - anchor) >= 0.04:
                if self.wav_sel is None or abs(self.wav_sel[0] - min(anchor, t)) > 1e-6 \
                        or abs(self.wav_sel[1] - max(anchor, t)) > 1e-6:
                    self.wav_sel = (min(anchor, t), max(anchor, t))
                    self._update_selection_label()
                    self.area.queue_draw()
            return
        self._pointer_at(x, y)

    def _on_drag_end(self, _gesture, _offset_x: float, _offset_y: float) -> None:
        if self._splitter_active:
            self._splitter_active = False
            self._save_wave_height()
            hover_y = self._hover[1] if self._hover is not None else -1.0
            self._set_splitter_cursor(self._near_splitter(hover_y))
            self.area.queue_draw()
        self._wav_selection_drag = False

    # -- drawing ---------------------------------------------------------
    def _draw_text(self, cr, text: str, x: float, y: float, size: float = 10.0,
                   color=TEXT_MUTED, align: str = "left") -> None:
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

    def _draw_overlay_text(self, cr, text: str, x: float, y: float, size: float = 10.0,
                           color=TEXT_MUTED, align: str = "right") -> None:
        try:
            cr.select_font_face("Sans")
            cr.set_font_size(size)
            ext = cr.text_extents(text)
            text_w = ext[2] if len(ext) > 2 else 0.0
            text_h = ext[3] if len(ext) > 3 else size
            left = x - text_w if align == "right" else (x - text_w / 2.0 if align == "center" else x)
            cr.set_source_rgba(0.043, 0.059, 0.082, 0.80)
            cr.rectangle(left - 4.0, y - text_h - 1.0, text_w + 8.0, text_h + 4.0)
            cr.fill()
        except Exception:  # noqa: BLE001
            pass
        self._draw_text(cr, text, x, y, size, color, align)

    def _draw_splitter(self, cr, width: int, wave_h: int, spec_top: int) -> None:
        mid = wave_h + (spec_top - wave_h) / 2.0
        active = bool(self._splitter_active or self._splitter_hover)
        if active:
            cr.set_source_rgb(*ACCENT)
        else:
            cr.set_source_rgb(0.17, 0.23, 0.30)
        cr.set_line_width(2.0)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.move_to(6.0, mid)
        cr.line_to(max(6.0, float(width) - 6.0), mid)
        cr.stroke()
        cr.set_line_cap(cairo.LINE_CAP_BUTT)

    def _draw(self, area, cr, width: int, height: int) -> None:
        if not self._analysis_css_attached:
            try:
                self._attach_analysis_css(area.get_display())
            except Exception:  # noqa: BLE001
                pass
        cr.set_source_rgb(*BG_DARK)
        cr.paint()
        if width <= 2 or height <= 2:
            return
        wave_h, spec_top, spec_h = self._panel_geometry(height)
        if self.iq_info is not None:
            self._draw_iq(cr, width, wave_h, spec_top, spec_h)
        elif self.wav_data is not None:
            self._draw_wav(cr, width, wave_h, spec_top, spec_h)
        else:
            self._draw_text(
                cr,
                "Відкрийте WAV-файл або IQ-файл/запис для аналізу",
                width / 2.0, height / 2.0, 13.0, TEXT_MUTED, "center",
            )
        range_text = self.range_label.get_text() if hasattr(self, "range_label") else ""
        peak_text = self.peak_label.get_text() if hasattr(self, "peak_label") else ""
        if range_text:
            self._draw_overlay_text(cr, range_text, width - 8, 16, 10, (0.72, 0.78, 0.84), "right")
        if peak_text:
            self._draw_overlay_text(cr, peak_text, width - 8, spec_top + 16, 10,
                                    (0.72, 0.78, 0.84), "right")
        self._draw_splitter(cr, width, wave_h, spec_top)

    def _draw_panel_frame(self, cr, x: float, y: float, w: float, h: float) -> None:
        cr.set_source_rgb(0.14, 0.19, 0.26)
        cr.set_line_width(1)
        cr.rectangle(x + 0.5, y + 0.5, max(1.0, w - 1.0), max(1.0, h - 1.0))
        cr.stroke()

    def _draw_wav(self, cr, width: int, wave_h: int, spec_top: int, spec_h: int) -> None:
        lut = analysis.build_lut(self.contrast, self.offset)
        palette = analysis.PALETTE

        # waveform panel
        cr.set_source_rgb(0.051, 0.078, 0.110)
        cr.rectangle(0, 0, width, wave_h)
        cr.fill()
        mid = wave_h / 2.0
        cr.set_source_rgb(0.125, 0.176, 0.235)
        cr.set_line_width(1)
        cr.move_to(0, mid)
        cr.line_to(width, mid)
        cr.stroke()
        if self.wav_wave:
            half = wave_h / 2.0 - 2.0
            cr.set_source_rgb(*ACCENT)
            cr.set_line_width(1)
            ncols = len(self.wav_wave)
            for x in range(int(width)):
                idx = min(ncols - 1, max(0, int(x * ncols / max(1, width))))
                lo, hi = self.wav_wave[idx]
                y_top = mid - hi * half
                y_bot = mid - lo * half
                if y_bot < y_top:
                    y_top, y_bot = y_bot, y_top
                y_top = max(1.0, min(wave_h - 2.0, y_top))
                y_bot = max(1.0, min(wave_h - 2.0, y_bot))
                cr.move_to(x + 0.5, y_top)
                cr.line_to(x + 0.5, y_bot)
            cr.stroke()
        filtered_view = (not self.filter_settings.get("bypass")
                         and self.wav_filtered is not None)
        self._draw_text(
            cr, "Осцилограма" + (" · після фільтрів" if filtered_view else ""),
            8, 14, 10, TEXT_MUTED,
        )

        # spectrogram panel
        cr.set_source_rgb(*SPEC_BG)
        cr.rectangle(0, spec_top, width, spec_h)
        cr.fill()
        if self.wav_spec:
            key = (
                self.wav_spec_version, round(self.contrast, 6), round(self.offset, 6),
            )
            if key != self._wav_surface_key or self._wav_surface is None:
                bgrx = analysis.spectrogram_to_bgrx(
                    self.wav_spec, SPEC_VIEW_W, SPEC_VIEW_H, lut, palette
                )
                buf = bytearray(bgrx)
                surface = cairo.ImageSurface.create_for_data(
                    buf, cairo.FORMAT_RGB24, SPEC_VIEW_W, SPEC_VIEW_H, SPEC_VIEW_W * 4
                )
                self._wav_surface_key = key
                self._wav_surface_buf = buf  # keep alive for the surface
                self._wav_surface = surface
            if self._wav_surface is not None:
                try:
                    cr.save()
                    cr.rectangle(0, spec_top, width, spec_h)
                    cr.clip()
                    cr.translate(0, spec_top)
                    cr.scale(width / SPEC_VIEW_W, spec_h / SPEC_VIEW_H)
                    cr.set_source_surface(self._wav_surface, 0, 0)
                    cr.get_source().set_filter(cairo.FILTER_BILINEAR)
                    cr.paint()
                    cr.restore()
                except Exception:  # noqa: BLE001
                    pass
        self._draw_text(
            cr, "Спектрограма" + (" · після фільтрів" if filtered_view else ""),
            8, spec_top + 14, 10, TEXT_MUTED,
        )
        self._draw_panel_frame(cr, 0, spec_top, width, spec_h)
        self._draw_panel_frame(cr, 0, 0, width, wave_h)

        view = self._wav_view_duration()
        if self.wav_sel and view > 0:
            a = max(self.wav_sel[0], self.wav_view_start)
            b = min(self.wav_sel[1], self.wav_view_start + view)
            if b > a:
                x0 = (a - self.wav_view_start) / view * width
                x1 = (b - self.wav_view_start) / view * width
                cr.set_source_rgba(*ACCENT, 0.18)
                cr.rectangle(x0, 0, x1 - x0, wave_h)
                cr.fill()
                cr.rectangle(x0, spec_top, x1 - x0, spec_h)
                cr.fill()
                cr.set_source_rgba(*ACCENT, 0.85)
                cr.set_line_width(1.0)
                cr.rectangle(x0 + 0.5, 0.5, max(1.0, x1 - x0 - 1.0), max(1.0, wave_h - 1.0))
                cr.stroke()
                cr.rectangle(x0 + 0.5, spec_top + 0.5, max(1.0, x1 - x0 - 1.0), max(1.0, spec_h - 1.0))
                cr.stroke()

        # cursor
        if view > 0:
            frac = (self.wav_pos - self.wav_view_start) / view
            if 0.0 <= frac <= 1.0:
                x = frac * width
                cr.set_source_rgb(*ACCENT)
                cr.set_line_width(1.5)
                cr.move_to(x, 0)
                cr.line_to(x, wave_h)
                cr.move_to(x, spec_top)
                cr.line_to(x, spec_top + spec_h)
                cr.stroke()
        # hover time
        if self._hover is not None and view > 0:
            hx, _hy = self._hover
            frac = max(0.0, min(1.0, hx / max(1, width)))
            when = self.wav_view_start + frac * view
            self._draw_text(
                cr, f"Час {analysis.format_time(when)}", width - 8, spec_top + 28, 10,
                ACCENT, "right",
            )

    def _draw_filter_spectrum(self, _area, cr, width: int, height: int) -> None:
        cr.set_source_rgb(*BG_DARK)
        cr.paint()
        self._draw_panel_frame(cr, 0, 0, width, height)
        before = self.filter_spec_before
        after = self.filter_spec_after
        if (before is None or after is None or len(before) < 2 or len(after) < 2
                or self.wav_data is None or width <= 2 or height <= 2):
            self._draw_text(cr, "Спектр до / після фільтрів (відкрийте WAV)", 8, height / 2.0,
                            10, TEXT_MUTED)
            return
        top = 18.0
        bottom = height - 5.0
        nyquist = max(1.0, self.wav_data.sample_rate / 2.0)

        def y_of(db: float) -> float:
            v = max(0.0, min(1.0, (db + 100.0) / 100.0))
            return bottom - v * (bottom - top)

        cr.set_source_rgb(0.10, 0.14, 0.19)
        cr.set_line_width(1.0)
        for db in (-20.0, -40.0, -60.0, -80.0):
            y = y_of(db)
            cr.move_to(0, y)
            cr.line_to(width, y)
        f = 1000.0
        while f < nyquist:
            x = f / nyquist * (width - 1)
            cr.move_to(x, top)
            cr.line_to(x, bottom)
            f += 1000.0
        cr.stroke()

        def draw_curve(values: list[float], color) -> None:
            cr.set_source_rgb(*color)
            cr.set_line_width(1.4)
            cr.set_line_join(cairo.LINE_JOIN_ROUND)
            n = len(values)
            for x in range(width):
                pos = (x / max(1, width - 1)) * (n - 1)
                lo = max(0, min(n - 1, int(pos)))
                hi = max(0, min(n - 1, lo + 1))
                frac = pos - int(pos)
                db = values[lo] + (values[hi] - values[lo]) * frac
                y = y_of(db)
                if x == 0:
                    cr.move_to(x, y)
                else:
                    cr.line_to(x, y)
            cr.stroke()

        draw_curve(before, (0.545, 0.596, 0.647))
        draw_curve(after, ACCENT)
        self._draw_overlay_text(cr, "Спектр до / після фільтрів", 8, 14, 10,
                                (0.72, 0.78, 0.84), "left")
        self._draw_overlay_text(cr, f"0…{nyquist / 1000.0:.1f} кГц", 8, height - 4, 9,
                                (0.72, 0.78, 0.84), "left")
        self._draw_overlay_text(cr, "— до", width - 104, 14, 10, (0.545, 0.596, 0.647), "right")
        self._draw_overlay_text(cr, "— після", width - 8, 14, 10, ACCENT, "right")

    def _iq_palette_surface(self, width: int, height: int, left: float, span: float,
                            sr: float, lut: list[int]) -> cairo.ImageSurface | None:
        data = self.iq_wf_data
        rows, cols = self.iq_wf_rows, self.iq_wf_cols
        if not data or rows <= 0 or cols < 2:
            return None
        key = (id(data), width, height, round(left, 3), round(span, 3), round(sr, 1),
               tuple(lut))
        if key == self._wf_cache_key and self._wf_surface is not None:
            return self._wf_surface
        palette = analysis.PALETTE
        buf = bytearray(width * height * 4)
        half = sr / 2.0
        if half <= 0:
            return None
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
        self._wf_cache_buf = buf  # keep alive for the surface
        self._wf_cache_key = key
        try:
            self._wf_surface = cairo.ImageSurface.create_for_data(
                buf, cairo.FORMAT_RGB24, width, height, width * 4
            )
        except Exception:  # noqa: BLE001
            self._wf_surface = None
        return self._wf_surface

    def _draw_iq(self, cr, width: int, wave_h: int, spec_top: int, spec_h: int) -> None:
        info = self.iq_info or {}
        lut = analysis.build_lut(self.contrast, self.offset)
        try:
            sr = float(info.get("sample_rate") or 0.0)
            duration = float(info.get("duration_s") or 0.0)
        except (TypeError, ValueError):
            sr = duration = 0.0
        left, span = self._iq_view()

        # panorama
        cr.set_source_rgb(0.055, 0.082, 0.113)
        cr.rectangle(0, 0, width, wave_h)
        cr.fill()
        cr.set_source_rgb(*GRID)
        cr.set_line_width(1)
        for gx in range(1, 4):
            x = width * gx / 4.0
            cr.move_to(x, 0)
            cr.line_to(x, wave_h)
        for gy in range(1, 4):
            y = wave_h * gy / 4.0
            cr.move_to(0, y)
            cr.line_to(width, y)
        cr.stroke()
        cr.set_source_rgb(*YELLOW)
        cr.set_dash([4, 4])
        cr.move_to(width / 2.0, 0)
        cr.line_to(width / 2.0, wave_h)
        cr.stroke()
        cr.set_dash([])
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
                # filled area under the trace
                cr.set_source_rgb(0.086, 0.290, 0.180)
                cr.move_to(ys[0][0], wave_h)
                for x, y in ys:
                    cr.line_to(x, y)
                cr.line_to(ys[-1][0], wave_h)
                cr.close_path()
                cr.fill()
                # bright trace
                cr.set_source_rgb(*ACCENT)
                cr.set_line_width(1.5)
                cr.move_to(ys[0][0], ys[0][1])
                for x, y in ys[1:]:
                    cr.line_to(x, y)
                cr.stroke()
        self._draw_text(cr, "Панорама IQ", 8, 14, 10, TEXT_MUTED)

        # waterfall
        cr.set_source_rgb(0.039, 0.059, 0.090)
        cr.rectangle(0, spec_top, width, spec_h)
        cr.fill()
        surface = self._iq_palette_surface(int(width), int(spec_h), left, span, sr, lut)
        if surface is not None:
            cr.save()
            cr.rectangle(0, spec_top, width, spec_h)
            cr.clip()
            cr.translate(0, spec_top)
            cr.set_source_surface(surface, 0, 0)
            cr.paint()
            cr.restore()
        else:
            self._draw_text(
                cr, "Водоспад IQ: завантаження…", width / 2.0, spec_top + spec_h / 2.0,
                11, TEXT_MUTED, "center",
            )
        self._draw_text(cr, "Спектрограма IQ", 8, spec_top + 14, 10, TEXT_MUTED)

        # overlays: VFO + passband on both panels
        if span > 0:
            vfo_frac = (self.iq_vfo - left) / span
            half_bw = self.iq_bw_khz * 1000.0 / 2.0
            left_frac = (self.iq_vfo - half_bw - left) / span
            right_frac = (self.iq_vfo + half_bw - left) / span
            for frac, color, line_w in (
                (left_frac, ORANGE, 1.0), (right_frac, ORANGE, 1.0), (vfo_frac, YELLOW, 1.5)
            ):
                if 0.0 <= frac <= 1.0:
                    x = frac * width
                    cr.set_source_rgb(*color)
                    cr.set_line_width(line_w)
                    cr.move_to(x, 0)
                    cr.line_to(x, wave_h)
                    cr.move_to(x, spec_top)
                    cr.line_to(x, spec_top + spec_h)
                    cr.stroke()
            # time cursor
            if duration > 0:
                t_frac = max(0.0, min(1.0, self.iq_pos / duration))
                y = spec_top + t_frac * spec_h
                cr.set_source_rgb(*ACCENT)
                cr.set_line_width(1.5)
                cr.move_to(0, y)
                cr.line_to(width, y)
                cr.stroke()
            # texts
            vfo_text = (
                f"VFO {self._format_iq_freq(self.iq_vfo)} · {self.iq_mode.upper()} · "
                f"{self.iq_bw_khz:g} кГц"
            )
            self._draw_text(cr, vfo_text, width / 2.0, 14, 10, YELLOW, "center")
            if self._hover is not None and self._hover[1] < spec_top:
                hx, _hy = self._hover
                frac = max(0.0, min(1.0, hx / max(1, width)))
                self._draw_text(
                    cr, self._format_iq_freq(left + frac * span), width - 8, wave_h - 8, 10,
                    ACCENT, "right",
                )

        # frequency scale under the waterfall
        if span > 0:
            ticks = 8
            decimals = 3 if span >= 1_000_000 else (4 if span >= 100_000 else 5)
            base_y = spec_top + spec_h
            for i in range(ticks + 1):
                frac = i / float(ticks)
                x = frac * width
                cr.set_source_rgb(*GRID)
                cr.set_line_width(1)
                cr.move_to(x, base_y - 5)
                cr.line_to(x, base_y)
                cr.stroke()
                offset = left + frac * span
                center = float(info.get("center_freq") or 0.0)
                if center > 0:
                    text = f"{(center + offset) / 1e6:.{decimals}f}"
                else:
                    text = f"{offset / 1e6:+.3f} МГц"
                tx = x
                if i == 0:
                    self._draw_text(cr, text, 4, base_y - 8, 9, TEXT_MUTED, "left")
                elif i == ticks:
                    self._draw_text(cr, text, width - 4, base_y - 8, 9, TEXT_MUTED, "right")
                else:
                    self._draw_text(cr, text, tx, base_y - 8, 9, TEXT_MUTED, "center")

        self._draw_panel_frame(cr, 0, spec_top, width, spec_h)
        self._draw_panel_frame(cr, 0, 0, width, wave_h)


class _IqManageDialog(Gtk.Window):
    def __init__(self, parent, api: IqApi | None, rows: list[dict],
                 client_dir: str, server_dir: str = "",
                 on_changed=None, on_delete_requested=None) -> None:
        super().__init__(transient_for=parent, modal=True, title="Керування IQ-записами")
        self.set_default_size(920, 560)
        self.api = api
        self.rows = [dict(row) for row in (rows or []) if isinstance(row, dict)]
        self.client_dir = str(client_dir or "")
        self.server_dir = str(server_dir or "")
        self.on_changed = on_changed
        self.on_delete_requested = on_delete_requested
        self._pending: set[str] = set()
        self._checks: list[tuple[Gtk.CheckButton, str]] = []
        self._busy = False
        self._rendering = False
        self._status_label = Gtk.Label(label="", xalign=0)
        self._status_label.add_css_class("muted")
        self._status_label.set_wrap(True)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        root.set_margin_top(12)
        root.set_margin_bottom(12)
        root.set_margin_start(12)
        root.set_margin_end(12)
        header = Gtk.Label(
            label=("Позначте IQ-записи (у дужках — де зараз лежить файл):\n"
                   f"Сервер: {self.server_dir or '—'}\n"
                   f"Клієнт: {self.client_dir or '—'}"),
            xalign=0,
        )
        header.set_wrap(True)
        root.append(header)

        self.list_box = Gtk.ListBox()
        self.list_box.set_selection_mode(Gtk.SelectionMode.NONE)
        scroller = Gtk.ScrolledWindow()
        scroller.set_vexpand(True)
        scroller.set_hexpand(True)
        scroller.set_child(self.list_box)
        root.append(scroller)
        root.append(self._status_label)

        selection = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.select_all = Gtk.CheckButton(label="Вибрати всі")
        self.select_all.connect("toggled", self._on_select_all)
        clear_btn = Gtk.Button(label="Зняти вибір")
        clear_btn.connect("clicked", lambda *_: self._clear_selection())
        refresh = Gtk.Button(label="Оновити")
        refresh.connect("clicked", lambda *_: self._refresh_from_server())
        selection.append(self.select_all)
        selection.append(clear_btn)
        selection.append(refresh)
        root.append(selection)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.sync_btn = Gtk.Button(label="Синхронізувати вибрані")
        self.sync_btn.set_tooltip_text(
            "Двостороння синхронізація: відсутні на клієнті завантажуються з сервера, "
            "відсутні на сервері — завантажуються на сервер"
        )
        self.sync_btn.connect("clicked", lambda *_: self._sync_selected())
        self.delete_server_btn = Gtk.Button(label="Видалити із сервера")
        self.delete_server_btn.set_tooltip_text(
            "Видалити вибрані записи лише з сервера (локальні копії залишаться)"
        )
        self.delete_server_btn.connect("clicked", lambda *_: self._request_delete("server"))
        self.delete_client_btn = Gtk.Button(label="Видалити з клієнта")
        self.delete_client_btn.set_tooltip_text(
            "Видалити вибрані локальні копії на цьому комп'ютері (серверні записи залишаться)"
        )
        self.delete_client_btn.connect("clicked", lambda *_: self._request_delete("client"))
        close = Gtk.Button(label="Закрити")
        close.connect("clicked", lambda *_: self.destroy())
        actions.append(self.sync_btn)
        actions.append(self.delete_server_btn)
        actions.append(self.delete_client_btn)
        actions.append(close)
        root.append(actions)
        self.set_child(root)
        self._render_rows()

    def _render_rows(self) -> None:
        self._rendering = True
        try:
            self.list_box.remove_all()
            self._checks = []
            if not self.rows:
                row = Gtk.ListBoxRow()
                label = Gtk.Label(label="Збережених IQ-записів немає.", xalign=0)
                label.add_css_class("muted")
                row.set_child(label)
                self.list_box.append(row)
            for item in self.rows:
                rec_id = str(item.get("id") or "")
                row = Gtk.ListBoxRow()
                line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                check = Gtk.CheckButton()
                if rec_id in self._pending:
                    check.set_active(True)
                check.connect("toggled", self._on_check_toggled, rec_id)
                label = Gtk.Label(label=iq_api.format_iq_row(item), xalign=0)
                label.set_wrap(True)
                label.set_hexpand(True)
                locations = []
                if item.get("on_server"):
                    locations.append("сервер")
                if item.get("on_client"):
                    locations.append("клієнт: " + str(item.get("local_path") or ""))
                if locations:
                    line.set_tooltip_text(" · ".join(locations))
                line.append(check)
                line.append(label)
                row.set_child(line)
                self.list_box.append(row)
                self._checks.append((check, rec_id))
            self.select_all.set_active(False)
            self.select_all.set_sensitive(bool(self.rows))
        finally:
            self._rendering = False
        self._update_buttons()

    def _on_check_toggled(self, check, rec_id: str) -> None:
        if self._rendering:
            return
        if check.get_active():
            self._pending.add(rec_id)
        else:
            self._pending.discard(rec_id)
        self._update_buttons()

    def _on_select_all(self, check: Gtk.CheckButton) -> None:
        if self._rendering:
            return
        active = bool(check.get_active())
        self._rendering = True
        try:
            for row_check, rec_id in self._checks:
                row_check.set_active(active)
                if active:
                    self._pending.add(rec_id)
                else:
                    self._pending.discard(rec_id)
        finally:
            self._rendering = False
        self._update_buttons()

    def _clear_selection(self) -> None:
        if self._rendering:
            return
        self._pending.clear()
        self._rendering = True
        try:
            for row_check, _rec_id in self._checks:
                row_check.set_active(False)
            self.select_all.set_active(False)
        finally:
            self._rendering = False
        self._update_buttons()

    def _selected_rows(self) -> list[dict]:
        return [row for row in self.rows if str(row.get("id") or "") in self._pending]

    def _update_buttons(self) -> None:
        selected = self._selected_rows()
        count = len(selected)
        server_count = sum(1 for row in selected if row.get("on_server"))
        client_count = sum(1 for row in selected if row.get("on_client"))
        self.sync_btn.set_sensitive(
            not self._busy and self.api is not None and count > 0
        )
        self.delete_server_btn.set_sensitive(
            not self._busy and self.api is not None and server_count > 0
        )
        self.delete_client_btn.set_sensitive(
            not self._busy and client_count > 0
        )
        self.sync_btn.set_label(
            f"Синхронізувати вибрані ({count})" if count else "Синхронізувати вибрані"
        )
        self.delete_server_btn.set_label(
            f"Видалити із сервера ({server_count})" if server_count else "Видалити із сервера"
        )
        self.delete_client_btn.set_label(
            f"Видалити з клієнта ({client_count})" if client_count else "Видалити з клієнта"
        )

    def _set_status_text(self, text: str) -> bool:
        self._status_label.set_text(text)
        return False

    def _refresh_from_server(self) -> None:
        if self._busy:
            return
        api = self.api
        self._status_label.set_text("Оновлення…")

        def work():
            items = api.list_recordings() if api is not None else []
            return iq_api.build_iq_rows(items, self.client_dir)

        def done(rows) -> None:
            self.rows = [dict(row) for row in (rows or []) if isinstance(row, dict)]
            valid = {str(row.get("id") or "") for row in self.rows}
            self._pending &= valid
            self._render_rows()
            self._status_label.set_text(f"Записів: {len(self.rows)}")
            if self.on_changed:
                self.on_changed()

        def failed(exc) -> None:
            self._status_label.set_text(f"Помилка: {exc}")

        self._run_bg(work, done, failed)

    def _sync_selected(self) -> None:
        if self._busy:
            return
        if self.api is None:
            self._status_label.set_text("Потрібне підключення до сервера")
            return
        ids = [str(row.get("id") or "") for row in self._selected_rows()
               if str(row.get("id") or "")]
        if not ids:
            return
        rows = [dict(row) for row in self.rows]
        api = self.api
        self._busy = True
        self._update_buttons()
        self._status_label.set_text("Синхронізація…")

        def progress(message: str) -> None:
            GLib.idle_add(self._set_status_text, message)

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
            self._status_label.set_text(text)
            if self.on_changed:
                self.on_changed()

        def failed(exc) -> None:
            self._busy = False
            self._update_buttons()
            self._status_label.set_text(f"Помилка синхронізації: {exc}")

        self._run_bg(work, done, failed)

    def _request_delete(self, kind: str) -> None:
        if self._busy:
            return
        field = "on_server" if kind == "server" else "on_client"
        affected = [dict(row) for row in self._selected_rows()
                    if row.get(field) and row.get("id")]
        if not affected:
            return
        if kind == "server" and self.api is None:
            self._status_label.set_text("Потрібне підключення до сервера")
            return
        count = len(affected)
        if kind == "server":
            title = f"Видалення файлів із СЕРВЕРА ({count})"
            message = (
                f"Ви видаляєте {count} IQ-запис(ів) із сервера.\n"
                "Файли буде стерто з диска сервера без можливості відновлення.\n"
                "Ви точно впевнені, що це потрібно?"
            )
        else:
            title = f"Видалення файлів з клієнта ({count})"
            message = (
                f"Ви видаляєте {count} локальних IQ-запис(ів) з цього комп'ютера.\n"
                "Локальні файли буде стерто без можливості відновлення.\n"
                "Ви точно впевнені, що це потрібно?"
            )
        dialog = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.YES_NO,
            text=title,
        )
        try:
            dialog.format_secondary_text(message)
        except Exception:  # noqa: BLE001
            pass

        def on_response(dialog_window, response):
            dialog_window.destroy()
            if response == Gtk.ResponseType.YES:
                callback = self.on_delete_requested
                try:
                    self.destroy()
                except Exception:  # noqa: BLE001
                    pass
                if callback:
                    callback(kind, affected)

        dialog.connect("response", on_response)
        dialog.present()

    @staticmethod
    def _bg_ok_callback(callback, result) -> bool:
        try:
            callback(result)
        except Exception:  # noqa: BLE001
            pass
        return False

    def _run_bg(self, work, on_ok, on_error=None) -> None:
        def worker() -> None:
            try:
                result = work()
            except Exception as exc:  # noqa: BLE001

                def err_cb(error=exc) -> bool:
                    if on_error is not None:
                        on_error(error)
                    return False

                GLib.idle_add(err_cb)
            else:
                GLib.idle_add(self._bg_ok_callback, on_ok, result)

        threading.Thread(target=worker, daemon=True).start()


__all__ = ["AnalysisPanel", "IQ_FORMATS", "IQ_MODES"]
