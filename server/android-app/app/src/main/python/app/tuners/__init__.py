"""SDR device backends and the factory that picks them at startup."""
from __future__ import annotations

import logging

from .. import config
from .base import AudioChunk, SdrDevice
from .discovery import (
    RtlProcessManager,
    create_devices,
    find_rtl_tcp_exe,
)
from .mock import MockDevice
from .multi import MultiDevice
from .rtltcp import RtltcpDevice
from .sdrplay import SdrplayDevice, list_sdrplay_devices

log = logging.getLogger(__name__)

__all__ = [
    "AudioChunk", "SdrDevice", "MockDevice", "RtltcpDevice", "SdrplayDevice",
    "MultiDevice", "RtlProcessManager", "create_device", "create_devices",
    "find_rtl_tcp_exe",
]


async def create_device(kind: str | None = None) -> SdrDevice:
    """Build a single device (or a MultiDevice in ``auto`` mode).

    Kept for scripts that only need the device object; the server lifespan
    uses :func:`create_devices` so it can also stop the rtl_tcp processes
    started for automatic discovery.
    """
    device, manager = await create_devices(kind)
    if manager is not None:
        # Let the device cleanup close the rtl_tcp children together with it.
        original_close = device.close

        async def _close_with_manager() -> None:
            try:
                await original_close()
            finally:
                await manager.close()

        device.close = _close_with_manager  # type: ignore[method-assign]
    return device
