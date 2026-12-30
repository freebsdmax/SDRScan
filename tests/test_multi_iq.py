# SPDX-License-Identifier: GPL-3.0-or-later
"""Live IQ recording in multi-SDR: receiver selection and raw IQ tap."""
from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "core"))

from app import config  # noqa: E402
from app.models import SdrInfo  # noqa: E402
from app.scan import ScanEngine  # noqa: E402
from app.tuners.multi import MultiDevice  # noqa: E402


class _FakeMulti:
    is_multi = True

    def __init__(self, devices: list[dict]) -> None:
        self.devices = devices
        self.info = SdrInfo(
            id="multi", name="2 SDR", driver="multi",
            min_freq=1, max_freq=6_000_000_000, sample_rate=0,
            max_sample_rate=92_000_000,
        )
        self.sample_rate = 92_000_000
        self.enabled: list[tuple[bool, str | None]] = []
        self.queue: asyncio.Queue[bytes] = asyncio.Queue()

    def iq_record_devices(self) -> list[dict]:
        return [dict(d) for d in self.devices]

    def iq_tap_available(self) -> bool:
        return True

    def iq_read_chunk(self, timeout: float = 0.5):
        async def _take() -> bytes:
            return await asyncio.wait_for(self.queue.get(), timeout=timeout)
        return _take()

    def set_iq_recording_enabled(self, enabled: bool, device_id: str | None = None) -> None:
        self.enabled.append((bool(enabled), device_id))


class MultiIqTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.patch = mock.patch.multiple(
            config,
            DATA_DIR=Path(self.tmp.name),
            IQ_RECORDINGS_DIR=Path(self.tmp.name) / "iq_recordings",
        )
        self.patch.start()

    async def asyncTearDown(self) -> None:
        self.patch.stop()
        self.tmp.cleanup()

    async def _engine(self, devices: list[dict]) -> tuple[ScanEngine, _FakeMulti]:
        dev = _FakeMulti(devices)

        async def publish_json(_payload: dict) -> None:
            pass

        async def publish_audio(_meta: dict, _pcm: bytes) -> None:
            pass

        engine = ScanEngine(dev, object(), publish_json, publish_audio)
        engine.current_mode = "nfm"
        return engine, dev

    async def test_requires_selection_when_multiple_receivers(self) -> None:
        devices = [
            {"id": "b200-1", "name": "USRP B200mini", "driver": "b200",
             "sample_rate": 50_000_000.0, "center_hz": 197_655_300.0},
            {"id": "fobos-2", "name": "Fobos SDR", "driver": "fobos",
             "sample_rate": 50_000_000.0, "center_hz": 243_655_300.0},
        ]
        engine, first = await self._engine(devices)
        with self.assertRaisesRegex(ValueError, "кілька приймачів"):
            engine.start_iq_recording(2.0)
        with self.assertRaisesRegex(ValueError, "не знайдено"):
            engine.start_iq_recording(1.0, device_id="missing")

        selected = "fobos-2"
        info = engine.start_iq_recording(2.0, device_id=selected)
        self.assertTrue(info["active"])
        self.assertEqual(info["recording"]["device_id"], selected)
        self.assertEqual(info["recording"]["device_name"], "Fobos SDR")
        self.assertEqual(info["recording"]["sample_rate"], 50_000_000.0)
        self.assertEqual(info["recording"]["center_freq"], 243_655_300.0)
        self.assertEqual(first.enabled[0], (True, selected))

        await first.queue.put(b"\x80\x80" * 1000)
        await first.queue.put(b"\x81\x7f" * 500)
        await asyncio.sleep(0.15)
        meta = engine.stop_iq_recording()
        self.assertIsNotNone(meta)
        self.assertEqual(meta["samples"], 1500)
        self.assertEqual(meta["size_bytes"], 3000)
        self.assertEqual(meta["device_id"], selected)

        self.assertTrue(first.enabled[-1][0] is False)

        # A new recording can start again after stop.
        second = engine.start_iq_recording(1.0, device_id=selected)
        self.assertEqual(second["recording"]["device_id"], selected)
        engine.stop_iq_recording()

    async def test_single_receiver_is_selected_automatically(self) -> None:
        devices = [
            {"id": "b200-1", "name": "USRP B200mini", "driver": "b200",
             "sample_rate": 20_000_000.0, "center_hz": 100_000_000.0},
        ]
        engine, dev = await self._engine(devices)
        info = engine.start_iq_recording(1.0)
        self.assertEqual(info["recording"]["device_id"], "b200-1")
        self.assertEqual(dev.enabled[0], (True, "b200-1"))
        engine.stop_iq_recording()

    async def test_multi_device_lists_panorama_receivers(self) -> None:
        class _Dev:
            def __init__(self, dev_id: str, name: str, rate: int) -> None:
                self.info = SdrInfo(
                    id=dev_id, name=name, driver="rtlsdr",
                    min_freq=24_000_000, max_freq=1_766_000_000,
                    sample_rate=rate,
                )
                self.sample_rate = rate
                self.calls: list[bool] = []

            def set_iq_recording_enabled(self, enabled: bool) -> None:
                self.calls.append(bool(enabled))

        a = _Dev("rtl-a", "RTL A", 2_400_000)
        b = _Dev("rtl-b", "RTL B", 2_400_000)
        multi = MultiDevice([a, b])
        for slot in multi.slots:
            slot.connected = True
        multi.slots[0].target_center = 100_000_000
        multi.slots[1].target_center = 102_400_000

        listed = multi.iq_record_devices()
        self.assertEqual([item["id"] for item in listed], ["rtl-a", "rtl-b"])
        self.assertEqual([item["center_hz"] for item in listed], [100_000_000.0, 102_400_000.0])

        multi.set_iq_recording_enabled(True, "rtl-b")
        self.assertEqual(a.calls, [False])
        self.assertEqual(b.calls, [True])
        self.assertEqual(multi.iq_record_devices()[1]["active"], False)
        multi.set_iq_recording_enabled(False, None)
        self.assertEqual(a.calls, [False, False])
        self.assertEqual(b.calls, [True, False])


if __name__ == "__main__":
    unittest.main()
