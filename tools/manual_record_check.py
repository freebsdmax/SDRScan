# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio
import json
import urllib.request

import websockets


def recordings():
    return json.load(urllib.request.urlopen(
        "http://127.0.0.1:47391/api/recordings", timeout=8))


async def main():
    before = {row["id"] for row in recordings()}
    async with websockets.connect("ws://127.0.0.1:47391/ws") as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "tune", "freq": 88_012_500, "mode": "wfm"}))
        await asyncio.sleep(1.0)

        await ws.send(json.dumps({"type": "record", "on": True}))
        await asyncio.sleep(3.0)
        await ws.send(json.dumps({"type": "record", "on": False}))
        await asyncio.sleep(1.5)

    new = [row for row in recordings() if row["id"] not in before]
    print("new recordings:", len(new))
    for row in new:
        print(" ", row["name"], row["freq"], row["mode"], row["duration_ms"], "ms")


asyncio.run(main())
