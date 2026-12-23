# SPDX-License-Identifier: GPL-3.0-or-later
"""End-to-end smoke test: REST + WebSocket + audio streaming.

Run against a live server:

    python smoke_test.py [http://127.0.0.1:47391]
"""
from __future__ import annotations

import asyncio
import json
import sys
import urllib.request

import websockets


def get_json(url: str) -> dict | list:
    with urllib.request.urlopen(url, timeout=10) as response:
        return json.loads(response.read())


async def main(base: str) -> int:
    health = get_json(f"{base}/api/health")
    print("health:", health["backend"], "recordings:", health["recordings"])

    ws_url = base.replace("http", "ws") + "/ws"
    audio_frames = 0
    events: list[str] = []
    recordings = 0

    async with websockets.connect(ws_url) as ws:
        hello = json.loads(await ws.recv())
        print("hello:", hello["type"], "device:", hello["device"]["driver"])
        print("profile:", hello["profile"]["name"], "entries:", len(hello["profile"]["entries"]))

        await ws.send(json.dumps({"type": "start"}))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 12.0

        while loop.time() < deadline:
            try:
                message = await asyncio.wait_for(ws.recv(), timeout=2.0)
            except asyncio.TimeoutError:
                continue
            if isinstance(message, bytes):
                audio_frames += 1
                continue
            event = json.loads(message)
            kind = event.get("type")
            events.append(kind)
            if kind == "signal_end":
                recordings += 1
                rec = event["recording"]
                print(
                    f"  signal: {rec['freq'] / 1e6:.4f} MHz "
                    f"{rec['duration_ms']} ms  {rec['size_bytes']} bytes"
                )

        await ws.send(json.dumps({"type": "stop"}))

    print("audio frames:", audio_frames)
    print("signal_end events:", recordings)
    print("event kinds:", sorted(set(events)))

    listing = get_json(f"{base}/api/recordings?limit=5")
    print("recordings in db:", len(listing))
    assert listing, "expected at least one recording"
    assert audio_frames > 0, "expected audio frames over the websocket"
    print("OK")
    return 0


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:47391"
    raise SystemExit(asyncio.run(main(url)))
