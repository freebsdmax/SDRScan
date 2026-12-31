# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline IQ file analysis: spectrum frames, demodulation and scanning.

IQ files uploaded from a client are stored under ``DATA_DIR/iq`` and opened as
memory-mapped-on-demand recordings: every request reads only the needed slice,
so multi-hundred-megabyte captures do not have to fit in RAM.  Supported raw
layouts are interleaved unsigned 8-bit (``cu8``), signed 16-bit LE (``cs16``)
and float32 LE (``cf32``), plus stereo WAV I/Q (PCM16 or float32) whose rate
is read from the WAV header.

Demodulation covers the analog modes used by the native clients:
AM, NFM, WFM, USB and LSB.  Output audio is always 16 kHz mono PCM16, matching
the rest of SDR Scan's audio pipeline.
"""
from __future__ import annotations

import atexit
import base64
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

SPECTRUM_LO_DB = -10.0
SPECTRUM_HI_DB = 30.0
SPECTRUM_SEGMENTS = 8
LIVE_BLOCK_SECONDS = 0.068
DEFAULT_WATERFALL_AVG = 8
OUTPUT_SR = 16000
ANALOG_MODES = ("am", "nfm", "wfm", "usb", "lsb")
DIGITAL_MODES = ("p25", "dmr", "nxdn", "nxdn96")
IQ_MODES = ANALOG_MODES + DIGITAL_MODES
RAW_FORMATS = ("cu8", "cs16", "cf32")
DEFAULT_BW = {
    "am": 9000.0, "nfm": 12500.0, "wfm": 200000.0, "usb": 3000.0, "lsb": 3000.0,
    "p25": 12500.0, "dmr": 12500.0, "nxdn": 8000.0, "nxdn96": 12500.0,
}
MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB test ceiling
MAX_SESSIONS = 12

_sessions: dict[str, "IqFile"] = {}
_lock = threading.Lock()


@dataclass
class IqFile:
    id: str
    name: str
    path: Path
    format: str
    kind: str                 # u8 | s16 | f32
    sample_rate: float
    center_freq: float
    data_offset: int
    total_samples: int
    bytes_per_iq: int
    size_bytes: int
    persistent: bool = False
    meta: dict | None = None

    @property
    def duration_s(self) -> float:
        return self.total_samples / self.sample_rate if self.sample_rate > 0 else 0.0

    def to_json(self) -> dict:
        data = {
            "iq_id": self.id,
            "name": self.name,
            "format": self.format,
            "sample_rate": self.sample_rate,
            "center_freq": self.center_freq,
            "samples": self.total_samples,
            "duration_s": self.duration_s,
            "size_bytes": self.size_bytes,
            "modes": list(IQ_MODES),
        }
        if self.meta:
            for key in ("mode", "offset_hz", "bandwidth_hz", "fft", "avg", "flatten"):
                if self.meta.get(key) is not None:
                    data[key] = self.meta[key]
        return data


def _iq_dir(base_dir: Path) -> Path:
    path = Path(base_dir) / "iq"
    path.mkdir(parents=True, exist_ok=True)
    return path


def safe_name(name: str) -> str:
    stem = Path(name or "capture.iq").name
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._") or "capture.iq"
    return stem[:80]


def new_upload_path(base_dir: Path, name: str) -> tuple[str, Path]:
    token = secrets.token_hex(8)
    path = _iq_dir(base_dir) / f"{token}_{safe_name(name)}"
    return token, path


def _probe_wav(path: Path) -> tuple[str, int, int, int]:
    """Return (kind, sample_rate, data_offset, data_bytes) for stereo I/Q WAV."""
    size = path.stat().st_size
    with path.open("rb") as fh:
        head = fh.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            raise ValueError("це не WAV-файл")
        pos = 12
        fmt: tuple[int, int, int, int] | None = None
        data_offset = -1
        data_size = 0
        while pos + 8 <= size:
            fh.seek(pos)
            chunk = fh.read(8)
            if len(chunk) < 8:
                break
            cid = chunk[:4]
            csize = int.from_bytes(chunk[4:8], "little")
            payload = pos + 8
            if cid == b"fmt ":
                body = fh.read(min(csize, 40))
                if len(body) >= 16:
                    audio_fmt = int.from_bytes(body[0:2], "little")
                    channels = int.from_bytes(body[2:4], "little")
                    rate = int.from_bytes(body[4:8], "little")
                    bits = int.from_bytes(body[14:16], "little")
                    fmt = (audio_fmt, channels, rate, bits)
            elif cid == b"data":
                data_offset = payload
                data_size = csize
                if csize == 0 or csize == 0xFFFFFFFF or payload + csize > size:
                    data_size = size - payload
                break
            if csize <= 0:
                break
            pos = payload + csize + (csize & 1)
    if fmt is None or data_offset < 0:
        raise ValueError("у WAV немає секцій fmt/data")
    audio_fmt, channels, rate, bits = fmt
    if channels != 2:
        raise ValueError("для IQ потрібен стерео WAV (2 канали I/Q)")
    if rate < 8000 or rate > 100_000_000:
        raise ValueError(f"некоректна частота дискретизації WAV: {rate}")
    if audio_fmt == 1 and bits == 16:
        kind, bytes_per_iq = "s16", 4
    elif audio_fmt == 3 and bits == 32:
        kind, bytes_per_iq = "f32", 8
    else:
        raise ValueError("WAV IQ підтримує PCM16 або float32 stereo")
    data_size -= data_size % bytes_per_iq
    return kind, rate, data_offset, data_size


def register_upload(
    token: str,
    path: Path,
    name: str,
    fmt: str,
    sample_rate: int,
    center_freq: float,
) -> IqFile:
    fmt = (fmt or "auto").strip().lower()
    if fmt in ("", "auto"):
        ext = path.suffix.lower()
        if ext == ".wav":
            fmt = "wav_iq"
        elif ext in (".cu8", ".u8"):
            fmt = "cu8"
        elif ext in (".cs16", ".c16"):
            fmt = "cs16"
        elif ext in (".cf32", ".c32"):
            fmt = "cf32"
        else:
            fmt = "cu8"
    if fmt == "wav":
        fmt = "wav_iq"
    if fmt not in (*RAW_FORMATS, "wav_iq"):
        raise ValueError(f"невідомий формат IQ: {fmt}")
    size = path.stat().st_size
    if size <= 0:
        raise ValueError("порожній IQ-файл")
    if fmt == "wav_iq":
        kind, rate, data_offset, data_bytes = _probe_wav(path)
        bytes_per_iq = {"s16": 4, "f32": 8}[kind]
        fmt = "wav_iq"
    else:
        rate = int(sample_rate)
        if rate < 8000 or rate > 100_000_000:
            raise ValueError("частота дискретизації має бути 8 кГц…100 МГц")
        kind = {"cu8": "u8", "cs16": "s16", "cf32": "f32"}[fmt]
        bytes_per_iq = {"u8": 2, "s16": 4, "f32": 8}[kind]
        data_offset = 0
        data_bytes = size - (size % bytes_per_iq)
    samples = data_bytes // bytes_per_iq
    if samples < 16:
        raise ValueError("замало IQ-семплів для аналізу")
    if center_freq is None:
        center_freq = 0.0
    center_freq = float(center_freq)
    if not math.isfinite(center_freq) or center_freq < 0 or center_freq > 100e9:
        center_freq = 0.0
    sess = IqFile(
        id=token,
        name=safe_name(name),
        path=path,
        format=fmt,
        kind=kind,
        sample_rate=float(rate),
        center_freq=center_freq,
        data_offset=int(data_offset),
        total_samples=int(samples),
        bytes_per_iq=int(bytes_per_iq),
        size_bytes=int(size),
    )
    with _lock:
        _sessions[token] = sess
        if len(_sessions) > MAX_SESSIONS:
            old_ids = list(_sessions.keys())[: len(_sessions) - MAX_SESSIONS]
            for old in old_ids:
                old_sess = _sessions.pop(old, None)
                if old_sess is not None and not old_sess.persistent:
                    try:
                        old_sess.path.unlink(missing_ok=True)
                    except OSError:
                        pass
    return sess


def get_session(iq_id: str) -> IqFile | None:
    with _lock:
        return _sessions.get(iq_id)


def close_session(iq_id: str) -> bool:
    with _lock:
        sess = _sessions.pop(iq_id, None)
    if sess is None:
        return False
    if not sess.persistent:
        try:
            sess.path.unlink(missing_ok=True)
        except OSError:
            pass
    return True


# ---------------------------------------------------------------------------
# Live IQ recordings (raw cu8 from the receiver stream)
# ---------------------------------------------------------------------------
def recordings_dir(base_dir: Path, directory: str | Path | None = None) -> Path:
    if directory is not None and str(directory).strip():
        path = Path(directory).expanduser().resolve()
    else:
        path = Path(base_dir) / "iq_recordings"
    path.mkdir(parents=True, exist_ok=True)
    return path


class IqRecorder:
    """Writes incoming raw cu8 IQ blocks to a persistent recording."""

    def __init__(self, base_dir: Path, sample_rate: float, center_freq: float,
                 mode: str = "nfm", *, offset_hz: float = 0.0,
                 bandwidth_hz: float = 0.0, fft: int = 1024, avg: int = 8,
                 flatten: bool = False, directory: str | Path | None = None) -> None:
        if sample_rate <= 0:
            raise ValueError("некоректна частота дискретизації для запису IQ")
        self.base_dir = Path(base_dir)
        self.dir = recordings_dir(self.base_dir, directory)
        self.sample_rate = float(sample_rate)
        self.center_freq = float(center_freq or 0.0)
        self.mode = str(mode or "")
        self.offset_hz = float(offset_hz or 0.0)
        self.bandwidth_hz = float(bandwidth_hz or 0.0)
        self.fft = int(fft or 1024)
        self.avg = max(1, min(16, int(avg or DEFAULT_WATERFALL_AVG)))
        self.flatten = bool(flatten)
        self.started_at = datetime.now(timezone.utc)
        local = self.started_at.astimezone()
        stamp = local.strftime("%Y-%m-%d_%H-%M-%S")
        freq = f"{self.center_freq / 1e6:.4f}MHz" if self.center_freq > 0 else "0MHz"
        stem = f"{stamp}_{freq}"
        self.rec_id = stem
        candidate = self.dir / f"{stem}.cu8"
        if candidate.exists():
            self.rec_id = f"{stem}_{uuid.uuid4().hex[:6]}"
            candidate = self.dir / f"{self.rec_id}.cu8"
        self.path = candidate
        self.meta_path = self.dir / f"{self.rec_id}.json"
        self._fh = self.path.open("wb")
        self.samples = 0
        self.bytes_written = 0
        self._closed = False
        self.error: str | None = None

    @property
    def duration_s(self) -> float:
        return self.samples / self.sample_rate if self.sample_rate > 0 else 0.0

    def status(self) -> dict:
        return {
            "id": self.rec_id,
            "name": self.path.name,
            "file": self.path.name,
            "format": "cu8",
            "sample_rate": self.sample_rate,
            "center_freq": self.center_freq,
            "mode": self.mode,
            "offset_hz": self.offset_hz,
            "bandwidth_hz": self.bandwidth_hz,
            "fft": self.fft,
            "avg": self.avg,
            "flatten": self.flatten,
            "samples": self.samples,
            "duration_s": self.duration_s,
            "size_bytes": self.bytes_written,
            "created_at": self.started_at.isoformat(),
        }

    def write(self, data: bytes) -> None:
        if self._closed or not data or self.error:
            return
        usable = len(data) - (len(data) & 1)
        if usable <= 0:
            return
        try:
            self._fh.write(data[:usable])
            self.bytes_written += usable
            self.samples += usable // 2
        except OSError as exc:
            self.error = str(exc)

    def stop(self) -> dict | None:
        if self._closed:
            return None
        self._closed = True
        try:
            self._fh.flush()
            self._fh.close()
        except OSError as exc:
            if self.error is None:
                self.error = str(exc)
        if self.bytes_written < 32 or self.error:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass
            return None
        meta = self.status()
        try:
            tmp = self.meta_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", "utf-8")
            os.replace(tmp, self.meta_path)
        except OSError:
            pass
        return meta


def _safe_rec_id(rec_id: str) -> str:
    rec_id = str(rec_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", rec_id):
        raise ValueError("некоректний id IQ-запису")
    return rec_id


def list_recordings(base_dir: Path, directory: str | Path | None = None) -> list[dict]:
    folder = recordings_dir(base_dir, directory)
    items: list[dict] = []
    for meta_path in folder.glob("*.json"):
        try:
            meta = json.loads(meta_path.read_text("utf-8"))
        except Exception:  # noqa: BLE001
            continue
        file_name = str(meta.get("file") or "")
        path = folder / file_name
        if not file_name or not path.is_file():
            continue
        size = path.stat().st_size
        sample_rate = float(meta.get("sample_rate") or 0.0)
        samples = size // 2
        meta["id"] = str(meta.get("id") or meta_path.stem)
        meta["name"] = str(meta.get("name") or path.name)
        meta["format"] = "cu8"
        meta["samples"] = samples
        meta["size_bytes"] = size
        meta["duration_s"] = samples / sample_rate if sample_rate > 0 else 0.0
        items.append(meta)
    items.sort(key=lambda m: str(m.get("created_at") or m.get("id") or ""), reverse=True)
    return items


def open_recording(base_dir: Path, rec_id: str,
                   directory: str | Path | None = None) -> IqFile:
    folder = recordings_dir(base_dir, directory)
    rid = _safe_rec_id(rec_id)
    meta_path = folder / f"{rid}.json"
    if not meta_path.is_file():
        raise FileNotFoundError("IQ-запис не знайдено")
    try:
        meta = json.loads(meta_path.read_text("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ValueError("пошкоджені метадані IQ-запису") from exc
    file_name = str(meta.get("file") or "")
    path = (folder / file_name).resolve()
    if not file_name or folder.resolve() not in path.parents or not path.is_file():
        raise FileNotFoundError("файл IQ-запису відсутній")
    sample_rate = float(meta.get("sample_rate") or 0.0)
    if sample_rate < 8000:
        raise ValueError("некоректна частота дискретизації IQ-запису")
    size = path.stat().st_size
    samples = size // 2
    if samples < 16:
        raise ValueError("IQ-запис порожній")
    token = secrets.token_hex(8)
    sess = IqFile(
        id=token,
        name=str(meta.get("name") or path.name),
        path=path,
        format="cu8",
        kind="u8",
        sample_rate=sample_rate,
        center_freq=float(meta.get("center_freq") or 0.0),
        data_offset=0,
        total_samples=int(samples),
        bytes_per_iq=2,
        size_bytes=int(size),
        persistent=True,
        meta=meta,
    )
    with _lock:
        _sessions[token] = sess
        if len(_sessions) > MAX_SESSIONS:
            old_ids = list(_sessions.keys())[: len(_sessions) - MAX_SESSIONS]
            for old in old_ids:
                old_sess = _sessions.pop(old, None)
                if old_sess is not None and not old_sess.persistent:
                    try:
                        old_sess.path.unlink(missing_ok=True)
                    except OSError:
                        pass
    return sess


def delete_recording(base_dir: Path, rec_id: str,
                     directory: str | Path | None = None) -> bool:
    folder = recordings_dir(base_dir, directory)
    rid = _safe_rec_id(rec_id)
    meta_path = folder / f"{rid}.json"
    if not meta_path.is_file():
        return False
    try:
        meta = json.loads(meta_path.read_text("utf-8"))
        file_name = str(meta.get("file") or "")
        if file_name:
            path = (folder / file_name).resolve()
            if folder.resolve() in path.parents:
                path.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass
    meta_path.unlink(missing_ok=True)
    return True


# ---------------------------------------------------------------------------
# IQ file access
# ---------------------------------------------------------------------------
def _read_iq(sess: IqFile, start: int, count: int) -> np.ndarray:
    start = max(0, min(int(start), sess.total_samples))
    count = max(0, min(int(count), sess.total_samples - start))
    if count <= 0:
        return np.zeros(0, dtype=np.complex64)
    offset = sess.data_offset + start * sess.bytes_per_iq
    with sess.path.open("rb") as fh:
        fh.seek(offset)
        buf = fh.read(count * sess.bytes_per_iq)
    if sess.kind == "u8":
        raw = np.frombuffer(buf, dtype=np.uint8)
        n = len(raw) // 2
        pair = raw[: n * 2].reshape(n, 2).astype(np.float32)
        i = (pair[:, 0] - 127.5) / 127.5
        q = (pair[:, 1] - 127.5) / 127.5
    elif sess.kind == "s16":
        raw = np.frombuffer(buf, dtype="<i2")
        n = len(raw) // 2
        pair = raw[: n * 2].reshape(n, 2).astype(np.float32) / 32768.0
        i = pair[:, 0]
        q = pair[:, 1]
    else:
        raw = np.frombuffer(buf, dtype="<f4")
        n = len(raw) // 2
        pair = raw[: n * 2].reshape(n, 2).astype(np.float32)
        pair = np.nan_to_num(pair, nan=0.0, posinf=0.0, neginf=0.0)
        i = pair[:, 0]
        q = pair[:, 1]
    return (i + 1j * q).astype(np.complex64, copy=False)


def _power_of_two(value: int, low: int = 128, high: int = 8192) -> int:
    value = max(low, min(high, int(value)))
    exp = int(round(math.log2(value)))
    return 1 << max(0, exp)


def _hann(n: int) -> np.ndarray:
    if n <= 1:
        return np.ones(max(1, n), dtype=np.float32)
    return np.hanning(n).astype(np.float32)


def _rolling_min(values: np.ndarray, window: int) -> np.ndarray:
    if window <= 1:
        return values.copy()
    pad = window // 2
    padded = np.pad(values, (pad, pad), mode="edge")
    return np.lib.stride_tricks.sliding_window_view(padded, window).min(axis=1)


def _rolling_max(values: np.ndarray, window: int) -> np.ndarray:
    if window <= 1:
        return values.copy()
    pad = window // 2
    padded = np.pad(values, (pad, pad), mode="edge")
    return np.lib.stride_tricks.sliding_window_view(padded, window).max(axis=1)


def _flatten_baseline(db: np.ndarray) -> np.ndarray:
    """Same morphological noise floor as the live receiver waterfall."""
    n = len(db)
    if n < 8:
        return db.copy()
    window = max(5, (n // 8) | 1)
    window = min(window, n if n % 2 == 1 else n - 1)
    if window < 3:
        return db.copy()
    low = _rolling_min(db, window)
    return _rolling_max(low, window)


def _relative_db(db: np.ndarray, flatten: bool) -> np.ndarray:
    values = np.asarray(db, dtype=np.float64)
    if flatten:
        rel = values - _flatten_baseline(values)
    else:
        rel = values - float(np.median(values))
    return rel - float(np.median(rel))


def _live_block_params(sess: IqFile, n: int) -> tuple[float, int, int]:
    sr = float(sess.sample_rate)
    block_samples = max(1, int(round(sr * LIVE_BLOCK_SECONDS)))
    if block_samples >= n:
        segments = min(SPECTRUM_SEGMENTS, max(1, block_samples // n))
    else:
        segments = 1
    return sr, block_samples, segments


def _welch_psd(sess: IqFile, start: int, n: int, segments: int,
               window: np.ndarray, coherent_gain: float) -> np.ndarray | None:
    total = n * segments
    iq = _read_iq(sess, start, total)
    if len(iq) == 0:
        return None
    if len(iq) < total:
        iq = np.pad(iq, (0, total - len(iq)))
    chunks = iq[:total].reshape(segments, n) * window
    spec = np.fft.fftshift(np.fft.fft(chunks, axis=1), axes=1)
    amp = np.abs(spec) / (n * max(coherent_gain, 1e-9))
    return np.mean(amp * amp, axis=0).astype(np.float64)


def spectrum_frame(sess: IqFile, time_s: float, fft: int = 1024,
                   avg: int = DEFAULT_WATERFALL_AVG, flatten: bool = False) -> dict:
    n = _power_of_two(fft)
    sr, block_samples, segments = _live_block_params(sess, n)
    window = _hann(n)
    coherent_gain = float(np.mean(window)) or 0.5
    avg = max(1, min(16, int(avg or 1)))
    total_blocks = max(1, int(math.ceil(sess.total_samples / block_samples)))
    frame = int(math.floor(max(0.0, float(time_s)) * sr / block_samples))
    frame = max(0, min(total_blocks - 1, frame))
    first = max(0, frame - avg + 1)
    psd = np.zeros(n, dtype=np.float64)
    used = 0
    for idx in range(first, frame + 1):
        current = _welch_psd(sess, idx * block_samples, n, segments, window, coherent_gain)
        if current is None:
            continue
        psd += current
        used += 1
    if used == 0:
        raise ValueError("файл не містить даних")
    psd /= used
    db = 10.0 * np.log10(psd + 1e-15)
    noise_db = float(np.median(db))
    rel = _relative_db(db, flatten)
    scale = np.clip((rel - SPECTRUM_LO_DB) / (SPECTRUM_HI_DB - SPECTRUM_LO_DB), 0.0, 1.0)
    data = np.rint(scale * 255.0).astype(np.uint8).tobytes()
    peak_idx = int(np.argmax(rel))
    bin_hz = sr / n
    peak_offset = (peak_idx - n / 2.0 + 0.5) * bin_hz
    return {
        "iq_id": sess.id,
        "time": float(time_s),
        "fft": n,
        "sample_rate": sr,
        "span_hz": sr,
        "center_freq": sess.center_freq,
        "lo": SPECTRUM_LO_DB,
        "hi": SPECTRUM_HI_DB,
        "noise_db": noise_db,
        "peak_db": float(rel[peak_idx]),
        "peak_offset_hz": float(peak_offset),
        "data": base64.b64encode(data).decode("ascii"),
    }


def waterfall_frame(sess: IqFile, rows: int = 256, fft: int = 1024,
                    avg: int = DEFAULT_WATERFALL_AVG, flatten: bool = False) -> dict:
    """Whole-file time/frequency overview processed like the live waterfall."""
    rows = max(16, min(256, int(rows)))
    n = _power_of_two(fft, low=256, high=2048)
    sr, block_samples, segments = _live_block_params(sess, n)
    window = _hann(n)
    coherent_gain = float(np.mean(window)) or 0.5
    avg = max(1, min(16, int(avg or 1)))
    total = n * segments
    duration = sess.total_samples / sr if sr > 0 else 0.0
    if avg > 1 and duration > 0:
        block_sec = block_samples / sr
        tau = -block_sec / math.log(1.0 - 1.0 / avg)
        row_dt = duration / rows
        alpha = 1.0 - math.exp(-row_dt / tau) if tau > 0 else 1.0
    else:
        alpha = 1.0
    alpha = float(np.clip(alpha, 0.0, 1.0))
    max_start = max(0, sess.total_samples - total)
    out = np.empty((rows, n), dtype=np.uint8)
    ema: np.ndarray | None = None
    for r in range(rows):
        frac = (r + 0.5) / rows
        center = int(frac * sess.total_samples)
        start = 0 if sess.total_samples < total else max(0, min(max_start, center - total // 2))
        current = _welch_psd(sess, start, n, segments, window, coherent_gain)
        if current is None:
            current = np.zeros(n, dtype=np.float64)
        if ema is None:
            ema = current.copy()
        else:
            ema += (current - ema) * alpha
        db = 10.0 * np.log10(ema + 1e-15)
        rel = _relative_db(db, flatten)
        scale = np.clip((rel - SPECTRUM_LO_DB) / (SPECTRUM_HI_DB - SPECTRUM_LO_DB), 0.0, 1.0)
        out[r, :] = np.rint(scale * 255.0).astype(np.uint8)
    return {
        "iq_id": sess.id,
        "rows": rows,
        "fft": n,
        "sample_rate": sr,
        "center_freq": sess.center_freq,
        "lo": SPECTRUM_LO_DB,
        "hi": SPECTRUM_HI_DB,
        "noise_db": 0.0,
        "data": base64.b64encode(out.tobytes()).decode("ascii"),
    }


# ---------------------------------------------------------------------------
# DSP helpers
# ---------------------------------------------------------------------------
def _decimate_avg(x: np.ndarray, factor: int) -> np.ndarray:
    """Cheap multi-stage anti-alias decimator using cascaded block averages."""
    factor = int(factor)
    while factor > 1 and len(x) > 0:
        root = max(2, int(round(math.sqrt(factor))))
        div = 1
        for d in range(min(root, factor), 1, -1):
            if factor % d == 0:
                div = d
                break
        if div <= 1:
            div = factor
        usable = (len(x) // div) * div
        if usable <= 0:
            return x[:0]
        x = x[:usable].reshape(-1, div).mean(axis=1)
        factor //= div
    return x


def _fir_lowpass(x: np.ndarray, cutoff_hz: float, sr: float, taps: int = 65) -> np.ndarray:
    if len(x) < 8 or cutoff_hz >= sr * 0.47 or cutoff_hz <= 0:
        return x
    n = max(9, int(taps) | 1)
    m = np.arange(n, dtype=np.float64) - (n - 1) / 2.0
    fc = cutoff_hz / sr
    h = 2.0 * fc * np.sinc(2.0 * fc * m) * np.hamming(n)
    total = float(np.sum(h))
    if total == 0.0:
        return x
    h /= total
    return np.convolve(x, h, mode="same")


def _resample_16k(audio: np.ndarray, sr: float) -> np.ndarray:
    if len(audio) == 0 or sr <= 0:
        return np.zeros(0, dtype=np.float32)
    if abs(sr - OUTPUT_SR) < 1.0:
        return audio.astype(np.float32, copy=False)
    out_len = max(1, int(round(len(audio) * OUTPUT_SR / sr)))
    cutoff = min(7000.0, sr * 0.45)
    filtered = _fir_lowpass(audio.astype(np.float32, copy=False), cutoff, sr, taps=65)
    src = np.arange(len(filtered), dtype=np.float64)
    dst = np.arange(out_len, dtype=np.float64) * (sr / OUTPUT_SR)
    return np.interp(dst, src, filtered).astype(np.float32)


def demod_chunk(
    sess: IqFile,
    start_s: float,
    duration_s: float,
    offset_hz: float,
    mode: str,
    bw_hz: float | None = None,
) -> bytes:
    mode = (mode or "nfm").lower()
    if mode in DIGITAL_MODES:
        return _demod_chunk_digital(sess, start_s, duration_s, offset_hz, mode, bw_hz)
    if mode not in ANALOG_MODES:
        raise ValueError(f"режим {mode} не підтримується для IQ-плеєра")
    try:
        duration = float(duration_s)
        start_s = float(start_s)
        offset_hz = float(offset_hz)
    except (TypeError, ValueError) as exc:
        raise ValueError("некоректні параметри демодуляції") from exc
    duration = max(0.05, min(5.0, duration))
    sr = sess.sample_rate
    if abs(offset_hz) > sr * 0.5:
        raise ValueError("VFO поза смугою IQ-файлу")
    bw = float(bw_hz) if bw_hz else DEFAULT_BW[mode]
    bw = max(500.0, min(bw, 250_000.0, sr * 0.95))
    out_samples = int(round(duration * OUTPUT_SR))
    if out_samples <= 0:
        return b""

    start_sample = int(round(max(0.0, start_s) * sr))
    count = min(int(round(duration * sr)), sess.total_samples - start_sample)
    if count < 16:
        return np.zeros(out_samples, dtype="<i2").tobytes()
    iq = _read_iq(sess, start_sample, count)
    if len(iq) < 16:
        return np.zeros(out_samples, dtype="<i2").tobytes()

    # Digital mixing to the VFO offset using absolute sample indices keeps the
    # local oscillator phase continuous between consecutive chunk requests.
    n_abs = np.arange(start_sample, start_sample + len(iq), dtype=np.float64)
    mix = np.exp((-2j * np.pi * offset_hz / sr) * n_abs).astype(np.complex64)
    z = (iq * mix).astype(np.complex64, copy=False)

    if mode == "wfm":
        decim = max(1, int(round(sr / 240_000.0)))
    else:
        decim = max(1, int(round(sr / 48_000.0)))
    work_sr = sr / decim
    z = _decimate_avg(z, decim)
    if len(z) < 8:
        return np.zeros(out_samples, dtype="<i2").tobytes()

    if mode in ("usb", "lsb"):
        n = len(z)
        spec = np.fft.fft(z)
        freqs = np.fft.fftfreq(n, d=1.0 / work_sr)
        half = max(300.0, bw * 0.5)
        if mode == "usb":
            mask = (freqs >= 0.0) & (freqs <= half)
        else:
            mask = (freqs <= 0.0) & (freqs >= -half)
        audio = np.real(np.fft.ifft(spec * mask)).astype(np.float32) * 2.0
    elif mode == "am":
        cutoff = max(500.0, min(bw * 0.5, work_sr * 0.46))
        z = _fir_lowpass(z, cutoff, work_sr, taps=65)
        env = np.abs(z).astype(np.float32)
        audio = env - float(np.mean(env))
        audio = _fir_lowpass(audio, min(max(2500.0, bw * 0.5), 6500.0, work_sr * 0.45), work_sr, taps=65)
        audio *= 2.0
    elif mode == "nfm":
        bw_eff = min(bw, work_sr * 0.92)
        z = _fir_lowpass(z, max(500.0, bw_eff * 0.5), work_sr, taps=65)
        phase = z[1:] * np.conj(z[:-1])
        disc = np.angle(phase).astype(np.float32)
        dev = max(1000.0, min(5000.0, bw_eff * 0.4))
        audio = np.empty(len(z), dtype=np.float32)
        audio[0] = 0.0
        audio[1:] = disc * (work_sr / (2.0 * np.pi * dev))
        audio = _fir_lowpass(audio, min(3400.0, work_sr * 0.45), work_sr, taps=65)
    else:  # wfm
        z = _fir_lowpass(z, max(500.0, min(bw * 0.5, work_sr * 0.46)), work_sr, taps=65)
        phase = z[1:] * np.conj(z[:-1])
        disc = np.angle(phase).astype(np.float32)
        audio = np.empty(len(z), dtype=np.float32)
        audio[0] = 0.0
        audio[1:] = disc * (work_sr / (2.0 * np.pi * 75_000.0))

    audio16 = _resample_16k(audio, work_sr)
    if len(audio16) > 0:
        audio16 = audio16 - float(np.mean(audio16))
        rms = float(np.sqrt(np.mean(audio16.astype(np.float64) ** 2)))
        if rms > 1e-6:
            gain = min(12.0, max(0.25, 0.18 / rms))
            audio16 = audio16 * gain
    if len(audio16) < out_samples:
        audio16 = np.pad(audio16, (0, out_samples - len(audio16)))
    else:
        audio16 = audio16[:out_samples]
    np.clip(audio16, -1.0, 1.0, out=audio16)
    return np.rint(audio16 * 32767.0).astype("<i2").tobytes()


# ---------------------------------------------------------------------------
# Digital voice playback (P25 / DMR / NXDN / NXDN96 through DSD-FME)
# ---------------------------------------------------------------------------
_DIGITAL_FLAGS = {"p25": "-ft", "dmr": "-fs", "nxdn": "-fi", "nxdn96": "-fn"}
_DIGITAL_CHANNELS = {"p25": 2, "dmr": 2, "nxdn": 1, "nxdn96": 1}
_DIGITAL_SESSIONS: dict[str, list] = {}
_DIGITAL_LOCK = threading.Lock()
_DIGITAL_IDLE = 20.0
_DIGITAL_MAX = 6


def _find_dsd_fme() -> str | None:
    env = os.environ.get("SDRSCAN_DSD_FME", "").strip()
    if env and os.path.isfile(env):
        return env
    dirs: list[Path] = []
    try:
        here = Path(__file__).resolve()
        for parent in [here.parent, *list(here.parents)[:8]]:
            dirs.extend([
                parent,
                parent / "dsd-fme",
                parent / "vendor" / "dsd-fme",
                parent / "vendor" / "linux-dsd-fme",
                parent / "vendor" / "windows-dsd-fme",
            ])
    except Exception:  # noqa: BLE001
        pass
    for root in ("/usr/local/bin", "/usr/bin", "/opt/sdrscan", "/opt/sdrscan/dsd-fme"):
        dirs.append(Path(root))
    for d in dirs:
        try:
            cand = d / "dsd-fme"
            if cand.is_file():
                return str(cand)
        except Exception:  # noqa: BLE001
            continue
    return shutil.which("dsd-fme")


class _DsdFmeSync:
    """One running DSD-FME child process used by local IQ playback."""

    def __init__(self, mode: str) -> None:
        exe = _find_dsd_fme()
        if not exe:
            raise ValueError(
                "DSD-FME не знайдено (потрібен для цифрових режимів P25/DMR/NXDN)"
            )
        self.mode = mode
        self.channels = _DIGITAL_CHANNELS[mode]
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._closed = False
        env = dict(os.environ)
        env.setdefault("CYGWIN", "nodosfilewarning")
        try:
            self._proc = subprocess.Popen(
                [exe, _DIGITAL_FLAGS[mode], "-i", "-", "-o", "-", "-s", "48000"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(Path(exe).resolve().parent),
                env=env,
                bufsize=0,
            )
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"не вдалося запустити DSD-FME: {exc}") from exc
        threading.Thread(target=self._read_out, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()
        time.sleep(0.04)
        if self._proc.poll() is not None:
            code = self._proc.returncode
            self.close()
            raise ValueError(f"DSD-FME завершився одразу (код {code})")

    def _read_out(self) -> None:
        try:
            assert self._proc.stdout is not None
            while True:
                chunk = self._proc.stdout.read(4096)
                if not chunk:
                    break
                with self._lock:
                    self._buf.extend(chunk)
        except Exception:  # noqa: BLE001
            pass

    def _read_err(self) -> None:
        try:
            assert self._proc.stderr is not None
            while self._proc.stderr.read(4096):
                pass
        except Exception:  # noqa: BLE001
            pass

    @property
    def alive(self) -> bool:
        return not self._closed and self._proc.poll() is None

    def feed(self, data: bytes) -> None:
        if not data or not self.alive:
            return
        try:
            assert self._proc.stdin is not None
            self._proc.stdin.write(data)
            self._proc.stdin.flush()
        except Exception:  # noqa: BLE001
            pass

    def clear_output(self) -> None:
        with self._lock:
            self._buf.clear()

    def read_raw(self, target_bytes: int, timeout: float) -> bytes:
        frame_bytes = self.channels * 2
        raw_target = target_bytes if self.channels == 2 else target_bytes // 2
        deadline = time.monotonic() + timeout
        while True:
            with self._lock:
                if len(self._buf) >= raw_target:
                    break
            if not self.alive or time.monotonic() >= deadline:
                break
            time.sleep(0.003)
        with self._lock:
            available = len(self._buf) - (len(self._buf) % frame_bytes)
            take = min(available, raw_target)
            take -= take % frame_bytes
            raw = bytes(self._buf[:take]) if take > 0 else b""
            if take > 0:
                del self._buf[:take]
            return raw

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._proc.stdin is not None:
                self._proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._proc.poll() is None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=0.4)
                except Exception:  # noqa: BLE001
                    self._proc.kill()
        except Exception:  # noqa: BLE001
            pass
        with self._lock:
            self._buf.clear()


def _close_digital_sessions() -> None:
    with _DIGITAL_LOCK:
        for item in list(_DIGITAL_SESSIONS.values()):
            try:
                item[0].close()
            except Exception:  # noqa: BLE001
                pass
        _DIGITAL_SESSIONS.clear()


atexit.register(_close_digital_sessions)


def _digital_discriminator_pcm(
    sess: IqFile, start_s: float, duration_s: float, offset_hz: float, bw: float
) -> bytes:
    sr = sess.sample_rate
    if sr <= 0 or duration_s <= 0:
        return b""
    start_sample = int(round(max(0.0, start_s) * sr))
    count = min(int(round(duration_s * sr)), sess.total_samples - start_sample)
    if count < 16:
        return b""
    iq = _read_iq(sess, start_sample, count)
    if len(iq) < 16:
        return b""
    n_abs = np.arange(start_sample, start_sample + len(iq), dtype=np.float64)
    mix = np.exp((-2j * np.pi * offset_hz / sr) * n_abs).astype(np.complex64)
    z = (iq * mix).astype(np.complex64, copy=False)
    decim = max(1, int(round(sr / 48_000.0)))
    work_sr = sr / decim
    z = _decimate_avg(z, decim)
    if len(z) < 8:
        return b""
    cutoff = max(500.0, min(bw * 0.5, work_sr * 0.45))
    z = _fir_lowpass(z, cutoff, work_sr, taps=65)
    phase = z[1:] * np.conj(z[:-1])
    inst = np.angle(phase).astype(np.float64) * (work_sr / (2.0 * np.pi) * 1.5)
    if len(inst) == 0:
        return b""
    out_n = max(1, int(round(count * 48_000.0 / sr)))
    src = np.arange(len(inst), dtype=np.float64)
    dst = np.arange(out_n, dtype=np.float64) * (len(inst) / out_n)
    vals = np.clip(np.interp(dst, src, inst), -32767.0, 32767.0)
    return np.rint(vals).astype("<i2").tobytes()


def _raw_to_pcm16(raw: bytes, channels: int, target_bytes: int) -> bytes:
    frame = channels * 2
    usable = len(raw) - (len(raw) % frame)
    if usable < frame:
        return bytes(target_bytes)
    arr = np.frombuffer(raw[:usable], dtype="<i2")
    if channels == 2:
        pairs = arr[: (len(arr) // 2) * 2].astype(np.int32).reshape(-1, 2)
        mono = ((pairs[:, 0] + pairs[:, 1]) >> 1).astype("<i2")
    else:
        mono = arr
    n = len(mono)
    if n == 0:
        return bytes(target_bytes)
    up = np.empty(n * 2, dtype=np.int32)
    up[0::2] = mono
    if n > 1:
        up[1:-1:2] = (mono[:-1].astype(np.int32) + mono[1:].astype(np.int32)) >> 1
    up[-1] = mono[-1]
    out = np.clip(up, -32768, 32767).astype("<i2").tobytes()
    if len(out) < target_bytes:
        out += bytes(target_bytes - len(out))
    return out[:target_bytes]


def _demod_chunk_digital(
    sess: IqFile,
    start_s: float,
    duration_s: float,
    offset_hz: float,
    mode: str,
    bw_hz: float | None = None,
) -> bytes:
    try:
        duration = float(duration_s)
        start_s = float(start_s)
        offset_hz = float(offset_hz)
    except (TypeError, ValueError) as exc:
        raise ValueError("некоректні параметри демодуляції") from exc
    duration = max(0.05, min(5.0, duration))
    sr = sess.sample_rate
    if abs(offset_hz) > sr * 0.5:
        raise ValueError("VFO поза смугою IQ-файлу")
    bw = float(bw_hz) if bw_hz else DEFAULT_BW.get(mode, 12500.0)
    bw = max(500.0, min(bw, 250_000.0, sr * 0.95))
    out_samples = int(round(duration * OUTPUT_SR))
    if out_samples <= 0:
        return b""
    target_bytes = out_samples * 2
    start = max(0.0, start_s)
    key = f"{sess.id}|{mode}|{offset_hz:.1f}|{bw:.1f}"
    with _DIGITAL_LOCK:
        now = time.monotonic()
        for k in [
            k for k, v in _DIGITAL_SESSIONS.items()
            if k != key and now - v[2] > _DIGITAL_IDLE
        ]:
            old = _DIGITAL_SESSIONS.pop(k, None)
            if old is not None:
                old[0].close()
        existing = _DIGITAL_SESSIONS.get(key)
        reuse = (
            existing is not None
            and existing[0].alive
            and abs(existing[1] - start) <= 0.05
        )
        fresh = not reuse
        if fresh:
            if existing is not None:
                existing[0].close()
                _DIGITAL_SESSIONS.pop(key, None)
            if len(_DIGITAL_SESSIONS) >= _DIGITAL_MAX:
                oldest_key = min(
                    _DIGITAL_SESSIONS, key=lambda k: _DIGITAL_SESSIONS[k][2]
                )
                _DIGITAL_SESSIONS.pop(oldest_key)[0].close()
            proc = _DsdFmeSync(mode)
            if start > 0.05:
                pre = min(0.5, start)
                warm = _digital_discriminator_pcm(
                    sess, start - pre, pre, offset_hz, bw
                )
                if warm:
                    proc.feed(warm)
                    time.sleep(0.11)
                    proc.clear_output()
            _DIGITAL_SESSIONS[key] = [proc, start, time.monotonic()]
        proc = _DIGITAL_SESSIONS[key][0]
        disc = _digital_discriminator_pcm(sess, start, duration, offset_hz, bw)
        if disc:
            proc.feed(disc)
        raw = proc.read_raw(target_bytes, 0.22 if fresh else 0.14)
        _DIGITAL_SESSIONS[key][1] = start + duration
        _DIGITAL_SESSIONS[key][2] = time.monotonic()
        return _raw_to_pcm16(raw, proc.channels, target_bytes)


# ---------------------------------------------------------------------------
# Offline signal finder
# ---------------------------------------------------------------------------
def scan_file(sess: IqFile, fft: int = 4096, threshold_db: float = 10.0) -> dict:
    n = _power_of_two(fft, low=256, high=8192)
    blocks = 48
    sr = sess.sample_rate
    max_start = max(0, sess.total_samples - n)
    power = np.zeros(n, dtype=np.float64)
    used = 0
    window = np.hanning(n).astype(np.float32)
    for i in range(blocks):
        start = int(round(max_start * (i / max(1, blocks - 1))))
        iq = _read_iq(sess, start, n)
        if len(iq) < n:
            if len(iq) == 0:
                continue
            iq = np.pad(iq, (0, n - len(iq)))
        spec = np.fft.fftshift(np.fft.fft(iq * window))
        power += np.abs(spec) ** 2
        used += 1
    if used == 0:
        return {"iq_id": sess.id, "signals": [], "fft": n, "threshold_db": threshold_db}
    power /= used
    db = 10.0 * np.log10(power + 1e-15)
    noise_db = float(np.median(db))
    rel = db - noise_db
    bin_hz = sr / n
    peaks: list[tuple[float, int, int]] = []
    for k in range(3, n - 3):
        level = rel[k]
        if level < threshold_db:
            continue
        if not (level >= rel[k - 3:k].max() and level >= rel[k + 1:k + 4].max()):
            continue
        # estimate -6 dB width around the peak
        left = k
        while left > 0 and rel[left] > level - 6.0:
            left -= 1
        right = k
        while right < n - 1 and rel[right] > level - 6.0:
            right += 1
        peaks.append((float(level), k, max(1, right - left)))
    peaks.sort(reverse=True)
    picked: list[dict] = []
    for level, k, width_bins in peaks:
        offset_hz = (k - n / 2.0 + 0.5) * bin_hz
        if any(abs(offset_hz - item["offset_hz"]) < max(bin_hz * 8.0, 8000.0) for item in picked):
            continue
        picked.append(
            {
                "offset_hz": float(offset_hz),
                "freq_hz": float(sess.center_freq + offset_hz) if sess.center_freq else None,
                "db": round(level, 1),
                "bandwidth_hz": round(width_bins * bin_hz, 0),
            }
        )
        if len(picked) >= 32:
            break
    return {
        "iq_id": sess.id,
        "signals": picked,
        "fft": n,
        "threshold_db": threshold_db,
        "sample_rate": sr,
        "center_freq": sess.center_freq,
    }


# ---------------------------------------------------------------------------
# Local (client-side) IQ file wrapper used by the GTK client when the server
# is not connected.  Same IqFile structure and DSP as the server engine.
# ---------------------------------------------------------------------------
def open_local_iq(path, fmt: str = "auto", sample_rate: float = 2_400_000,
                  center_freq: float = 0.0) -> IqFile:
    file_path = Path(path).expanduser()
    if not file_path.is_file():
        raise ValueError("Файл IQ не знайдено")
    fmt = (fmt or "auto").strip().lower()
    if fmt in ("", "auto"):
        ext = file_path.suffix.lower()
        if ext == ".wav":
            fmt = "wav_iq"
        elif ext in (".cu8", ".u8"):
            fmt = "cu8"
        elif ext in (".cs16", ".c16"):
            fmt = "cs16"
        elif ext in (".cf32", ".c32"):
            fmt = "cf32"
        else:
            fmt = "cu8"
    if fmt == "wav":
        fmt = "wav_iq"
    if fmt not in (*RAW_FORMATS, "wav_iq"):
        raise ValueError(f"Невідомий формат IQ: {fmt}")
    size = file_path.stat().st_size
    if size <= 0:
        raise ValueError("Порожній IQ-файл")
    if fmt == "wav_iq":
        kind, rate, data_offset, data_bytes = _probe_wav(file_path)
        bytes_per_iq = {"s16": 4, "f32": 8}[kind]
    else:
        rate = int(sample_rate)
        if rate < 8000 or rate > 100_000_000:
            raise ValueError("Некоректна частота дискретизації IQ (8 кГц–100 МГц)")
        kind = {"cu8": "u8", "cs16": "s16", "cf32": "f32"}[fmt]
        bytes_per_iq = {"u8": 2, "s16": 4, "f32": 8}[kind]
        data_offset = 0
        data_bytes = size - (size % bytes_per_iq)
    samples = data_bytes // bytes_per_iq
    if samples < 16:
        raise ValueError("Замало IQ-семплів для аналізу")
    try:
        center = float(center_freq)
    except (TypeError, ValueError):
        center = 0.0
    if not math.isfinite(center) or center < 0 or center > 100e9:
        center = 0.0
    return IqFile(
        id="local-" + uuid.uuid4().hex,
        name=file_path.name,
        path=file_path,
        format=fmt,
        kind=kind,
        sample_rate=float(rate),
        center_freq=center,
        data_offset=int(data_offset),
        total_samples=int(samples),
        bytes_per_iq=int(bytes_per_iq),
        size_bytes=int(size),
        persistent=True,
        meta=None,
    )
