# SPDX-License-Identifier: GPL-3.0-or-later
"""UVD (``УВД``) 740 MHz protocol decoder.

The protocol/format follows the open-source ``dump740`` project
(Copyright (c) 2016 Alexandr Ivanov, GPL-3.0-or-later,
https://github.com/SkyRzn/dump740), reimplemented for SDR Scan as a vectorised
Python/NumPy pipeline.

UVD messages are short amplitude-coded pulse trains sent around 740 MHz
(730 MHz is also mentioned by dump740).  The receiver must be tuned to
740 MHz; the decoder works on raw 8-bit interleaved IQ (``cu8``) at a
nominal 2 MS/s.  Higher integer sample rates (for example 8 MS/s from a
Fobos SDR) are box-car averaged and decimated to 2 MS/s first.
"""
from __future__ import annotations

import collections
import threading
import time
from datetime import datetime
from typing import Any

import numpy as np

UVD_FREQ_HZ = 740_000_000
UVD_NOMINAL_RATE = 2_000_000
UVD_MAX_RECENT = 100

# dump740 protocol constants (timing offsets are in 2 MS/s samples, 0.5 us).
TYPE_ZK1 = 1
TYPE_ZK2 = 2
TYPE_ZK3 = 3
_TYPE_NAMES = {TYPE_ZK1: "ZK1", TYPE_ZK2: "ZK2", TYPE_ZK3: "ZK3"}
_TIMINGS: dict[int, tuple[int, ...]] = {
    TYPE_ZK1: (28, 45, 61, 85),
    TYPE_ZK2: (22, 50, 66, 82),
    TYPE_ZK3: (36, 56, 80, 88),
}
_MAG_SCALE = 363.45

# A complete message occupies at most 728 dump740 samples.  Keep a little
# margin because pulse() may return the right sample of a two-sample peak, and
# overlap blocks by this many samples so messages crossing block boundaries
# are decoded exactly once.
_MSG_SPAN = 760
_TAIL_SAMPLES = 800
_SKIP_AFTER_LAST_PULSE = 641  # dump740: i = last_pulse + 640, then i++


def bcd_decode(data: int, digits: int) -> int:
    """Decode dump740's little-endian 4-bit decimal nibbles."""
    data = int(data)
    value = 0
    place = 1
    for _ in range(digits):
        value += (data & 0xF) * place
        data >>= 4
        place *= 10
    return value


def _decode_fields(kind: int, data: int) -> tuple[dict[str, Any], str]:
    data = int(data) & 0xFFFFF
    fields: dict[str, Any] = {"data": f"{data:05x}"}
    if kind == TYPE_ZK1:
        code = data & 0xFFFFF
        fields["code"] = f"{code:05x}"
        return fields, f"Код: {code:05x}"
    if kind == TYPE_ZK2:
        raw_fuel = (data >> 16) & 0xF
        fuel = raw_fuel * 5 if raw_fuel <= 10 else (raw_fuel - 10) * 10 + 50
        alt_type = (data >> 14) & 1
        altitude = bcd_decode(data & 0x3FFF, 4) * 10
        fields.update(
            {
                "fuel_percent": fuel,
                "altitude_type": "absolute" if alt_type else "relative",
                "altitude_m": altitude,
            }
        )
        kind_text = "абс." if alt_type else "відн."
        return fields, f"Висота: {altitude} м ({kind_text}) · Паливо: {fuel}%"
    if kind == TYPE_ZK3:
        speed = bcd_decode(data & 0x3FF, 3) * 10
        angle = bcd_decode((data >> 10) & 0x3FF, 3)
        fields.update({"speed_kmh": speed, "angle_deg": angle})
        return fields, f"Швидкість: {speed} км/год · Курс: {angle}°"
    return fields, ""


def _cu8_to_mag(raw: bytes, sample_rate: float) -> np.ndarray:
    """Convert interleaved unsigned 8-bit IQ to dump740 magnitude samples."""
    if not raw:
        return np.zeros(0, dtype=np.uint16)
    arr = np.frombuffer(raw, dtype=np.uint8)
    n = (arr.size // 2) * 2
    if n < 2:
        return np.zeros(0, dtype=np.uint16)
    arr = arr[:n]
    i = arr[0::2].astype(np.float32) - 127.5
    q = arr[1::2].astype(np.float32) - 127.5
    rate = float(sample_rate or UVD_NOMINAL_RATE)
    if not np.isfinite(rate) or rate <= 0:
        rate = float(UVD_NOMINAL_RATE)
    ratio = rate / float(UVD_NOMINAL_RATE)
    if abs(ratio - 1.0) > 0.01:
        k = int(round(ratio))
        if k >= 2 and abs(ratio - k) <= max(0.02 * ratio, 0.01):
            # Fast box-car decimation for integer multiples (e.g. Fobos 8 -> 2).
            usable = (len(i) // k) * k
            if usable <= 0:
                return np.zeros(0, dtype=np.uint16)
            i = i[:usable].reshape(-1, k).mean(axis=1)
            q = q[:usable].reshape(-1, k).mean(axis=1)
        else:
            # Fallback for non-integer rates: linear resampling to 2 MS/s.
            out_len = int(len(i) / ratio)
            if out_len <= 0:
                return np.zeros(0, dtype=np.uint16)
            pos = np.arange(out_len, dtype=np.float64) * ratio
            lo = np.floor(pos).astype(np.int64)
            lo = np.clip(lo, 0, max(0, len(i) - 2))
            frac = (pos - lo).astype(np.float32)
            hi = np.minimum(lo + 1, len(i) - 1)
            i = i[lo] * (1.0 - frac) + i[hi] * frac
            q = q[lo] * (1.0 - frac) + q[hi] * frac
    mag = np.rint(np.hypot(i, q) * _MAG_SCALE)
    return np.clip(mag, 0, 65535).astype(np.uint16)


class UvdDecoder:
    """Decode a stream of cu8 IQ chunks into UVD protocol messages."""

    def __init__(self, max_recent: int = UVD_MAX_RECENT) -> None:
        self._lock = threading.RLock()
        self._max_recent = max(1, int(max_recent))
        self._recent: collections.deque[dict[str, Any]] = collections.deque(
            maxlen=self._max_recent
        )
        self._next_id = 1
        self._total_messages = 0
        self._total_samples = 0
        self._next_scan = 0
        self._tail = np.zeros(0, dtype=np.uint16)
        self.last_feed_ts = 0.0

    def reset(self, *, keep_messages: bool = False) -> None:
        with self._lock:
            self._tail = np.zeros(0, dtype=np.uint16)
            self._total_samples = 0
            self._next_scan = 0
            self.last_feed_ts = 0.0
            if not keep_messages:
                self._recent.clear()
                self._next_id = 1
                self._total_messages = 0

    # -- internal --------------------------------------------------------
    @staticmethod
    def _read_data(a: np.ndarray, last_pulse: int) -> int:
        base = last_pulse + 8
        r1 = 0
        r2 = 0
        for bit in range(20):
            idx = base + bit * 16
            if a[idx] > a[idx + 8]:
                r1 |= 1 << bit
            if a[idx + 320] > a[idx + 328]:
                r2 |= 1 << bit
        if r1 != r2:
            return -1
        return r1

    def _scan_buffer(
        self, buf: np.ndarray, g0: int, start_global: int, now_ts: float
    ) -> tuple[int, list[tuple[int, int]]]:
        n = len(buf)
        if n < _MSG_SPAN + 2:
            return start_global, []
        a = buf.astype(np.int32, copy=False)

        # pair_ok[p] == bool(pulse(buf, p)): p is the left sample of a pair.
        pair_ok = np.zeros(n, dtype=bool)
        pos = np.arange(1, n - 2, dtype=np.int64)
        high = (a[pos] + a[pos + 1]) >> 2
        cond = (a[pos - 1] < high) & (a[pos + 2] < high)
        pair_ok[pos[cond]] = True

        limit = n - _MSG_SPAN
        if limit < 1:
            return start_global, []

        # At each possible start choose the first matching message type in
        # dump740's priority order ZK1 > ZK2 > ZK3.
        type_at = np.zeros(n, dtype=np.int8)
        for kind in (TYPE_ZK3, TYPE_ZK2, TYPE_ZK1):
            valid = pair_ok.copy()
            valid[:1] = False
            valid[limit + 1 :] = False
            for off in _TIMINGS[kind]:
                shifted = np.zeros(n, dtype=bool)
                if off < n:
                    shifted[: n - off] = pair_ok[off:]
                valid &= shifted
            type_at[valid] = kind

        cand = np.flatnonzero(type_at)
        if not len(cand):
            return max(start_global, g0 + limit + 1), []

        local = max(1, int(start_global) - int(g0))
        next_i = local
        found: list[tuple[int, int]] = []
        for raw_i in cand:
            i = int(raw_i)
            if i < next_i:
                continue
            if i > limit:
                break
            kind = int(type_at[i])
            timing = _TIMINGS[kind]
            last_pair = i + timing[-1]
            last_pulse = last_pair if a[last_pair] > a[last_pair + 1] else last_pair + 1
            data = self._read_data(a, last_pulse)
            if data < 0:
                # dump740 does not skip ahead when the duplicated data halves
                # disagree; the next candidate is simply the following sample.
                continue
            found.append((kind, data))
            next_i = last_pulse + _SKIP_AFTER_LAST_PULSE
        return g0 + max(next_i, limit + 1), found

    # -- public ----------------------------------------------------------
    def feed(self, raw: bytes | bytearray | memoryview, sample_rate: float) -> list[dict[str, Any]]:
        """Decode one raw cu8 IQ block and return newly decoded messages."""
        raw_bytes = bytes(raw) if not isinstance(raw, bytes) else raw
        if not raw_bytes:
            return []
        with self._lock:
            mag = _cu8_to_mag(raw_bytes, float(sample_rate))
            if not len(mag):
                return []
            chunk_start = self._total_samples
            tail_len = len(self._tail)
            if tail_len:
                buf = np.concatenate((self._tail, mag))
            else:
                buf = mag
            g0 = chunk_start - tail_len
            now_ts = time.time()
            next_scan, decoded = self._scan_buffer(buf, g0, self._next_scan, now_ts)
            self._next_scan = next_scan
            self._total_samples = chunk_start + len(mag)
            self._tail = buf[-_TAIL_SAMPLES:].copy()
            self.last_feed_ts = time.monotonic()

            new_messages: list[dict[str, Any]] = []
            for kind, data in decoded:
                msg_id = self._next_id
                self._next_id += 1
                self._total_messages += 1
                fields, details = _decode_fields(kind, data)
                raw_value = ((kind & 0xFF) << 24) | (data & 0xFFFFF)
                msg: dict[str, Any] = {
                    "id": msg_id,
                    "ts": now_ts,
                    "time": datetime.fromtimestamp(now_ts).strftime("%H:%M:%S.%f")[:-3],
                    "type": _TYPE_NAMES.get(kind, "?"),
                    "raw": f"*{raw_value:08x};",
                    "details": details,
                    **fields,
                }
                self._recent.append(msg)
                new_messages.append(msg)
            return new_messages

    def snapshot(self) -> dict[str, Any]:
        """Return counters plus recent messages, newest first."""
        with self._lock:
            return {
                "messages": list(reversed(self._recent)),
                "messages_total": self._total_messages,
                "last_message_ts": float(self._recent[-1]["ts"]) if self._recent else None,
            }
