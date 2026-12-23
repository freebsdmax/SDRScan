# SPDX-License-Identifier: GPL-3.0-or-later
"""Capture live audio from a running SDR Scan server to a WAV file."""
from __future__ import annotations

import asyncio
import json
import sys
import time
import wave

import websockets

FREQ = int(sys.argv[1]) if len(sys.argv) > 1 else 101_100_000
MODE = sys.argv[2] if len(sys.argv) > 2 else "nfm"
OUT = sys.argv[3] if len(sys.argv) > 3 else r"D:\sdrscan\dist\fm-capture.wav"
SECONDS = float(sys.argv[4]) if len(sys.argv) > 4 else 4.0


async def main() -> None:
    async with websockets.connect("ws://127.0.0.1:47391/ws") as ws:
        hello = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
        print("device:", hello.get("device", {}).get("name"))
        await ws.send(json.dumps({"type": "start"}))
        await asyncio.sleep(0.4)
        await ws.send(json.dumps({"type": "tune", "freq": FREQ, "mode": MODE}))
        await asyncio.sleep(0.4)

        chunks: list[bytes] = []
        started = time.time()
        while time.time() - started < SECONDS:
            try:
                message = await asyncio.wait_for(ws.recv(), timeout=2)
            except asyncio.TimeoutError:
                break
            if isinstance(message, (bytes, bytearray)):
                chunks.append(bytes(message))

        data = b"".join(chunks)
        print("audio bytes:", len(data), "seconds:", round(len(data) / 2 / 16000, 2))
        with wave.open(OUT, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(data)
        print("saved:", OUT)


asyncio.run(main())
