# SPDX-License-Identifier: GPL-3.0-or-later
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
from .b200 import B200Device, list_b200_devices
from .fobos import FobosDevice, list_fobos_devices
from .hackrf import HackrfDevice, list_hackrf_devices
from .mock import MockDevice
from .multi import MultiDevice
from .rtltcp import RtltcpDevice
from .sdrplay import SdrplayDevice, list_sdrplay_devices

log = logging.getLogger(__name__)

__all__ = [
    "AudioChunk", "SdrDevice", "MockDevice", "RtltcpDevice", "SdrplayDevice",
    "FobosDevice", "HackrfDevice", "B200Device", "MultiDevice", "RtlProcessManager",
    "create_device", "create_devices", "find_rtl_tcp_exe",
    "list_fobos_devices", "list_hackrf_devices", "list_b200_devices", "list_sdrplay_devices",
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
