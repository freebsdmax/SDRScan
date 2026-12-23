# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio
import json
import urllib.request

import websockets


def api(path, data=None):
    url = "http://127.0.0.1:47391" + path
    if data is None:
        return json.load(urllib.request.urlopen(url, timeout=8))
    req = urllib.request.Request(
        url, data=json.dumps(data).encode(), method="POST",
        headers={"Content-Type": "application/json"},
    )
    return json.load(urllib.request.urlopen(req, timeout=8))


async def main():
    async with websockets.connect("ws://127.0.0.1:47391/ws") as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "stop"}))
        await asyncio.sleep(4)

        rows = api("/api/recordings")
        print("rows", len(rows))
        for row in rows[:10]:
            print(" ", row["name"], row["freq"], row["mode"], row["duration_ms"])
        print("noise-only:", [r["id"] for r in rows if r["name"] == "noise-only"])
        print("music-test:", [(r["freq"], r["duration_ms"]) for r in rows
                              if r["name"] == "music-test"])

        with open(r"D:\sdrscan\dist\profile-backup.json", encoding="utf-8-sig") as fh:
            backup = json.load(fh)
        api("/api/profile", backup)
        print("profile restored:", backup.get("name"))

        await ws.send(json.dumps({"type": "start"}))


asyncio.run(main())
