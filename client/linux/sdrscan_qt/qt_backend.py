# SPDX-License-Identifier: GPL-3.0-or-later
"""Toolkit-independent backend helpers for the SDR Scan Qt client.

Ported from the GTK client; keeps the same WebSocket/REST protocol and local
recording index format.  Only audio playback helpers use QtMultimedia.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import struct
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import websockets

APP_ID = "org.sdrscan.Client.Qt"
APP_VERSION = "0.2.7"
UPDATE_REPO = "freebsdmax/SDRScan"
UPDATE_ASSET = "sdrscan-client-linux-qt.tar.gz"
UPDATE_WINDOWS_ASSET = "SDRScan-Client-Setup.exe"
UPDATE_CHANNELS = ("stable", "beta")
UPDATE_CHANNEL_LABELS = {
    "stable": "Стабільний реліз",
    "beta": "Бета (пререліз)",
}

DATA_DIR = Path(os.environ.get("SDRSCAN_CLIENT_DATA", Path.home() / ".local/share/sdrscan"))
REC_DIR = DATA_DIR / "recordings"
CONFIG_DIR = Path(os.environ.get("SDRSCAN_CLIENT_CONFIG", Path.home() / ".config/sdrscan"))
CLIENT_CONFIG = CONFIG_DIR / "client.json"

ACCENT = "#39d98a"
MUTED = "#8b98a5"

WF_W = 240
WF_H = 160
SPEC_MODES = ["nfm", "am", "usb", "lsb", "wfm", "p25", "dmr", "nxdn", "nxdn96"]
FFT_OPTIONS = [256, 512, 1024, 2048]
AVG_OPTIONS = [1, 2, 3, 4, 6, 8, 10, 12]
SPECTRUM_FPS_CHOICES = ["Авто", "5", "10", "12", "15", "20", "30"]
FILTER_WINDOW_CHOICES = [
    ("blackman-harris-4", "Blackman-Harris 4"),
    ("blackman-harris-7", "Blackman-Harris 7"),
    ("blackman", "Blackman"),
    ("hamming", "Hamming"),
    ("hann", "Hann"),
    ("none", "Без вікна"),
]
FILTER_ORDER_CHOICES = [(0, "Авто"), (250, "250"), (500, "500"), (1000, "1000"), (2000, "2000")]
DEFAULT_BANDWIDTH_KHZ = {
    "nfm": 12.5, "am": 9.0, "usb": 3.0, "lsb": 3.0, "wfm": 200.0,
    "p25": 12.5, "dmr": 12.5, "nxdn": 8.0, "nxdn96": 12.5,
}
SPECTRUM_SLICE_COLORS = [
    (0.224, 0.851, 0.541), (0.486, 0.769, 1.000), (1.000, 0.690, 0.125),
    (0.780, 0.573, 0.918), (1.000, 0.420, 0.616), (0.302, 0.816, 0.882),
    (1.000, 0.820, 0.400), (0.949, 0.427, 0.427),
]
RECORD_FILTER_DEFAULTS = {
    "voice_enabled": True, "voice_std_db": 3.2, "voice_jitter_db": 1.8,
    "voice_window_ms": 320, "weak_enabled": True, "weak_min_corr": 0.10,
    "weak_min_share": 0.50, "weak_window_ms": 760, "weak_max_peak": 0.30,
    "weak_min_std_db": 1.2, "weak_wait_ms": 1300, "weak_min_level_dbfs": 0.0,
    "tone_enabled": True, "tone_purity": 0.94, "tone_flatness": 0.025,
    "confirm_percent": 33,
}


def parse_version(text: str) -> list[int]:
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


def is_beta_version(text: str) -> bool:
    raw = str(text or "").strip().lstrip("vV")
    return bool(raw) and any(ch.isalpha() for ch in raw)


def channel_for_version(text: str) -> str:
    return "beta" if is_beta_version(text) else "stable"


def _shorten_notes(text, limit: int = 1400) -> str:
    notes = str(text or "").replace("\r\n", "\n").strip()
    if len(notes) > limit:
        notes = notes[:limit].rstrip() + "…"
    return notes


def _github_releases_url() -> str:
    return (
        os.environ.get("SDRSCAN_UPDATE_API_URL", "").strip()
        or f"https://api.github.com/repos/{UPDATE_REPO}/releases?per_page=30"
    )


def fetch_releases(timeout: float = 8.0) -> list[dict]:
    request = urllib.request.Request(
        _github_releases_url(),
        headers={"User-Agent": "SDR-Scan-Updater", "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, list):
        raise ValueError("invalid GitHub releases response")
    return [item for item in data if isinstance(item, dict)]


def _release_asset(release: dict, asset_name: str) -> dict:
    for asset in release.get("assets") or []:
        if isinstance(asset, dict) and str(asset.get("name") or "").lower() == asset_name.lower():
            return asset
    return {}


def select_release_channel(
    releases: list[dict],
    channel: str,
    current_version: str,
    asset_name: str,
) -> dict:
    """Pick the newest release of *channel* for *asset_name*.

    ``stable`` skips prereleases and tags with a beta letter suffix; ``beta``
    considers every non-draft release and therefore includes stable ones too.
    """
    if channel not in UPDATE_CHANNELS:
        raise ValueError(f"unknown update channel: {channel!r}")
    candidates: list[dict] = []
    for release in releases:
        if release.get("draft"):
            continue
        version = str(release.get("tag_name") or "").strip().lstrip("vV")
        if not version:
            continue
        beta = bool(release.get("prerelease")) or is_beta_version(version)
        if channel == "stable" and beta:
            continue
        candidates.append(release)
    if not candidates:
        return {
            "channel": channel,
            "available": False,
            "reinstall": False,
            "reason": "no_releases",
            "version": None,
        }
    best = candidates[0]
    for release in candidates[1:]:
        best_version = str(best.get("tag_name") or "").strip().lstrip("vV")
        version = str(release.get("tag_name") or "").strip().lstrip("vV")
        if parse_version(version) > parse_version(best_version):
            best = release
    version = str(best.get("tag_name") or "").strip().lstrip("vV")
    page = str(best.get("html_url") or "")
    asset = _release_asset(best, asset_name)
    download = str(asset.get("browser_download_url") or "")
    checksum_asset = _release_asset(best, "SHA256-distrib.txt")
    info = {
        "channel": channel,
        "available": False,
        "version": version,
        "tag": str(best.get("tag_name") or ""),
        "prerelease": bool(best.get("prerelease")) or is_beta_version(version),
        "page": page,
        "published_at": str(best.get("published_at") or ""),
        "notes": _shorten_notes(best.get("body")),
        "asset_name": asset_name,
        "download": download,
        "asset_size": int(asset.get("size") or 0),
        "checksum_url": str(checksum_asset.get("browser_download_url") or ""),
        "reason": "",
        "reinstall": False,
    }
    pv, pc = parse_version(version), parse_version(current_version)
    if pv < pc:
        info["reason"] = "up_to_date"
    elif pv == pc:
        # Same version as the installed client: allow reinstalling it on top
        # when the release has the asset.
        info["reason"] = "up_to_date"
        info["reinstall"] = bool(download)
    elif not download:
        info["reason"] = "no_asset"
    else:
        info["available"] = True
    return info


def check_updates(
    asset_name: str = UPDATE_ASSET,
    current_version: str = APP_VERSION,
    timeout: float = 8.0,
) -> dict:
    """Return both channels (stable/beta) for the client release feed."""
    releases = fetch_releases(timeout=timeout)
    return {
        "current": current_version,
        "asset": asset_name,
        "channels": {
            channel: select_release_channel(releases, channel, current_version, asset_name)
            for channel in UPDATE_CHANNELS
        },
    }


def check_for_update(
    asset_name: str = UPDATE_ASSET,
    channel: str | None = None,
) -> dict | None:
    """Auto-check helper: newest release for the current update channel."""
    try:
        info = check_updates(asset_name=asset_name)
    except Exception:
        return None
    channel = channel or channel_for_version(APP_VERSION)
    entry = info["channels"].get(channel) or {}
    if not entry.get("available"):
        return None
    return {
        "version": entry.get("version", ""),
        "page": entry.get("page", ""),
        "download": entry.get("download", ""),
        "notes": entry.get("notes", ""),
        "channel": channel,
    }


class UpdateApiError(RuntimeError):
    """Friendly error raised by the server-update HTTP helpers."""


def _update_api_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict | None = None,
    timeout: float = 8.0,
) -> dict:
    data = None
    headers = {"User-Agent": "SDR-Scan-Client-Updater", "Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            raw = exc.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                detail = str(parsed.get("detail") or "")
            else:
                detail = raw.strip()
        except Exception:
            pass
        if exc.code == 404:
            raise UpdateApiError(
                "Сервер не підтримує віддалене оновлення (потрібна новіша версія сервера)"
            ) from exc
        raise UpdateApiError(detail or f"Сервер відповів HTTP {exc.code}") from exc
    except Exception as exc:
        raise UpdateApiError(f"Немає зв'язку із сервером: {exc}") from exc
    try:
        parsed = json.loads(body)
    except Exception as exc:
        raise UpdateApiError("Сервер повернув некоректну відповідь") from exc
    if not isinstance(parsed, dict):
        raise UpdateApiError("Сервер повернув некоректну відповідь")
    return parsed


def fetch_server_update_info(base_url: str, timeout: float = 8.0) -> dict:
    base = (base_url or "").rstrip("/")
    if not base:
        raise UpdateApiError("Немає підключення до сервера")
    return _update_api_json(f"{base}/api/update/check", timeout=timeout)


def start_server_update(
    base_url: str,
    channel: str,
    version: str | None = None,
    timeout: float = 12.0,
) -> dict:
    base = (base_url or "").rstrip("/")
    if not base:
        raise UpdateApiError("Немає підключення до сервера")
    payload: dict = {"channel": channel}
    if version:
        payload["version"] = version
    return _update_api_json(
        f"{base}/api/update/start", method="POST", payload=payload, timeout=timeout
    )


def get_server_update_status(base_url: str, timeout: float = 4.0) -> dict:
    base = (base_url or "").rstrip("/")
    if not base:
        raise UpdateApiError("Немає підключення до сервера")
    return _update_api_json(f"{base}/api/update/status", timeout=timeout)


def fetch_server_health(base_url: str, timeout: float = 3.0) -> dict | None:
    base = (base_url or "").rstrip("/")
    if not base:
        return None
    try:
        with urllib.request.urlopen(f"{base}/api/health", timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def load_client_settings() -> dict:
    try:
        data = json.loads(CLIENT_CONFIG.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_client_settings(data: dict) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        CLIENT_CONFIG.write_text(json.dumps(data, indent=2), "utf-8")
    except Exception:
        pass


def normalize_filter_window(raw) -> str:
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


def normalize_filter_order(raw) -> int:
    try:
        value = int(float(str(raw).replace(",", ".")))
    except (TypeError, ValueError):
        return 0
    return value if value == 0 or 32 <= value <= 4096 else 0


def normalize_spectrum_fps(raw) -> str:
    text = str(raw or "").strip().lower()
    if text in ("", "auto", "0", "none", "off"):
        return "auto"
    try:
        value = float(text.replace(",", "."))
    except ValueError:
        return "auto"
    if value <= 0 or value != value or value in (float("inf"), float("-inf")):
        return "auto"
    choice = str(int(round(value)))
    return choice if choice in ("5", "10", "12", "15", "20", "30") else "auto"


def normalize_wideband_tile_percent(raw) -> float:
    value = float(str(raw).strip().replace(",", "."))
    if value != value or value < 0 or value > 100 or value in (float("inf"), float("-inf")):
        raise ValueError("tile percent")
    if value < 5:
        return 0.0
    return float(round(value, 1))


def when_text(iso: str) -> str:
    try:
        return (
            datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
            .astimezone()
            .strftime("%d.%m.%Y %H:%M:%S")
        )
    except Exception:
        return str(iso or "")


def display_recording(rec: dict, suffix: str = "") -> str:
    mhz = f"{rec.get('freq', 0) / 1e6:.4f} MHz"
    name = rec.get("name")
    label = f"{name} ({mhz})" if name else mhz
    duration = rec.get("duration_ms", 0)
    dur = f"{duration / 1000:.1f}s" if duration else "запис…"
    return (
        f"{when_text(rec.get('started_at', ''))}   {label}   "
        f"{str(rec.get('mode', '')).upper()}   {dur}{suffix}"
    )


class WavWriter:
    """Streaming 16-bit mono WAV writer (16 kHz recordings)."""

    def __init__(self, path: Path, sample_rate: int = 16000) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.sample_rate = sample_rate
        self.file = open(path, "wb")
        self.file.write(b"\x00" * 44)
        self.data_bytes = 0

    def write(self, pcm: bytes) -> None:
        if not pcm:
            return
        self.file.write(pcm)
        self.data_bytes += len(pcm)

    def close(self) -> int:
        try:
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
        finally:
            self.file.close()
        return self.data_bytes


class LocalStore:
    """Local WAV recordings + JSON index (same format as GTK/Windows clients)."""

    def __init__(self, index_path: Path, directory: Path) -> None:
        self.index_path = Path(index_path)
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.items: list[dict] = []
        self._load()

    def change_directory(self, directory: Path) -> None:
        self.dir = Path(directory)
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
                datetime.fromisoformat(str(started_at).replace("Z", "+00:00"))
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
                known = {str(Path(i["path"]).resolve()) for i in self.items if i.get("path")}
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
            data = json.loads(self.index_path.read_text("utf-8"))
            if isinstance(data, list):
                self.items = [i for i in data if isinstance(i, dict)]
        except Exception:
            self.items = []

    def _save(self) -> None:
        try:
            self.index_path.parent.mkdir(parents=True, exist_ok=True)
            self.index_path.write_text(json.dumps(self.items, indent=2), "utf-8")
        except Exception:
            pass


class Backend:
    """Background asyncio WebSocket/REST client (same protocol as GTK client)."""

    RECONNECT_DELAY = 5.0
    CONNECT_TIMEOUT = 5.0
    KEEPALIVE_INTERVAL = 10.0
    KEEPALIVE_TIMEOUT = 5.0

    def __init__(self, dispatch) -> None:
        self.dispatch = dispatch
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
        threading.Thread(target=self._run, args=(generation, normalized), daemon=True).start()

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
                    max_size=None,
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
# Qt audio playback helpers
# ---------------------------------------------------------------------------
def _audio_available() -> bool:
    try:
        from PySide6 import QtMultimedia  # noqa: F401
        return True
    except Exception:
        return False


class QtStreamPlayer:
    """Live PCM16 mono 16 kHz player using QAudioSink push mode."""

    SAMPLE_RATE = 16000

    def __init__(self) -> None:
        self._sink = None
        self._io = None
        self.volume = 1.0
        self._lock = threading.Lock()

    @property
    def playing(self) -> bool:
        return self._sink is not None

    def _ensure(self) -> bool:
        if self._sink is not None:
            return True
        try:
            from PySide6.QtCore import QByteArray
            from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices
        except Exception:
            return False
        fmt = QAudioFormat()
        fmt.setSampleRate(self.SAMPLE_RATE)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        device = QMediaDevices.defaultAudioOutput()
        if device is None or device.isNull():
            return False
        try:
            self._sink = QAudioSink(device, fmt)
            self._sink.setBufferSize(32000 * 2)
            self._sink.setVolume(max(0.0, min(1.0, float(self.volume))))
            self._io = self._sink.start()
            if self._io is None:
                self._sink = None
                return False
            # ~120 ms silence cushion against network/decoder jitter
            self._io.write(QByteArray(bytes(3840)))
            return True
        except Exception:
            self._sink = None
            self._io = None
            return False

    def push(self, pcm: bytes) -> None:
        if not pcm:
            return
        with self._lock:
            if not self._ensure():
                return
            try:
                # Keep the sink queue bounded (drop oldest-ish excess is not
                # easy with QIODevice; just stop writing when far ahead).
                if self._sink is not None and self._sink.bytesFree() < len(pcm):
                    return
                self._io.write(pcm)
            except Exception:
                pass

    def set_volume(self, value: float) -> None:
        self.volume = max(0.0, min(1.0, float(value)))
        if self._sink is not None:
            try:
                self._sink.setVolume(self.volume)
            except Exception:
                pass

    def stop(self) -> None:
        with self._lock:
            if self._sink is not None:
                try:
                    self._sink.stop()
                    self._sink.deleteLater()
                except Exception:
                    pass
            self._sink = None
            self._io = None

    def shutdown(self) -> None:
        self.stop()


class QtFilePlayer:
    """WAV file playback using QMediaPlayer (play/pause/seek/volume/EOS)."""

    def __init__(self) -> None:
        self._player = None
        self._output = None
        self.volume = 1.0
        self.eos = False
        self._source: str = ""

    @property
    def playing(self) -> bool:
        return self._player is not None

    def _ensure(self) -> bool:
        if self._player is not None:
            return True
        try:
            from PySide6.QtCore import QUrl
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
        except Exception:
            return False
        try:
            self._output = QAudioOutput()
            self._output.setVolume(max(0.0, min(1.0, float(self.volume))))
            self._player = QMediaPlayer()
            self._player.setAudioOutput(self._output)
            self._player.mediaStatusChanged.connect(self._on_status)
            return True
        except Exception:
            self._player = None
            self._output = None
            return False

    def _on_status(self, status) -> None:
        try:
            from PySide6.QtMultimedia import QMediaPlayer
            if status in (
                QMediaPlayer.MediaStatus.EndOfMedia,
                QMediaPlayer.MediaStatus.InvalidMedia,
            ):
                self.eos = True
        except Exception:
            pass

    def play(self, path: str, start: float = 0.0) -> None:
        self.stop()
        if not self._ensure():
            raise RuntimeError("QtMultimedia недоступний")
        from PySide6.QtCore import QUrl
        self._source = str(path)
        self._player.setSource(QUrl.fromLocalFile(self._source))
        self._player.setPosition(int(max(0.0, start) * 1000))
        self.eos = False
        self._player.play()

    def seek(self, seconds: float) -> None:
        if self._player is not None:
            try:
                self._player.setPosition(int(max(0.0, float(seconds)) * 1000))
            except Exception:
                pass

    def pause(self) -> None:
        if self._player is not None:
            self._player.pause()

    def resume(self) -> None:
        if self._player is not None:
            self._player.play()

    def set_volume(self, value: float) -> None:
        self.volume = max(0.0, min(1.0, float(value)))
        if self._output is not None:
            try:
                self._output.setVolume(self.volume)
            except Exception:
                pass

    def poll_eos(self) -> bool:
        return self.eos

    def position(self) -> float | None:
        if self._player is None:
            return None
        try:
            return max(0.0, float(self._player.position()) / 1000.0)
        except Exception:
            return None

    def stop(self) -> None:
        if self._player is not None:
            try:
                from PySide6.QtCore import QUrl
                self._player.stop()
                self._player.setSource(QUrl())
            except Exception:
                pass
        self.eos = False


def make_live_player():
    return QtStreamPlayer()


def make_file_player():
    return QtFilePlayer()
