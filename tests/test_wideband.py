# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for the prototype wideband multi-VFO scanner recorder."""
from __future__ import annotations

import asyncio
import ctypes
import json
import math
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "core"))

from app import analysis, config, wideband  # noqa: E402
from app.models import ScanEntry, ScanProfile, default_profile  # noqa: E402
from app.scan import ScanEngine  # noqa: E402
from app.tuners.mock import MockDevice  # noqa: E402
from app.tuners.base import AudioChunk  # noqa: E402
import sys
from app.tuners import rtltcp
from app.tuners.rtltcp import RtltcpDevice, parse_cu8_iq  # noqa: E402

SR = 2_400_000
BLOCK = 163_200
AUDIO_HZ = 1000.0
FM_DEV = 75_000.0


_PANO_DEVICE: RtltcpDevice | None = None


def _displayed_panorama(iq: np.ndarray, bins: int = 1024) -> bytes:
    """Displayed panorama for the same IQ block, computed by the device's
    own waterfall code (same bytes the scanner shows on the spectrum)."""
    global _PANO_DEVICE
    if _PANO_DEVICE is None or _PANO_DEVICE.spectrum_bins != bins:
        dev = RtltcpDevice("", 0, dev_id="pano", sample_rate=SR)
        dev.set_spectrum_bins(bins)
        dev.waterfall_avg = 1
        dev.waterfall_flatten = True
        _PANO_DEVICE = dev
    return _PANO_DEVICE._spectrum(np.asarray(iq, dtype=np.complex64))[0]


def _iq_to_cu8(iq: np.ndarray) -> bytes:
    out = np.empty(iq.size * 2, dtype=np.uint8)
    out[0::2] = np.clip(np.rint(iq.real * 127.5 + 127.5), 0, 255).astype(np.uint8)
    out[1::2] = np.clip(np.rint(iq.imag * 127.5 + 127.5), 0, 255).astype(np.uint8)
    return out.tobytes()


def _synthetic_chunks() -> list[tuple[np.ndarray, float]]:
    rng = np.random.default_rng(7)
    stations = [
        (0.0, 0.25, 0.0, 1.9),
        (-400_000.0, 0.20, 0.4, 1.7),
        (400_000.0, 0.22, 0.8, 2.1),
    ]
    chunks = []
    count = int(3.1 * SR / BLOCK)
    for index in range(count):
        t = index * BLOCK / SR + np.arange(BLOCK) / SR
        iq = np.zeros(BLOCK, dtype=np.complex64)
        for offset, amp, start, end in stations:
            mask = (t >= start) & (t < end)
            if not np.any(mask):
                continue
            phase = (
                2.0 * math.pi * offset * t[mask]
                + (FM_DEV / AUDIO_HZ) * np.sin(2.0 * math.pi * AUDIO_HZ * t[mask])
            )
            iq[mask] += amp * np.exp(1j * phase)
        iq += 0.008 * (rng.standard_normal(BLOCK) + 1j * rng.standard_normal(BLOCK))
        noise_power = (0.008 * 0.008 * 2.0) * (200_000.0 / SR)
        chunks.append((iq.astype(np.complex64), 10.0 * math.log10(noise_power + 1e-12)))
    return chunks


def _modulated_chunks() -> list[tuple[np.ndarray, float]]:
    """Three FM channels: static+steady spur, faint voice in static, talk."""
    rng = np.random.default_rng(23)
    count = int(3.1 * SR / BLOCK)
    t = np.arange(count * BLOCK, dtype=np.float64) / SR
    dur = float(t[-1]) + 1.0 / SR
    n16 = int(round(dur * 16000.0))
    t16 = np.arange(n16, dtype=np.float64) / 16000.0

    def shaped(scale: float) -> np.ndarray:
        white = rng.standard_normal(n16)
        out = np.convolve(white, np.ones(4) / 4.0, mode="same")
        return out / max(float(np.std(out)), 1e-9) * scale

    # Empty channel: loud WFM static plus a steady 616.4 Hz receiver spur.
    spur = 0.65 * math.sqrt(2.0) * 6000.0 * np.sin(2.0 * math.pi * 616.4 * t16)
    spur += shaped(6000.0 * math.sqrt(1.0 - 0.65 ** 2))
    # Speech/music-like channel: same kind of noise, but syllabically gated.
    envelope = (0.5 + 0.5 * np.sin(2.0 * math.pi * 4.0 * t16) + 0.5) ** 2
    talk = shaped(5000.0) * envelope
    # Faint voice under loud static (91.5 MHz case): constant static plus
    # syllable-modulated band noise.  Only cross-band co-modulation sees it.
    syllables = np.clip(np.sin(2.0 * math.pi * 3.4 * t16), 0.0, 1.0) ** 1.5
    faint_voice = shaped(6000.0) * (0.25 + 0.75 * syllables)
    weak = shaped(4200.0) + faint_voice

    def upsample(audio16: np.ndarray) -> np.ndarray:
        return np.interp(t, t16, audio16)

    channels = []
    for offset, audio16 in ((0.0, weak), (-300_000.0, spur), (300_000.0, talk)):
        audio = upsample(audio16)
        phase = 2.0 * math.pi * (FM_DEV / (SR * 32768.0)) * np.cumsum(audio)
        channels.append((offset, phase))

    noise_sigma = 0.008
    noise_db = 10.0 * math.log10((noise_sigma ** 2 * 2.0) * (200_000.0 / SR) + 1e-12)
    chunks: list[tuple[np.ndarray, float]] = []
    for index in range(count):
        lo = index * BLOCK
        hi = lo + BLOCK
        tt = t[lo:hi]
        iq = np.zeros(hi - lo, dtype=np.complex64)
        for offset, phase in channels:
            iq += (0.22 * np.exp(1j * (2.0 * math.pi * offset * tt + phase[lo:hi]))).astype(np.complex64)
        iq += (noise_sigma * (rng.standard_normal(hi - lo) + 1j * rng.standard_normal(hi - lo))).astype(np.complex64)
        chunks.append((iq.astype(np.complex64), noise_db))
    return chunks


class _FakeDevice(RtltcpDevice):
    def __init__(self, chunks, driver: str = "rtltcp", raw_scale: float = 0.0):
        super().__init__("", 0, dev_id="fake-rtl", sample_rate=SR)
        self._chunks = chunks
        self._index = 0
        self._raw_scale = float(raw_scale or 0.0)
        self.info.driver = driver
        self._input_iq_scale = self._raw_scale if self._raw_scale else 1.0

    async def tune(self, freq: int, mode: str) -> None:
        self._freq = int(freq)
        self._mode = mode
        self._offset_hz = 0.0

    async def read(self) -> AudioChunk:
        if self._index >= len(self._chunks):
            return AudioChunk(pcm=b"", rssi=-120.0, ts=time.time(), iq_cu8=b"")
        iq, noise_db = self._chunks[self._index]
        self._index += 1
        # The displayed panorama is computed from the same normalized IQ block
        # (exactly like the device DSP), so spectral selection sees the same
        # relative-dB peak heights the waterfall shows.
        spectrum = _displayed_panorama(iq, 1024)
        if self._raw_scale:
            return AudioChunk(
                pcm=b"",
                rssi=-50.0,
                ts=time.time(),
                spectrum=spectrum,
                spectrum_bins=1024,
                spectrum_span_hz=float(self.sample_rate),
                noise_db=noise_db,
                raw_iq=(iq * np.float32(self._raw_scale)).astype(np.complex64),
                raw_iq_scale=self._raw_scale,
            )
        return AudioChunk(
            pcm=b"",
            rssi=-50.0,
            ts=time.time(),
            spectrum=spectrum,
            spectrum_bins=1024,
            spectrum_span_hz=float(self.sample_rate),
            noise_db=noise_db,
            iq_cu8=_iq_to_cu8(iq),
        )

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        return 0


class _ContinuousFakeDevice(RtltcpDevice):
    """Endless synthetic RTL stream: two always-on FM stations."""

    def __init__(self):
        super().__init__("", 0, dev_id="fake-rtl", sample_rate=SR)
        self._index = 0
        self._rng = np.random.default_rng(9)
        self.tune_count = 0
        self.drain_count = 0

    async def tune(self, freq: int, mode: str) -> None:
        self.tune_count += 1
        self._freq = int(freq)
        self._mode = mode
        self._offset_hz = 0.0

    async def read(self) -> AudioChunk:
        index = self._index
        self._index += 1
        start = index * BLOCK / SR
        t = start + np.arange(BLOCK) / SR
        noise = 0.008 * (
            self._rng.standard_normal(BLOCK) + 1j * self._rng.standard_normal(BLOCK)
        )
        iq = noise.astype(np.complex64)
        for offset, amp in ((100_000.0, 0.25), (-100_000.0, 0.22)):
            phase = (
                2.0 * math.pi * offset * t
                + (FM_DEV / AUDIO_HZ) * np.sin(2.0 * math.pi * AUDIO_HZ * t)
            )
            iq = iq + (amp * np.exp(1j * phase)).astype(np.complex64)
        noise_power = (0.008 * 0.008 * 2.0) * (200_000.0 / SR)
        spectrum = _displayed_panorama(iq.astype(np.complex64), 1024)
        return AudioChunk(
            pcm=b"",
            rssi=-50.0,
            ts=time.time(),
            spectrum=spectrum,
            spectrum_bins=1024,
            spectrum_span_hz=float(self.sample_rate),
            noise_db=10.0 * math.log10(noise_power + 1e-12),
            iq_cu8=_iq_to_cu8(iq),
        )

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        self.drain_count += 1
        return 0


class _LateSignalFakeDevice(RtltcpDevice):
    """Station A (102.5 MHz) is always on; station B (102.7 MHz) starts at 1.8 s."""

    def __init__(self, late_after: float = 1.8):
        super().__init__("", 0, dev_id="fake-rtl", sample_rate=SR)
        self._index = 0
        self._rng = np.random.default_rng(9)
        self.late_after = float(late_after)
        self.info.driver = "rtltcp"

    async def tune(self, freq: int, mode: str) -> None:
        self._freq = int(freq)
        self._mode = mode
        self._offset_hz = 0.0

    async def read(self) -> AudioChunk:
        index = self._index
        self._index += 1
        start = index * BLOCK / SR
        t = start + np.arange(BLOCK) / SR
        noise = 0.008 * (
            self._rng.standard_normal(BLOCK) + 1j * self._rng.standard_normal(BLOCK)
        )
        iq = noise.astype(np.complex64)
        phase_a = (FM_DEV / AUDIO_HZ) * np.sin(2.0 * math.pi * AUDIO_HZ * t)
        iq = iq + (0.25 * np.exp(1j * phase_a)).astype(np.complex64)
        if start + BLOCK / SR >= self.late_after:
            mask = t >= self.late_after
            phase_b = (
                2.0 * math.pi * 200_000.0 * t[mask]
                + (FM_DEV / 1300.0) * np.sin(2.0 * math.pi * 1300.0 * t[mask])
            )
            iq[mask] += (0.25 * np.exp(1j * phase_b)).astype(np.complex64)
        noise_power = (0.008 * 0.008 * 2.0) * (200_000.0 / SR)
        spectrum = _displayed_panorama(iq.astype(np.complex64), 1024)
        return AudioChunk(
            pcm=b"",
            rssi=-50.0,
            ts=time.time(),
            spectrum=spectrum,
            spectrum_bins=1024,
            spectrum_span_hz=float(self.sample_rate),
            noise_db=10.0 * math.log10(noise_power + 1e-12),
            iq_cu8=_iq_to_cu8(iq),
        )

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        return 0


class _NoisePeakFakeDevice(RtltcpDevice):
    """Pure-noise IQ (rejected by the noise gate) with steady displayed peaks."""

    def __init__(
        self,
        sample_rate: int = SR,
        block: int = 32_768,
        peaks: tuple[tuple[float, float], ...] = ((-100_000.0, 24.0), (100_000.0, 22.0)),
        delay: float = 0.012,
    ) -> None:
        super().__init__("", 0, dev_id="fake-noise-peaks", sample_rate=sample_rate)
        self.info.driver = "rtltcp"
        self.info.sample_rate = int(sample_rate)
        self._block_n = int(block)
        self._peaks = list(peaks)
        self._delay = float(delay)
        self._rng = np.random.default_rng(51)
        self._bins = 1024

    async def tune(self, freq: int, mode: str) -> None:
        self._freq = int(freq)
        self._mode = mode
        self._offset_hz = 0.0

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        return 0

    async def read(self) -> AudioChunk:
        if self._delay > 0:
            await asyncio.sleep(self._delay)
        # Pure complex noise: FM demod of noise stays noise, which the noise
        # gate classifies as non-signal.
        iq = (0.01 * (self._rng.standard_normal(self._block_n) + 1j * self._rng.standard_normal(self._block_n))).astype(np.complex64)
        sr = float(self.info.sample_rate)
        n = self._bins
        spectrum = np.clip(64 + self._rng.integers(-4, 5, n), 0, 255).astype(np.uint8)
        for offset_hz, height_db in self._peaks:
            center = int(round(offset_hz / sr * n)) + n // 2
            byte = int(np.clip(
                (height_db - wideband.SPECTRUM_LO_DB)
                / (wideband.SPECTRUM_HI_DB - wideband.SPECTRUM_LO_DB) * 255.0,
                0.0, 255.0,
            ))
            shoulder = max(0, byte - 12)
            for delta, val in ((-1, shoulder), (0, byte), (1, shoulder)):
                idx = center + delta
                if 0 <= idx < n:
                    spectrum[idx] = max(int(spectrum[idx]), val)
        return AudioChunk(
            pcm=b"",
            rssi=-50.0,
            ts=time.time(),
            spectrum=spectrum.tobytes(),
            spectrum_bins=n,
            spectrum_span_hz=sr,
            noise_db=-110.0,
            raw_iq=iq,
            raw_iq_scale=1.0,
        )


class _BandFakeDevice(RtltcpDevice):
    """Arbitrary FM stations at offsets (Hz) relative to the LO center."""

    def __init__(
        self,
        sample_rate: int = 10_000_000,
        block: int = 65_536,
        stations: tuple[tuple[float, float], ...] = ((0.0, 0.20), (3_000_000.0, 0.34)),
        delay: float = 0.008,
        driver: str = "rtltcp",
    ) -> None:
        super().__init__("", 0, dev_id="fake-band", sample_rate=sample_rate)
        self.info.driver = driver
        self.info.sample_rate = int(sample_rate)
        self._block_n = int(block)
        self._stations = list(stations)
        self._delay = float(delay)
        self._index = 0
        self._rng = np.random.default_rng(17)
        self.tune_count = 0

    async def tune(self, freq: int, mode: str) -> None:
        self.tune_count += 1
        self._freq = int(freq)
        self._mode = mode
        self._offset_hz = 0.0

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        return 0

    async def read(self) -> AudioChunk:
        if self._delay > 0:
            await asyncio.sleep(self._delay)
        index = self._index
        self._index += 1
        sr = float(self.info.sample_rate)
        t = (index * self._block_n + np.arange(self._block_n, dtype=np.float64)) / sr
        iq = np.zeros(self._block_n, dtype=np.complex64)
        dev = (FM_DEV / AUDIO_HZ) * np.sin(2.0 * math.pi * AUDIO_HZ * t)
        for offset, amp in self._stations:
            phase = 2.0 * math.pi * offset * t + dev
            iq += (amp * np.exp(1j * phase)).astype(np.complex64)
        iq += (
            0.008 * (self._rng.standard_normal(self._block_n) + 1j * self._rng.standard_normal(self._block_n))
        ).astype(np.complex64)
        noise_db = 10.0 * math.log10((0.008 ** 2 * 2.0) * (200_000.0 / sr) + 1e-12)
        spectrum = _displayed_panorama(iq, 1024)
        return AudioChunk(
            pcm=b"",
            rssi=-50.0,
            ts=time.time(),
            spectrum=spectrum,
            spectrum_bins=1024,
            spectrum_span_hz=sr,
            noise_db=noise_db,
            raw_iq=iq,
            raw_iq_scale=1.0,
        )


class _FakeStorage:
    def __init__(self) -> None:
        self.records = []

    def add(self, rec) -> None:
        self.records.append(rec)


class _FakeEngine:
    def __init__(self, device, root: Path) -> None:
        self.device = device
        self.root = root
        self.storage = _FakeStorage()
        self.events = []
        self.profile = ScanProfile(
            entries=[],
            squelch_db=8.5,
            min_signal_ms=100,
            hang_ms=300,
            settle_ms=0,
            measure_ms=20,
            max_record_seconds=10,
        )
        self.state = "scanning"
        self.current_mode = "wfm"
        self.current_freq = 0
        self.lo_freq = 0
        self.bandwidth_hz = None
        self.bandwidth_by_mode = {"wfm": 200_000}
        self.filter_window = "blackman-harris-4"
        self.filter_order = 0
        self.filter_audio = True
        self._offset_hz = 0
        self._stop = asyncio.Event()
        self._manual = None
        self._reload = False
        self.scan_tile = None
        self.active_channels = []

    # Scanner-activity hooks used by the wideband pipeline (mirror ScanEngine).
    def set_scan_tile(self, info) -> None:
        self.scan_tile = dict(info) if info else None

    def clear_activity(self) -> None:
        self.scan_tile = None
        self.active_channels = []

    def update_active_channels(self, channels) -> bool:
        def sig(items):
            return sorted(
                (
                    int(c.get("freq", 0) or 0),
                    str(c.get("mode") or ""),
                    str(c.get("name") or ""),
                    str(c.get("state") or ""),
                    bool(c.get("band_search")),
                    str(c.get("kind") or ""),
                )
                for c in items
            )

        ordered = sorted(
            (dict(item) for item in channels),
            key=lambda c: (int(c["freq"]), str(c.get("mode") or "")),
        )
        changed = sig(self.active_channels) != sig(ordered)
        self.active_channels = ordered
        return changed

    def activity_emit_due(self, min_interval: float = 0.15) -> bool:
        return True

    def _mode_bandwidth_hz(self, mode: str) -> int:
        return int(self.bandwidth_by_mode.get(mode, 12_500))

    def _apply_mode_bandwidth(self, mode: str) -> None:
        self.current_mode = mode
        self.bandwidth_hz = self._mode_bandwidth_hz(mode)
        self.device.set_bandwidth(self.bandwidth_hz)

    def _path_for(self, started, rec_id, freq, name):
        return self.root / f"{rec_id}_{freq}.wav"

    async def _read(self):
        return await self.device.read()

    async def _emit_spectrum(self, chunk) -> None:
        pass

    async def _emit_state(self) -> None:
        pass

    async def _flush_stale_iq(self) -> None:
        pass

    async def publish_json(self, payload) -> None:
        self.events.append(payload)

    async def publish_audio(self, meta, pcm) -> None:
        pass


class WidebandGroupingTests(unittest.TestCase):
    def test_fresh_install_profile_is_empty(self):
        profile = default_profile()
        self.assertEqual(profile.name, "default")
        self.assertEqual(profile.entries, [])

    def test_groups_close_frequencies_and_honours_limit(self):
        plan = [
            (102_500_000, "wfm", "a"),
            (102_100_000, "wfm", "b"),
            (102_900_000, "wfm", "c"),
            (130_000_000, "wfm", "d"),
        ]
        groups = wideband.group_plan(plan, 3, 2_400_000)
        self.assertEqual(len(groups), 2)
        self.assertEqual([item[0] for item in groups[0]], [102_500_000, 102_100_000, 102_900_000])
        self.assertEqual([item[0] for item in groups[1]], [130_000_000])

    def test_digital_entries_stay_single(self):
        plan = [
            (145_000_000, "dmr", "digital"),
            (145_100_000, "nfm", "voice"),
        ]
        groups = wideband.group_plan(plan, 3, 2_400_000)
        self.assertEqual(groups, [[plan[0]], [plan[1]]])

    def test_peak_ranking_strongest_first(self):
        scored = [
            (9.0, (100_000_000, "nfm", None)),
            (18.0, (100_005_000, "nfm", None)),   # same cluster, stronger wins
            (7.0, (100_100_000, "nfm", None)),
            (12.0, (100_105_000, "nfm", None)),
        ]
        ranked = wideband._rank_peak_candidates(scored, {"nfm": 12_500.0})
        self.assertEqual(
            [item[0] for _snr, item in ranked],
            [100_005_000, 100_105_000],
        )
        self.assertEqual([snr for snr, _item in ranked], [18.0, 12.0])
        # The legacy helper keeps the same peaks in frequency order.
        self.assertEqual(
            [item[0] for item in wideband._pick_peak_candidates(scored, {"nfm": 12_500.0})],
            [100_005_000, 100_105_000],
        )

    def test_tile_busy_extension_covers_max_record_seconds(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = _FakeEngine(_FakeDevice([]), Path(tmp))
            engine.profile.max_record_seconds = 30
            self.assertGreaterEqual(wideband._tile_busy_extra_s(engine), 35.0)
            engine.profile.max_record_seconds = 0
            self.assertGreaterEqual(
                wideband._tile_busy_extra_s(engine),
                float(config.MAX_RECORD_SECONDS) + 5.0,
            )
            engine.profile.max_record_seconds = 5
            self.assertGreaterEqual(wideband._tile_busy_extra_s(engine), 10.0)

    def test_50mhz_tiles_keep_channels_close_to_center(self):
        # 88-150 MHz at 50 MS/s: no profile frequency may sit far from its
        # tile centre, otherwise the Fobos analog roll-off kills it (90.4 MHz
        # at an 18.6 MHz offset was missed completely).
        plan = [
            (freq, "wfm", None)
            for freq in range(88_000_000, 150_000_001, 12_500)
        ]
        groups = wideband.tile_groups(plan, 10, 50_000_000)
        centers = sorted({g.center_hz for g in groups})
        self.assertEqual(len(centers), 4)
        for group in groups:
            for freq, _mode, _name in group.items:
                self.assertLessEqual(
                    abs(freq - group.center_hz), 8_400_000,
                    f"{freq / 1e6} MHz is too far from tile {group.center_hz / 1e6}",
                )
        # 90.4 MHz sits within +-6 MHz of its tile centre.
        tile_for_904 = [
            g.center_hz for g in groups
            if any(freq == 90_400_000 for freq, _m, _n in g.items)
        ]
        self.assertEqual(len(tile_for_904), 1)
        self.assertLessEqual(abs(90_400_000 - tile_for_904[0]), 6_100_000)
        # 120-150 NFM at 50 MS/s: 2 tiles, 146.25 within 3 MHz of its centre.
        plan120 = [
            (freq, "nfm", None)
            for freq in range(120_000_000, 150_000_001, 12_500)
        ]
        groups120 = wideband.tile_groups(plan120, 10, 50_000_000)
        centers120 = sorted({g.center_hz for g in groups120})
        self.assertEqual(len(centers120), 2)
        tile_for_146 = [
            g.center_hz for g in groups120
            if any(freq == 146_250_000 for freq, _m, _n in g.items)
        ]
        self.assertLessEqual(abs(146_250_000 - tile_for_146[0]), 3_000_000)

    def test_span_split(self):
        plan = [(100_000_000, "nfm", "a"), (102_500_000, "nfm", "b"), (102_600_000, "nfm", "c")]
        groups = wideband.group_plan(plan, 3, 2_400_000)
        self.assertEqual([[item[0] for item in group] for group in groups],
                         [[100_000_000], [102_500_000, 102_600_000]])

    def test_groups_across_interspersed_far_entries(self):
        plan = [
            (102_500_000, "nfm", "a"),
            (130_000_000, "nfm", "far"),
            (102_100_000, "nfm", "b"),
            (102_900_000, "nfm", "c"),
        ]
        groups = wideband.group_plan(plan, 3, 2_400_000)
        self.assertEqual(len(groups), 2)
        self.assertEqual(
            sorted(item[0] for item in groups[0]),
            [102_100_000, 102_500_000, 102_900_000],
        )
        self.assertEqual(groups[1][0][0], 130_000_000)

    def test_tile_percent_changes_tile_width(self):
        self.assertAlmostEqual(wideband.tile_width_for(50_000_000.0, 0.0), 16_800_000.0)
        self.assertAlmostEqual(wideband.tile_width_for(2_400_000.0, 0.0), 2_400_000.0 * 0.84)
        self.assertAlmostEqual(wideband.tile_width_for(50_000_000.0, 84.0), 42_000_000.0)
        self.assertAlmostEqual(wideband.tile_width_for(20_000_000.0, 84.0), 16_800_000.0)
        self.assertEqual(wideband.tile_width_for(1_000_000.0, 100.0), 1_000_000.0)
        self.assertEqual(wideband.tile_width_for(100_000.0, 0.0), 200_000.0)
        plan = [(88_000_000, "wfm", None), (112_000_000, "wfm", None)]
        old_pct = config.WIDEBAND_TILE_PERCENT
        try:
            config.WIDEBAND_TILE_PERCENT = 0.0
            legacy = wideband.tile_groups(plan, 3, 50_000_000)
            self.assertEqual(len({g.center_hz for g in legacy}), 2)
            config.WIDEBAND_TILE_PERCENT = 84.0
            wide = wideband.tile_groups(plan, 3, 50_000_000)
            self.assertEqual(len({g.center_hz for g in wide}), 1)
            self.assertEqual(len(wide), 1)
            # 45 % of 50 MHz = 22.5 MHz: 88 and 112 MHz no longer fit one tile.
            config.WIDEBAND_TILE_PERCENT = 45.0
            split = wideband.tile_groups(plan, 3, 50_000_000)
            self.assertEqual(len({g.center_hz for g in split}), 2)
            self.assertEqual([items[0][0] for items in (g.items for g in split)], [88_000_000, 112_000_000])
        finally:
            config.WIDEBAND_TILE_PERCENT = old_pct

    def test_band_search_peaks_find_offset_signals(self):
        rng = np.random.default_rng(7)
        n = 163_200
        t = np.arange(n) / SR
        iq = 0.008 * (
            rng.standard_normal(n) + 1j * rng.standard_normal(n)
        )
        for offset, amp in ((200_000.0, 0.3), (-300_000.0, 0.15)):
            iq = iq + amp * np.exp(2j * math.pi * offset * t)
        iq = iq.astype(np.complex64)
        pano = _displayed_panorama(iq, 1024)
        peaks = wideband.band_search_peaks(
            iq, pano, 100_000_000, SR, float(SR), 12_500.0, 8.5
        )
        freqs = [freq for _snr, freq in peaks]
        self.assertTrue(any(abs(f - 100_200_000) <= 3_000 for f in freqs), peaks)
        self.assertTrue(any(abs(f - 99_700_000) <= 3_000 for f in freqs), peaks)
        self.assertEqual(len(freqs), 2, peaks)
        self.assertGreaterEqual(peaks[0][0], peaks[-1][0])
        # Reported score is the visible peak height on the displayed panorama.
        for score, freq in peaks:
            visible, _idx = wideband.displayed_channel_peak_db(
                pano, 100_000_000, float(SR), freq, 12_500.0
            )
            self.assertAlmostEqual(score, visible, delta=0.2)
            self.assertLessEqual(score, wideband.SPECTRUM_HI_DB + 0.2)
        # Threshold applies to the visible height (saturates at +30 dB).
        self.assertEqual(
            wideband.band_search_peaks(
                iq, pano, 100_000_000, SR, float(SR), 12_500.0, 60.0
            ),
            [],
        )
        # Zero-IF DC spike (+/-2 display bins around the LO center) is ignored.
        dc_rng = np.random.default_rng(5)
        dc_iq = (
            dc_rng.standard_normal(65_536) * 0.008
            + 1.2
            + 1j * dc_rng.standard_normal(65_536) * 0.008
        ).astype(np.complex64)
        dc_pano = _displayed_panorama(dc_iq, 1024)
        self.assertEqual(
            wideband.band_search_peaks(
                dc_iq, dc_pano, 100_000_000, SR, float(SR), 12_500.0, 8.5
            ),
            [],
        )
        zeros = np.zeros(2048, dtype=np.complex64)
        self.assertEqual(
            wideband.band_search_peaks(
                zeros, bytes([64]) * 1024, 100_000_000, SR, float(SR), 12_500.0, 8.5
            ),
            [],
        )

    def test_displayed_peak_helpers(self):
        self.assertAlmostEqual(wideband.spectrum_byte_to_db(0), -10.0)
        self.assertAlmostEqual(wideband.spectrum_byte_to_db(255), 30.0)
        self.assertEqual(
            wideband.display_bin_for_hz(100_000_000, 2_400_000.0, 1024, 100_000_000.0),
            512,
        )
        self.assertEqual(
            wideband.display_bin_for_hz(100_000_000, 2_400_000.0, 1024, 100_600_000.0),
            768,
        )
        self.assertIsNone(
            wideband.display_bin_for_hz(100_000_000, 2_400_000.0, 1024, 101_200_000.0)
        )
        self.assertIsNone(
            wideband.display_bin_for_hz(100_000_000, 2_400_000.0, 0, 100_000_000.0)
        )
        frame = np.full(1024, 64, dtype=np.uint8)
        frame[768] = 255
        spec = frame.tobytes()
        height, idx = wideband.displayed_channel_peak_db(
            spec, 100_000_000, 2_400_000.0, 100_600_000, 12_500.0
        )
        self.assertEqual(idx, 768)
        self.assertGreater(height, 25.0)
        # Channel window covers at least one bin on each side.
        height2, idx2 = wideband.displayed_channel_peak_db(
            spec, 100_000_000, 2_400_000.0, 100_602_400, 12_500.0
        )
        self.assertEqual(idx2, 769)
        self.assertGreater(height2, 25.0)


class RustPortParityTests(unittest.TestCase):
    def test_bom_tolerant_config_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_bytes(
                b"\xef\xbb\xbf" + json.dumps({"wideband_tile_percent": 84}).encode("utf-8")
            )
            with mock.patch.object(config, "CONFIG_PATH", path):
                loaded = config._load()
            self.assertEqual(loaded["wideband_tile_percent"], 84)
            self.assertEqual(loaded["port"], config.DEFAULTS["port"])

    def test_tile_percent_normalization(self):
        self.assertEqual(config.normalize_tile_percent(0), 0.0)
        self.assertEqual(config.normalize_tile_percent(4.9), 0.0)
        self.assertEqual(config.normalize_tile_percent(5), 5.0)
        self.assertEqual(config.normalize_tile_percent("84,26"), 84.3)
        self.assertEqual(config.normalize_tile_percent(150), 100.0)
        self.assertEqual(config.normalize_tile_percent("bad"), 0.0)
        self.assertEqual(config.normalize_tile_percent(float("nan")), 0.0)

    def test_band_search_flag_only_for_freq_entries(self):
        entry = ScanEntry(kind="freq", freq=100_000_000, band_search=True)
        self.assertTrue(entry.band_search)
        again = ScanEntry.model_validate_json(entry.model_dump_json())
        self.assertTrue(again.band_search)
        rng = ScanEntry(
            kind="range", start=100_000_000, end=101_000_000, band_search=True
        )
        self.assertFalse(rng.band_search)

    def test_visit_expired_only_extends_for_recordings(self):
        self.assertFalse(wideband.visit_expired(0.5, 1.0, 20.0, False))
        self.assertFalse(wideband.visit_expired(0.5, 1.0, 20.0, True))
        # Time is up and only candidates/idle channels remain: expired.
        self.assertTrue(wideband.visit_expired(1.0, 1.0, 20.0, False))
        self.assertTrue(wideband.visit_expired(1.5, 1.0, 20.0, False))
        # A confirmed recording extends the visit up to visit + margin.
        self.assertFalse(wideband.visit_expired(1.5, 1.0, 20.0, True))
        self.assertFalse(wideband.visit_expired(20.9, 1.0, 20.0, True))
        self.assertTrue(wideband.visit_expired(21.0, 1.0, 20.0, True))

    def test_wfm_guard_blocks_edge_duplicates_and_keeps_narrow_spacing(self):
        wfm = wideband.channel_guard_hz(200_000.0)
        self.assertGreater(wfm, 112_500.0)
        self.assertLess(wfm, 200_000.0)
        nfm = wideband.channel_guard_hz(12_500.0)
        self.assertGreater(nfm, 0.0)
        self.assertLess(nfm, 12_500.0)

    def test_late_candidates_do_not_fit_time_limited_tile_visit(self):
        self.assertTrue(wideband.recording_fits_visit(0.5, 1.0, 35.0, 0.82, 30.0))
        self.assertFalse(wideband.recording_fits_visit(6.0, 1.0, 35.0, 0.82, 30.0))
        self.assertFalse(wideband.recording_fits_visit(1.0, 5.0, 0.0, 0.3, 30.0))

    def test_active_channel_infos_gate_and_expose_spectral_snr(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = _FakeEngine(_FakeDevice([]), Path(tmp))
            channel = wideband.WidebandChannel(
                engine, 102_400_000, "wfm", "A",
                center=102_500_000, sample_rate=SR, iq_scale=1.0,
            )
            channel.state = "candidate"
            channel.snr = 6.0
            channel.spectral_snr = 12.36
            self.assertEqual(
                wideband.active_channel_infos([channel], False), [],
                "candidate must stay hidden before its first demodulated block",
            )
            channel.blocks_seen = 1
            info = wideband.active_channel_infos([channel], False)
            self.assertEqual(len(info), 1)
            self.assertEqual(info[0]["state"], "candidate")
            self.assertEqual(info[0]["snr"], 6.0)
            self.assertEqual(info[0]["spectral_snr"], 12.4)
            # Recordings always stay listed, with or without processed blocks.
            channel.state = "recording"
            channel.blocks_seen = 0
            info = wideband.active_channel_infos([channel], True)
            self.assertEqual(len(info), 1)
            self.assertEqual(info[0]["kind"], "peak")
            self.assertTrue(info[0]["band_search"])
            channel.spectral_snr = None
            info = wideband.active_channel_infos([channel], False)
            self.assertIsNone(info[0]["spectral_snr"])

    def test_wideband_channel_forces_audio_filter_for_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = _FakeEngine(_FakeDevice([]), Path(tmp))
            engine.filter_audio = False
            channel = wideband.WidebandChannel(
                engine, 102_400_000, "am", "A",
                center=102_500_000, sample_rate=SR, iq_scale=1.0,
            )
            self.assertTrue(
                channel.clone.filter_audio,
                "gate/recording must stay band-limited even if live audio filter is off",
            )

    def test_spectrum_channel_scores_nearest_peak_option(self):
        frame = np.full(512, 64, dtype=np.uint8)
        frame[85] = 119  # bin 85 centre = 91_300_781.25 Hz (50 MHz span)
        spec = frame.tobytes()
        items = [
            (91_162_500 + 12_500 * k, "wfm", None, 200_000.0)
            for k in range(25)
        ]
        old = config.WIDEBAND_NEAREST_PEAK
        try:
            config.WIDEBAND_NEAREST_PEAK = False
            legacy = wideband.spectrum_channel_scores(
                spec, 108_000_000, 50_000_000.0, items, 2.5
            )
            self.assertGreater(len(legacy), 10)
            self.assertEqual(legacy[0][1][0], 91_162_500)
            config.WIDEBAND_NEAREST_PEAK = True
            nearest = wideband.spectrum_channel_scores(
                spec, 108_000_000, 50_000_000.0, items, 2.5
            )
            self.assertEqual(len(nearest), 1, nearest)
            self.assertEqual(nearest[0][1][0], 91_300_000)
            self.assertAlmostEqual(
                nearest[0][0], wideband.spectrum_byte_to_db(119), places=6
            )
        finally:
            config.WIDEBAND_NEAREST_PEAK = old

    def test_fobos_usb2_link_caps_rate_to_20msps(self):
        from app.tuners import fobos

        l3 = dict(fobos._LIMITS[3])
        capped = fobos.limits_for_usb_link(l3, 3, 0x0300)
        self.assertEqual(capped["max_rate"], 20_000_000)
        self.assertEqual(max(capped["rates"]), 20_000_000)
        self.assertEqual(fobos._LIMITS[3]["max_rate"], 50_000_000)  # original intact
        self.assertEqual(
            fobos.limits_for_usb_link(l3, 4, 0x0300)["max_rate"], 50_000_000
        )
        self.assertEqual(
            fobos.limits_for_usb_link(l3, 0, 0x0200)["max_rate"], 20_000_000
        )
        self.assertEqual(
            fobos.limits_for_usb_link(l3, 0, 0x0300)["max_rate"], 50_000_000
        )
        l4 = dict(fobos._LIMITS[4])
        c4 = fobos.limits_for_usb_link(l4, 3, 0x0300)
        self.assertEqual(c4["max_rate"], 20_000_000)
        dev = fobos.FobosDevice()
        dev._limits = capped
        self.assertEqual(dev.normalize_sample_rate(50_000_000), 20_000_000)
        self.assertEqual(dev.normalize_sample_rate(16_000_000), 16_000_000)

    def test_scan_engine_wideband_tile_config_and_snapshot(self):
        async def publish_json(_payload):
            pass

        async def publish_audio(_meta, _pcm):
            pass

        old_pct = config.WIDEBAND_TILE_PERCENT
        old_nearest = config.WIDEBAND_NEAREST_PEAK
        old_saved = dict(config._config)
        try:
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
                config, "CONFIG_PATH", Path(tmp) / "config.json"
            ):
                engine = ScanEngine(MockDevice(), object(), publish_json, publish_audio)
                self.assertFalse(engine.snapshot()["wideband_nearest_peak"])
                self.assertTrue(engine.set_wideband_config(nearest_peak=True))
                self.assertTrue(config.WIDEBAND_NEAREST_PEAK)
                self.assertTrue(engine.snapshot()["wideband_nearest_peak"])
                self.assertTrue(engine.set_wideband_config(nearest_peak="false"))
                self.assertFalse(config.WIDEBAND_NEAREST_PEAK)
                self.assertFalse(engine.set_wideband_config(nearest_peak="bad"))
                self.assertTrue(engine.set_wideband_config(tile_percent=84))
                self.assertEqual(config.WIDEBAND_TILE_PERCENT, 84.0)
                snap = engine.snapshot()
                self.assertEqual(snap["wideband_tile_percent"], 84.0)
                rate = max(240_000, int(engine.device.info.sample_rate or 0))
                self.assertAlmostEqual(snap["wideband_tile_hz"], rate * 0.84)
                self.assertIsNone(snap["scan_tile"])
                self.assertEqual(snap["active_channels"], [])
                self.assertFalse(engine.set_wideband_config(tile_percent=101))
                self.assertFalse(engine.set_wideband_config(tile_percent="bad"))
                # Values below 5 % select the legacy auto tile rule (0).
                self.assertTrue(engine.set_wideband_config(tile_percent=2))
                self.assertEqual(config.WIDEBAND_TILE_PERCENT, 0.0)
                self.assertAlmostEqual(
                    engine.snapshot()["wideband_tile_hz"],
                    wideband.tile_width_for(float(rate), 0.0),
                )
                engine.set_scan_tile({
                    "center_hz": 100_000_000,
                    "span_hz": float(rate),
                    "low_hz": 99_000_000.0,
                    "high_hz": 101_000_000.0,
                    "band_search": False,
                    "entry_freq": None,
                    "name": None,
                    "mode": "nfm",
                })
                channel = {
                    "freq": 100_500_000,
                    "mode": "nfm",
                    "name": "voice",
                    "state": "candidate",
                    "snr": 9.4,
                    "band_search": False,
                    "kind": "profile",
                }
                self.assertTrue(engine.update_active_channels([channel]))
                snap = engine.snapshot()
                self.assertEqual(snap["scan_tile"]["center_hz"], 100_000_000)
                self.assertEqual(len(snap["active_channels"]), 1)
                self.assertEqual(snap["active_channels"][0]["state"], "candidate")
                # SNR-only refresh must not report a visible change; a state
                # change (candidate -> recording) must.
                self.assertFalse(engine.update_active_channels([
                    {**channel, "snr": 11.2}
                ]))
                self.assertTrue(engine.update_active_channels([
                    {**channel, "snr": 11.2, "state": "recording"}
                ]))
                engine.clear_activity()
                snap = engine.snapshot()
                self.assertIsNone(snap["scan_tile"])
                self.assertEqual(snap["active_channels"], [])
        finally:
            config.WIDEBAND_TILE_PERCENT = old_pct
            config.WIDEBAND_NEAREST_PEAK = old_nearest
            config._config.clear()
            config._config.update(old_saved)


class DecimatorTests(unittest.TestCase):
    def test_rtl_auto_gain_keeps_tuner_agc_enabled(self):
        async def run():
            dev = RtltcpDevice("127.0.0.1", 1, dev_id="gain", sample_rate=SR)
            dev._writer = object()  # pretend connected
            commands = []

            async def fake_cmd(cmd, param):
                commands.append((cmd, param))

            dev._cmd = fake_cmd
            await dev.set_gain(None)
            self.assertEqual(commands, [(RtltcpDevice.CMD_SET_GAIN_MODE, 0)])
            commands.clear()
            await dev.set_gain(28.0)
            self.assertEqual(
                commands,
                [(RtltcpDevice.CMD_SET_GAIN_MODE, 1), (RtltcpDevice.CMD_SET_GAIN, 280)],
            )

        asyncio.run(run())

    def test_wideband_source_only_accepts_real_rtltcp_devices(self):
        class _NotRtl(RtltcpDevice):
            def __init__(self, driver: str):
                super().__init__("127.0.0.1", 1, dev_id="other", sample_rate=SR)
                self.info.driver = driver

        class _Engine:
            def __init__(self, device):
                self.device = device

        rtl = RtltcpDevice("127.0.0.1", 1, dev_id="rtl", sample_rate=SR)
        self.assertIs(wideband.wideband_source(_Engine(rtl)), rtl)
        for driver in ("fobos", "hackrf", "sdrplay", "b200"):
            other = _NotRtl(driver)
            self.assertIs(wideband.wideband_source(_Engine(other)), other)
        self.assertIsNone(wideband.wideband_source(_Engine(_NotRtl("mock"))))
        mock_dev = MockDevice()
        self.assertIs(wideband.wideband_source(_Engine(mock_dev)), mock_dev)
        self.assertEqual(wideband.wideband_span_hz(mock_dev, _Engine(mock_dev)), 240_000)

    def test_plan_slot_shards_preserves_frequencies_and_groups(self):
        from app.wideband import plan_slot_shards

        plan = [(100_000_000 + i * 100_000, "wfm", f"a{i}") for i in range(8)]
        plan += [(500_000_000 + i * 100_000, "wfm", f"b{i}") for i in range(4)]
        spans = [50_000_000, 10_000_000, 8_000_000]
        shards = plan_slot_shards(plan, spans, 3)
        self.assertEqual(len(shards), 3)
        got = [item[0] for shard in shards for item in shard]
        self.assertEqual(sorted(got), sorted(item[0] for item in plan))
        # Every group formed for the widest span stays whole in one shard;
        # only groups that fit a narrower dongle may go there.
        groups = wideband.group_plan(plan, 3, max(spans))
        shard_sets = [{item[0] for item in shard} for shard in shards]
        for group in groups:
            gset = {item[0] for item in group}
            owners = [i for i, sset in enumerate(shard_sets) if gset <= sset]
            self.assertEqual(len(owners), 1)
        self.assertTrue(shards[0])

    """The shared decimator must really suppress neighbouring channels.

    The wideband scanner keeps several software VFOs inside one span, so an
    adjacent strong station must not leak into an otherwise empty channel
    (before the tap alignment fix it was only ~8 dB down at 200 kHz).
    """

    def _output_db(self, offset_hz: float) -> float:
        device = RtltcpDevice("", 0, dev_id="decim", sample_rate=SR)
        n = 163_200
        t = np.arange(n) / SR
        iq = np.exp(1j * (2.0 * math.pi * offset_hz * t + 0.4)).astype(np.complex64)
        out, rate = device._decimate_iq(iq)
        self.assertEqual(int(round(rate)), 240_000)
        steady = out[200:]
        return 10.0 * math.log10(float(np.mean(np.abs(steady) ** 2)) + 1e-30)

    def test_stopband_leak_is_suppressed(self):
        inband = self._output_db(30_000.0)
        outband = self._output_db(200_000.0)
        self.assertLess(outband - inband, -45.0)

    def test_native_tap_layout_matches_polyphase_path(self):
        # Android uses sdr_fir_decimate_cf32: out[n] = dot(buf[n*ratio:], taps).
        # Verify the cached combined taps reproduce the NumPy polyphase path.
        device = RtltcpDevice("", 0, dev_id="decim", sample_rate=SR)
        device._decimate_iq(np.zeros(200, dtype=np.complex64))
        fast = device._decim_fast[10]
        taps, length = fast
        ratio = 10
        n = 2000
        t = np.arange(n) / SR
        iq = (0.4 * np.exp(1j * 2.0 * math.pi * 30_000.0 * t)).astype(np.complex64)
        out_len = n // ratio
        buf = np.concatenate([np.zeros(length - 1, dtype=np.complex64), iq])
        native_out = np.array(
            [np.dot(buf[i * ratio : i * ratio + length], taps) for i in range(out_len)],
            dtype=np.complex64,
        )
        ref_out, _rate = device._decimate_iq(iq)
        np.testing.assert_allclose(native_out, ref_out[:out_len], atol=2e-4)

    def test_dsp_chunks_cover_output_exactly(self):
        from app.tuners import rtltcp

        for total in (0, 1, 100, 4095, 4096, 16320, 16385, 32767):
            ranges = rtltcp._dsp_ranges(total)
            covered = []
            for start, end in ranges:
                self.assertGreater(end, start)
                covered.extend(range(start, end))
            self.assertEqual(covered, list(range(total)))
            if total >= rtltcp._DSP_MIN_CHUNK_TOTAL:
                self.assertGreater(len(ranges), 1)

        self.assertTrue(
            all(rtltcp._dsp_ranges(total) is not None for total in (0, 4096))
        )
        self.assertEqual(rtltcp._dsp_ranges(0), [])
        if rtltcp._DSP_WORKERS > 1:
            self.assertGreater(len(rtltcp._dsp_ranges(16320)), 1)

    def test_chunked_native_paths_match_single_call(self):
        from app.tuners import rtltcp

        class _FakeNative:
            @staticmethod
            def _reads(ptr, count):
                arr = np.ctypeslib.as_array(
                    ctypes.cast(ptr, ctypes.POINTER(ctypes.c_float)),
                    shape=(count,),
                )
                return arr

            def sdr_fir_cf32(
                self, buf_ptr, n_buf, taps_ptr, h_len, out_ptr, out_len
            ):
                buf = self._reads(buf_ptr, 2 * n_buf).view(np.complex64)
                taps = self._reads(taps_ptr, h_len).astype(np.complex64)
                out = self._reads(out_ptr, 2 * out_len).view(np.complex64)
                out[:] = np.correlate(buf, taps, mode="valid")[:out_len]

            def sdr_fir_decimate_cf32(
                self, buf_ptr, n_buf, taps_ptr, h_len, decim, out_ptr, out_len
            ):
                buf = self._reads(buf_ptr, 2 * n_buf).view(np.complex64)
                taps = self._reads(taps_ptr, h_len)
                out = self._reads(out_ptr, 2 * out_len).view(np.complex64)
                idx = (
                    np.arange(out_len, dtype=np.int64)[:, None] * decim
                    + np.arange(h_len, dtype=np.int64)[None, :]
                )
                out[:] = (buf[idx] * taps[None, :]).sum(axis=1)

        fake = _FakeNative()
        rate = 960_000
        n = 20_000
        rng = np.random.default_rng(11)
        iq = (
            rng.standard_normal(n) + 1j * rng.standard_normal(n)
        ).astype(np.complex64)

        with mock.patch.object(rtltcp, "_fast_dsp", return_value=fake):
            dev_native = RtltcpDevice("", 0, dev_id="chunk", sample_rate=rate)
            dec_native, rate_native = dev_native._decimate_iq(iq)
            filt_native = dev_native._filter_iq(dec_native, rate_native)
        with mock.patch.object(rtltcp, "_fast_dsp", return_value=None):
            dev_ref = RtltcpDevice("", 0, dev_id="ref", sample_rate=rate)
            dec_ref, rate_ref = dev_ref._decimate_iq(iq)
            filt_ref = dev_ref._filter_iq(dec_ref, rate_ref)

        self.assertEqual(rate_native, rate_ref)
        np.testing.assert_allclose(dec_native, dec_ref, rtol=1e-4, atol=2e-4)
        np.testing.assert_allclose(filt_native, filt_ref, rtol=1e-4, atol=2e-4)

    def test_fobos_read_exposes_copied_raw_iq_in_spectrum_mode(self):
        from app.tuners.fobos import FobosDevice

        class _FakeFobos(FobosDevice):
            def __init__(self, iq, mode):
                super().__init__("fakefobos", sample_rate=8_000_000)
                self._opened = True
                self._compute_mode = mode
                self._fake_iq = iq

            async def _take_chunk_items(self):
                return []

            def _release_items(self, items):
                pass

            def _convert_chunk_items(self, items, dc_remove: bool = True):
                return self._fake_iq

        n = 32_768
        rng = np.random.default_rng(3)
        iq = (
            (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 900.0
        ).astype(np.complex64)
        dev = _FakeFobos(iq, "spectrum")
        dev.set_wideband_iq_enabled(True)
        chunk = asyncio.run(dev.read())
        self.assertIsNotNone(chunk.raw_iq)
        self.assertEqual(chunk.raw_iq_scale, 8192.0)
        np.testing.assert_array_equal(chunk.raw_iq, iq)
        # The converter's scratch buffer may be overwritten by the next read;
        # the shared block must survive.
        iq[:] = 0
        self.assertGreater(float(np.max(np.abs(chunk.raw_iq))), 0.0)
        full_dev = _FakeFobos(iq.copy(), "full")
        full_dev._opened = True
        full_chunk = asyncio.run(full_dev.read())
        self.assertIsNone(full_chunk.raw_iq)

    def test_spectrum_only_demod_keeps_iq_and_spectrum_but_no_audio(self):
        device = RtltcpDevice("", 0, dev_id="decim", sample_rate=SR)
        n = 163_200
        t = np.arange(n) / SR
        iq = (0.3 * np.exp(1j * 2.0 * math.pi * 30_000.0 * t)).astype(np.complex64)
        device.set_compute_mode("spectrum")
        chunk = device._demod_iq(parse_cu8_iq(_iq_to_cu8(iq)))
        self.assertEqual(chunk.pcm, b"")
        self.assertGreater(len(chunk.spectrum), 0)
        self.assertIsNotNone(chunk.noise_db)
        self.assertTrue(math.isfinite(chunk.rssi))
        # Full mode on a clone must still produce audio for the same block.
        clone = RtltcpDevice("", 0, dev_id="clone", sample_rate=SR)
        clone._mode = "wfm"
        clone.bandwidth_hz = 200_000
        full = clone._demod_iq(parse_cu8_iq(_iq_to_cu8(iq)), compute_spectrum=False)
        self.assertGreater(len(full.pcm), 0)


class WidebandSyntheticTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._old_peak_scan = config.WIDEBAND_PEAK_SCAN
        # Legacy tests exercise the deterministic grid path; peak-mode tests
        # opt in explicitly below.
        config.WIDEBAND_PEAK_SCAN = False

    def tearDown(self):
        config.WIDEBAND_PEAK_SCAN = self._old_peak_scan

    async def test_three_fm_signals_recorded_and_noise_rejected(self):
        old_dwell = config.WIDEBAND_SCAN_DWELL_MS
        config.WIDEBAND_SCAN_DWELL_MS = 250
        try:
            chunks = _synthetic_chunks()
            with tempfile.TemporaryDirectory() as tmp:
                engine = _FakeEngine(_FakeDevice(chunks), Path(tmp))
                group = [
                    (102_500_000, "wfm", "A"),
                    (102_100_000, "wfm", "B"),
                    (102_900_000, "wfm", "C"),
                    (102_300_000, "wfm", "NOISE"),
                ]
                groups = wideband.group_plan(group, 4, SR)
                self.assertEqual(len(groups), 1)
                await wideband.scan_group(engine, groups[0])

                started = {
                    int(event["recording"]["freq"])
                    for event in engine.events
                    if event.get("type") == "signal_start"
                }
                ended = {
                    int(event["recording"]["freq"])
                    for event in engine.events
                    if event.get("type") == "signal_end"
                }
                self.assertEqual(started, {102_100_000, 102_500_000, 102_900_000})
                self.assertEqual(ended, {102_100_000, 102_500_000, 102_900_000})
                start_events = [
                    event for event in engine.events
                    if event.get("type") == "signal_start"
                ]
                self.assertTrue(all(event["recording"].get("wideband") for event in start_events))
                self.assertEqual(
                    {rec.freq for rec in engine.storage.records},
                    {102_100_000, 102_500_000, 102_900_000},
                )
                self.assertEqual(len(engine.storage.records), 3)
                for rec in engine.storage.records:
                    path = engine._path_for(rec.started_at, rec.id, rec.freq, rec.name)
                    self.assertTrue(path.exists())
                    self.assertGreater(path.stat().st_size, 10_000)
                # Noise-only channel never materialises as a saved recording.
                self.assertFalse(
                    any(
                        event.get("recording", {}).get("freq") == 102_300_000
                        for event in engine.events
                        if isinstance(event.get("recording"), dict)
                    )
                )
        finally:
            config.WIDEBAND_SCAN_DWELL_MS = old_dwell

    async def test_always_on_station_does_not_hold_batch_forever(self):
        """An always-on carrier is recorded once per visit, then scan moves on."""
        old_dwell = config.WIDEBAND_SCAN_DWELL_MS
        config.WIDEBAND_SCAN_DWELL_MS = 50
        try:
            with tempfile.TemporaryDirectory() as tmp:
                device = _ContinuousFakeDevice()
                engine = _FakeEngine(device, Path(tmp))
                engine.profile.max_record_seconds = 1
                group = [
                    (102_400_000, "wfm", "A"),
                    (102_600_000, "wfm", "B"),
                ]
                await asyncio.wait_for(
                    wideband.scan_group(engine, group, center_hz=102_500_000),
                    timeout=8.0,
                )
                self.assertEqual(
                    sorted(rec.freq for rec in engine.storage.records),
                    [102_400_000, 102_600_000],
                )
                self.assertEqual(len(engine.storage.records), 2)
        finally:
            config.WIDEBAND_SCAN_DWELL_MS = old_dwell

    async def test_scan_tile_batches_share_one_tune_and_stream(self):
        """Peak mode uses one tune/stream and records only signal channels."""
        old_dwell = config.WIDEBAND_SCAN_DWELL_MS
        config.WIDEBAND_SCAN_DWELL_MS = 50
        config.WIDEBAND_PEAK_SCAN = True
        try:
            with tempfile.TemporaryDirectory() as tmp:
                device = _ContinuousFakeDevice()
                engine = _FakeEngine(device, Path(tmp))
                engine.profile.max_record_seconds = 1
                batches = [
                    [(102_000_000, "wfm", "NOISE-LOW")],
                    [(102_400_000, "wfm", "A")],
                    [(102_600_000, "wfm", "B")],
                    [(102_800_000, "wfm", "NOISE-HIGH")],
                ]
                await asyncio.wait_for(
                    wideband.scan_tile(engine, batches, center_hz=102_500_000),
                    timeout=8.0,
                )
                self.assertEqual(device.tune_count, 1)
                self.assertEqual(device.drain_count, 1)
                self.assertEqual(
                    sorted(rec.freq for rec in engine.storage.records),
                    [102_400_000, 102_600_000],
                )
        finally:
            config.WIDEBAND_SCAN_DWELL_MS = old_dwell

    async def test_spur_rejected_but_talk_and_faint_voice_in_static_recorded(self):
        """A WFM channel of static + 616 Hz receiver spur must not record;
        speech-like audio and faint voice buried in static must record."""
        old_dwell = config.WIDEBAND_SCAN_DWELL_MS
        config.WIDEBAND_SCAN_DWELL_MS = 50
        try:
            with tempfile.TemporaryDirectory() as tmp:
                engine = _FakeEngine(_FakeDevice(_modulated_chunks()), Path(tmp))
                engine.profile.max_record_seconds = 1
                group = [
                    (102_200_000, "wfm", "SPUR"),
                    (102_500_000, "wfm", "WEAK"),
                    (102_800_000, "wfm", "TALK"),
                ]
                groups = wideband.group_plan(group, 3, SR)
                self.assertEqual(len(groups), 1)
                await asyncio.wait_for(
                    wideband.scan_group(engine, groups[0]), timeout=20.0
                )
                self.assertEqual(
                    sorted(rec.freq for rec in engine.storage.records),
                    [102_500_000, 102_800_000],
                )
                self.assertFalse(
                    any(
                        event.get("recording", {}).get("freq") == 102_200_000
                        for event in engine.events
                        if isinstance(event.get("recording"), dict)
                    )
                )
        finally:
            config.WIDEBAND_SCAN_DWELL_MS = old_dwell

    async def test_record_filter_settings_control_faint_voice_recording(self):
        """Disabling the faint-voice detector keeps static+weak voice out."""
        old_dwell = config.WIDEBAND_SCAN_DWELL_MS
        config.WIDEBAND_SCAN_DWELL_MS = 50
        try:
            with tempfile.TemporaryDirectory() as tmp:
                engine = _FakeEngine(_FakeDevice(_modulated_chunks()), Path(tmp))
                engine.profile.max_record_seconds = 1
                group = [
                    (102_200_000, "wfm", "SPUR"),
                    (102_500_000, "wfm", "WEAK"),
                    (102_800_000, "wfm", "TALK"),
                ]
                groups = wideband.group_plan(group, 3, SR)
                only_strong = analysis.normalize_record_filter({"weak_enabled": False})
                with mock.patch.object(config, "record_filter", lambda: only_strong):
                    await asyncio.wait_for(
                        wideband.scan_group(engine, groups[0]), timeout=20.0
                    )
                self.assertEqual(
                    sorted(rec.freq for rec in engine.storage.records),
                    [102_800_000],
                )
        finally:
            config.WIDEBAND_SCAN_DWELL_MS = old_dwell

    async def test_peak_pipeline_scans_new_signal_while_recording(self):
        """An ongoing recording must not block peak observation of new signals."""
        old_peak = config.WIDEBAND_PEAK_SCAN
        old_dwell = config.WIDEBAND_SCAN_DWELL_MS
        old_channels = config.WIDEBAND_SCAN_CHANNELS
        old_observe = config.WIDEBAND_PEAK_OBSERVE_MS
        config.WIDEBAND_PEAK_SCAN = True
        config.WIDEBAND_SCAN_DWELL_MS = 50
        config.WIDEBAND_SCAN_CHANNELS = 2
        config.WIDEBAND_PEAK_OBSERVE_MS = 200
        task = None
        try:
            with tempfile.TemporaryDirectory() as tmp:
                engine = _FakeEngine(_LateSignalFakeDevice(late_after=1.8), Path(tmp))
                engine.profile.max_record_seconds = 10
                engine.profile.squelch_db = 8.5
                engine.profile.min_signal_ms = 100
                plan = [[(102_500_000, "wfm", "A"), (102_700_000, "wfm", "B")]]
                # A continuous recording on A extends the tile visit; station
                # B appears later and must be discovered while A is recording.
                task = asyncio.create_task(wideband.scan_tile(
                    engine, plan, center_hz=102_500_000,
                    persistent=False, visit_seconds=1.0,
                ))
                await asyncio.sleep(2.8)
                self.assertFalse(task.done())
                engine._stop.set()
                await asyncio.wait_for(task, timeout=3.0)
                self.assertEqual(
                    sorted({rec.freq for rec in engine.storage.records}),
                    [102_500_000, 102_700_000],
                )
        finally:
            if task is not None and not task.done():
                task.cancel()
            config.WIDEBAND_PEAK_SCAN = old_peak
            config.WIDEBAND_SCAN_DWELL_MS = old_dwell
            config.WIDEBAND_SCAN_CHANNELS = old_channels
            config.WIDEBAND_PEAK_OBSERVE_MS = old_observe

    async def test_visit_extends_while_recording_for_one_continuous_clip(self):
        """A continuous transmission is not sliced at the tile-visit boundary."""
        old_peak = config.WIDEBAND_PEAK_SCAN
        old_dwell = config.WIDEBAND_SCAN_DWELL_MS
        old_channels = config.WIDEBAND_SCAN_CHANNELS
        old_observe = config.WIDEBAND_PEAK_OBSERVE_MS
        config.WIDEBAND_PEAK_SCAN = True
        config.WIDEBAND_SCAN_DWELL_MS = 50
        config.WIDEBAND_SCAN_CHANNELS = 2
        config.WIDEBAND_PEAK_OBSERVE_MS = 200
        task = None
        try:
            with tempfile.TemporaryDirectory() as tmp:
                engine = _FakeEngine(_ContinuousFakeDevice(), Path(tmp))
                engine.profile.max_record_seconds = 10
                engine.profile.squelch_db = 8.5
                engine.profile.min_signal_ms = 100
                plan = [[(102_400_000, "wfm", "A"), (102_600_000, "wfm", "B")]]
                task = asyncio.create_task(wideband.scan_tile(
                    engine, plan, center_hz=102_500_000,
                    persistent=False, visit_seconds=0.8,
                ))
                await asyncio.sleep(2.5)
                self.assertFalse(task.done())
                self.assertEqual(engine.storage.records, [])
                engine._stop.set()
                await asyncio.wait_for(task, timeout=3.0)
                self.assertEqual(
                    sorted({rec.freq for rec in engine.storage.records}),
                    [102_400_000, 102_600_000],
                )
                for rec in engine.storage.records:
                    self.assertGreater(rec.duration_ms, 1200)
        finally:
            if task is not None and not task.done():
                task.cancel()
            config.WIDEBAND_PEAK_SCAN = old_peak
            config.WIDEBAND_SCAN_DWELL_MS = old_dwell
            config.WIDEBAND_SCAN_CHANNELS = old_channels
            config.WIDEBAND_PEAK_OBSERVE_MS = old_observe

    async def test_persistent_peak_pipeline_stops_and_saves(self):
        """Single-tile (persistent) scanning runs until Stop and saves active recordings."""
        old_peak = config.WIDEBAND_PEAK_SCAN
        old_dwell = config.WIDEBAND_SCAN_DWELL_MS
        old_channels = config.WIDEBAND_SCAN_CHANNELS
        old_observe = config.WIDEBAND_PEAK_OBSERVE_MS
        config.WIDEBAND_PEAK_SCAN = True
        config.WIDEBAND_SCAN_DWELL_MS = 50
        config.WIDEBAND_SCAN_CHANNELS = 2
        config.WIDEBAND_PEAK_OBSERVE_MS = 200
        task = None
        try:
            with tempfile.TemporaryDirectory() as tmp:
                engine = _FakeEngine(_ContinuousFakeDevice(), Path(tmp))
                engine.profile.max_record_seconds = 10
                engine.profile.squelch_db = 8.5
                engine.profile.min_signal_ms = 100
                plan = [[(102_400_000, "wfm", "A"), (102_600_000, "wfm", "B")]]
                task = asyncio.create_task(wideband.scan_tile(
                    engine, plan, center_hz=102_500_000,
                    persistent=True, visit_seconds=None,
                ))
                await asyncio.sleep(1.5)
                self.assertFalse(task.done())
                engine._stop.set()
                await asyncio.wait_for(task, timeout=3.0)
                self.assertEqual(
                    sorted({rec.freq for rec in engine.storage.records}),
                    [102_400_000, 102_600_000],
                )
        finally:
            if task is not None and not task.done():
                task.cancel()
            config.WIDEBAND_PEAK_SCAN = old_peak
            config.WIDEBAND_SCAN_DWELL_MS = old_dwell
            config.WIDEBAND_SCAN_CHANNELS = old_channels
            config.WIDEBAND_PEAK_OBSERVE_MS = old_observe

    async def test_static_burst_candidate_rejected_under_strict_filter(self):
        """Quiet carrier hiss followed by loud static must not become a file."""
        with tempfile.TemporaryDirectory() as tmp:
            engine = _FakeEngine(_FakeDevice([]), Path(tmp))
            engine.profile.min_signal_ms = 100
            engine.profile.hang_ms = 300
            engine.profile.max_record_seconds = 2
            engine.profile.squelch_db = 6.0
            rng = np.random.default_rng(41)
            quiet = rng.standard_normal(int(16000 * 0.4)) * 100.0
            loud = rng.standard_normal(int(16000 * 2.0)) * 6000.0
            pcm = np.clip(
                np.rint(np.concatenate([quiet, loud])), -32768, 32767
            ).astype("<i2").tobytes()
            strict = analysis.builtin_record_filters()["strict"]
            with mock.patch.object(config, "record_filter", lambda: strict):
                channel = wideband.WidebandChannel(
                    engine, 145_375_000, "nfm", "radio",
                    center=145_000_000, sample_rate=SR, iq_scale=1.0,
                )
                main = AudioChunk(pcm=b"", rssi=-50.0, ts=time.time(), noise_db=-80.0)
                start = time.monotonic()
                for offset in range(0, len(pcm), 420):
                    elapsed = (offset // 2) / 16000.0
                    result = AudioChunk(
                        pcm=pcm[offset:offset + 420], rssi=-40.0, ts=time.time()
                    )
                    await channel.process(main, result, start + elapsed)
            self.assertEqual(channel.state, "idle")
            self.assertTrue(channel._visit_done)
            self.assertEqual(engine.events, [])
            self.assertEqual(engine.storage.records, [])
            self.assertEqual(list(Path(tmp).glob("*.wav")), [])

    async def test_band_search_records_actual_frequencies_and_reports_activity(self):
        """band_search records arbitrary peaks anywhere in the span."""
        old_peak = config.WIDEBAND_PEAK_SCAN
        old_dwell = config.WIDEBAND_SCAN_DWELL_MS
        old_channels = config.WIDEBAND_SCAN_CHANNELS
        old_observe = config.WIDEBAND_PEAK_OBSERVE_MS
        config.WIDEBAND_PEAK_SCAN = True
        config.WIDEBAND_SCAN_DWELL_MS = 50
        config.WIDEBAND_SCAN_CHANNELS = 2
        config.WIDEBAND_PEAK_OBSERVE_MS = 200
        task = None
        try:
            with tempfile.TemporaryDirectory() as tmp:
                # 10 MHz span: signals at -2.6 MHz and +3.0 MHz from the
                # configured 145.5 MHz LO; both are recorded at their real
                # frequencies anywhere in the span.
                device = _BandFakeDevice(
                    10_000_000, 65_536,
                    ((-2_600_000.0, 0.30), (3_000_000.0, 0.34)),
                    delay=0.008,
                )
                engine = _FakeEngine(device, Path(tmp))
                engine.profile.max_record_seconds = 10
                engine.profile.squelch_db = 8.5
                engine.profile.min_signal_ms = 100
                tile = wideband.BandSearchTile(145_500_000, "wfm", "Search")
                task = asyncio.create_task(wideband.scan_band_search(
                    engine, tile, persistent=True, visit_seconds=None,
                ))
                await asyncio.sleep(2.4)
                self.assertFalse(task.done())
                self.assertIsNotNone(engine.scan_tile)
                self.assertTrue(engine.scan_tile["band_search"])
                self.assertEqual(engine.scan_tile["entry_freq"], 145_500_000)
                self.assertEqual(engine.scan_tile["center_hz"], 145_500_000)
                self.assertEqual(engine.scan_tile["low_hz"], 145_500_000 - 5_000_000.0)
                self.assertEqual(engine.scan_tile["high_hz"], 145_500_000 + 5_000_000.0)
                self.assertEqual(engine.scan_tile["name"], "Search")
                self.assertTrue(engine.active_channels, "expected live peak channels")
                for active in engine.active_channels:
                    self.assertTrue(active["band_search"])
                    self.assertEqual(active["kind"], "peak")
                    self.assertIn(active["state"], ("candidate", "recording"))
                    self.assertIsNotNone(active["spectral_snr"])
                engine._stop.set()
                await asyncio.wait_for(task, timeout=4.0)
                records = engine.storage.records
                self.assertEqual(len(records), 2, records)
                freqs = sorted(rec.freq for rec in records)
                self.assertLessEqual(abs(freqs[0] - 142_900_000), 6_000, freqs)
                self.assertLessEqual(abs(freqs[1] - 148_500_000), 6_000, freqs)
                self.assertTrue(all(rec.name == "Search" for rec in records))
                self.assertTrue(all(rec.mode == "wfm" for rec in records))
                # Activity is cleared when the band-search pass ends.
                self.assertIsNone(engine.scan_tile)
                self.assertEqual(engine.active_channels, [])
        finally:
            if task is not None and not task.done():
                task.cancel()
            config.WIDEBAND_PEAK_SCAN = old_peak
            config.WIDEBAND_SCAN_DWELL_MS = old_dwell
            config.WIDEBAND_SCAN_CHANNELS = old_channels
            config.WIDEBAND_PEAK_OBSERVE_MS = old_observe

    async def test_process_drops_candidate_when_live_squelch_exceeds_spectral_snr(self):
        with tempfile.TemporaryDirectory() as tmp:
            engine = _FakeEngine(_FakeDevice([]), Path(tmp))
            engine.profile.squelch_db = 2.0
            channel = wideband.WidebandChannel(
                engine, 102_400_000, "wfm", None,
                center=102_500_000, sample_rate=SR, iq_scale=1.0,
            )
            channel.spectral_snr = 5.0
            main = AudioChunk(pcm=b"", rssi=-40.0, ts=time.time(), noise_db=-80.0)
            result = AudioChunk(pcm=b"\x00" * 840, rssi=-40.0, ts=time.time())
            start = time.monotonic()
            await channel.process(main, result, start)
            self.assertEqual(channel.state, "candidate")
            self.assertEqual(channel.blocks_seen, 1)
            path = Path(channel.path)
            self.assertTrue(path.exists(), "candidate clip missing")
            # Raising the live profile squelch above spectral_snr must drop
            # the candidate on its next processed block, deleting the clip.
            engine.profile.squelch_db = 6.0
            await channel.process(main, result, start + 0.020)
            self.assertEqual(channel.blocks_seen, 2)
            self.assertEqual(channel.state, "idle")
            self.assertTrue(channel._visit_done)
            self.assertFalse(path.exists(), "rejected candidate clip must be removed")

    async def test_peak_candidates_without_recording_do_not_hold_tile_visit(self):
        old_peak = config.WIDEBAND_PEAK_SCAN
        old_dwell = config.WIDEBAND_SCAN_DWELL_MS
        old_channels = config.WIDEBAND_SCAN_CHANNELS
        old_observe = config.WIDEBAND_PEAK_OBSERVE_MS
        config.WIDEBAND_PEAK_SCAN = True
        config.WIDEBAND_SCAN_DWELL_MS = 50
        config.WIDEBAND_SCAN_CHANNELS = 4
        config.WIDEBAND_PEAK_OBSERVE_MS = 100
        task = None
        try:
            with tempfile.TemporaryDirectory() as tmp:
                # Noise audio is rejected by the noise gate, while the
                # displayed panorama shows steady peaks at both profile
                # channels: a candidate is pending when the 0.6 s visit ends.
                device = _NoisePeakFakeDevice(
                    SR, 32_768,
                    ((-100_000.0, 24.0), (100_000.0, 22.0)),
                    delay=0.012,
                )
                engine = _FakeEngine(device, Path(tmp))
                plan = [[(102_400_000, "wfm", "A"), (102_600_000, "wfm", "B")]]
                started = time.monotonic()
                task = asyncio.create_task(wideband.scan_tile(
                    engine, plan, center_hz=102_500_000,
                    persistent=False, visit_seconds=0.6,
                ))
                saw_candidate = False
                deadline = time.monotonic() + 4.0
                while time.monotonic() < deadline and not saw_candidate:
                    tile = engine.scan_tile
                    if tile is not None:
                        # The scan band is exactly the profile frequencies in
                        # this tile (102.4..102.6 MHz), not the 84 % hardware
                        # tile window around the 102.5 MHz center.
                        self.assertEqual(tile["low_hz"], 102_400_000.0)
                        self.assertEqual(tile["high_hz"], 102_600_000.0)
                        self.assertEqual(tile["center_hz"], 102_500_000)
                        self.assertEqual(tile["span_hz"], float(SR))
                    for active in list(engine.active_channels):
                        self.assertEqual(active["state"], "candidate")
                        spectral = active.get("spectral_snr")
                        self.assertIsNotNone(spectral)
                        self.assertGreaterEqual(spectral, 8.5)
                        saw_candidate = True
                    if not saw_candidate:
                        await asyncio.sleep(0.003)
                self.assertTrue(saw_candidate, "no candidate observed before the visit ended")
                await asyncio.wait_for(task, timeout=4.0)
                elapsed = time.monotonic() - started
                self.assertLess(
                    elapsed, 2.0,
                    f"tile visit took {elapsed:.2f}s with only unconfirmed candidates",
                )
                self.assertEqual(engine.storage.records, [])
                self.assertEqual(
                    [ev for ev in engine.events
                     if ev.get("type") in ("signal_start", "signal_end")],
                    [],
                    "aborted candidates must not emit start/end events",
                )
                self.assertIsNone(engine.scan_tile)
                self.assertEqual(engine.active_channels, [])
        finally:
            if task is not None and not task.done():
                task.cancel()
            config.WIDEBAND_PEAK_SCAN = old_peak
            config.WIDEBAND_SCAN_DWELL_MS = old_dwell
            config.WIDEBAND_SCAN_CHANNELS = old_channels
            config.WIDEBAND_PEAK_OBSERVE_MS = old_observe

    async def test_band_search_candidates_without_recording_do_not_hold_visit(self):
        old_peak = config.WIDEBAND_PEAK_SCAN
        old_dwell = config.WIDEBAND_SCAN_DWELL_MS
        old_channels = config.WIDEBAND_SCAN_CHANNELS
        old_observe = config.WIDEBAND_PEAK_OBSERVE_MS
        config.WIDEBAND_PEAK_SCAN = True
        config.WIDEBAND_SCAN_DWELL_MS = 50
        config.WIDEBAND_SCAN_CHANNELS = 2
        config.WIDEBAND_PEAK_OBSERVE_MS = 100
        task = None
        try:
            with tempfile.TemporaryDirectory() as tmp:
                # NFM band-search tile over noise-only IQ with one displayed peak.
                device = _NoisePeakFakeDevice(
                    10_000_000, 65_536, ((2_600_000.0, 24.0),), delay=0.010,
                )
                engine = _FakeEngine(device, Path(tmp))
                tile = wideband.BandSearchTile(145_500_000, "nfm", "Band")
                started = time.monotonic()
                task = asyncio.create_task(wideband.scan_band_search(
                    engine, tile, persistent=False, visit_seconds=0.6,
                ))
                saw_candidate = False
                deadline = time.monotonic() + 4.0
                while time.monotonic() < deadline and not saw_candidate:
                    for active in list(engine.active_channels):
                        if active["state"] == "candidate":
                            self.assertEqual(active["kind"], "peak")
                            spectral = active.get("spectral_snr")
                            self.assertIsNotNone(spectral)
                            self.assertGreaterEqual(spectral, 8.5)
                            saw_candidate = True
                    if not saw_candidate:
                        await asyncio.sleep(0.003)
                self.assertTrue(saw_candidate, "no band_search candidate observed")
                await asyncio.wait_for(task, timeout=4.0)
                elapsed = time.monotonic() - started
                self.assertLess(
                    elapsed, 2.0,
                    f"band_search visit took {elapsed:.2f}s with only unconfirmed candidates",
                )
                self.assertEqual(engine.storage.records, [])
                self.assertIsNone(engine.scan_tile)
                self.assertEqual(engine.active_channels, [])
        finally:
            if task is not None and not task.done():
                task.cancel()
            config.WIDEBAND_PEAK_SCAN = old_peak
            config.WIDEBAND_SCAN_DWELL_MS = old_dwell
            config.WIDEBAND_SCAN_CHANNELS = old_channels
            config.WIDEBAND_PEAK_OBSERVE_MS = old_observe

    async def test_raising_squelch_drops_peak_candidates_live(self):
        old_peak = config.WIDEBAND_PEAK_SCAN
        old_dwell = config.WIDEBAND_SCAN_DWELL_MS
        old_channels = config.WIDEBAND_SCAN_CHANNELS
        old_observe = config.WIDEBAND_PEAK_OBSERVE_MS
        config.WIDEBAND_PEAK_SCAN = True
        config.WIDEBAND_SCAN_DWELL_MS = 50
        config.WIDEBAND_SCAN_CHANNELS = 2
        config.WIDEBAND_PEAK_OBSERVE_MS = 100
        task = None
        try:
            with tempfile.TemporaryDirectory() as tmp:
                device = _NoisePeakFakeDevice(
                    SR, 32_768,
                    ((-100_000.0, 24.0), (100_000.0, 22.0)),
                    delay=0.012,
                )
                engine = _FakeEngine(device, Path(tmp))
                plan = [[(102_400_000, "wfm", "A"), (102_600_000, "wfm", "B")]]
                task = asyncio.create_task(wideband.scan_tile(
                    engine, plan, center_hz=102_500_000,
                    persistent=True, visit_seconds=None,
                ))
                deadline = time.monotonic() + 4.0
                while time.monotonic() < deadline and not engine.active_channels:
                    await asyncio.sleep(0.003)
                self.assertTrue(engine.active_channels, "no peak candidate appeared")
                # Raising the live squelch above the displayed peaks drops the
                # pending candidates immediately; recordings would continue.
                engine.profile.squelch_db = 25.0
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and engine.active_channels:
                    await asyncio.sleep(0.003)
                self.assertEqual(engine.active_channels, [])
                self.assertFalse(task.done())
                engine._stop.set()
                await asyncio.wait_for(task, timeout=3.0)
                self.assertEqual(engine.storage.records, [])
                self.assertEqual(
                    [ev for ev in engine.events
                     if ev.get("type") in ("signal_start", "signal_end")],
                    [],
                )
                self.assertEqual(list(Path(tmp).glob("*.wav")), [])
        finally:
            if task is not None and not task.done():
                task.cancel()
            config.WIDEBAND_PEAK_SCAN = old_peak
            config.WIDEBAND_SCAN_DWELL_MS = old_dwell
            config.WIDEBAND_SCAN_CHANNELS = old_channels
            config.WIDEBAND_PEAK_OBSERVE_MS = old_observe

    async def test_continuous_recording_ignores_late_classifier_noise(self):
        """A confirmed station stays one file while SNR holds, even if the
        audio gate later labels several seconds as noise (WFM music/speech)."""
        with tempfile.TemporaryDirectory() as tmp:
            engine = _FakeEngine(_FakeDevice([]), Path(tmp))
            engine.profile.squelch_db = 6.0
            engine.profile.hang_ms = 300
            engine.profile.min_signal_ms = 100
            engine.profile.max_record_seconds = 10
            channel = wideband.WidebandChannel(
                engine, 90_400_000, "wfm", None,
                center=90_000_000, sample_rate=SR, iq_scale=1.0,
            )
            gate_calls = {"n": 0}

            def fake_push(_pcm):
                gate_calls["n"] += 1
                # Confirm the candidate, then simulate WFM music/speech that
                # the classifier keeps calling noise while the station plays.
                return "voice" if gate_calls["n"] <= 8 else "noise"

            channel._gate.ready = True
            main = AudioChunk(pcm=b"", rssi=-50.0, ts=time.time(), noise_db=-80.0)
            pcm = b"\x00\x01" * 960  # 60 ms audio blocks
            start = time.monotonic()
            with mock.patch.object(channel._gate, "push", side_effect=fake_push):
                # 1) Candidate opens and is confirmed after >=0.6 s evaluated.
                for i in range(11):
                    result = AudioChunk(pcm=pcm, rssi=-70.0, ts=time.time())
                    await channel.process(main, result, start + i * 0.06)
                self.assertEqual(channel.state, "recording")
                # 2) 0.9 s of gate=noise blocks with high SNR must NOT close it.
                for k in range(1, 16):
                    result = AudioChunk(pcm=pcm, rssi=-70.0, ts=time.time())
                    await channel.process(main, result, start + 0.60 + k * 0.06)
                self.assertEqual(channel.state, "recording")
                # 3) Now the signal really disappears: hang_ms closes the file.
                low = AudioChunk(pcm=pcm, rssi=-95.0, ts=time.time())
                for k in range(1, 8):
                    await channel.process(main, low, start + 1.56 + k * 0.06)
                self.assertEqual(channel.state, "idle")
            self.assertEqual(len(engine.storage.records), 1)
            rec = engine.storage.records[0]
            self.assertGreater(rec.duration_ms, 1200)
            self.assertEqual(
                [ev["type"] for ev in engine.events
                 if ev.get("type") in ("signal_start", "signal_end")],
                ["signal_start", "signal_end"],
            )

    async def test_noise_candidate_rejected_despite_voice_burst(self):
        """A short false 'voice' burst inside static must not confirm noise."""
        with tempfile.TemporaryDirectory() as tmp:
            engine = _FakeEngine(_FakeDevice([]), Path(tmp))
            engine.profile.squelch_db = 6.0
            engine.profile.hang_ms = 300
            engine.profile.min_signal_ms = 100
            engine.profile.max_record_seconds = 10
            channel = wideband.WidebandChannel(
                engine, 90_400_000, "wfm", None,
                center=90_000_000, sample_rate=SR, iq_scale=1.0,
            )
            calls = {"n": 0}

            def fake_push(_pcm):
                calls["n"] += 1
                # Static first, then a short false voice cluster (like WFM
                # hiss on HackRF), then static again.
                return "voice" if 10 < calls["n"] <= 13 else "noise"

            channel._gate.ready = True
            main = AudioChunk(pcm=b"", rssi=-50.0, ts=time.time(), noise_db=-80.0)
            pcm = b"\x00\x01" * 960  # 60 ms audio blocks
            result = AudioChunk(pcm=pcm, rssi=-70.0, ts=time.time())
            start = time.monotonic()
            with mock.patch.object(channel._gate, "push", side_effect=fake_push):
                for i in range(30):
                    await channel.process(main, result, start + i * 0.06)
            self.assertEqual(channel.state, "idle")
            self.assertTrue(channel._visit_done)
            self.assertEqual(engine.storage.records, [])
            self.assertEqual(
                [ev for ev in engine.events
                 if ev.get("type") in ("signal_start", "signal_end")],
                [],
            )
            self.assertEqual(list(Path(tmp).glob("*.wav")), [])

    async def test_fobos_raw_iq_path_records_wideband_channels(self):
        """Fobos feeds 16-bit complex IQ + scale instead of cu8 bytes."""
        old_dwell = config.WIDEBAND_SCAN_DWELL_MS
        config.WIDEBAND_SCAN_DWELL_MS = 300
        try:
            chunks = _synthetic_chunks()
            with tempfile.TemporaryDirectory() as tmp:
                engine = _FakeEngine(_FakeDevice(chunks, driver="fobos", raw_scale=8192.0), Path(tmp))
                group = [
                    (102_500_000, "wfm", "A"),
                    (102_100_000, "wfm", "B"),
                    (102_900_000, "wfm", "C"),
                    (102_300_000, "wfm", "NOISE"),
                ]
                groups = wideband.group_plan(group, 4, SR)
                self.assertEqual(len(groups), 1)
                await wideband.scan_group(engine, groups[0])
                self.assertEqual(
                    {rec.freq for rec in engine.storage.records},
                    {102_100_000, 102_500_000, 102_900_000},
                )
                self.assertEqual(len(engine.storage.records), 3)
        finally:
            config.WIDEBAND_SCAN_DWELL_MS = old_dwell


if __name__ == "__main__":
    unittest.main()
