# SPDX-License-Identifier: GPL-3.0-or-later
"""Configuration for the SDR Scan server.

Priority: environment variable > server/config.json > built-in default.
The JSON file is created with defaults on first start and can be edited
locally (or via server/<os>/configure.*).
"""
from __future__ import annotations

import json
import math
import os
import socket
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent        # server/core/app
CORE_DIR = APP_DIR.parent                        # server/core
SERVER_DIR = CORE_DIR.parent                     # server
PROJECT_DIR = SERVER_DIR.parent                  # repository / install root

FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    # one-file PyInstaller build: keep settings and data in a writable place
    BASE_DIR = Path(
        os.environ.get("SDRSCAN_HOME", Path(os.environ.get("LOCALAPPDATA", Path.home())) / "SdrScan")
    ).expanduser()
else:
    # In source checkouts this is <repo>/server and in the Linux release
    # tarball it is the top-level sdrscan-server-linux/ folder (which holds
    # config.json, core/ and linux/).  Settings/data/state must stay next to
    # the server itself, not next to the extracted directory.
    BASE_DIR = SERVER_DIR

CONFIG_PATH = Path(
    os.environ.get("SDRSCAN_CONFIG", BASE_DIR / "config.json")
).expanduser()

DEFAULT_PORT = 47391

DEFAULTS: dict = {
    "host": "0.0.0.0",
    "port": DEFAULT_PORT,
    "backend": "auto",
    "rtl_tcp_host": "127.0.0.1",
    "rtl_tcp_port": 1234,
    "rtl_tcp_endpoints": "",
    "rtl_sample_rate": 240000,
    "rtl_gain": "auto",
    "auto_rtl_tcp": True,
    "rtl_tcp_exe": "",
    "multi_overlap_percent": 25.0,
    "sdrplay_serial": "",
    "sdrplay_sample_rate": 2400000,
    "sdrplay_ppm": 0.0,
    "fobos_serial": "",
    "fobos_sample_rate": 8000000,
    "hackrf_serial": "",
    "hackrf_sample_rate": 8000000,
    "b200_serial": "",
    "b200_sample_rate": 8000000,
    "b200_antenna": "",
    "b200_args": "",
    "b200_wire_format": "",
    # Configurable mock SDR emulator: WAV folder -> modulated stations in the
    # currently visible span (see tuners/mock.py and /api/mock/config).
    "mock_folder": "",
    "mock_stations": 4,
    "mock_modulation": "random",
    "mock_snr_db": 22.0,
    "mock_seed": 0,
    "mock_subdirs": True,
    "mock_hop": False,
    "noise_gate": True,
    "noise_flatness": 0.50,
    # Prototype wideband scanner: monitor up to N profile frequencies inside
    # the current receiver span at once (0/1 disables the parallel path).
    "wideband_scan_channels": 3,
    "wideband_scan_dwell_ms": 120,
    # Experimental: inspect the full-span PSD first and only demodulate
    # channels above the squelch; observation window per tuning tile.
    "wideband_peak_scan": True,
    "wideband_peak_observe_ms": 500,
    # Wideband tuning tile width as % of the current receiver span.
    # 0 = legacy auto rule min(span * 0.84, 16.8 MHz); 5..100 = that share.
    # Peak-mode channel picking: True = use the profile frequency closest to
    # the visible peak centre; False = legacy lowest-frequency tie.
    "wideband_tile_percent": 0.0,
    "wideband_nearest_peak": False,
    "data_dir": "",
    "iq_recordings_dir": "",
    "retention_hours": 72,
    "max_record_seconds": 300,
    "dsd_trunking": True,
    "dsd_channel_map": "",
    "dsd_group_list": "",
    # Shared receiver/waterfall settings saved on the server (see receiver_settings()).
    "spectrum_fft": 1024,
    "sample_rate": 2400000,
    "bandwidth_by_mode": {"wfm": 200000, "dmr": 12500, "nxdn": 8000, "nxdn96": 12500},
    "spectrum_avg": 8,
    "spectrum_flatten": False,
    "spectrum_fps": "auto",
    "channel_filter_window": "blackman-harris-4",
    "channel_filter_order": 0,
    "filter_audio": True,
    # Per-receiver work assignment and IQ rate overrides in multi-SDR mode:
    # {"device-id": "both"|"spectrum"|"scan"|"uvd"}, {"device-id": rate_hz}.
    # "uvd" dedicates one receiver to the 740 MHz UVD decoder.
    "device_roles": {},
    "device_rates": {},
    "device_gains": {},
    "device_gain_profiles": {},
    "device_options": {},
    # Scanner recording filter ("Фільтр запису…"): which signal types are
    # recorded and how strict each detector is; see app.analysis.
    "record_filter": {},
    "record_filter_presets": {},
}


def _load() -> dict:
    try:
        if CONFIG_PATH.exists():
            # utf-8-sig tolerates a UTF-8 BOM (e.g. config.json re-saved by
            # Windows Notepad); plain json.loads would reject it.
            raw = json.loads(CONFIG_PATH.read_text("utf-8-sig"))
            if isinstance(raw, dict):
                return {**DEFAULTS, **raw}
    except Exception as exc:  # noqa: BLE001
        print(f"[config] cannot read {CONFIG_PATH}: {exc}")
    return dict(DEFAULTS)


def _ensure_file(config: dict) -> None:
    try:
        if CONFIG_PATH.exists():
            return
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(config, indent=2) + "\n", "utf-8")
    except Exception as exc:  # noqa: BLE001
        print(f"[config] cannot create {CONFIG_PATH}: {exc}")


_config = _load()
_ensure_file(_config)


def _get(env_name: str, key: str):
    if env_name in os.environ:
        return os.environ[env_name]
    return _config.get(key, DEFAULTS[key])


HOST = str(_get("SDRSCAN_HOST", "host"))
PORT = int(_get("SDRSCAN_PORT", "port"))

BACKEND = str(_get("SDRSCAN_BACKEND", "backend")).strip().lower()
RTL_TCP_HOST = str(_get("SDRSCAN_RTL_TCP_HOST", "rtl_tcp_host"))
RTL_TCP_PORT = int(_get("SDRSCAN_RTL_TCP_PORT", "rtl_tcp_port"))
RTL_TCP_ENDPOINTS = str(_get("SDRSCAN_RTL_TCP_ENDPOINTS", "rtl_tcp_endpoints") or "").strip()
RTL_TCP_ENDPOINTS_FILE = str(
    os.environ.get("SDRSCAN_RTL_TCP_ENDPOINTS_FILE", "") or ""
).strip()
RTL_TCP_EXE = str(_get("SDRSCAN_RTL_TCP_EXE", "rtl_tcp_exe") or "").strip()
RTL_SAMPLE_RATE = int(_get("SDRSCAN_RTL_SAMPLE_RATE", "rtl_sample_rate"))
SDRPLAY_SERIAL = str(_get("SDRSCAN_SDRPLAY_SERIAL", "sdrplay_serial") or "").strip()
try:
    SDRPLAY_SAMPLE_RATE = int(_get("SDRSCAN_SDRPLAY_SAMPLE_RATE", "sdrplay_sample_rate"))
except (TypeError, ValueError):
    SDRPLAY_SAMPLE_RATE = 2_400_000
try:
    SDRPLAY_PPM = float(str(_get("SDRSCAN_SDRPLAY_PPM", "sdrplay_ppm") or 0).replace(",", "."))
except (TypeError, ValueError):
    SDRPLAY_PPM = 0.0
FOBOS_SERIAL = str(_get("SDRSCAN_FOBOS_SERIAL", "fobos_serial") or "").strip()
try:
    FOBOS_SAMPLE_RATE = int(_get("SDRSCAN_FOBOS_SAMPLE_RATE", "fobos_sample_rate"))
except (TypeError, ValueError):
    FOBOS_SAMPLE_RATE = 8_000_000
HACKRF_SERIAL = str(_get("SDRSCAN_HACKRF_SERIAL", "hackrf_serial") or "").strip()
try:
    HACKRF_SAMPLE_RATE = int(_get("SDRSCAN_HACKRF_SAMPLE_RATE", "hackrf_sample_rate"))
except (TypeError, ValueError):
    HACKRF_SAMPLE_RATE = 8_000_000
HACKRF_SAMPLE_RATE = max(2_000_000, min(20_000_000, HACKRF_SAMPLE_RATE))
B200_SERIAL = str(_get("SDRSCAN_B200_SERIAL", "b200_serial") or "").strip()
try:
    B200_SAMPLE_RATE = int(_get("SDRSCAN_B200_SAMPLE_RATE", "b200_sample_rate"))
except (TypeError, ValueError):
    B200_SAMPLE_RATE = 8_000_000
B200_SAMPLE_RATE = max(1_000_000, min(56_000_000, B200_SAMPLE_RATE))
B200_ANTENNA = str(_get("SDRSCAN_B200_ANTENNA", "b200_antenna") or "").strip()
B200_ARGS = str(_get("SDRSCAN_B200_ARGS", "b200_args") or "").strip()
B200_WIRE_FORMAT = str(
    _get("SDRSCAN_B200_WIRE_FORMAT", "b200_wire_format") or ""
).strip().lower()
if B200_WIRE_FORMAT not in ("sc16", "sc12", "sc8"):
    B200_WIRE_FORMAT = ""


def b200_effective_args() -> str:
    """Merge b200_wire_format into UHD device args (otw_format=sc8/sc12)."""
    wire = B200_WIRE_FORMAT
    if not wire:
        return B200_ARGS
    parts = [
        part.strip()
        for part in B200_ARGS.replace(";", ",").split(",")
        if part.strip() and not part.strip().lower().startswith("otw_format=")
    ]
    if wire != "sc16":
        parts.append(f"otw_format={wire}")
    return ",".join(parts)


_MOCK_MODULATIONS = ("random", "am", "nfm", "wfm", "usb", "lsb")


def mock_settings() -> dict:
    """Normalized mock-emulator settings (live values from config.json map)."""
    folder = str(_config.get("mock_folder", "") or "").strip()
    try:
        stations = int(round(float(_config.get("mock_stations", 4))))
    except (TypeError, ValueError):
        stations = 4
    stations = max(1, min(12, stations))
    modulation = str(_config.get("mock_modulation", "random") or "random").strip().lower()
    if modulation not in _MOCK_MODULATIONS:
        modulation = "random"
    try:
        snr_db = float(str(_config.get("mock_snr_db", 22.0)).replace(",", "."))
    except (TypeError, ValueError):
        snr_db = 22.0
    if not (snr_db > 0) or snr_db != snr_db:
        snr_db = 22.0
    snr_db = max(5.0, min(50.0, snr_db))
    try:
        seed = int(round(float(_config.get("mock_seed", 0) or 0)))
    except (TypeError, ValueError):
        seed = 0
    seed = max(0, min(999_999, seed))
    subdirs = _parse_bool(_config.get("mock_subdirs", True), True)
    hop = False  # stations always play simultaneously
    return {
        "folder": folder,
        "stations": stations,
        "modulation": modulation,
        "snr_db": round(snr_db, 1),
        "seed": seed,
        "subdirs": bool(subdirs),
        "hop": bool(hop),
    }


def save_mock_settings(patch: dict) -> dict:
    """Validate, persist and apply a partial mock-emulator configuration."""
    if not isinstance(patch, dict):
        raise ValueError("mock settings object expected")
    current = mock_settings()
    if "folder" in patch:
        folder = str(patch.get("folder") or "").strip()
        if len(folder) > 1000:
            raise ValueError("задовгий шлях до теки WAV")
        current["folder"] = folder
    if "stations" in patch:
        try:
            value = int(round(float(patch.get("stations"))))
        except (TypeError, ValueError) as exc:
            raise ValueError("кількість станцій: ціле 1..12") from exc
        current["stations"] = max(1, min(12, value))
    if "modulation" in patch:
        modulation = str(patch.get("modulation") or "random").strip().lower()
        if modulation not in _MOCK_MODULATIONS:
            raise ValueError("модуляція: random, am, nfm, wfm, usb, lsb")
        current["modulation"] = modulation
    if "snr_db" in patch:
        try:
            snr = float(str(patch.get("snr_db")).replace(",", "."))
        except (TypeError, ValueError) as exc:
            raise ValueError("SNR: число 5..50 дБ") from exc
        if not (snr > 0) or snr != snr:
            raise ValueError("SNR: число 5..50 дБ")
        current["snr_db"] = round(max(5.0, min(50.0, snr)), 1)
    if "seed" in patch:
        try:
            seed = int(round(float(patch.get("seed") or 0)))
        except (TypeError, ValueError) as exc:
            raise ValueError("seed: ціле 0..999999") from exc
        current["seed"] = max(0, min(999_999, seed))
    if "subdirs" in patch:
        current["subdirs"] = _parse_bool(patch.get("subdirs"), True)
    current["hop"] = False
    save_receiver_settings({
        "mock_folder": current["folder"],
        "mock_stations": current["stations"],
        "mock_modulation": current["modulation"],
        "mock_snr_db": current["snr_db"],
        "mock_seed": current["seed"],
        "mock_subdirs": current["subdirs"],
        "mock_hop": current["hop"],
    })
    return current


def _parse_gain(raw) -> float | None:
    text = str(raw).strip().lower()
    if not text or text == "auto":
        return None
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return None


RTL_GAIN = _parse_gain(_get("SDRSCAN_RTL_GAIN", "rtl_gain"))


def save_gain(db: float | None) -> None:
    """Persist the RF gain chosen from the client into config.json."""
    try:
        data: dict = {}
        if CONFIG_PATH.exists():
            raw = json.loads(CONFIG_PATH.read_text("utf-8-sig"))
            if isinstance(raw, dict):
                data = raw
        data["rtl_gain"] = "auto" if db is None else round(float(db), 1)
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", "utf-8")
        os.replace(tmp, CONFIG_PATH)
    except Exception as exc:  # noqa: BLE001
        print(f"[config] cannot save RF gain to {CONFIG_PATH}: {exc}")


def _parse_bool(raw, default: bool) -> bool:
    text = str(raw).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return default


AUTO_RTL_TCP = _parse_bool(_get("SDRSCAN_AUTO_RTL", "auto_rtl_tcp"), True)
try:
    MULTI_OVERLAP_PERCENT = float(
        str(_get("SDRSCAN_MULTI_OVERLAP", "multi_overlap_percent") or 25).replace(",", ".")
    )
except (TypeError, ValueError):
    MULTI_OVERLAP_PERCENT = 25.0
MULTI_OVERLAP_PERCENT = max(0.0, min(50.0, MULTI_OVERLAP_PERCENT))
# Runtime changes (client selector / GUI) update this in-memory value too.
_config["multi_overlap_percent"] = MULTI_OVERLAP_PERCENT


def multi_overlap_fraction() -> float:
    """Overlap of the two inner slices for an even receiver count (0..0.5)."""
    try:
        raw = float(
            str(_config.get("multi_overlap_percent", DEFAULTS["multi_overlap_percent"]))
            .replace(",", ".")
        )
    except (TypeError, ValueError):
        raw = 25.0
    return max(0.0, min(50.0, raw)) / 100.0


NOISE_GATE = _parse_bool(_get("SDRSCAN_NOISE_GATE", "noise_gate"), True)
try:
    NOISE_FLATNESS = float(_get("SDRSCAN_NOISE_FLATNESS", "noise_flatness"))
except (TypeError, ValueError):
    NOISE_FLATNESS = 0.50
try:
    WIDEBAND_SCAN_CHANNELS = int(
        float(str(_get("SDRSCAN_WIDEBAND_SCAN_CHANNELS", "wideband_scan_channels") or 3))
    )
except (TypeError, ValueError):
    WIDEBAND_SCAN_CHANNELS = 3
WIDEBAND_SCAN_CHANNELS = max(0, min(32, WIDEBAND_SCAN_CHANNELS))
try:
    WIDEBAND_SCAN_DWELL_MS = int(
        float(str(_get("SDRSCAN_WIDEBAND_SCAN_DWELL_MS", "wideband_scan_dwell_ms") or 120))
    )
except (TypeError, ValueError):
    WIDEBAND_SCAN_DWELL_MS = 120
WIDEBAND_SCAN_DWELL_MS = max(50, min(10_000, WIDEBAND_SCAN_DWELL_MS))
WIDEBAND_PEAK_SCAN = _parse_bool(
    _get("SDRSCAN_WIDEBAND_PEAK_SCAN", "wideband_peak_scan"), True
)
try:
    WIDEBAND_PEAK_OBSERVE_MS = int(
        float(str(
            _get("SDRSCAN_WIDEBAND_PEAK_OBSERVE_MS", "wideband_peak_observe_ms")
            or 500
        ))
    )
except (TypeError, ValueError):
    WIDEBAND_PEAK_OBSERVE_MS = 500
WIDEBAND_PEAK_OBSERVE_MS = max(100, min(5000, WIDEBAND_PEAK_OBSERVE_MS))


def normalize_tile_percent(raw: object) -> float:
    """Wideband tile width in % of span: <5 (or invalid) = legacy auto (0)."""
    try:
        value = float(str(raw).replace(",", ".")) if isinstance(raw, str) else float(raw)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(value) or value < 5.0:
        return 0.0
    return round(min(100.0, value) * 10.0) / 10.0


WIDEBAND_TILE_PERCENT = normalize_tile_percent(
    _get("SDRSCAN_WIDEBAND_TILE_PERCENT", "wideband_tile_percent")
)
WIDEBAND_NEAREST_PEAK = _parse_bool(
    _get("SDRSCAN_WIDEBAND_NEAREST_PEAK", "wideband_nearest_peak"), False
)

# Digital voice decoder (DSD-FME) / trunking options.
DSD_TRUNKING = _parse_bool(_get("SDRSCAN_DSD_TRUNKING", "dsd_trunking"), True)
DSD_CHANNEL_MAP = str(_get("SDRSCAN_DSD_CHANNEL_MAP", "dsd_channel_map") or "").strip()
DSD_GROUP_LIST = str(_get("SDRSCAN_DSD_GROUP_LIST", "dsd_group_list") or "").strip()


_SPECTRUM_FPS_CHOICES = ("auto", "5", "10", "12", "15", "20", "30")


_CHANNEL_FILTER_WINDOWS = (
    "blackman-harris-4",
    "blackman-harris-7",
    "blackman",
    "hamming",
    "hann",
    "none",
)


def normalize_filter_window(raw) -> str:
    """Channel/IF FIR window name (SDR#-style presets)."""
    text = str(raw if raw is not None else "").strip().lower()
    text = text.replace("_", "-").replace(" ", "-")
    aliases = {
        "bh4": "blackman-harris-4",
        "blackmanharris4": "blackman-harris-4",
        "blackman-harris4": "blackman-harris-4",
        "blackman-harris-4": "blackman-harris-4",
        "bh7": "blackman-harris-7",
        "blackmanharris7": "blackman-harris-7",
        "blackman-harris7": "blackman-harris-7",
        "blackman-harris-7": "blackman-harris-7",
        "blackman": "blackman",
        "hamming": "hamming",
        "hann": "hann",
        "hanning": "hann",
        "hann-poisson": "hann",
        "rectangular": "none",
        "none": "none",
    }
    return aliases.get(text, "blackman-harris-4")


def normalize_filter_order(raw) -> int:
    """Channel FIR order (taps); 0 = auto (WFM 250, other modes 1000)."""
    text = str(raw if raw is not None else "").strip().lower()
    if text in ("", "auto", "0", "none"):
        return 0
    try:
        value = int(round(float(text.replace(",", "."))))
    except (TypeError, ValueError):
        return 0
    if value <= 0:
        return 0
    if value < 32 or value > 4096:
        return 0
    return value


def normalize_spectrum_fps(raw) -> str:
    """Waterfall frame-rate choice (stable presets; anything else -> auto)."""
    text = str(raw if raw is not None else "").strip().lower()
    if text in ("", "auto", "0", "none", "off"):
        return "auto"
    try:
        value = float(text.replace(",", "."))
    except (TypeError, ValueError):
        return "auto"
    if not (value > 0) or value != value:
        return "auto"
    choice = str(int(round(value)))
    return choice if choice in _SPECTRUM_FPS_CHOICES else "auto"


def _as_int(raw, default: int) -> int:
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return default


def receiver_settings() -> dict:
    """Saved shared receiver/waterfall settings, sanitised."""
    fft = _as_int(_config.get("spectrum_fft"), 1024)
    if fft < 128 or fft > 4096 or (fft & (fft - 1)) != 0:
        fft = 1024
    sample_rate = _as_int(_config.get("sample_rate"), 0)
    if sample_rate and not (240_000 <= sample_rate <= 64_000_000):
        sample_rate = 0
    raw_bw = _config.get("bandwidth_by_mode")
    bandwidths: dict[str, int] = {}
    if isinstance(raw_bw, dict):
        for key, value in raw_bw.items():
            hz = _as_int(value, 0)
            if isinstance(key, str) and key.strip() and 500 <= hz <= 250_000:
                bandwidths[key.strip().lower()] = hz
    avg = _as_int(_config.get("spectrum_avg"), 2)
    avg = max(1, min(12, avg))
    # v2 default is the raw PSD (flatten off) so the live panorama matches
    # saved IQ recordings; legacy configs without the marker are migrated.
    flatten_ver = _as_int(_config.get("spectrum_flatten_ver"), 0)
    flatten = flatten_ver >= 2 and _parse_bool(_config.get("spectrum_flatten", False), False)
    spectrum_fps = normalize_spectrum_fps(_config.get("spectrum_fps", "auto"))
    filter_window = normalize_filter_window(_config.get("channel_filter_window", "blackman-harris-4"))
    filter_order = normalize_filter_order(_config.get("channel_filter_order", 0))
    filter_audio = _parse_bool(_config.get("filter_audio", True), True)
    raw_roles = _config.get("device_roles")
    roles: dict[str, str] = {}
    if isinstance(raw_roles, dict):
        for key, value in raw_roles.items():
            role = str(value or "").strip().lower()
            if isinstance(key, str) and key.strip() and role in ("both", "spectrum", "scan", "uvd"):
                roles[key.strip()] = role
    raw_rates = _config.get("device_rates")
    rates: dict[str, int] = {}
    if isinstance(raw_rates, dict):
        for key, value in raw_rates.items():
            hz = _as_int(value, 0)
            if isinstance(key, str) and key.strip() and 240_000 <= hz <= 64_000_000:
                rates[key.strip()] = hz
    raw_gains = _config.get("device_gains")
    gains: dict[str, float | None] = {}
    if isinstance(raw_gains, dict):
        for key, value in raw_gains.items():
            if not isinstance(key, str) or not key.strip():
                continue
            if value is None or (
                isinstance(value, str)
                and value.strip().lower() in ("", "auto")
            ):
                gains[key.strip()] = None
                continue
            try:
                db = float(str(value).replace(",", "."))
            except (TypeError, ValueError):
                continue
            if db == db and 0.0 <= db <= 50.0:
                gains[key.strip()] = round(db, 1)
    raw_profiles = _config.get("device_gain_profiles")
    profiles: dict[str, dict] = {}
    if isinstance(raw_profiles, dict):
        for key, value in raw_profiles.items():
            if not isinstance(key, str) or not key.strip() or not isinstance(value, dict):
                continue
            entry: dict = {}
            lna = value.get("lna", value.get("lna_db"))
            vga = value.get("vga", value.get("vga_db"))
            amp = value.get("amp", value.get("amp_enabled"))
            try:
                if lna is not None:
                    lna_f = float(lna)
                    if lna_f == lna_f:
                        entry["lna"] = max(0.0, min(76.0, lna_f))
                if vga is not None:
                    vga_f = float(vga)
                    if vga_f == vga_f:
                        entry["vga"] = max(0.0, min(62.0, vga_f))
            except (TypeError, ValueError):
                pass
            if amp is not None:
                entry["amp"] = bool(amp)
            if entry:
                profiles[key.strip()] = entry
    raw_options = _config.get("device_options")
    options: dict[str, dict] = {}
    if isinstance(raw_options, dict):
        for key, value in raw_options.items():
            if not isinstance(key, str) or not key.strip() or not isinstance(value, dict):
                continue
            entry: dict = {}
            if "ppm" in value:
                try:
                    ppm = int(round(float(value["ppm"])))
                    if -1000 <= ppm <= 1000:
                        entry["ppm"] = ppm
                except (TypeError, ValueError):
                    pass
            for name in ("bias_tee", "offset_tuning", "digital_agc"):
                if name in value:
                    entry[name] = bool(value[name])
            if "antenna" in value:
                antenna = str(value.get("antenna") or "").strip()
                if antenna in ("TX/RX", "RX2"):
                    entry["antenna"] = antenna
            if "direct_sampling" in value:
                try:
                    ds = int(value["direct_sampling"])
                    if ds in (0, 1, 2):
                        entry["direct_sampling"] = ds
                except (TypeError, ValueError):
                    pass
            if "baseband_filter_hz" in value:
                raw_filter = value["baseband_filter_hz"]
                if raw_filter is None or (
                    isinstance(raw_filter, str)
                    and raw_filter.strip().lower() in ("", "auto", "0")
                ):
                    entry["baseband_filter_hz"] = None
                else:
                    try:
                        hz = int(round(float(raw_filter)))
                        if 100_000 <= hz <= 64_000_000:
                            entry["baseband_filter_hz"] = hz
                    except (TypeError, ValueError):
                        pass
            if "wire_format" in value:
                wire = str(value.get("wire_format") or "").strip().lower()
                if wire in ("sc16", "sc12", "sc8"):
                    entry["wire_format"] = wire
            for name, lo, hi in (("num_recv_frames", 1, 4096), ("recv_frame_size", 512, 32768)):
                if name in value:
                    raw_num = value[name]
                    if raw_num is None or (
                        isinstance(raw_num, str)
                        and raw_num.strip().lower() in ("", "auto", "0")
                    ):
                        entry[name] = None
                    else:
                        try:
                            num = int(round(float(raw_num)))
                            if lo <= num <= hi:
                                entry[name] = num
                        except (TypeError, ValueError):
                            pass
            if "master_clock_rate" in value:
                raw_mcr = value["master_clock_rate"]
                if raw_mcr is None or (
                    isinstance(raw_mcr, str)
                    and raw_mcr.strip().lower() in ("", "auto", "0")
                ):
                    entry["master_clock_rate"] = None
                else:
                    try:
                        mcr = int(round(float(raw_mcr)))
                        if 5_000_000 <= mcr <= 56_000_000:
                            entry["master_clock_rate"] = mcr
                    except (TypeError, ValueError):
                        pass
            for name, allowed in (
                ("clock_source", ("internal", "external")),
                ("time_source", ("internal", "external")),
            ):
                if name in value:
                    text = str(value.get(name) or "").strip().lower()
                    if text in allowed:
                        entry[name] = text
            if entry:
                options[key.strip()] = entry
    return {
        "fft": fft,
        "sample_rate": sample_rate,
        "bandwidth_by_mode": bandwidths,
        "avg": avg,
        "flatten": flatten,
        "spectrum_fps": spectrum_fps,
        "filter_window": filter_window,
        "filter_order": filter_order,
        "filter_audio": filter_audio,
        "device_roles": roles,
        "device_rates": rates,
        "device_gains": gains,
        "device_gain_profiles": profiles,
        "device_options": options,
    }


def save_receiver_settings(patch: dict) -> None:
    """Persist shared receiver/waterfall settings into config.json."""
    global NOISE_GATE
    if not patch:
        return
    try:
        data: dict = {}
        if CONFIG_PATH.exists():
            raw = json.loads(CONFIG_PATH.read_text("utf-8-sig"))
            if isinstance(raw, dict):
                data = raw
        data.update(patch)
        _config.update(patch)
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", "utf-8")
        os.replace(tmp, CONFIG_PATH)
    except Exception as exc:  # noqa: BLE001
        print(f"[config] cannot save receiver settings to {CONFIG_PATH}: {exc}")
    if "noise_gate" in patch:
        NOISE_GATE = _parse_bool(patch["noise_gate"], NOISE_GATE)


_record_filter_cache: dict | None = None


def record_filter() -> dict:
    """Current recording-filter settings (normalized, cached)."""
    global _record_filter_cache
    if _record_filter_cache is None:
        from .analysis import normalize_record_filter

        _record_filter_cache = normalize_record_filter(_config.get("record_filter"), None)
    return _record_filter_cache


def save_record_filter(patch: dict) -> dict:
    """Merge a partial recording-filter change, persist and return it."""
    global _record_filter_cache
    from .analysis import normalize_record_filter

    if not isinstance(patch, dict):
        raise ValueError("record_filter must be an object")
    merged = normalize_record_filter(patch, base=record_filter())
    save_receiver_settings({"record_filter": merged})
    _record_filter_cache = merged
    return merged


def record_filter_builtins() -> dict:
    from .analysis import builtin_record_filters

    return builtin_record_filters()


def record_filter_presets() -> dict[str, dict]:
    """User-saved custom presets (name -> filter)."""
    from .analysis import normalize_record_filter

    raw = _config.get("record_filter_presets")
    out: dict[str, dict] = {}
    if isinstance(raw, dict):
        for name, value in raw.items():
            key = str(name or "").strip()[:40]
            if key and isinstance(value, dict):
                out[key] = normalize_record_filter(value, None)
    return out


def save_record_filter_preset(name: str, patch: dict) -> dict[str, dict]:
    key = str(name or "").strip()[:40]
    if not key:
        raise ValueError("preset name is empty")
    from .analysis import normalize_record_filter

    presets = record_filter_presets()
    presets[key] = normalize_record_filter(patch, None)
    save_receiver_settings({"record_filter_presets": presets})
    return presets


def delete_record_filter_preset(name: str) -> dict[str, dict]:
    key = str(name or "").strip()[:40]
    presets = record_filter_presets()
    if key in presets:
        presets.pop(key, None)
        save_receiver_settings({"record_filter_presets": presets})
    return presets

_data_dir = _get("SDRSCAN_DATA", "data_dir")
DATA_DIR = (
    Path(_data_dir).expanduser().resolve()
    if str(_data_dir).strip()
    else (BASE_DIR / "data").resolve()
)
AUDIO_DIR = DATA_DIR / "audio"
DB_PATH = DATA_DIR / "sdrscan.sqlite3"
PROFILE_PATH = DATA_DIR / "profile.json"
STATE_PATH = Path(os.environ.get("SDRSCAN_STATE", BASE_DIR / "state.json")).expanduser()
LAST_TUNE_PATH = DATA_DIR / "last_tune.json"


def _resolve_iq_recordings_dir(raw) -> Path:
    text = str(raw or "").strip()
    if not text:
        return (DATA_DIR / "iq_recordings").resolve()
    path = Path(text).expanduser()
    if not path.is_absolute():
        path = DATA_DIR / path
    return path.resolve()


IQ_RECORDINGS_DIR = _resolve_iq_recordings_dir(
    _get("SDRSCAN_IQ_RECORDINGS_DIR", "iq_recordings_dir")
)


def save_iq_recordings_dir(value: str) -> Path:
    """Persist and apply the folder for IQ recordings at runtime."""
    global IQ_RECORDINGS_DIR
    text = str(value or "").strip()
    if len(text) > 500:
        raise ValueError("задовгий шлях до теки IQ-записів")
    path = _resolve_iq_recordings_dir(text)
    path.mkdir(parents=True, exist_ok=True)
    save_receiver_settings({"iq_recordings_dir": text})
    IQ_RECORDINGS_DIR = path
    return path


def save_last_tune(lo: int, offset: float, mode: str) -> None:
    """Remember the last manual tuning so a restart resumes it."""
    try:
        LAST_TUNE_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {"lo": int(lo), "offset": float(offset), "mode": str(mode)}
        tmp = LAST_TUNE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), "utf-8")
        os.replace(tmp, LAST_TUNE_PATH)
    except Exception as exc:  # noqa: BLE001
        print(f"[config] cannot save last tune to {LAST_TUNE_PATH}: {exc}")


# Fresh-install default tune (103.9 MHz WFM, centre).  Replaced by the saved
# data/last_tune.json on the first tune; clear_last_tune() writes a zero marker
# so "Scan" after a restart does not jump back to this frequency.
DEFAULT_LAST_TUNE = {"lo": 103_900_000, "offset": 0.0, "mode": "wfm"}


def load_last_tune() -> dict | None:
    try:
        if not LAST_TUNE_PATH.exists():
            return dict(DEFAULT_LAST_TUNE)
        raw = json.loads(LAST_TUNE_PATH.read_text("utf-8"))
        if not isinstance(raw, dict):
            return None
        try:
            if int(raw.get("lo", 0) or 0) <= 0:
                return None
        except (TypeError, ValueError):
            return None
        return raw
    except Exception:  # noqa: BLE001
        return dict(DEFAULT_LAST_TUNE)


def clear_last_tune() -> None:
    try:
        LAST_TUNE_PATH.parent.mkdir(parents=True, exist_ok=True)
        LAST_TUNE_PATH.write_text('{"lo": 0, "offset": 0.0, "mode": "wfm"}', "utf-8")
    except Exception:  # noqa: BLE001
        pass

AUDIO_SR = 16000
AUDIO_CODEC = "pcm_s16le"
MAX_RECORD_SECONDS = int(_get("SDRSCAN_MAX_RECORD_SECONDS", "max_record_seconds"))
RETENTION_HOURS = int(_get("SDRSCAN_RETENTION_HOURS", "retention_hours"))
PURGE_INTERVAL_SECONDS = int(os.environ.get("SDRSCAN_PURGE_INTERVAL", "3600"))


def lan_address() -> str | None:
    """Best-effort LAN IPv4 so the startup log can show a usable address."""
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
        finally:
            sock.close()
    except Exception:  # noqa: BLE001
        return None
