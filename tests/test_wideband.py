# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for the prototype wideband multi-VFO scanner recorder."""
from __future__ import annotations

import asyncio
import math
import sys
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "core"))

from app import config, wideband  # noqa: E402
from app.models import ScanProfile, default_profile  # noqa: E402
from app.tuners.base import AudioChunk  # noqa: E402
from app.tuners.rtltcp import RtltcpDevice, parse_cu8_iq  # noqa: E402

SR = 2_400_000
BLOCK = 163_200
AUDIO_HZ = 1000.0
FM_DEV = 75_000.0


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


class _FakeDevice(RtltcpDevice):
    def __init__(self, chunks):
        super().__init__("", 0, dev_id="fake-rtl", sample_rate=SR)
        self._chunks = chunks
        self._index = 0

    async def tune(self, freq: int, mode: str) -> None:
        self._freq = int(freq)
        self._mode = mode
        self._offset_hz = 0.0

    async def read(self) -> AudioChunk:
        if self._index >= len(self._chunks):
            return AudioChunk(pcm=b"", rssi=-120.0, ts=time.time(), iq_cu8=b"")
        iq, noise_db = self._chunks[self._index]
        self._index += 1
        return AudioChunk(
            pcm=b"",
            rssi=-50.0,
            ts=time.time(),
            spectrum=b"\x00" * 1024,
            spectrum_bins=1024,
            spectrum_span_hz=float(self.sample_rate),
            noise_db=noise_db,
            iq_cu8=_iq_to_cu8(iq),
        )

    async def drain(self, quiet: float = 0.02, budget: float = 0.08) -> int:
        return 0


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
        for driver in ("hackrf", "fobos", "sdrplay", "mock"):
            other = _NotRtl(driver)
            self.assertIsNone(wideband.wideband_source(_Engine(other)))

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


if __name__ == "__main__":
    unittest.main()
