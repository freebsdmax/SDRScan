# SPDX-License-Identifier: GPL-3.0-or-later
"""Blocking REST client for the SDR Scan IQ endpoints (no GTK imports).

The GTK client calls these methods from worker threads; the server core
already exposes every endpoint (server/core/app/main.py).
"""
from __future__ import annotations

import contextlib
import json
import os
import re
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


def default_iq_download_dir(directory: str | None = None) -> Path:
    """Local client folder for synced/analyzed IQ recordings."""
    raw_dir = str(directory or "").strip()
    if raw_dir:
        target = Path(raw_dir).expanduser()
    else:
        raw = str(os.environ.get("XDG_DATA_HOME", "") or "").strip()
        base = Path(raw).expanduser() if raw else (Path.home() / ".local" / "share")
        target = base / "SdrScan" / "iq"
    target.mkdir(parents=True, exist_ok=True)
    return target


def _safe_file_name(name: str, fallback: str = "recording.cu8") -> str:
    leaf = str(name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    leaf = re.sub(r"[^A-Za-z0-9._-]", "_", leaf)
    return leaf or fallback


def iq_location_label(rec: dict) -> str:
    on_server = bool(rec.get("on_server"))
    on_client = bool(rec.get("on_client"))
    if on_server and on_client:
        return "сервер + клієнт"
    if on_server:
        return "сервер"
    if on_client:
        return "клієнт"
    return ""


def format_iq_row(rec: dict) -> str:
    loc = iq_location_label(rec)
    base = format_iq_recording(rec)
    return f"[{loc}] {base}" if loc else base


def write_local_iq_sidecar(directory: str | Path, rec: dict, file_name: str) -> Path:
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    rid = _safe_file_name(str(rec.get("id") or Path(file_name).stem), "recording")
    payload = {
        "id": str(rec.get("id") or rid),
        "name": file_name,
        "file": file_name,
        "format": str(rec.get("format") or "cu8"),
        "sample_rate": float(rec.get("sample_rate") or 0.0),
        "center_freq": float(rec.get("center_freq") or 0.0),
        "freq_low_hz": float(rec.get("freq_low_hz") or 0.0),
        "freq_high_hz": float(rec.get("freq_high_hz") or 0.0),
        "mode": str(rec.get("mode") or "nfm"),
        "offset_hz": float(rec.get("offset_hz") or 0.0),
        "bandwidth_hz": float(rec.get("bandwidth_hz") or 0.0),
        "fft": int(rec.get("fft") or 1024),
        "avg": int(rec.get("avg") or 8),
        "flatten": bool(rec.get("flatten", False)),
        "flatten_ver": 2,
        "samples": int(rec.get("samples") or 0),
        "size_bytes": int(rec.get("size_bytes") or 0),
        "duration_s": float(rec.get("duration_s") or 0.0),
        "created_at": str(rec.get("created_at") or ""),
        "device_id": str(rec.get("device_id") or ""),
        "device_name": str(rec.get("device_name") or ""),
    }
    path = folder / f"{rid}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", "utf-8")
    return path


def load_local_iq_recordings(directory: str | Path) -> list[dict]:
    folder = Path(directory)
    if not folder.is_dir():
        return []
    out: list[dict] = []
    for meta_path in folder.glob("*.json"):
        try:
            raw = json.loads(meta_path.read_text("utf-8"))
            if not isinstance(raw, dict):
                continue
            rec = dict(raw)
            fname = _safe_file_name(str(rec.get("file") or rec.get("name") or ""), "")
            if not fname:
                continue
            path = folder / fname
            if not path.is_file():
                continue
            size = path.stat().st_size
            if size < 32:
                continue
            rec["id"] = str(rec.get("id") or meta_path.stem)
            rec["file"] = fname
            rec["name"] = fname
            rec["format"] = "cu8"
            rec["size_bytes"] = size
            rec["samples"] = size // 2
            sr = float(rec.get("sample_rate") or 0.0)
            if sr > 0:
                rec["duration_s"] = (size // 2) / sr
            rec["on_server"] = False
            rec["on_client"] = True
            rec["local_path"] = str(path)
            rec["location_label"] = "клієнт"
            out.append(rec)
        except Exception:  # noqa: BLE001
            continue
    out.sort(key=lambda m: str(m.get("created_at") or ""), reverse=True)
    return out


def build_iq_rows(server_items: list[dict] | None, client_dir: str | Path) -> list[dict]:
    local = load_local_iq_recordings(client_dir)
    by_id = {str(item.get("id") or ""): item for item in local}
    by_name = {str(item.get("file") or ""): item for item in local}
    used: set[str] = set()
    rows: list[dict] = []
    for item in server_items or []:
        if not isinstance(item, dict):
            continue
        rec = dict(item)
        rec["on_server"] = True
        rid = str(rec.get("id") or "")
        fname = str(rec.get("file") or rec.get("name") or "")
        loc = by_id.get(rid) or by_name.get(fname)
        if loc is not None and Path(str(loc.get("local_path") or "")).is_file():
            rec["on_client"] = True
            rec["local_path"] = loc["local_path"]
            used.add(str(loc.get("id") or ""))
        else:
            rec["on_client"] = False
            rec["local_path"] = ""
        rec["location_label"] = iq_location_label(rec)
        rows.append(rec)
    for loc in local:
        if str(loc.get("id") or "") in used:
            continue
        rows.append(dict(loc))
    return rows


def delete_local_iq(row: dict, client_dir: str | Path) -> None:
    folder = Path(client_dir)
    path = Path(str(row.get("local_path") or ""))
    if not str(path):
        fname = _safe_file_name(str(row.get("name") or row.get("file") or ""), "")
        if fname:
            path = folder / fname
    with contextlib.suppress(OSError):
        if path and path.is_file():
            path.unlink()
    rid = _safe_file_name(str(row.get("id") or Path(str(path)).stem), "recording")
    with contextlib.suppress(OSError):
        (folder / f"{rid}.json").unlink()


def sync_iq_rows(
    api: "IqApi | None",
    rows: list[dict],
    selected_ids: list[str],
    client_dir: str | Path,
    progress=None,
) -> dict:
    """Synchronise selected IQ rows between the server and the local client folder.

    * on both sides with equal size -> only refresh the local sidecar (skipped);
    * on both sides with different size -> download the server copy;
    * server only -> download to client;
    * client only -> upload to server and update the local sidecar with server id.
    """
    folder = default_iq_download_dir(str(client_dir))
    by_id = {str(r.get("id") or ""): r for r in rows if isinstance(r, dict)}
    downloaded = uploaded = skipped = failed = 0
    last_error = ""
    ids = list(dict.fromkeys(str(i) for i in selected_ids if str(i)))
    for index, rid in enumerate(ids):
        row = by_id.get(rid)
        if row is None:
            continue
        name = _safe_file_name(str(row.get("name") or row.get("file") or rid), f"{rid}.cu8")
        dest = folder / name
        local_path = Path(str(row.get("local_path") or "")) if row.get("on_client") else None
        if local_path is not None and local_path.is_file():
            dest = local_path
            name = dest.name
        try:
            if row.get("on_server"):
                if api is None:
                    if row.get("on_client") and dest.is_file():
                        write_local_iq_sidecar(folder, row, dest.name)
                        skipped += 1
                        continue
                    raise IqApiError("немає з'єднання із сервером")
                expected = int(row.get("size_bytes") or 0)
                if row.get("on_client") and dest.is_file():
                    if expected <= 0 or dest.stat().st_size == expected:
                        write_local_iq_sidecar(folder, row, dest.name)
                        skipped += 1
                        continue
                if progress:
                    progress(f"Синхронізація з сервера {index + 1}/{len(ids)}: {name}")
                api.download_recording(rid, dest)
                write_local_iq_sidecar(folder, row, dest.name)
                downloaded += 1
            elif row.get("on_client"):
                if api is None:
                    raise IqApiError("немає з'єднання із сервером")
                if not dest.is_file():
                    raise IqApiError("локальний IQ-файл відсутній")
                if progress:
                    progress(f"Синхронізація на сервер {index + 1}/{len(ids)}: {name}")
                saved = api.upload_recording(dest, row)
                old_id = str(row.get("id") or "")
                new_id = str(saved.get("id") or old_id)
                if old_id and new_id and old_id != new_id:
                    with contextlib.suppress(OSError):
                        (folder / f"{_safe_file_name(old_id, 'recording')}.json").unlink()
                write_local_iq_sidecar(folder, saved, dest.name)
                uploaded += 1
        except Exception as exc:  # noqa: BLE001
            failed += 1
            last_error = str(exc)
    return {
        "downloaded": downloaded,
        "uploaded": uploaded,
        "skipped": skipped,
        "failed": failed,
        "last_error": last_error,
        "dir": str(folder),
    }


def sync_iq_rows_with_refresh(
    api: "IqApi",
    rows: list[dict],
    selected_ids: list[str],
    client_dir: str | Path,
    progress=None,
) -> tuple[list[dict], dict]:
    """Run :func:`sync_iq_rows` then rebuild the unified rows from fresh metadata."""
    result = sync_iq_rows(api, rows, selected_ids, client_dir, progress)
    server_items: list[dict] = []
    if api is not None:
        try:
            server_items = api.list_recordings()
        except Exception:  # noqa: BLE001 - keep local rows even if refresh failed
            server_items = [r for r in rows if r.get("on_server")]
    return build_iq_rows(server_items, client_dir), result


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

    def upload_recording(self, path: str | Path, rec: dict,
                         timeout: float = 3600.0) -> dict:
        """Upload one local IQ recording into the server IQ-recordings folder."""
        file_path = Path(path)
        params = {
            "name": file_path.name,
            "id": str(rec.get("id") or ""),
            "sample_rate": f"{float(rec.get('sample_rate') or 2_400_000):.3f}",
            "center_freq": f"{float(rec.get('center_freq') or 0):.3f}",
            "mode": str(rec.get("mode") or "nfm"),
            "offset_hz": f"{float(rec.get('offset_hz') or 0):.3f}",
            "bandwidth_hz": f"{float(rec.get('bandwidth_hz') or 0):.3f}",
            "fft": str(int(rec.get("fft") or 1024)),
            "avg": str(int(rec.get("avg") or 8)),
            "flatten": "true" if rec.get("flatten") else "false",
            "created_at": str(rec.get("created_at") or ""),
            "device_id": str(rec.get("device_id") or ""),
            "device_name": str(rec.get("device_name") or ""),
        }
        query = urllib.parse.urlencode(params)
        url = self.base_url + "/api/iq/recordings/upload?" + query
        size = file_path.stat().st_size
        with file_path.open("rb") as handle:
            raw = self._open(
                "POST", "/api/iq/recordings/upload?" + query,
                data=handle,
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Length": str(size),
                },
                timeout=timeout,
            )
        data = json.loads(raw.decode("utf-8")) if raw else {}
        if not isinstance(data, dict) or not data.get("id"):
            raise IqApiError("сервер не повернув метадані IQ-запису")
        return data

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
    "build_iq_rows",
    "default_iq_download_dir",
    "delete_local_iq",
    "format_iq_recording",
    "format_iq_row",
    "format_iq_scan_signal",
    "iq_location_label",
    "load_local_iq_recordings",
    "normalize_base_url",
    "sync_iq_rows",
    "sync_iq_rows_with_refresh",
    "write_local_iq_sidecar",
]
