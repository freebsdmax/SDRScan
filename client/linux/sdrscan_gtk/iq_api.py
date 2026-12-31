# SPDX-License-Identifier: GPL-3.0-or-later
"""Blocking REST client for the SDR Scan IQ endpoints (no GTK imports).

The GTK client calls these methods from worker threads; the server core
already exposes every endpoint (server/core/app/main.py).
"""
from __future__ import annotations

import contextlib
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path


class IqApiError(Exception):
    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


def normalize_base_url(url: str) -> str:
    text = (url or "").strip()
    if text and not text.startswith(("http://", "https://")):
        text = "http://" + text
    return text.rstrip("/")


def default_iq_download_dir() -> Path:
    """Local client folder for explicitly synced (downloaded) IQ recordings."""
    raw = str(os.environ.get("XDG_DATA_HOME", "") or "").strip()
    base = Path(raw).expanduser() if raw else (Path.home() / ".local" / "share")
    target = base / "SdrScan" / "iq"
    target.mkdir(parents=True, exist_ok=True)
    return target


def _format_time(seconds: float) -> str:
    try:
        seconds = max(0.0, float(seconds))
    except (TypeError, ValueError):
        seconds = 0.0
    minutes = int(seconds) // 60
    return f"{minutes}:{seconds - minutes * 60:04.1f}"


def _format_freq_range(center: float, rate: float) -> str:
    if center > 0 and rate > 0:
        low = max(0.0, center - rate / 2.0) / 1e6
        high = (center + rate / 2.0) / 1e6
        return f"{low:.4f}–{high:.4f} МГц"
    if center > 0:
        return f"{center / 1e6:.4f} МГц"
    return "0 МГц"


def format_iq_recording(rec: dict) -> str:
    """Single-line label for an IQ recording (matches the Windows client)."""
    when = str(rec.get("name") or "")
    created = str(rec.get("created_at") or "")
    if created:
        try:
            parsed = datetime.fromisoformat(created.replace("Z", "+00:00"))
            when = parsed.astimezone().strftime("%d.%m %H:%M")
        except ValueError:
            pass
    try:
        center = float(rec.get("center_freq") or 0.0)
        rate = float(rec.get("sample_rate") or 0.0)
        duration = float(rec.get("duration_s") or 0.0)
        size = float(rec.get("size_bytes") or 0.0)
    except (TypeError, ValueError):
        center = rate = duration = size = 0.0
    freq = _format_freq_range(center, rate)
    if rate >= 1_000_000:
        rate_text = f"{rate / 1e6:.2f} МГц/с"
    else:
        rate_text = f"{rate / 1000.0:.1f} кГц/с"
    return f"{when} · {freq} · {rate_text} · {_format_time(duration)} · {size / 1e6:.1f} МБ"


def format_iq_scan_signal(sig: dict, center_freq: float) -> str:
    try:
        offset = float(sig.get("offset_hz") or 0.0)
        db = float(sig.get("db") or 0.0)
        bw_khz = float(sig.get("bandwidth_hz") or 0.0) / 1000.0
        freq_hz = sig.get("freq_hz")
    except (TypeError, ValueError):
        offset, db, bw_khz, freq_hz = 0.0, 0.0, 0.0, None
    if center_freq > 0 and freq_hz is not None:
        freq_text = f"{float(freq_hz) / 1e6:.4f} МГц"
    else:
        freq_text = f"{offset / 1000.0:+.1f} кГц"
    return f"{freq_text}  +{db:.1f} дБ  ~{bw_khz:.1f} кГц"


def format_iq_device(dev: dict) -> str:
    """Human label for a receiver offered by /api/iq/record/devices."""
    name = str(dev.get("name") or dev.get("id") or "SDR")
    driver = str(dev.get("driver") or "")
    try:
        rate = float(dev.get("sample_rate") or 0.0)
        center = float(dev.get("center_hz") or 0.0)
    except (TypeError, ValueError):
        rate = center = 0.0
    if rate >= 1_000_000:
        rate_text = f"{rate / 1e6:.3g} MS/s"
    elif rate > 0:
        rate_text = f"{rate / 1000.0:.1f} кГц"
    else:
        rate_text = "?"
    center_text = _format_freq_range(center, rate) if center > 0 else "центр ?"
    parts = [name]
    if driver:
        parts.append(driver)
    parts.append(rate_text)
    parts.append(center_text)
    return " · ".join(parts)


class IqApi:
    def __init__(self, base_url: str) -> None:
        self.base_url = normalize_base_url(base_url)

    # -- low level ------------------------------------------------------
    def _error_message(self, body: bytes, status: int) -> str:
        detail = ""
        try:
            data = json.loads(body.decode("utf-8", "replace"))
            if isinstance(data, dict) and data.get("detail") is not None:
                detail = str(data["detail"])
        except Exception:  # noqa: BLE001
            detail = body.decode("utf-8", "replace").strip()
        if not detail:
            detail = "невідома помилка"
        return f"Помилка {status}: {detail}"

    def _open(
        self,
        method: str,
        path: str,
        params: dict | None = None,
        data=None,
        headers: dict | None = None,
        timeout: float = 20.0,
    ) -> bytes:
        url = self.base_url + path
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            url += "?" + urllib.parse.urlencode(clean)
        request = urllib.request.Request(url, data=data, method=method)
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read()
            except Exception:  # noqa: BLE001
                body = b""
            raise IqApiError(self._error_message(body, exc.code), exc.code) from None
        except urllib.error.URLError as exc:
            raise IqApiError(f"Немає зв'язку з сервером: {exc.reason}") from None
        except TimeoutError:
            raise IqApiError("Сервер не відповів вчасно") from None

    def _json(self, method: str, path: str, params: dict | None = None, timeout: float = 20.0):
        raw = self._open(method, path, params=params, timeout=timeout)
        if not raw:
            return None
        return json.loads(raw.decode("utf-8"))

    def _post(self, path: str, params: dict | None = None, timeout: float = 20.0):
        return self._json("POST", path, params=params, timeout=timeout)

    def _delete(self, path: str, timeout: float = 20.0):
        return self._json("DELETE", path, timeout=timeout)

    # -- saved IQ recordings -------------------------------------------
    def list_recordings(self) -> list[dict]:
        data = self._json("GET", "/api/iq/recordings")
        return data if isinstance(data, list) else []

    def record_status(self) -> dict:
        data = self._json("GET", "/api/iq/record/status")
        return data if isinstance(data, dict) else {}

    def record_devices(self) -> list[dict]:
        data = self._json("GET", "/api/iq/record/devices")
        if isinstance(data, dict):
            items = data.get("devices")
        else:
            items = data
        return [item for item in (items or []) if isinstance(item, dict)]

    def start_record(
        self,
        seconds: float | None = None,
        device_id: str | None = None,
        device_ids: list[str] | None = None,
    ) -> dict:
        params: dict = {}
        if seconds is not None:
            params["seconds"] = seconds
        ids = [str(item).strip() for item in (device_ids or []) if str(item).strip()]
        if len(ids) == 1:
            params["device_id"] = ids[0]
        elif len(ids) > 1:
            params["device_ids"] = ",".join(ids)
        elif device_id:
            params["device_id"] = device_id
        data = self._post("/api/iq/record/start", params=params or None)
        return data if isinstance(data, dict) else {}

    def stop_record(self) -> dict:
        data = self._post("/api/iq/record/stop")
        return data if isinstance(data, dict) else {}

    def open_recording(self, rec_id: str) -> dict:
        data = self._post(f"/api/iq/recordings/{urllib.parse.quote(rec_id, safe='')}/open")
        if not isinstance(data, dict):
            raise IqApiError("Сервер не повернув iq_id")
        return data

    def delete_recording(self, rec_id: str) -> dict:
        return self._delete(f"/api/iq/recordings/{urllib.parse.quote(rec_id, safe='')}") or {}

    def download_recording(self, rec_id: str, dest_path: str | Path,
                           timeout: float = 3600.0) -> int:
        """Stream one server IQ recording into ``dest_path`` (atomic .part -> file)."""
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        url = (self.base_url + "/api/iq/recordings/"
               + urllib.parse.quote(rec_id, safe="") + "/file")
        request = urllib.request.Request(url, method="GET")
        total = 0
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                with tmp.open("wb") as fh:
                    while True:
                        chunk = response.read(256 * 1024)
                        if not chunk:
                            break
                        fh.write(chunk)
                        total += len(chunk)
            tmp.replace(dest)
            return total
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read()
            except Exception:  # noqa: BLE001
                body = b""
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise IqApiError(self._error_message(body, exc.code), exc.code) from None
        except urllib.error.URLError as exc:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise IqApiError(f"немає з'єднання з сервером: {exc.reason}") from None
        except TimeoutError:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise IqApiError("сервер не відповідає вчасно") from None
        except Exception:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise

    def recordings_dir(self) -> dict:
        data = self._json("GET", "/api/iq/recordings_dir")
        return data if isinstance(data, dict) else {"path": "", "custom": False}

    def set_recordings_dir(self, path: str) -> dict:
        data = self._post("/api/iq/recordings_dir", params={"path": path})
        return data if isinstance(data, dict) else {"path": path}

    # -- IQ sessions ----------------------------------------------------
    def close_session(self, iq_id: str) -> dict:
        return self._delete(f"/api/iq/{urllib.parse.quote(iq_id, safe='')}") or {}

    def upload(
        self,
        path: str | Path,
        format: str = "auto",
        sample_rate: float = 2_400_000,
        center_freq: float = 0.0,
        timeout: float = 900.0,
    ) -> dict:
        file_path = Path(path)
        query = urllib.parse.urlencode(
            {
                "name": file_path.name,
                "format": format or "auto",
                "sample_rate": int(round(sample_rate)),
                "center_freq": f"{float(center_freq):.3f}",
            }
        )
        size = file_path.stat().st_size
        with file_path.open("rb") as handle:
            raw = self._open(
                "POST",
                "/api/iq/open?" + query,
                data=handle,
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(size),
                },
                timeout=timeout,
            )
        data = json.loads(raw.decode("utf-8")) if raw else {}
        if not isinstance(data, dict) or not data.get("iq_id"):
            raise IqApiError("Сервер не повернув iq_id")
        return data

    def spectrum(
        self,
        iq_id: str,
        time_s: float = 0.0,
        fft: int = 1024,
        avg: int = 8,
        flatten: bool = False,
        timeout: float = 30.0,
    ) -> dict:
        data = self._json(
            "GET",
            f"/api/iq/{urllib.parse.quote(iq_id, safe='')}/spectrum",
            params={
                "time": f"{float(time_s):.3f}",
                "fft": int(fft),
                "avg": int(avg),
                "flatten": "true" if flatten else "false",
            },
            timeout=timeout,
        )
        return data if isinstance(data, dict) else {}

    def waterfall(
        self,
        iq_id: str,
        rows: int = 192,
        fft: int = 1024,
        avg: int = 8,
        flatten: bool = False,
        timeout: float = 60.0,
    ) -> dict:
        data = self._json(
            "GET",
            f"/api/iq/{urllib.parse.quote(iq_id, safe='')}/waterfall",
            params={
                "rows": int(rows),
                "fft": int(fft),
                "avg": int(avg),
                "flatten": "true" if flatten else "false",
            },
            timeout=timeout,
        )
        return data if isinstance(data, dict) else {}

    def audio(
        self,
        iq_id: str,
        start: float,
        duration: float,
        offset: float,
        mode: str,
        bw_hz: float,
        timeout: float = 30.0,
    ) -> bytes:
        return self._open(
            "GET",
            f"/api/iq/{urllib.parse.quote(iq_id, safe='')}/audio",
            params={
                "start": f"{float(start):.4f}",
                "duration": f"{float(duration):.4f}",
                "offset": f"{float(offset):.2f}",
                "mode": mode,
                "bw": f"{float(bw_hz):.2f}",
            },
            timeout=timeout,
        )

    def scan(
        self,
        iq_id: str,
        fft: int = 4096,
        threshold_db: float = 10.0,
        timeout: float = 60.0,
    ) -> dict:
        data = self._json(
            "GET",
            f"/api/iq/{urllib.parse.quote(iq_id, safe='')}/scan",
            params={"fft": int(fft), "threshold_db": f"{float(threshold_db):.1f}"},
            timeout=timeout,
        )
        return data if isinstance(data, dict) else {}


__all__ = [
    "IqApi",
    "IqApiError",
    "default_iq_download_dir",
    "format_iq_recording",
    "format_iq_scan_signal",
    "normalize_base_url",
]
