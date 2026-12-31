# SPDX-License-Identifier: GPL-3.0-or-later
"""Multi-receiver panorama: run several SDRs as one wider receiver.

Every receiver is tuned to its own slice around the common virtual centre.  A
small pump task per receiver keeps its stream flowing and caches the latest
raw PSD; the VFO / demodulator reads from whichever receiver covers the tuned
frequency, while all receivers contribute their slice to one stitched
spectrum frame.  This is what turns two or more RTL-SDR / SDRplay receivers
into a single wide waterfall without changing the client protocol.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import inspect
import logging
import math
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .. import config
from .. import uvd as uvd_engine
from ..models import SdrInfo
from .base import (
    SPECTRUM_HI_DB,
    SPECTRUM_LO_DB,
    AudioChunk,
    SdrDevice,
    run_dsp_thread,
)
from .rtltcp import _flatten_baseline

log = logging.getLogger(__name__)

# Keep the outer edges of each dongle's passband out of the panorama: real
# tuners roll off there and the adjacent receiver overlaps into the trimmed
# region, so the seam is hidden and the two slices blend cleanly.
_USABLE_FRACTION = {
    "sdrplay": 0.92,
    "rtltcp": 0.90,
    "fobos": 0.92,
    "hackrf": 0.90,
    "b200": 0.92,
    "mock": 0.90,
}
_CENTER_OVERLAP_FRACTION = 0.25   # even device count: overlap of the two inner slices
_LEVEL_EMA = 0.25                 # smoothing of per-receiver level alignment


def usable_fraction(device: SdrDevice) -> float:
    driver = str(getattr(getattr(device, "info", None), "driver", "") or "").lower()
    return _USABLE_FRACTION.get(driver, 0.90)


def _device_gain_max(device: object) -> float:
    """Full RF gain range of one receiver (dB) for shared gain controls."""
    getter = getattr(device, "gain_max_db", None)
    try:
        value = float(getter()) if callable(getter) else float(getter)
    except Exception:  # noqa: BLE001
        value = 50.0
    return value if math.isfinite(value) and value > 0 else 50.0


def _device_rate_bounds(device: SdrDevice) -> tuple[int, int]:
    """Allowed IQ sample-rate range for a receiver driver."""
    info = getattr(device, "info", None)
    driver = str(getattr(info, "driver", "") or "").lower()
    max_rate = int(
        getattr(device, "max_sample_rate", 0)
        or getattr(info, "max_sample_rate", 0)
        or 3_200_000
    )
    if driver == "sdrplay":
        hi = min(3_200_000, max(2_000_000, max_rate))
        return 2_000_000, hi
    if driver == "fobos":
        lo = int(getattr(device, "min_sample_rate", 0) or 8_000_000)
        hi = max(lo, max_rate)
        return lo, hi
    if driver == "hackrf":
        lo = int(getattr(device, "min_sample_rate", 0) or 2_000_000)
        hi = max(lo, min(20_000_000, max_rate or 20_000_000))
        return lo, hi
    if driver == "b200":
        lo = int(getattr(device, "min_sample_rate", 0) or 1_000_000)
        hi = max(lo, min(56_000_000, max_rate or 56_000_000))
        return lo, hi
    if driver == "mock":
        lo = 240_000
        hi = max(lo, min(50_000_000, max_rate or 50_000_000))
        return lo, hi
    hi = min(3_200_000, max(240_000, max_rate))
    return 240_000, hi


def _device_rate_target(device: SdrDevice, desired: int | float | None) -> int:
    """Clamp/round a desired rate to one accepted by this receiver."""
    lo, hi = _device_rate_bounds(device)
    try:
        value = int(round(float(desired))) if desired else lo
    except (TypeError, ValueError):
        value = lo
    value = max(lo, min(hi, value))
    normalizer = getattr(device, "normalize_sample_rate", None)
    if callable(normalizer):
        try:
            snapped = int(normalizer(value))
            if snapped > 0:
                value = max(lo, min(hi, snapped))
        except Exception:  # noqa: BLE001
            pass
    return value


def _device_rate_choices(device: SdrDevice, current: int = 0) -> list[int]:
    """Reasonable IQ sample-rate presets for the per-device settings UI."""
    info = getattr(device, "info", None)
    driver = str(getattr(info, "driver", "") or "").lower()
    lo, hi = _device_rate_bounds(device)
    if driver == "fobos":
        raw = [8, 10, 12.5, 16, 20, 25, 32, 40, 50]
        if hi >= 64_000_000:
            raw.append(64)
        values = [int(r * 1_000_000) for r in raw]
    elif driver == "sdrplay":
        values = [2_000_000, 2_400_000, 3_200_000]
    elif driver == "hackrf":
        values = [2, 4, 8, 10, 12.5, 16, 20]
        values = [int(r * 1_000_000) for r in values]
    elif driver == "b200":
        values = [1, 2, 4, 8, 12.5, 16, 20, 25, 32, 40, 50, 56]
        values = [int(r * 1_000_000) for r in values]
    elif driver == "mock":
        values = [240_000, 480_000, 960_000, 1_200_000, 2_000_000, 2_400_000, 3_200_000,
                  4_800_000, 8_000_000, 10_000_000, 16_000_000, 20_000_000, 25_000_000,
                  32_000_000, 40_000_000, 50_000_000]
    else:
        values = [1_200_000, 2_000_000, 2_400_000, 3_200_000]
    out: list[int] = []
    for value in values + ([int(current)] if current else []):
        try:
            target = _device_rate_target(device, value)
        except Exception:  # noqa: BLE001
            continue
        if lo <= target <= hi and target not in out:
            out.append(target)
    out.sort()
    return out


def compute_layout(widths: list[float], overlap_fraction: float = _CENTER_OVERLAP_FRACTION) -> tuple[list[float], float]:
    """Place receiver slice centres around 0 and return (centres, half_span).

    Slices are laid out side by side (even counts overlap the two innermost
    slices slightly so the VFO at the virtual centre sits inside a receiver
    passband), then shifted as a group so the complete stitched union is
    symmetric ``[-half_span, +half_span]`` around the virtual centre.  Keeping
    the union centred (rather than clipping both sides to the narrower reach)
    preserves every receiver's full usable width, so unequal pairs such as
    Fobos 50 MS/s + HackRF 20 MS/s show the whole 64 MHz instead of 50 MHz.
    Odd counts put the widest receiver in the middle; even counts overlap the
    two innermost slices.
    """
    widths = [max(1.0, float(w)) for w in widths]
    n = len(widths)
    if n == 0:
        return [], 0.0
    if n == 1:
        return [0.0], widths[0] / 2.0

    x = [0.0] * n
    if n % 2 == 1:
        center = max(range(n), key=lambda i: widths[i])
        rest = sorted((i for i in range(n) if i != center), key=lambda i: widths[i], reverse=True)
        left: list[int] = []
        right: list[int] = []
        lsum = rsum = 0.0
        for i in rest:
            if lsum <= rsum:
                left.append(i)
                lsum += widths[i]
            else:
                right.append(i)
                rsum += widths[i]
        x[center] = 0.0
        pos = -widths[center] / 2.0
        for i in left:
            x[i] = pos - widths[i] / 2.0
            pos -= widths[i]
        pos = widths[center] / 2.0
        for i in right:
            x[i] = pos + widths[i] / 2.0
            pos += widths[i]
    else:
        order = sorted(range(n), key=lambda i: widths[i], reverse=True)
        left = []
        right = []
        lsum = rsum = 0.0
        for i in order:
            if lsum <= rsum:
                left.append(i)
                lsum += widths[i]
            else:
                right.append(i)
                rsum += widths[i]
        if not left or not right:
            return [0.0], widths[0] / 2.0

        wl = widths[left[0]]
        wr = widths[right[0]]
        overlap = overlap_fraction * min(wl, wr)
        c = max(0.0, ((wl + wr) / 2.0 - overlap) / 2.0)

        x[left[0]] = -c
        edge = -c - widths[left[0]] / 2.0
        for i in left[1:]:
            x[i] = edge - widths[i] / 2.0
            edge = x[i] - widths[i] / 2.0

        x[right[0]] = +c
        edge = c + widths[right[0]] / 2.0
        for i in right[1:]:
            x[i] = edge + widths[i] / 2.0
            edge = x[i] + widths[i] / 2.0

    edge_lo = min(x[i] - widths[i] / 2.0 for i in range(n))
    edge_hi = max(x[i] + widths[i] / 2.0 for i in range(n))
    mid = (edge_lo + edge_hi) / 2.0
    x = [xi - mid for xi in x]
    half_span = (edge_hi - edge_lo) / 2.0
    return x, half_span

def _extract_psd(chunk: AudioChunk) -> np.ndarray | None:
    """Raw PSD from a chunk, with a fallback for devices that only send bytes."""
    if chunk.psd_db is not None:
        try:
            arr = np.asarray(chunk.psd_db, dtype=np.float32)
            if arr.size > 1:
                return arr.copy()
        except Exception:  # noqa: BLE001
            pass
    if chunk.spectrum and chunk.spectrum_bins > 1:
        raw = np.frombuffer(bytes(chunk.spectrum), dtype=np.uint8).astype(np.float32)
        # MockDevice reports dB above floor in the usual display range.
        rel = raw / 255.0 * (SPECTRUM_HI_DB - SPECTRUM_LO_DB) + SPECTRUM_LO_DB
        return (rel - 80.0).astype(np.float32)
    return None


def _sample_psd(psd: np.ndarray, span: float, d: np.ndarray) -> np.ndarray:
    n = len(psd)
    if n <= 1:
        return np.full(len(d), float(psd[0]) if n else 0.0)
    pos = (d / (span / 2.0)) * ((n - 1) / 2.0) + (n - 1) / 2.0
    pos = np.clip(pos, 0.0, n - 1.0)
    return np.interp(pos, np.arange(n, dtype=np.float64), psd)


def _psd_noise_density_db(psd: np.ndarray, span_hz: float) -> float | None:
    """Robust noise power spectral density (dBFS/Hz) of a raw PSD slice.

    The median ignores narrow carriers; dividing by the FFT bin width makes
    the value independent of the receiver's sample rate so different radios
    can be auto-levelled to the same noise density.
    """
    try:
        arr = np.asarray(psd, dtype=np.float64)
        if arr.size < 2 or span_hz <= 0:
            return None
        bin_hz = float(span_hz) / float(arr.size)
        if bin_hz <= 0:
            return None
        value = float(np.median(arr)) - 10.0 * math.log10(bin_hz)
    except Exception:  # noqa: BLE001
        return None
    return value if math.isfinite(value) else None


def stitch_psd(
    slices: list[dict[str, Any]],
    half_span: float,
    out_bins: int,
    *,
    flatten: bool = False,
) -> bytes:
    """Combine placed raw PSD slices into one mapped panorama (uint8 bytes).

    Each slice has ``x`` (centre offset from the virtual centre), ``span``,
    ``usable``, ``psd`` (dBFS array) and ``offset_db`` (level alignment).
    """
    out_bins = max(16, int(out_bins))
    total = max(1.0, 2.0 * float(half_span))
    ys = -half_span + (np.arange(out_bins, dtype=np.float64) + 0.5) * (total / out_bins)
    acc = np.zeros(out_bins, dtype=np.float64)
    wsum = np.zeros(out_bins, dtype=np.float64)

    for item in slices:
        psd = np.asarray(item["psd"], dtype=np.float64) + float(item.get("offset_db") or 0.0)
        if len(psd) < 2:
            continue
        if flatten:
            # Normalise each receiver's baseline independently.  The global
            # stitched panorama can be much wider than one edge slice; a
            # single opening window over the whole width would otherwise
            # leave the narrow slice systematically brighter/darker.
            psd = psd - _flatten_baseline(psd)
            psd = psd - float(np.median(psd))
        span = float(item["span"])
        usable = float(item.get("usable") or span * 0.90)
        if span <= 0.0:
            continue
        x = float(item["x"])
        d = ys - x
        full_half = span / 2.0
        valid = np.abs(d) < full_half
        if not np.any(valid):
            continue
        dv = d[valid]
        vals = _sample_psd(psd, span, dv)
        margin = max((span - usable) / 2.0, 1e-9)
        inside = full_half - np.abs(dv)
        if span - usable <= 1e-6:
            weights = (inside > 0.0).astype(np.float64)
        else:
            weights = np.clip(inside / margin, 0.0, 1.0)
        acc[valid] += vals * weights
        wsum[valid] += weights

    out = np.full(out_bins, np.nan, dtype=np.float64)
    good = wsum > 1e-9
    out[good] = acc[good] / wsum[good]
    if not np.all(good):
        fill = float(np.nanmedian(out[good])) - 12.0 if np.any(good) else -120.0
        out[~good] = fill

    rel = out - float(np.median(out))

    scaled = (rel - SPECTRUM_LO_DB) / (SPECTRUM_HI_DB - SPECTRUM_LO_DB)
    return np.clip(scaled * 255.0, 0.0, 255.0).astype(np.uint8).tobytes()


@dataclass
class _Slot:
    device: SdrDevice
    role: str = "both"          # "both" | "spectrum" | "scan" | "uvd"
    usable_hz: float = 0.0
    span_hz: float = 0.0
    x: float = 0.0
    connected: bool = False
    error: str = ""
    target_center: int = 0
    target_mode: str = "nfm"
    physical_offset: float = 0.0
    desired_rate: int = 0
    bandwidth_hz: int | None = None
    io_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=4))
    psd_db: np.ndarray | None = None
    psd_span_hz: float = 0.0
    psd_time: float = 0.0
    level_db: float | None = None
    noise_density_db: float | None = None
    psd_floor_db: float | None = None
    worker: asyncio.Task | None = None

    @property
    def name(self) -> str:
        return str(getattr(self.device.info, "name", "") or self.device.info.id)


class MultiDevice(SdrDevice):
    """A virtual SDR made of several real receivers and a stitched panorama."""

    is_multi = True

    def __init__(self, devices: list[SdrDevice], *, preopened: bool = False) -> None:
        saved = config.receiver_settings()
        saved_roles = saved.get("device_roles") or {}
        self.slots: list[_Slot] = [
            _Slot(
                device=device,
                connected=bool(preopened),
                role=str(saved_roles.get(str(device.info.id), "both") or "both"),
            )
            for device in devices
        ]
        self._all_slot_count = len(self.slots)
        self._preopened = bool(preopened)
        self._opened = False
        self._closed = False
        self._center = 0
        self._mode = "nfm"
        self._user_offset = 0.0
        self._active: _Slot | None = None
        self._half_span = 0.0
        self._topo_lock = asyncio.Lock()
        self._topology_event = asyncio.Event()
        self._workers: list[asyncio.Task] = []
        self._rates_configured = False
        self._base_sample_rate = 0
        self._level_offsets: dict[int, float] | None = None
        # None = automatic RF gain (per-receiver AGC/default plus common
        # panorama noise-floor levelling); a number is the manual client gain.
        self._gain_db: float | None = next(
            (
                float(slot.device.info.gain_db)
                for slot in self.slots
                if slot.device.info.gain_db is not None
            ),
            None,
        )
        self._tune_gen = 0
        # Scanner works independently from the panorama/listen receiver(s):
        # set_scanning(True) routes tune/read/bandwidth to one scan slot while
        # the panorama keeps its own centre, mode and stitched spectrum.
        self._scanning = False
        self._scan_spectrum_only = False
        self._wideband_scan_slots: set[int] = set()
        self._scan_target: tuple[int, str] | None = None
        self._scan_active: _Slot | None = None
        self._extra_scan_slots: set[int] = set()
        self._last_reconn_notify: dict[int, float] = {}
        # UVD 740 MHz decoder: runs only while one connected slot has role "uvd".
        self._uvd = uvd_engine.UvdDecoder()
        self._uvd_publish: Any = None
        self._uvd_last_emit = 0.0
        self._uvd_last_total = 0
        self._iq_cu8_recording = False
        self._iq_record_slot_ids: set[str] = set()
        self._iq_tap_queue: asyncio.Queue = asyncio.Queue(maxsize=64)
        self.spectrum_fps = "30"
        self.channel_filter_window = config.normalize_filter_window(
            saved.get("filter_window", "blackman-harris-4")
        )
        self.channel_filter_order = config.normalize_filter_order(
            saved.get("filter_order", 0)
        )
        self.filter_audio = bool(saved.get("filter_audio", True))

        self.spectrum_bins = int(saved.get("fft") or 1024)
        self.spectrum_avg = int(saved.get("avg") or 8)
        self.spectrum_flatten = bool(saved.get("flatten", False))
        self.waterfall_avg = self.spectrum_avg
        self.waterfall_flatten = self.spectrum_flatten
        self.bandwidth_hz: int | None = None
        self.sample_rate = 0

        self.info = SdrInfo(
            id="multi",
            name=f"{len(self.slots)} SDR",
            driver="multi",
            min_freq=max(
                (int(getattr(s.device.info, "min_freq", 0) or 0) for s in self.slots),
                default=0,
            ),
            max_freq=min(
                (int(getattr(s.device.info, "max_freq", 9_000_000_000) or 9_000_000_000) for s in self.slots),
                default=0,
            ),
            sample_rate=0,
            tuner="",
            max_sample_rate=0,
            gain_db=self.slots[0].device.info.gain_db if self.slots else None,
        )
        self._layout(silent=True)
        self._update_info()

    # -- helpers ---------------------------------------------------------
    def _pano_slots(self, connected: bool = True) -> list[_Slot]:
        slots = [
            s for s in self.slots
            if s.role in ("both", "spectrum") and (not connected or s.connected)
        ]
        if not slots:
            # If every receiver was assigned to scanning, still keep a
            # panorama/listen fallback instead of leaving the client blind.
            slots = [
                s for s in self.slots
                if s.role == "scan" and (not connected or s.connected)
            ]
        return slots

    def _scan_slots(self, connected: bool = True) -> list[_Slot]:
        slots = [
            s for s in self.slots
            if s.role in ("both", "scan") and (not connected or s.connected)
        ]
        if not slots:
            slots = [
                s for s in self.slots
                if s.role == "spectrum" and (not connected or s.connected)
            ]
        return slots

    def _is_pano_slot(self, slot: _Slot) -> bool:
        return slot in self._pano_slots(connected=False)

    def _is_scan_slot(self, slot: _Slot) -> bool:
        return slot in self._scan_slots(connected=False)

    def _choose_scan_slot(self) -> _Slot | None:
        connected = [s for s in self.slots if s.connected]
        ordered = (
            [s for s in connected if s.role == "scan"]
            + [s for s in connected if s.role == "both"]
            + [s for s in connected if s.role == "spectrum"]
        )
        if not ordered:
            return None
        previous = self._scan_active
        if previous is not None and previous.connected and previous in ordered:
            return previous
        if previous is not None:
            self._drain_queue(previous.queue)
        return ordered[0]

    def _layout(self, silent: bool = False) -> None:
        for slot in self.slots:
            span = float(slot.desired_rate or getattr(slot.device, "sample_rate", 0) or getattr(slot.device.info, "sample_rate", 0) or 0)
            if span <= 0:
                span = float(slot.device.info.sample_rate or 240_000)
            slot.span_hz = span
            slot.usable_hz = span * usable_fraction(slot.device)
        connected = self._pano_slots(connected=True)
        connected_ids = {id(slot) for slot in connected}
        for slot in self.slots:
            if id(slot) not in connected_ids:
                slot.x = 0.0
        if not connected:
            self._half_span = 0.0
        elif len(connected) == 1:
            # With a single remaining receiver the panorama is its normal
            # full-width capture (not the trimmed multi-device slice).
            connected[0].x = 0.0
            self._half_span = connected[0].span_hz / 2.0
        else:
            widths = [slot.usable_hz for slot in connected]
            xs, half = compute_layout(
                widths, overlap_fraction=config.multi_overlap_fraction()
            )
            for slot, x in zip(connected, xs):
                slot.x = float(x)
            self._half_span = float(half)
        if not silent:
            self._update_info()

    def _update_info(self) -> None:
        self.info.connected = False
        if not self.slots:
            self.info.id = "multi"
            self.info.driver = "multi"
            self.info.name = "0 SDR"
            self.info.tuner = ""
            self.info.sample_rate = 0
            self.info.max_sample_rate = 0
            self.info.gain_db = None
            self.sample_rate = 0
            return
        n = len(self.slots)
        self.info.id = "multi"
        self.info.driver = "multi"
        self.info.name = f"{n} SDR: " + " + ".join(s.name for s in self.slots)
        self.info.tuner = " + ".join(
            str(getattr(s.device.info, "tuner", "") or getattr(s.device.info, "name", "") or s.device.info.driver)
            for s in self.slots
        )
        pano = self._pano_slots(connected=False)
        self.info.sample_rate = int(round(2.0 * self._half_span))
        self.info.max_sample_rate = int(round(sum(s.usable_hz for s in pano)))
        # The client uses sample_rate as the current panorama width and caps
        # its span choices at max_sample_rate.  Report the actual stitched
        # width for both so it draws/treats the frame as one wide receiver.
        self.info.max_sample_rate = self.info.sample_rate
        self.sample_rate = self.info.sample_rate
        self.info.gain_db = self._gain_db
        self.info.connected = any(s.connected for s in self.slots)

    # -- panorama slice labels ------------------------------------------
    def panorama_slices(self) -> list[dict]:
        """Frequency ranges of the receivers that currently feed the panorama.

        Each item is one connected panorama receiver in stitched-panorama
        coordinates: ``lo_hz..hi_hz`` is the clipped visible slice (usable
        width for two or more receivers, full width for one receiver).
        """
        pano = self._pano_slots(connected=True)
        if not pano:
            return []
        single = len(pano) == 1
        center_all = int(round(self._center or 0))
        stitch_lo = None
        stitch_hi = None
        if center_all and self._half_span > 0:
            stitch_lo = center_all - self._half_span
            stitch_hi = center_all + self._half_span
        slices: list[dict] = []
        for slot in pano:
            span = float(
                slot.span_hz
                or slot.desired_rate
                or getattr(slot.device, "sample_rate", 0)
                or getattr(slot.device.info, "sample_rate", 0)
                or 0.0
            )
            if span <= 0:
                continue
            if single:
                center = center_all or int(round(slot.target_center or getattr(slot.device, "center_freq", 0) or 0))
                width = span
            else:
                center = int(round((self._center or 0) + slot.x))
                width = float(slot.usable_hz or span * 0.90)
            half = width / 2.0
            lo = center - half
            hi = center + half
            if stitch_lo is not None and stitch_hi is not None:
                lo = max(lo, stitch_lo)
                hi = min(hi, stitch_hi)
                center = int(round((lo + hi) / 2.0))
            if hi <= lo:
                continue
            slices.append(
                {
                    "id": str(slot.device.info.id),
                    "name": slot.name,
                    "driver": str(slot.device.info.driver or ""),
                    "center_hz": center,
                    "span_hz": int(round(width)),
                    "lo_hz": int(round(lo)),
                    "hi_hz": int(round(hi)),
                    "noise_floor_db": (
                        round(slot.psd_floor_db, 1) if slot.psd_floor_db is not None else None
                    ),
                    "level_offset_db": (
                        round(self._level_offsets.get(id(slot), 0.0), 1)
                        if self._level_offsets else None
                    ),
                }
            )
        return slices

    # -- UVD 740 MHz decoder --------------------------------------------
    @staticmethod
    def _set_uvd_iq(slot: _Slot, enabled: bool) -> None:
        """Ask a receiver backend to emit raw cu8 IQ for the UVD decoder."""
        setter = getattr(slot.device, "set_iq_recording_enabled", None)
        if callable(setter):
            with contextlib.suppress(Exception):
                setter(bool(enabled))

    def set_uvd_publisher(self, callback: Any) -> None:
        self._uvd_publish = callback

    def _iq_slot_selected(self, slot: _Slot) -> bool:
        if not self._iq_cu8_recording:
            return False
        if not self._iq_record_slot_ids:
            return True
        return str(slot.device.info.id) in self._iq_record_slot_ids

    def _sync_iq_recording_slots(self) -> None:
        for slot in self.slots:
            want = slot.role == "uvd" or self._iq_slot_selected(slot)
            self._set_uvd_iq(slot, want)

    def set_iq_recording_enabled(
        self,
        enabled: bool,
        device_id: str | None = None,
        device_ids: list[str] | set[str] | tuple[str, ...] | None = None,
    ) -> None:
        """Enable raw cu8 IQ on selected receiver(s); empty id = all."""
        self._iq_cu8_recording = bool(enabled)
        ids: set[str] = set()
        if enabled:
            if device_ids:
                ids = {str(item) for item in device_ids if str(item).strip()}
            elif device_id:
                ids = {str(device_id)}
        self._iq_record_slot_ids = ids
        if enabled:
            self._iq_tap_queue = asyncio.Queue(maxsize=64)
        else:
            while not self._iq_tap_queue.empty():
                with contextlib.suppress(asyncio.QueueEmpty):
                    self._iq_tap_queue.get_nowait()
        self._sync_iq_recording_slots()

    def iq_record_devices(self) -> list[dict]:
        """Connected panorama receivers that can supply raw IQ to a file."""
        drivers = ("rtltcp", "rtlsdr", "sdrplay", "fobos", "hackrf", "b200")
        out: list[dict] = []
        for slot in self._pano_slots(connected=True):
            info = slot.device.info
            driver = str(getattr(info, "driver", "") or "").lower()
            if driver not in drivers:
                continue
            rate = int(
                getattr(slot.device, "sample_rate", 0)
                or slot.desired_rate
                or getattr(info, "sample_rate", 0)
                or 0
            )
            center = int(
                slot.target_center
                or getattr(slot.device, "_freq", 0)
                or 0
            )
            out.append({
                "id": str(info.id),
                "name": slot.name,
                "driver": driver,
                "sample_rate": float(rate),
                "center_hz": float(center),
                "active": slot is self._active,
            })
        return out

    def iq_tap_available(self) -> bool:
        return True

    async def iq_read_tagged_chunk(
        self, timeout: float = 0.5
    ) -> tuple[str, bytes] | None:
        queue = self._iq_tap_queue
        try:
            item = await asyncio.wait_for(queue.get(), timeout=timeout)
        except asyncio.TimeoutError:
            return None
        if isinstance(item, (tuple, list)) and len(item) == 2:
            dev_id, data = item
            if isinstance(data, (bytes, bytearray)):
                return str(dev_id or ""), bytes(data)
        if isinstance(item, (bytes, bytearray)):
            return "", bytes(item)
        return None

    async def iq_read_chunk(self, timeout: float = 0.5) -> bytes | None:
        tagged = await self.iq_read_tagged_chunk(timeout=timeout)
        return tagged[1] if tagged is not None else None

    def uvd_snapshot(self) -> dict:
        slot = next((s for s in self.slots if s.role == "uvd"), None)
        decoded = self._uvd.snapshot()
        result = {
            "selected": slot is not None,
            "running": False,
            "status": "Сканер не вибраний",
            "scanner_id": None,
            "scanner_name": None,
            "freq_hz": uvd_engine.UVD_FREQ_HZ,
            "sample_rate": 0,
            "messages": decoded["messages"],
            "messages_total": decoded["messages_total"],
            "last_message_ts": decoded["last_message_ts"],
        }
        if slot is None:
            return result
        rate = int(
            slot.desired_rate
            or getattr(slot.device, "sample_rate", 0)
            or 0
        )
        result.update(
            {
                "scanner_id": str(slot.device.info.id),
                "scanner_name": slot.name,
                "sample_rate": rate,
            }
        )
        if not slot.connected:
            result["status"] = "Сканер не підключений"
            return result
        result["running"] = True
        last_feed = self._uvd.last_feed_ts
        if last_feed and time.monotonic() - last_feed < 2.0:
            result["status"] = "Декодування 740 МГц"
        else:
            result["status"] = "Очікування IQ на 740 МГц"
        return result

    async def _publish_uvd(self, force: bool = False) -> None:
        callback = self._uvd_publish
        if not callable(callback):
            return
        snap = self.uvd_snapshot()
        total = int(snap.get("messages_total") or 0)
        now = time.monotonic()
        if not force:
            if total == self._uvd_last_total and now - self._uvd_last_emit < 1.0:
                return
            if now - self._uvd_last_emit < 0.2:
                return
        self._uvd_last_emit = now
        self._uvd_last_total = total
        try:
            result = callback({"type": "uvd", "uvd": snap})
            if inspect.isawaitable(result):
                await result
        except Exception:  # noqa: BLE001 - UVD UI updates must not break the pump
            log.debug("uvd: publish failed", exc_info=True)

    def _sync_call(self, slot: _Slot, method: str, *args, **kwargs) -> Any:
        fn = getattr(slot.device, method, None)
        if not callable(fn):
            return None
        try:
            return fn(*args, **kwargs)
        except Exception:  # noqa: BLE001
            log.exception("multi: %s.%s failed", slot.name, method)
            return None

    async def _apply_receiver_settings(self) -> None:
        for slot in self.slots:
            if not slot.connected:
                continue
            self._sync_call(slot, "set_spectrum_bins", self.spectrum_bins)
            self._sync_call(slot, "set_waterfall_config", avg=self.spectrum_avg, flatten=self.spectrum_flatten)
            if self.bandwidth_hz is not None:
                self._sync_call(slot, "set_bandwidth", self.bandwidth_hz)

    async def _apply_initial_rates(self) -> None:
        if self._rates_configured:
            return
        self._rates_configured = True
        saved = config.receiver_settings()
        desired = int(saved.get("sample_rate") or 0)
        overrides = saved.get("device_rates") or {}
        rates: list[int] = []
        pano_rates: list[int] = []
        for slot in self.slots:
            current = int(getattr(slot.device, "sample_rate", 0) or slot.device.info.sample_rate or 240_000)
            slot_id = str(slot.device.info.id)
            saved_rate = int(overrides.get(slot_id) or 0)
            driver = str(getattr(slot.device.info, "driver", "") or "").lower()
            if slot.role == "uvd":
                target = _device_rate_target(slot.device, uvd_engine.UVD_NOMINAL_RATE)
            elif saved_rate > 0:
                target = saved_rate
            elif driver in ("hackrf", "b200", "mock") and desired == 2_400_000 and current >= 8_000_000:
                # The global default panorama width (2.4 MHz) predates wideband
                # receivers; keep their configured 8 MS/s default unless a
                # per-device rate or an explicit other global rate was saved.
                target = current
            else:
                target = desired if desired >= 240_000 else current
            target = _device_rate_target(slot.device, target)
            slot.desired_rate = target
            setter = getattr(slot.device, "set_sample_rate", None)
            if slot.connected and callable(setter) and target != current:
                try:
                    result = setter(target)
                    if inspect.isawaitable(result):
                        result = await result
                    if not result:
                        log.warning("multi: %s rejected sample rate %s", slot.name, target)
                except Exception as exc:  # noqa: BLE001
                    log.warning("multi: cannot set %s sample rate %s: %s", slot.name, target, exc)
            rates.append(int(target))
            if slot.role in ("both", "spectrum"):
                pano_rates.append(int(target))
        chosen = pano_rates or rates
        self._base_sample_rate = int(round(sum(chosen) / max(1, len(chosen))) if chosen else 0)
        self._layout()
        self._update_info()

    async def _apply_saved_gain(self, slot: _Slot) -> bool:
        """Restore the per-device RF gain remembered for this receiver id.

        Also restores the optional separate LNA/VGA/AMP profile (HackRF,
        Fobos) and refreshes the multi-device manual gain reported to clients.
        """
        settings = config.receiver_settings()
        saved_gains = settings.get("device_gains") or {}
        saved_profiles = settings.get("device_gain_profiles") or {}
        slot_id = str(slot.device.info.id)
        applied = False
        if slot_id in saved_gains:
            setter = getattr(slot.device, "set_gain", None)
            if callable(setter):
                value = saved_gains[slot_id]
                try:
                    result = setter(value)
                    if inspect.isawaitable(result):
                        result = await result
                    if result is not False:
                        applied = True
                        if value is not None:
                            numeric = float(value)
                            if self._gain_db is None:
                                self._gain_db = numeric
                            elif abs(float(self._gain_db) - numeric) > 0.01:
                                # Different receivers remember different
                                # manual gains: no single multi value.
                                self._gain_db = None
                            self.info.gain_db = self._gain_db
                except Exception as exc:  # noqa: BLE001
                    log.warning("multi: cannot restore gain on %s: %s", slot.name, exc)
        profile = saved_profiles.get(slot_id)
        if isinstance(profile, dict):
            profile_setter = getattr(slot.device, "set_gain_profile", None)
            if callable(profile_setter):
                try:
                    result = profile_setter(
                        lna_db=profile.get("lna"),
                        vga_db=profile.get("vga"),
                        amp=profile.get("amp"),
                    )
                    if inspect.isawaitable(result):
                        result = await result
                    if result is not False:
                        applied = True
                except Exception as exc:  # noqa: BLE001
                    log.warning("multi: cannot restore gain profile on %s: %s", slot.name, exc)
        return applied

    async def _apply_saved_options(self, slot: _Slot) -> bool:
        saved = config.receiver_settings().get("device_options") or {}
        entry = saved.get(str(slot.device.info.id))
        if not isinstance(entry, dict) or not entry:
            return False
        setter = getattr(slot.device, "set_hardware_option", None)
        if not callable(setter):
            return False
        applied = False
        for key, value in entry.items():
            try:
                result = setter(key, value)
                if inspect.isawaitable(result):
                    result = await result
                if result:
                    applied = True
            except Exception as exc:  # noqa: BLE001
                log.warning("multi: cannot restore option %s on %s: %s", key, slot.name, exc)
        return applied

    async def _apply_saved_gains(self) -> None:
        for slot in self.slots:
            if slot.connected:
                await self._apply_saved_gain(slot)
                await self._apply_saved_options(slot)
        self.info.gain_db = self._gain_db

    @staticmethod
    def _drain_queue(queue: asyncio.Queue) -> None:
        while True:
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                return

    def _choose_slot(self, offset: float) -> _Slot | None:
        best: _Slot | None = None
        best_dist = float("inf")
        pano = self._pano_slots(connected=True)
        for slot in pano:
            dist = abs(offset - slot.x)
            if dist <= slot.usable_hz / 2.0 + 1e-6:
                if dist < best_dist:
                    best = slot
                    best_dist = dist
        if best is not None:
            return best
        for slot in pano:
            dist = abs(offset - slot.x)
            if dist < best_dist:
                best = slot
                best_dist = dist
        return best

    def _slot_compute_mode(self, slot: _Slot) -> str:
        """How much DSP a receiver needs right now.

        `full` — the VFO/listen receiver or the active scanner channel
        (demodulated audio + spectrum); `spectrum` — a panorama-only slice
        that still feeds the stitched waterfall but never needs audio; `skip`
        — scan-only receivers that are idle (just keep the stream drained).
        """
        if not slot.connected:
            return "skip"
        if self._scanning and id(slot) in self._wideband_scan_slots:
            return "spectrum"
        if (
            self._scan_spectrum_only
            and self._scanning
            and (slot is self._scan_active or id(slot) in self._extra_scan_slots)
        ):
            # Wideband prototype: the scanner demodulates the individual
            # channels itself, so the scanning receiver only needs spectrum
            # frames and raw IQ blocks.
            return "spectrum"
        if self._scanning and (slot is self._scan_active or id(slot) in self._extra_scan_slots):
            return "full"
        pano = self._pano_slots(connected=True)
        if slot in pano:
            return "full" if slot is self._active else "spectrum"
        return "skip"

    @staticmethod
    def _preopen_rate(slot: _Slot) -> int:
        if slot.role == "uvd":
            return _device_rate_target(slot.device, uvd_engine.UVD_NOMINAL_RATE)
        saved = config.receiver_settings()
        desired = int(saved.get("sample_rate") or 0)
        overrides = saved.get("device_rates") or {}
        slot_id = str(slot.device.info.id)
        current = int(getattr(slot.device, "sample_rate", 0) or slot.device.info.sample_rate or 240_000)
        saved_rate = int(overrides.get(slot_id) or 0)
        driver = str(getattr(slot.device.info, "driver", "") or "").lower()
        if saved_rate > 0:
            target = saved_rate
        elif driver in ("hackrf", "b200", "mock") and desired == 2_400_000 and current >= 8_000_000:
            target = current
        else:
            target = desired if desired >= 240_000 else current
        return _device_rate_target(slot.device, target)

    @staticmethod
    async def _apply_preopen_rate(slot: _Slot, target: int | None = None) -> None:
        # Fobos applies the rate metadata when closed, so its first open can
        # start directly at the configured 10+ MS/s instead of opening at
        # 8 MS/s and doing a risky live reconfiguration that sometimes needs
        # a full reconnect.
        if str(getattr(slot.device.info, "driver", "") or "").lower() != "fobos":
            return
        rate = int(target if target is not None else (slot.desired_rate or MultiDevice._preopen_rate(slot)))
        if rate <= 0:
            return
        setter = getattr(slot.device, "set_sample_rate", None)
        if not callable(setter):
            return
        with contextlib.suppress(Exception):
            result = setter(rate)
            if inspect.isawaitable(result):
                await result

    # -- lifecycle -------------------------------------------------------
    async def open(self) -> None:
        if self._opened:
            return
        self._closed = False
        preopened = self._preopened
        self._preopened = False
        if not preopened:
            async def _open_one(slot: _Slot) -> bool:
                previous_error = slot.error
                try:
                    if not slot.connected:
                        await self._apply_preopen_rate(slot, self._preopen_rate(slot))
                        await asyncio.wait_for(slot.device.open(), timeout=35.0)
                    slot.connected = True
                    slot.error = ""
                    slot.device.info.connected = True
                    return True
                except Exception as exc:  # noqa: BLE001
                    slot.connected = False
                    slot.error = str(exc)
                    slot.device.info.connected = False
                    with contextlib.suppress(Exception):
                        await slot.device.close()
                    if slot.error != previous_error:
                        log.warning("multi: cannot open %s: %s", slot.name, exc)
                    return False

            results = await asyncio.gather(*[_open_one(s) for s in self.slots])
            if not any(results):
                # Keep every detected receiver in the list: ScanEngine will
                # call open() again and the GUI keeps showing them as waiting.
                raise ConnectionError("no SDR devices could be opened yet")
        else:
            for slot in self.slots:
                slot.connected = True
                slot.error = ""
                slot.device.info.connected = True

        for slot in self.slots:
            slot.psd_db = None
            slot.psd_time = 0.0
            self._drain_queue(slot.queue)

        await self._apply_initial_rates()
        await self._apply_saved_gains()
        self._layout()
        await self._apply_receiver_settings()
        self._opened = True
        self._tune_gen += 1
        if not self._center:
            self._center = 100_000_000

        for slot in self.slots:
            if self._is_pano_slot(slot):
                slot.target_center = int(round(self._center + slot.x))
                slot.physical_offset = 0.0
            elif slot.role == "uvd":
                slot.target_center = uvd_engine.UVD_FREQ_HZ
                slot.target_mode = "nfm"
                slot.physical_offset = 0.0
                self._set_uvd_iq(slot, True)
                continue
            elif not slot.target_center:
                slot.target_center = int(round(self._center))
            slot.target_mode = self._mode
        self._workers = [
            asyncio.create_task(self._pump(slot), name=f"multi-{slot.device.info.id}")
            for slot in self.slots
        ]
        log.info(
            "multi-SDR ready: %s | span %.3f MHz | roles %s",
            self.info.name,
            self.info.sample_rate / 1e6,
            ", ".join(f"{s.device.info.id}={s.role}" for s in self.slots),
        )

    async def add_device(self, device: SdrDevice, sample_rate: int | None = None) -> bool:
        """Hot-add a newly plugged receiver to this virtual device."""
        if self._closed and self.slots:
            return False
        dev_id = str(device.info.id or "")
        if any(s.device.info.id == dev_id for s in self.slots):
            return False
        saved_cfg = config.receiver_settings()
        saved_roles = saved_cfg.get("device_roles") or {}
        saved_rates = saved_cfg.get("device_rates") or {}
        slot = _Slot(
            device=device,
            connected=False,
            role=str(saved_roles.get(dev_id, "both") or "both"),
        )
        saved = int(
            sample_rate
            or saved_rates.get(dev_id)
            or self._base_sample_rate
            or saved_cfg.get("sample_rate")
            or 2_400_000
        )
        slot.desired_rate = _device_rate_target(device, saved)
        slot.target_center = int(round(self._center)) if self._center else 100_000_000
        slot.target_mode = self._mode
        fps_setter = getattr(device, "set_spectrum_fps", None)
        if callable(fps_setter):
            with contextlib.suppress(Exception):
                fps_setter(self.spectrum_fps)
        filter_setter = getattr(device, "set_channel_filter", None)
        if callable(filter_setter):
            with contextlib.suppress(Exception):
                filter_setter(
                    window=self.channel_filter_window,
                    order=self.channel_filter_order,
                    audio=self.filter_audio,
                )
        self.slots.append(slot)
        self._layout()
        if not self._opened:
            return True
        slot.worker = asyncio.create_task(self._pump(slot), name=f"multi-{dev_id}")
        self._workers.append(slot.worker)
        log.info("multi: hot-added %s (role=%s, waiting for connection)", slot.name, slot.role)
        return True

    async def remove_device(self, dev_id: str) -> bool:
        """Remove a hot-unplugged receiver from the pool without stopping the rest."""
        if self._closed:
            return False
        slot = next((s for s in self.slots if str(s.device.info.id) == str(dev_id)), None)
        if slot is None:
            return False
        worker = slot.worker
        slot.worker = None
        if worker is not None:
            worker.cancel()
            self._workers = [task for task in self._workers if task is not worker]
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await worker
        self.slots.remove(slot)
        slot.connected = False
        slot.device.info.connected = False
        slot.psd_db = None
        slot.psd_time = 0.0
        self._drain_queue(slot.queue)
        async with slot.io_lock:
            with contextlib.suppress(Exception):
                await slot.device.close()
        if self._active is slot:
            self._active = None
        if self._scan_active is slot:
            self._scan_active = None
        if self._level_offsets is not None:
            self._level_offsets.pop(id(slot), None)
        self._workers = [task for task in self._workers if not task.done()]
        self._layout()
        self._update_info()
        log.info("multi: removed %s", slot.name)
        if self._opened:
            await self._on_topology_change()
        return True

    def iq_capable(self) -> bool:
        """Single connected panorama receiver can record raw IQ."""
        connected = self._pano_slots(connected=True)
        return (
            len(connected) == 1
            and str(connected[0].device.info.driver or "").lower()
            in ("rtltcp", "rtlsdr", "sdrplay", "fobos", "hackrf", "b200")
        )

    def span_choices(self, percents: tuple[float, ...] = (0.0, 10.0, 25.0, 50.0)) -> list[dict]:
        """Available panorama widths for each overlap percentage (2+ receivers)."""
        connected = self._pano_slots(connected=True)
        if len(connected) < 2:
            return []
        widths = [s.usable_hz for s in connected]
        current = round(config.multi_overlap_fraction() * 100.0, 2)
        values = sorted(set([float(p) for p in percents] + [current]))
        out: list[dict] = []
        for pct in values:
            if pct < 0.0 or pct > 50.0:
                continue
            _, half = compute_layout(widths, overlap_fraction=pct / 100.0)
            out.append({"percent": round(pct, 2), "span_hz": int(round(2.0 * half))})
        return out

    async def set_overlap(self, percent: float) -> bool:
        """Change two-receiver centre overlap live (0..50 %) and retune."""
        try:
            value = float(percent)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(value) or value < 0.0 or value > 50.0:
            return False
        config.save_receiver_settings({"multi_overlap_percent": value})
        self._level_offsets = None
        async with self._topo_lock:
            if self._closed or not self._opened:
                self._layout(silent=True)
                return True
            self._layout()
            connected = self._pano_slots(connected=True)
            if len(connected) >= 2 and self._center:
                await self._retune_locked()
            else:
                self._update_info()
                self._topology_event.set()
        log.info("multi: overlap %.1f%% -> span %.3f MHz", value, self.info.sample_rate / 1e6)
        return True

    async def close(self) -> None:
        self._closed = True
        self._opened = False
        self._topology_event.set()
        workers, self._workers = self._workers, []
        for task in workers:
            task.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
        for slot in self.slots:
            slot.worker = None
            slot.connected = False
            slot.psd_db = None
            slot.psd_time = 0.0
            self._drain_queue(slot.queue)
            with contextlib.suppress(Exception):
                await slot.device.close()
            slot.device.info.connected = False
        self._active = None
        self._scan_active = None
        self._scanning = False
        self._update_info()

    async def _pump(self, slot: _Slot) -> None:
        is_b200 = str(getattr(slot.device.info, "driver", "") or "").lower() == "b200"
        consecutive_failures = 0
        while not self._closed:
            try:
                if not slot.connected:
                    async with slot.io_lock:
                        await self._apply_preopen_rate(slot)
                        await asyncio.wait_for(slot.device.open(), timeout=35.0)
                        slot.device.info.connected = True
                        if slot.desired_rate:
                            setter = getattr(slot.device, "set_sample_rate", None)
                            if callable(setter):
                                try:
                                    res = setter(slot.desired_rate)
                                    if inspect.isawaitable(res):
                                        await res
                                except Exception as exc:  # noqa: BLE001
                                    log.warning("multi: cannot set %s sample rate on reconnect: %s", slot.name, exc)
                        # Re-apply settings lost by the reconnect.
                        await self._apply_saved_gain(slot)
                        await self._apply_saved_options(slot)
                        self._sync_call(slot, "set_spectrum_bins", self.spectrum_bins)
                        self._sync_call(slot, "set_waterfall_config", avg=self.spectrum_avg, flatten=self.spectrum_flatten)
                        slot_bw = slot.bandwidth_hz
                        if slot_bw is None and self._is_pano_slot(slot):
                            slot_bw = self.bandwidth_hz
                        if slot_bw is not None:
                            self._sync_call(slot, "set_bandwidth", slot_bw)
                        if self._scanning and slot is self._scan_active and self._scan_target:
                            center, mode = self._scan_target
                            phys_offset = 0.0
                        else:
                            center, mode = slot.target_center, slot.target_mode
                            phys_offset = slot.physical_offset
                        await slot.device.tune(center, mode)
                        slot.device.set_offset(phys_offset)
                        if slot.role == "uvd":
                            self._set_uvd_iq(slot, True)
                    slot.connected = True
                    slot.error = ""
                    slot.psd_db = None
                    consecutive_failures = 0
                    log.info("multi: %s connected", slot.name)
                    # Recompute panorama width (grow when a receiver returns)
                    # and retune all connected receivers to the new slices.
                    await self._on_topology_change()
                    continue

                gen = self._tune_gen
                if slot.role == "uvd":
                    # Dedicated UVD receiver: keep it on 740 MHz / 2 MS/s (or
                    # the nearest supported rate, e.g. 8 MS/s on Fobos) and
                    # feed raw cu8 IQ to the decoder.  It never participates in
                    # the panorama or frequency scanner.
                    setter = getattr(slot.device, "set_compute_mode", None)
                    if callable(setter):
                        with contextlib.suppress(Exception):
                            setter("skip")
                    self._set_uvd_iq(slot, True)
                    async with slot.io_lock:
                        chunk = await slot.device.read()
                    await asyncio.sleep(0)
                    if self._closed:
                        break
                    if gen != self._tune_gen or slot.role != "uvd":
                        continue
                    raw = chunk.iq_cu8
                    if raw:
                        rate = int(
                            getattr(slot.device, "sample_rate", 0)
                            or slot.desired_rate
                            or uvd_engine.UVD_NOMINAL_RATE
                        )
                        try:
                            await run_dsp_thread(lambda: self._uvd.feed(raw, rate))
                        except Exception:  # noqa: BLE001 - keep receiver alive
                            log.exception("uvd: decode failed on %s", slot.name)
                    await self._publish_uvd()
                    continue
                mode = self._slot_compute_mode(slot)
                iq_tap = self._iq_slot_selected(slot)
                if iq_tap and mode == "skip":
                    mode = "spectrum"
                scan_like = self._scanning and (
                    slot is self._scan_active or id(slot) in self._extra_scan_slots
                )
                # Scanner receivers never need more than two queued blocks
                # (settle + two-block measurement).  While the queue is full
                # drain raw samples instead of demodulating blocks the scanner
                # would discard anyway; this keeps multi-dongle scans light.
                if not iq_tap and (mode == "skip" or (
                    mode in ("full", "spectrum")
                    and scan_like
                    and slot.queue.qsize() >= 2
                )):
                    # Scan-only receiver while idle: keep its stream drained
                    # without running demodulation/FFT on every block.  This
                    # keeps several connected SDRs from starving the active
                    # receiver of CPU (which caused choppy live audio).
                    skipper = getattr(slot.device, "skip", None)
                    async with slot.io_lock:
                        if callable(skipper):
                            await skipper()
                        else:
                            await slot.device.read()
                    if self._closed:
                        break
                    # Some backends (SDRplay) can hand out buffered blocks
                    # without ever suspending; yield so the event loop keeps
                    # serving the active receiver and WebSocket clients.
                    await asyncio.sleep(0.002)
                    continue
                setter = getattr(slot.device, "set_compute_mode", None)
                if callable(setter):
                    with contextlib.suppress(Exception):
                        setter(mode)
                async with slot.io_lock:
                    chunk = await slot.device.read()
                # Yield after every block: some backends return buffered data
                # synchronously, and the active receiver must never starve the
                # scanner/control/WebSocket tasks.
                await asyncio.sleep(0)
                if self._closed:
                    break
                if gen != self._tune_gen:
                    # A retune happened while this block was in flight.
                    continue
                if iq_tap and chunk.iq_cu8:
                    self._enqueue(
                        self._iq_tap_queue,
                        (str(slot.device.info.id), bytes(chunk.iq_cu8)),
                    )
                psd = _extract_psd(chunk)
                if psd is not None:
                    now_psd = time.monotonic()
                    psd_span = float(chunk.psd_span_hz or chunk.spectrum_span_hz or slot.span_hz)
                    slot.psd_db = psd
                    slot.psd_span_hz = psd_span
                    slot.psd_time = now_psd
                    density = _psd_noise_density_db(psd, psd_span)
                    if density is not None:
                        slot.noise_density_db = (
                            density if slot.noise_density_db is None
                            else slot.noise_density_db * 0.8 + density * 0.2
                        )
                    try:
                        slot.psd_floor_db = float(np.percentile(psd, 25.0))
                    except Exception:  # noqa: BLE001
                        pass
                if math.isfinite(float(chunk.rssi)):
                    slot.level_db = float(chunk.rssi)
                if slot is self._active or (
                    self._scanning
                    and (slot is self._scan_active or id(slot) in self._extra_scan_slots)
                ):
                    self._enqueue(slot.queue, chunk)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                error_text = str(exc)
                if is_b200:
                    consecutive_failures += 1
                was_connected = slot.connected
                was_active = slot is self._active or (
                    self._scanning
                    and (slot is self._scan_active or id(slot) in self._extra_scan_slots)
                )
                self._extra_scan_slots.discard(id(slot))
                slot.connected = False
                slot.error = error_text
                slot.device.info.connected = False
                if slot.role == "uvd":
                    self._uvd.reset(keep_messages=True)
                with contextlib.suppress(Exception):
                    await slot.device.close()
                # A failed reconnect (not only a live stream failure) can
                # mean the helper process (rtl_tcp) is stuck serving a dead
                # client; let discovery restart it, throttled so a genuinely
                # missing dongle does not churn processes every second.
                notify_now = was_connected
                if not notify_now:
                    last_notify = self._last_reconn_notify.get(id(slot), 0.0)
                    if time.monotonic() - last_notify >= 8.0:
                        notify_now = True
                        self._last_reconn_notify[id(slot)] = time.monotonic()
                if notify_now:
                    notify = getattr(slot.device, "notify_failure", None)
                    if callable(notify):
                        with contextlib.suppress(Exception):
                            notify()
                if not self._closed:
                    if was_connected:
                        log.warning("multi: %s unavailable (%s); retrying", slot.name, exc)
                        # Only a real connected -> disconnected transition
                        # changes the topology. Failed reconnect attempts of
                        # an already waiting receiver must NOT retune the
                        # active receiver (that caused audio to hiccup every
                        # second while e.g. an RSP was unavailable).
                        await self._on_topology_change()
                        if was_active:
                            self._drain_queue(slot.queue)
                            self._enqueue(slot.queue, exc)
                    else:
                        log.debug("multi: %s still unavailable: %s", slot.name, exc)
                    # UHD B200 firmware/FPGA reload after a physical replug
                    # needs time to re-enumerate; retrying every second makes
                    # UHD fail with ihex_reader record handler errors.
                    if is_b200:
                        retry_s = 3.0 if consecutive_failures <= 1 else (
                            6.0 if consecutive_failures == 2 else 8.0
                        )
                    else:
                        retry_s = 1.0
                    await asyncio.sleep(retry_s)

    @staticmethod
    def _enqueue(queue: asyncio.Queue, item: Any) -> None:
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            with contextlib.suppress(asyncio.QueueFull):
                queue.put_nowait(item)

    # -- tuning ----------------------------------------------------------
    async def _tune_device_slot(
        self, slot: _Slot, center: int, mode: str, offset: float = 0.0
    ) -> None:
        if not slot.connected:
            return
        try:
            await asyncio.wait_for(slot.io_lock.acquire(), timeout=0.5)
        except asyncio.TimeoutError:
            # The receiver is still busy/reconnecting; its pump will pick up
            # the latest target once it is back online.
            return
        try:
            await slot.device.tune(int(center), str(mode or "nfm"))
            slot.device.set_offset(float(offset))
            drain = getattr(slot.device, "drain", None)
            if callable(drain):
                with contextlib.suppress(Exception):
                    result = drain(quiet=0.015, budget=0.08)
                    if inspect.isawaitable(result):
                        await result
        except Exception as exc:  # noqa: BLE001
            slot.connected = False
            slot.error = str(exc)
            slot.device.info.connected = False
            with contextlib.suppress(Exception):
                await slot.device.close()
            log.warning("multi: tune of %s failed: %s", slot.name, exc)
            notify = getattr(slot.device, "notify_failure", None)
            if callable(notify):
                with contextlib.suppress(Exception):
                    notify()
        finally:
            slot.io_lock.release()

    async def _tune_slot(self, slot: _Slot) -> None:
        await self._tune_device_slot(slot, slot.target_center, slot.target_mode, 0.0)

    async def _retune_scan_locked(self) -> None:
        """Tune only the active scanner receiver (lock held)."""
        if not self._scanning:
            return
        slot = self._choose_scan_slot()
        self._scan_active = slot
        if slot is None or not slot.connected or self._scan_target is None:
            return
        center, mode = self._scan_target
        slot.target_center = int(center)
        slot.target_mode = str(mode or "nfm")
        slot.physical_offset = 0.0
        self._tune_gen += 1
        await self._tune_device_slot(slot, center, mode, 0.0)
        self._drain_queue(slot.queue)

    def set_scan_spectrum_only(self, active: bool) -> None:
        """Let the scanner use raw wideband IQ while the scan receiver only
        computes its panorama spectrum (no single-VFO demodulation)."""
        self._scan_spectrum_only = bool(active)

    def set_wideband_scan_slot(self, slot: _Slot, active: bool) -> None:
        """Per-receiver wideband mode so several dongles can scan at once."""
        if active and self._scanning and slot.connected:
            self._wideband_scan_slots.add(id(slot))
        else:
            self._wideband_scan_slots.discard(id(slot))

    def set_scanning(self, active: bool) -> None:
        """Route tune/read/bandwidth to a scan receiver while panorama keeps running."""
        active = bool(active)
        if active == self._scanning:
            return
        self._wideband_scan_slots.clear()
        self._scanning = active
        if active:
            self._extra_scan_slots.clear()
            # Keep a dedicated panorama/VFO receiver alive for listening
            # while the scanner uses a different slot.
            pano = self._pano_slots(connected=True)
            if self._active is not None and (
                not self._active.connected or self._active not in pano
            ):
                self._active = None
            if self._active is None:
                chosen = self._choose_slot(self._user_offset)
                self._active = chosen if chosen in pano else None
            if self._active is not None:
                self._drain_queue(self._active.queue)
            self._scan_active = self._choose_scan_slot()
            if self._scan_active is not None:
                self._drain_queue(self._scan_active.queue)
        else:
            for extra in self.slots:
                if id(extra) in self._extra_scan_slots:
                    self._drain_queue(extra.queue)
            self._extra_scan_slots.clear()
            if self._scan_active is not None:
                self._drain_queue(self._scan_active.queue)
            self._scan_active = None

    async def _retune_locked(self) -> None:
        """Apply current layout positions to connected panorama receivers (lock held)."""
        connected = self._pano_slots(connected=True)
        if not connected:
            self._active = None
            self._user_offset = 0.0
            self._update_info()
            return
        self._tune_gen += 1
        gen = self._tune_gen
        for slot in connected:
            slot.target_center = int(round(self._center + slot.x)) if self._center else slot.target_center
            slot.target_mode = self._mode
            slot.physical_offset = 0.0
        await asyncio.gather(*[self._tune_slot(s) for s in connected])
        if gen != self._tune_gen:
            return
        if not any(s.connected for s in self._pano_slots(connected=True)):
            self._layout()
            self._active = None
            self._user_offset = 0.0
            return
        # A tune failure may have removed a receiver from the layout.
        if len(self._pano_slots(connected=True)) != len(connected):
            self._layout()
        for slot in connected:
            self._drain_queue(slot.queue)
        self._active = None
        limit = max(1.0, self.sample_rate * 0.47) if self.sample_rate > 0 else 0.0
        offset = max(-limit, min(limit, self._user_offset)) if limit > 0 else 0.0
        self._user_offset = offset
        selected = self._choose_slot(offset)
        if selected is not None:
            selected.physical_offset = offset - selected.x
            selected.device.set_offset(selected.physical_offset)
            self._active = selected
            self._drain_queue(selected.queue)

    async def _on_topology_change(self) -> None:
        """Recompute panorama width and retune when a receiver appears/disappears."""
        if self._closed or not self._opened:
            return
        async with self._topo_lock:
            if self._closed or not self._opened:
                return
            self._layout()
            if self._scanning:
                if self._scan_active is not None and not self._scan_active.connected:
                    self._scan_active = None
                await self._retune_scan_locked()
            if not any(s.connected for s in self._pano_slots(connected=True)):
                self._active = None
                self._user_offset = 0.0
                if not self._scanning:
                    self._tune_gen += 1
                for slot in self.slots:
                    self._drain_queue(slot.queue)
                self._update_info()
                self._topology_event.set()
                return
            await self._retune_locked()
            self._topology_event.set()

    async def tune(self, freq: int, mode: str) -> None:
        if not self._opened:
            raise RuntimeError("multi device is not open")
        async with self._topo_lock:
            if not self._opened:
                raise RuntimeError("multi device is not open")
            if self._scanning:
                self._scan_target = (int(freq), str(mode or "nfm"))
                await self._retune_scan_locked()
                return
            self._center = int(freq)
            self._mode = str(mode or "nfm")
            self._user_offset = 0.0
            self._layout()
            await self._retune_locked()

    def set_offset(self, hz: float) -> bool:
        try:
            value = float(hz)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(value):
            return False
        if self._scanning:
            slot = self._scan_active or self._choose_scan_slot()
            if slot is None:
                return False
            limit = max(1.0, slot.span_hz * 0.47)
            value = max(-limit, min(limit, value))
            self._scan_active = slot
            result = slot.device.set_offset(value)
            self._tune_gen += 1
            self._drain_queue(slot.queue)
            return True if result is None else bool(result)
        limit = max(1.0, self.sample_rate * 0.47)
        value = max(-limit, min(limit, value))
        self._user_offset = value
        chosen = self._choose_slot(value)
        if chosen is None:
            return False
        previous = self._active
        if previous is not None and previous is not chosen:
            previous.physical_offset = 0.0
            previous.device.set_offset(0.0)
        if chosen is not previous:
            self._drain_queue(chosen.queue)
        chosen.physical_offset = value - chosen.x
        result = chosen.device.set_offset(chosen.physical_offset)
        self._active = chosen
        return True if result is None else bool(result)

    async def set_device_config(
        self,
        dev_id: object,
        *,
        role: object = None,
        sample_rate: object = None,
    ) -> bool:
        """Change one receiver's work role and/or IQ rate while running."""
        if self._closed:
            return False
        target_id = str(dev_id or "")
        slot = next((s for s in self.slots if str(s.device.info.id) == target_id), None)
        if slot is None:
            return False
        new_role: str | None = None
        if role is not None:
            new_role = str(role).strip().lower()
            if new_role not in ("both", "spectrum", "scan", "uvd"):
                return False
        requested_rate: int | None = None
        if sample_rate is not None:
            try:
                requested = int(float(sample_rate))
            except (TypeError, ValueError):
                return False
            if requested < 240_000 or requested > 64_000_000:
                return False
            requested_rate = requested

        changed = False
        async with self._topo_lock:
            old_role = slot.role
            became_uvd = False
            left_uvd = False
            if new_role == "uvd" and old_role != "uvd":
                # The UVD decoder uses one dedicated scanner at a time.
                saved_roles = dict(config.receiver_settings().get("device_roles") or {})
                for other in self.slots:
                    if other is not slot and other.role == "uvd":
                        other.role = "both"
                        saved_roles[str(other.device.info.id)] = "both"
                        changed = True
                slot.role = "uvd"
                saved_roles[str(slot.device.info.id)] = "uvd"
                config.save_receiver_settings({"device_roles": saved_roles})
                changed = True
                became_uvd = True
            elif new_role is not None and new_role != slot.role:
                slot.role = new_role
                changed = True
                saved_roles = dict(config.receiver_settings().get("device_roles") or {})
                saved_roles[str(slot.device.info.id)] = new_role
                config.save_receiver_settings({"device_roles": saved_roles})
                if old_role == "uvd":
                    left_uvd = True

            if slot.role == "uvd":
                # UVD always needs 2 MS/s (or the nearest supported rate,
                # e.g. 8 MS/s on Fobos SDR), so ignore per-device rate edits.
                target_rate = _device_rate_target(
                    slot.device, uvd_engine.UVD_NOMINAL_RATE
                )
            elif requested_rate is not None:
                target_rate = _device_rate_target(slot.device, requested_rate)
            elif left_uvd:
                target_rate = _device_rate_target(
                    slot.device, self._preopen_rate(slot)
                )
            else:
                target_rate = None

            if target_rate is not None:
                old_rate = int(
                    slot.desired_rate or getattr(slot.device, "sample_rate", 0) or 0
                )
                current_rate = int(getattr(slot.device, "sample_rate", 0) or 0)
                if target_rate != old_rate or target_rate != current_rate:
                    slot.desired_rate = target_rate
                    changed = True
                    if slot.role != "uvd" and requested_rate is not None:
                        saved_rates = dict(
                            config.receiver_settings().get("device_rates") or {}
                        )
                        saved_rates[str(slot.device.info.id)] = target_rate
                        config.save_receiver_settings({"device_rates": saved_rates})
                    setter = getattr(slot.device, "set_sample_rate", None)
                    if slot.connected and callable(setter):
                        try:
                            async with slot.io_lock:
                                result = setter(target_rate)
                                if inspect.isawaitable(result):
                                    result = await result
                        except Exception as exc:  # noqa: BLE001
                            log.warning(
                                "multi: cannot set %s rate %s: %s",
                                slot.name, target_rate, exc,
                            )

            if slot.role == "uvd":
                slot.target_center = uvd_engine.UVD_FREQ_HZ
                slot.target_mode = "nfm"
                slot.physical_offset = 0.0
                self._set_uvd_iq(slot, True)
                if became_uvd or left_uvd:
                    self._uvd.reset()
                    self._uvd_last_total = 0
            elif left_uvd:
                self._uvd.reset()
                self._uvd_last_total = 0
                self._sync_iq_recording_slots()

            if not changed:
                return True
            self._layout()
            if not self._opened:
                self._update_info()
                return True
            if self._scanning:
                if slot is self._scan_active and not slot.connected:
                    self._scan_active = None
                await self._retune_scan_locked()
            if self._center and any(s.connected for s in self._pano_slots(connected=True)):
                await self._retune_locked()
            else:
                self._update_info()
            if slot.role == "uvd" and slot.connected:
                await self._tune_device_slot(
                    slot, uvd_engine.UVD_FREQ_HZ, "nfm", 0.0
                )
                self._drain_queue(slot.queue)
        log.info(
            "multi: device %s config -> role=%s rate=%s",
            slot.name, slot.role, slot.desired_rate,
        )
        return True

    # -- data path -------------------------------------------------------
    def notify_failure(self) -> None:
        """Ask all currently disconnected backends to restart their source."""
        for slot in self.slots:
            if slot.connected:
                continue
            notify = getattr(slot.device, "notify_failure", None)
            if callable(notify):
                with contextlib.suppress(Exception):
                    notify()

    async def read(self) -> AudioChunk:
        if not self._opened:
            raise RuntimeError("multi device is not open")
        while True:
            if self._closed:
                raise ConnectionError("multi: closed")
            if self._scanning:
                slot = self._scan_active
                if slot is None or not slot.connected or not self._is_scan_slot(slot):
                    slot = self._choose_scan_slot()
                    if slot is not None:
                        self._scan_active = slot
            else:
                slot = self._active
                if slot is not None and not self._is_pano_slot(slot):
                    self._active = None
                    slot = None
            if slot is None or not slot.connected:
                if any(s.connected for s in self.slots):
                    # Topology change is in progress; wait until it promotes
                    # a connected receiver.
                    await asyncio.sleep(0.05)
                    continue
                # All receivers are temporarily unplugged. Their pump tasks
                # keep retrying; wait for the first one to return instead of
                # tearing down the whole engine and spamming the client with
                # "no receivers connected".
                self._topology_event.clear()
                if any(s.connected for s in self.slots):
                    continue
                try:
                    await asyncio.wait_for(self._topology_event.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    pass
                continue
            try:
                item = await asyncio.wait_for(slot.queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                if self._closed:
                    raise ConnectionError("multi: closed")
                continue
            current = self._scan_active if self._scanning else self._active
            if current is not slot or not slot.connected:
                # Active receiver changed while this frame was queued.
                continue
            if isinstance(item, BaseException):
                if any(s.connected for s in self.slots):
                    # Another receiver is available; topology change will
                    # switch to it on the next loop iteration.
                    continue
                raise ConnectionError(f"multi: {slot.name}: {item}")
            chunk: AudioChunk = item
            pano = self._pano_slots(connected=True)
            if len(pano) > 1 and slot in pano:
                self._attach_stitched_spectrum(slot, chunk)
            return chunk

    async def skip(self) -> None:
        await asyncio.sleep(0.03)
        slot = self._scan_active if self._scanning else self._active
        if slot is not None:
            self._drain_queue(slot.queue)

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        slot = self._scan_active if self._scanning else self._active
        if slot is not None:
            self._drain_queue(slot.queue)
        return 0

    def _stitched_ready(self, active: _Slot | None = None) -> list[_Slot]:
        now = time.monotonic()
        ready = [
            s for s in self._pano_slots(connected=True)
            if s.psd_db is not None
            and len(s.psd_db) > 1
            and s.span_hz > 0
            and (s is active or (s.connected and now - s.psd_time < 3.0))
        ]
        ready.sort(key=lambda s: s.x)
        return ready

    def _stitched_bytes(self, ready: list[_Slot]) -> tuple[bytes, float]:
        # Receiver levels must line up at the seams, otherwise one dongle's
        # slice looks like a bright/dark step in the panorama.
        #
        # Both auto and manual gain: align each slice's noise floor to the
        # first receiver.  This uses the measured PSD baseline per receiver
        # (characteristic of its tuner/ADC/gain chain), so RTL-SDR, SDRplay,
        # Fobos and HackRF all show the same brightness even without an
        # overlap between outer slices and even though their reports differ
        # greatly at the same manual dB setting.  The overlap-based chain is
        # only a fallback for a receiver that has not produced a PSD yet.
        first = ready[0]
        raw_offsets: dict[int, float] = {}
        use_floor_leveling = True
        if use_floor_leveling:
            floors: list[float] = []
            for slot in ready:
                floor = slot.psd_floor_db
                if floor is None and slot.psd_db is not None:
                    try:
                        floor = float(np.percentile(slot.psd_db, 25.0))
                    except Exception:  # noqa: BLE001
                        floor = None
                floors.append(float(floor) if floor is not None and math.isfinite(floor) else math.nan)
            if all(math.isfinite(value) for value in floors):
                reference = floors[0]
                for slot, floor in zip(ready, floors):
                    raw_offsets[id(slot)] = reference - floor
            else:
                use_floor_leveling = False
        if not use_floor_leveling:
            raw_offsets[id(first)] = 0.0
            for prev, cur in zip(ready, ready[1:]):
                prev_off = raw_offsets[id(prev)]
                diff = self._overlap_diff(prev, cur, prev_off)
                raw_offsets[id(cur)] = prev_off + (diff if diff is not None else 0.0)
        # The first slice defines the reference level; smooth each follower's
        # alignment over time so seam brightness stays stable.
        if self._level_offsets is None:
            self._level_offsets = {}
        offsets: dict[int, float] = {}
        for slot in ready:
            key = id(slot)
            target = raw_offsets[key]
            if slot is first:
                value = 0.0
            elif key in self._level_offsets:
                old = self._level_offsets[key]
                value = old + (target - old) * _LEVEL_EMA
            else:
                value = target
            offsets[key] = value
            self._level_offsets[key] = value

        slices = [
            {
                "x": s.x,
                "span": float(s.psd_span_hz or s.span_hz),
                "usable": s.usable_hz,
                "psd": s.psd_db,
                "offset_db": offsets.get(id(s), 0.0),
            }
            for s in ready
        ]
        panorama = stitch_psd(
            slices,
            self._half_span,
            int(self.spectrum_bins),
            flatten=self.spectrum_flatten,
        )
        return panorama, 2.0 * self._half_span

    def _attach_stitched_spectrum(self, active: _Slot, chunk: AudioChunk) -> None:
        # Prefer the chunk's own PSD over the cached one for the active slot.
        psd = _extract_psd(chunk)
        if psd is None and not chunk.spectrum:
            return
        if psd is not None:
            active.psd_db = psd
            active.psd_span_hz = float(chunk.psd_span_hz or chunk.spectrum_span_hz or active.span_hz)
            active.psd_time = time.monotonic()

        ready = self._stitched_ready(active)
        if not ready:
            return
        panorama, span = self._stitched_bytes(ready)
        chunk.spectrum = panorama
        chunk.spectrum_bins = len(panorama)
        chunk.spectrum_span_hz = span

    def spectrum_source_separate(self) -> bool:
        """True while the scanner uses a receiver outside the panorama group."""
        if not self._scanning or self._scan_active is None:
            return False
        return self._scan_active not in self._pano_slots(connected=True)

    def extra_scan_views(self) -> list["MultiScanSlotView"]:
        """Connected scan-role receivers besides the primary scanner slot."""
        if not self._scanning:
            return []
        views: list["MultiScanSlotView"] = []
        for slot in self.slots:
            if slot.role != "scan" or not slot.connected:
                continue
            if slot is self._scan_active:
                continue
            views.append(MultiScanSlotView(self, slot))
        return views

    def register_extra_scan_slot(self, slot: _Slot, active: bool) -> None:
        if active and self._scanning and slot.connected and slot is not self._scan_active:
            self._extra_scan_slots.add(id(slot))
            slot.psd_time = 0.0
        else:
            self._extra_scan_slots.discard(id(slot))

    async def scan_tune(self, slot: _Slot, freq: int, mode: str) -> None:
        if not self._opened:
            raise RuntimeError("multi device is not open")
        slot.target_center = int(freq)
        slot.target_mode = str(mode or "nfm")
        slot.physical_offset = 0.0
        await self._tune_device_slot(slot, slot.target_center, slot.target_mode, 0.0)
        self._drain_queue(slot.queue)

    def scan_set_bandwidth(self, slot: _Slot, hz: int | None) -> None:
        slot.bandwidth_hz = hz
        self._sync_call(slot, "set_bandwidth", hz)

    def scan_skip(self, slot: _Slot) -> None:
        self._drain_queue(slot.queue)

    async def scan_drain(self, slot: _Slot, quiet: float = 0.02, budget: float = 0.08) -> int:
        # The MultiDevice pump is the ONLY reader of slot.device.  Calling
        # device.drain() here raced with its in-flight read() on the same
        # socket/buffer (concurrent StreamReader reads raised and tore the
        # receiver down after a few wideband batches).  Tuning already
        # drains the device under slot.io_lock; clearing the queue is enough.
        self._drain_queue(slot.queue)
        return 1

    async def scan_read(self, slot: _Slot) -> AudioChunk:
        if not self._opened:
            raise RuntimeError("multi device is not open")
        while True:
            if self._closed:
                raise ConnectionError("multi: closed")
            if not slot.connected:
                raise ConnectionError(f"multi: {slot.name}: receiver unavailable")
            try:
                item = await asyncio.wait_for(slot.queue.get(), timeout=1.0)
            except asyncio.TimeoutError as exc:
                if self._closed:
                    raise ConnectionError("multi: closed") from exc
                if not slot.connected:
                    raise ConnectionError(f"multi: {slot.name}: receiver unavailable") from exc
                continue
            if isinstance(item, BaseException):
                raise ConnectionError(f"multi: {slot.name}: {item}")
            return item

    def listen_stream_separate(self) -> bool:
        """True while a panorama receiver keeps the manual VFO audio alive."""
        if not self.spectrum_source_separate():
            return False
        slot = self._active
        return (
            slot is not None
            and slot.connected
            and slot is not self._scan_active
            and self._is_pano_slot(slot)
        )

    async def listen_read(self) -> AudioChunk | None:
        """Next VFO audio block from the panorama receiver while scanning.

        The scanner consumes `read()` (the scan slot) and the stitched
        panorama is emitted by `panorama_frame()`; this method lets the scan
        engine relay live audio for the manually tuned VFO frequency in
        parallel when the two roles live on different SDRs.
        """
        if not self.listen_stream_separate():
            return None
        slot = self._active
        if slot is None:
            return None
        try:
            item = await asyncio.wait_for(slot.queue.get(), timeout=0.5)
        except asyncio.TimeoutError:
            return None
        if self._closed:
            raise ConnectionError("multi: closed")
        if not self.listen_stream_separate() or self._active is not slot:
            return None
        if isinstance(item, BaseException):
            return None
        return item

    def panorama_frame(self) -> dict | None:
        """Latest stitched panorama from cached PSDs of the panorama group."""
        if not self._opened:
            return None
        ready = self._stitched_ready(None)
        if not ready:
            return None
        data, span = self._stitched_bytes(ready)
        center = int(round(self._center or 100_000_000))
        return {
            "data": data,
            "bins": len(data),
            "span_hz": float(span),
            "freq": center,
            "tuned": int(round(center + self._user_offset)),
            "offset": float(self._user_offset),
            "mode": self._mode,
        }

    @staticmethod
    def _overlap_diff(prev: _Slot, cur: _Slot, prev_align: float) -> float | None:
        span_p = float(prev.psd_span_hz or prev.span_hz)
        span_c = float(cur.psd_span_hz or cur.span_hz)
        if span_p <= 0 or span_c <= 0 or prev.psd_db is None or cur.psd_db is None:
            return None
        lo = max(prev.x - span_p / 2.0, cur.x - span_c / 2.0)
        hi = min(prev.x + span_p / 2.0, cur.x + span_c / 2.0)
        if hi - lo < max(span_p, span_c) * 0.005:
            return None
        eps = (hi - lo) * 0.02
        ys = np.linspace(lo + eps, hi - eps, 33)
        vp = _sample_psd(np.asarray(prev.psd_db, dtype=np.float64), span_p, ys - prev.x) + prev_align
        vc = _sample_psd(np.asarray(cur.psd_db, dtype=np.float64), span_c, ys - cur.x)
        diff = float(np.median(vp - vc))
        if not math.isfinite(diff):
            return None
        return max(-40.0, min(40.0, diff))

    # -- settings --------------------------------------------------------
    def sample_rate_limit(self) -> int:
        """Largest panorama width the panorama receivers can be asked for."""
        total = 0
        for slot in self._pano_slots(connected=True):
            _, hi = _device_rate_bounds(slot.device)
            total += hi
        if total > 0:
            return int(total)
        return int(self.info.max_sample_rate or 3_200_000)

    def set_spectrum_bins(self, bins: int) -> None:
        bins = int(bins)
        if 128 <= bins <= 4096 and (bins & (bins - 1)) == 0:
            if bins != self.spectrum_bins:
                self.spectrum_bins = bins
                for slot in self.slots:
                    self._sync_call(slot, "set_spectrum_bins", bins)

    def set_waterfall_config(self, avg: int | None = None, flatten: bool | None = None) -> None:
        if avg is not None:
            try:
                self.spectrum_avg = max(1, min(12, int(avg)))
            except (TypeError, ValueError):
                pass
        if flatten is not None:
            self.spectrum_flatten = bool(flatten)
        self.waterfall_avg = self.spectrum_avg
        self.waterfall_flatten = self.spectrum_flatten
        for slot in self.slots:
            self._sync_call(slot, "set_waterfall_config", avg=self.spectrum_avg, flatten=self.spectrum_flatten)

    def set_spectrum_fps(self, fps) -> bool:
        self.spectrum_fps = config.normalize_spectrum_fps(fps)
        ok = False
        for slot in self.slots:
            setter = getattr(slot.device, "set_spectrum_fps", None)
            if callable(setter):
                try:
                    ok = bool(setter(self.spectrum_fps)) or ok
                except Exception:  # noqa: BLE001
                    pass
        return ok

    def set_channel_filter(self, window=None, order=None, audio=None) -> bool:
        if window is not None:
            self.channel_filter_window = config.normalize_filter_window(window)
        if order is not None:
            self.channel_filter_order = config.normalize_filter_order(order)
        if audio is not None:
            self.filter_audio = bool(audio)
        ok = False
        for slot in self.slots:
            setter = getattr(slot.device, "set_channel_filter", None)
            if callable(setter):
                try:
                    ok = bool(
                        setter(
                            window=self.channel_filter_window,
                            order=self.channel_filter_order,
                            audio=self.filter_audio,
                        )
                    ) or ok
                except Exception:  # noqa: BLE001
                    pass
        return ok

    def set_bandwidth(self, hz: int | None) -> None:
        if hz is None:
            value: int | None = None
        else:
            try:
                value = int(hz)
            except (TypeError, ValueError):
                return
            if not (500 <= value <= 250_000):
                return
        if not self._scanning:
            self.bandwidth_hz = value
            targets = self._pano_slots(connected=True) or self.slots
        else:
            targets = [self._scan_active] if self._scan_active is not None else []
        for slot in targets:
            slot.bandwidth_hz = value
            self._sync_call(slot, "set_bandwidth", value)

    def gain_max_db(self) -> float:
        """Shared RF gain ceiling: the smallest maximum among connected SDRs."""
        connected = [slot for slot in self.slots if slot.connected]
        targets = connected or list(self.slots)
        if not targets:
            return 50.0
        return min(_device_gain_max(slot.device) for slot in targets)

    async def set_gain(self, db: float | None) -> bool:
        if db is None:
            value: float | None = None
        else:
            try:
                value = float(db)
            except (TypeError, ValueError):
                return False
            if not math.isfinite(value):
                return False
            value = max(0.0, min(self.gain_max_db(), value))
        ok = False
        saved_gains = dict(config.receiver_settings().get("device_gains") or {})
        saved_profiles = dict(
            config.receiver_settings().get("device_gain_profiles") or {}
        )
        saved_gains_changed = False
        profiles_changed = False
        for slot in self.slots:
            setter = getattr(slot.device, "set_gain", None)
            if not callable(setter):
                continue
            try:
                result = setter(value)
                if inspect.isawaitable(result):
                    result = await result
                if result:
                    ok = True
                    if slot.connected:
                        slot_id = str(slot.device.info.id)
                        saved_gains[slot_id] = value
                        if saved_profiles.pop(slot_id, None) is not None:
                            profiles_changed = True
                        saved_gains_changed = True
            except Exception as exc:  # noqa: BLE001
                log.warning("multi: set gain on %s failed: %s", slot.name, exc)
        if saved_gains_changed or profiles_changed:
            config.save_receiver_settings({
                "device_gains": saved_gains,
                "device_gain_profiles": saved_profiles,
            })
        if ok:
            self._gain_db = value
            self.info.gain_db = value
            self._level_offsets = None
        return ok

    async def set_device_gain_profile(
        self,
        dev_id: object = None,
        *,
        lna_db: object = None,
        vga_db: object = None,
        amp: object = None,
    ) -> bool:
        """Apply separate LNA / VGA / RF-AMP stages to one receiver."""
        target_id = str(dev_id or "")
        slots = [
            s for s in self.slots
            if not target_id or str(s.device.info.id) == target_id
        ]
        ok = False
        saved_profiles = dict(
            config.receiver_settings().get("device_gain_profiles") or {}
        )
        changed = False
        for slot in slots:
            setter = getattr(slot.device, "set_gain_profile", None)
            if not callable(setter):
                continue
            try:
                async with slot.io_lock:
                    result = setter(lna_db=lna_db, vga_db=vga_db, amp=amp)
                    if inspect.isawaitable(result):
                        result = await result
            except Exception as exc:  # noqa: BLE001
                log.warning("multi: set gain profile on %s failed: %s", slot.name, exc)
                continue
            if result:
                ok = True
                getter = getattr(slot.device, "gain_profile", None)
                prof = getter() if callable(getter) else None
                if isinstance(prof, dict):
                    saved_profiles[str(slot.device.info.id)] = {
                        "lna": prof.get("lna_db"),
                        "vga": prof.get("vga_db"),
                        "amp": prof.get("amp"),
                    }
                    changed = True
        if changed:
            config.save_receiver_settings({"device_gain_profiles": saved_profiles})
        if ok:
            self._level_offsets = None
        return ok

    async def set_device_option(
        self, dev_id: object = None, key: object = None, value: object = None
    ) -> bool:
        """Apply and persist one extra hardware option for a receiver."""
        name = str(key or "").strip()
        if not name:
            return False
        target_id = str(dev_id or "")
        slots = [
            s for s in self.slots
            if not target_id or str(s.device.info.id) == target_id
        ]
        ok = False
        saved = dict(config.receiver_settings().get("device_options") or {})
        changed = False
        option_keys = (
            "baseband_filter_hz", "bias_tee", "ppm",
            "offset_tuning", "direct_sampling", "digital_agc",
            "antenna", "wire_format", "num_recv_frames", "recv_frame_size",
            "master_clock_rate", "clock_source", "time_source",
        )
        for slot in slots:
            setter = getattr(slot.device, "set_hardware_option", None)
            if not callable(setter):
                continue
            try:
                async with slot.io_lock:
                    result = setter(name, value)
                    if inspect.isawaitable(result):
                        result = await result
            except Exception as exc:  # noqa: BLE001
                log.warning("multi: set option %s on %s failed: %s", name, slot.name, exc)
                continue
            if result:
                ok = True
                getter = getattr(slot.device, "hardware_options", None)
                opts = getter() if callable(getter) else None
                if isinstance(opts, dict):
                    entry = dict(saved.get(str(slot.device.info.id)) or {})
                    for opt_key in option_keys:
                        if opt_key in opts:
                            entry[opt_key] = opts[opt_key]
                    saved[str(slot.device.info.id)] = entry
                    changed = True
        if changed:
            config.save_receiver_settings({"device_options": saved})
        if ok and name in ("baseband_filter_hz", "ppm", "direct_sampling"):
            self._level_offsets = None
        return ok

    async def set_sample_rate(self, hz: int) -> bool:
        try:
            hz = int(hz)
        except (TypeError, ValueError):
            return False
        if hz < 240_000:
            return False
        if self.info.sample_rate and abs(hz - self.info.sample_rate) <= max(1000, 0.005 * self.info.sample_rate):
            # Clients often echo the current stitched span back to the server.
            return True
        max_rate = self.sample_rate_limit()
        if hz > max_rate:
            return False
        pano = self._pano_slots(connected=True)
        if not pano:
            return False
        active_count = max(1, len(pano))
        per = hz / active_count
        changed = False
        applied_rates: list[tuple[_Slot, int]] = []
        async with self._topo_lock:
            for slot in pano:
                target = _device_rate_target(slot.device, per)
                slot.desired_rate = target
                if not slot.connected:
                    continue
                setter = getattr(slot.device, "set_sample_rate", None)
                if not callable(setter):
                    continue
                try:
                    async with slot.io_lock:
                        result = setter(target)
                        if inspect.isawaitable(result):
                            result = await result
                    if result:
                        applied_rates.append((slot, int(target)))
                    changed = bool(result) or changed
                except Exception as exc:  # noqa: BLE001
                    log.warning("multi: sample rate on %s failed: %s", slot.name, exc)
            if not changed:
                return False
            if applied_rates:
                saved_rates = dict(
                    config.receiver_settings().get("device_rates") or {}
                )
                for slot, rate in applied_rates:
                    saved_rates[str(slot.device.info.id)] = rate
                config.save_receiver_settings({"device_rates": saved_rates})
            rates = [int(s.desired_rate or 0) for s in pano]
            self._base_sample_rate = int(round(sum(rates) / max(1, len(rates))))
            self._layout()
            self._level_offsets = None
            if self._center and any(s.connected for s in self._pano_slots(connected=True)):
                await self._retune_locked()
        return True

    @property
    def base_sample_rate(self) -> int:
        return int(self._base_sample_rate or self.info.sample_rate or 0)

    # -- reporting -------------------------------------------------------
    def describe_devices(self) -> list[dict]:
        out: list[dict] = []
        pano_ids = {id(s) for s in self._pano_slots(connected=False)}
        for slot in self.slots:
            item = slot.device.info.model_dump()
            gain_profile = getattr(slot.device, "gain_profile", None)
            if callable(gain_profile):
                try:
                    prof = gain_profile()
                    if isinstance(prof, dict):
                        item.update(prof)
                except Exception:  # noqa: BLE001
                    pass
            hardware_options = getattr(slot.device, "hardware_options", None)
            if callable(hardware_options):
                try:
                    opts = hardware_options()
                    if isinstance(opts, dict):
                        item.update(opts)
                except Exception:  # noqa: BLE001
                    pass
            current_rate = int(
                slot.desired_rate
                or getattr(slot.device, "sample_rate", 0)
                or item.get("sample_rate")
                or 0
            )
            item["sample_rate"] = current_rate
            if self._scanning and slot is self._scan_active and self._scan_target:
                center_hz = int(self._scan_target[0])
            elif slot.role == "uvd":
                center_hz = uvd_engine.UVD_FREQ_HZ
            elif id(slot) in pano_ids:
                center_hz = int(round(self._center + slot.x)) if self._center else int(slot.target_center or 0)
            else:
                center_hz = int(slot.target_center or self._center or 0)
            item.update(
                {
                    "role": (
                        "uvd" if slot.role == "uvd"
                        else ("active" if slot is self._active else "panorama")
                    ),
                    "work_role": slot.role,
                    "active": bool(slot is self._active),
                    "scan_active": bool(
                        self._scanning
                        and (slot is self._scan_active or id(slot) in self._extra_scan_slots)
                    ),
                    "in_panorama": bool(id(slot) in pano_ids),
                    "connected": bool(slot.connected),
                    "error": slot.error,
                    "center_hz": center_hz,
                    "desired_rate": current_rate,
                    "rate_choices": _device_rate_choices(slot.device, current_rate),
                    "slice_offset_hz": round(slot.x, 1),
                    "span_hz": round(slot.span_hz, 1),
                    "usable_hz": round(slot.usable_hz, 1),
                    "gain_max_db": round(_device_gain_max(slot.device), 1),
                    "bandwidth_hz": slot.bandwidth_hz,
                    "psd_age_ms": int((time.monotonic() - slot.psd_time) * 1000) if slot.psd_time else None,
                    "level_db": round(slot.level_db, 1) if slot.level_db is not None else None,
                    "psd_floor_db": round(slot.psd_floor_db, 1) if slot.psd_floor_db is not None else None,
                    "noise_density_db": (
                        round(slot.noise_density_db, 1) if slot.noise_density_db is not None else None
                    ),
                }
            )
            out.append(item)
        return out


class MultiScanSlotView(SdrDevice):
    """Scan-engine facade for one extra scan-role receiver inside MultiDevice.

    The MultiDevice pumps every slot; this view only exposes the per-slot
    tune/read/drain operations so the scan engine can distribute the profile
    frequency plan across several scanner dongles in parallel.
    """

    is_multi = True

    def __init__(self, multi: MultiDevice, slot: _Slot) -> None:
        self._multi = multi
        self._slot = slot
        self.info = slot.device.info

    @property
    def raw_device(self):
        """Underlying receiver backend feeding this slot."""
        return self._slot.device

    def set_scan_spectrum_only(self, active: bool) -> None:
        self._multi.set_wideband_scan_slot(self._slot, bool(active))

    async def open(self) -> None:
        if not self._slot.connected:
            raise ConnectionError(f"{self._slot.name} is not connected")
        self._multi.register_extra_scan_slot(self._slot, True)

    async def close(self) -> None:
        self._multi.register_extra_scan_slot(self._slot, False)
        self._multi.set_wideband_scan_slot(self._slot, False)
        self._multi._drain_queue(self._slot.queue)

    async def tune(self, freq: int, mode: str) -> None:
        await self._multi.scan_tune(self._slot, freq, mode)

    def set_offset(self, hz: float) -> bool:
        return True

    async def read(self) -> AudioChunk:
        return await self._multi.scan_read(self._slot)

    async def skip(self) -> None:
        self._multi.scan_skip(self._slot)
        await asyncio.sleep(0.01)

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        return await self._multi.scan_drain(self._slot, quiet=quiet, budget=budget)

    def set_bandwidth(self, hz: int | None) -> None:
        self._multi.scan_set_bandwidth(self._slot, hz)
