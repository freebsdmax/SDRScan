# SPDX-License-Identifier: GPL-3.0-or-later
"""RF gain ceiling: full range for one receiver, min max in multi-SDR."""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "core"))

from app.models import SdrInfo  # noqa: E402
from app.scan import ScanEngine  # noqa: E402
from app.tuners.multi import MultiDevice  # noqa: E402


class _GainDev:
    def __init__(self, dev_id: str, driver: str, gain_max: float) -> None:
        self.info = SdrInfo(
            id=dev_id, name=dev_id, driver=driver,
            min_freq=1, max_freq=6_000_000_000, sample_rate=2_400_000,
        )
        self.sample_rate = 2_400_000
        self._gain_max = gain_max
        self.gain: float | None = None

    def gain_max_db(self) -> float:
        return self._gain_max

    async def set_gain(self, db: float | None) -> bool:
        if db is None:
            self.gain = None
        else:
            self.gain = max(0.0, min(self._gain_max, float(db)))
        return True


class GainRangeTests(unittest.IsolatedAsyncioTestCase):
    async def test_multi_uses_smaller_maximum(self) -> None:
        multi = MultiDevice([_GainDev("b200", "b200", 76.0), _GainDev("fobos", "fobos", 50.0)])
        for slot in multi.slots:
            slot.connected = True
        self.assertEqual(multi.gain_max_db(), 50.0)
        await multi.set_gain(70.0)
        self.assertEqual([s.device.gain for s in multi.slots], [50.0, 50.0])

    async def test_single_receiver_keeps_full_range(self) -> None:
        b200 = _GainDev("b200", "b200", 76.0)
        multi = MultiDevice([b200])
        multi.slots[0].connected = True
        self.assertEqual(multi.gain_max_db(), 76.0)
        await multi.set_gain(70.0)
        self.assertEqual(b200.gain, 70.0)

    async def test_snapshot_exposes_gain_max(self) -> None:
        async def publish_json(_payload: dict) -> None:
            pass

        async def publish_audio(_meta: dict, _pcm: bytes) -> None:
            pass

        b200 = _GainDev("b200", "b200", 76.0)
        multi = MultiDevice([b200])
        multi.slots[0].connected = True
        engine = ScanEngine(multi, object(), publish_json, publish_audio)
        snap = engine.snapshot()
        self.assertEqual(snap["gain_max_db"], 76.0)
        self.assertEqual(snap["device"]["gain_max_db"], 76.0)
        self.assertEqual(snap["devices"][0]["gain_max_db"], 76.0)


if __name__ == "__main__":
    unittest.main()
