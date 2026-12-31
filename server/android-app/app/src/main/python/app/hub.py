# SPDX-License-Identifier: GPL-3.0-or-later
"""WebSocket fan-out with per-client buffering.

Audio must never block the scan loop, so every client owns a bounded queue
and a dedicated sender task.  If a phone falls behind, its oldest audio is
dropped instead of stalling the server.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from fastapi import WebSocket


class Client:
    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws
        self.address = (
            f"{ws.client.host}:{ws.client.port}" if ws.client is not None else "unknown"
        )
        self.connected_at = datetime.now(timezone.utc)
        self.queue: asyncio.Queue[tuple[str, Any] | None] = asyncio.Queue(maxsize=256)
        self.task: asyncio.Task | None = None
        # Live spectrum frames are skipped for clients whose Spectrum tab is
        # not active (per-client pause via `spectrum_subscribe`).
        self.wants_spectrum = True

    def send_json(self, obj: dict) -> None:
        self._put(("json", obj))

    def send_bytes(self, data: bytes) -> None:
        self._put(("bytes", data))

    def _put(self, item: tuple[str, Any]) -> None:
        try:
            self.queue.put_nowait(item)
        except asyncio.QueueFull:
            # drop the oldest item to make room for the new one
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                self.queue.put_nowait(item)
            except asyncio.QueueFull:
                pass

    async def sender(self) -> None:
        while True:
            item = await self.queue.get()
            if item is None:
                return
            kind, payload = item
            try:
                if kind == "json":
                    await self.ws.send_json(payload)
                else:
                    await self.ws.send_bytes(payload)
            except Exception:  # noqa: BLE001 - socket closed
                return

    def close(self) -> None:
        try:
            self.queue.put_nowait(None)
        except asyncio.QueueFull:
            pass
        if self.task is not None:
            self.task.cancel()


class Hub:
    def __init__(self) -> None:
        self.clients: set[Client] = set()

    def add(self, client: Client) -> None:
        self.clients.add(client)

    def discard(self, client: Client) -> None:
        self.clients.discard(client)

    @property
    def online(self) -> int:
        return len(self.clients)

    async def publish_json(self, obj: dict) -> None:
        is_spectrum = obj.get("type") == "spectrum"
        for client in list(self.clients):
            if is_spectrum and not client.wants_spectrum:
                continue
            client.send_json(obj)

    async def publish_audio(self, meta: dict, pcm: bytes) -> None:
        for client in list(self.clients):
            client.send_json(meta)
            client.send_bytes(pcm)
