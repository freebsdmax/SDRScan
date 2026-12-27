# SPDX-License-Identifier: GPL-3.0-or-later
"""Scanner Stop must keep the receiver open and the waterfall streaming."""
from __future__ import annotations

import asyncio
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "core"))

from app.models import ScanEntry, ScanProfile  # noqa: E402
from app.scan import ScanEngine  # noqa: E402
from app.tuners.mock import MockDevice  # noqa: E402


class _Storage:
    def add(self, rec) -> None:
        pass


class StopScannerWaterfallTests(unittest.IsolatedAsyncioTestCase):
    async def test_stop_scan_pauses_only_scanner_and_keeps_spectrum(self) -> None:
        messages: list[dict] = []

        async def publish_json(payload: dict) -> None:
            messages.append(payload)

        async def publish_audio(meta: dict, pcm: bytes) -> None:
            pass

        engine = ScanEngine(MockDevice(), _Storage(), publish_json, publish_audio)
        engine.profile = ScanProfile(
            entries=[
                ScanEntry(
                    kind="freq", freq=145_500_000, mode="nfm", name="test", enabled=True
                )
            ],
            settle_ms=0,
            measure_ms=10,
            min_signal_ms=60_000,
            hang_ms=0,
        )
        await engine.start()
        try:
            for _ in range(100):
                if engine.state in ("scanning", "recording"):
                    break
                await asyncio.sleep(0.02)
            self.assertIn(engine.state, ("scanning", "recording"))

            self.assertTrue(await engine.stop_scan())
            self.assertEqual(engine.state, "idle")
            self.assertTrue(engine._opened)
            self.assertFalse(engine._task.done())

            before = sum(1 for msg in messages if msg.get("type") == "spectrum")
            await asyncio.sleep(0.45)
            after = sum(1 for msg in messages if msg.get("type") == "spectrum")
            self.assertGreater(after, before, "waterfall frames must continue while paused")

            # Starting again resumes scanning on the same open receiver.
            await engine.start()
            for _ in range(100):
                if engine.state in ("scanning", "recording"):
                    break
                await asyncio.sleep(0.02)
            self.assertIn(engine.state, ("scanning", "recording"))
            self.assertFalse(engine._scan_paused)

            # Dragging the waterfall sends tune/offset; while the scanner is
            # active these must not switch it into manual listening.
            await engine.tune(144_000_000, "nfm")
            self.assertIsNone(engine._manual)
            self.assertIn(engine.state, ("scanning", "recording"))
            self.assertFalse(await engine.set_offset(50_000))
            self.assertIsNone(engine._manual)
            self.assertIn(engine.state, ("scanning", "recording"))
        finally:
            await engine.stop()


if __name__ == "__main__":
    unittest.main()
