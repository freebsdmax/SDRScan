"""SDR device backends and the factory that picks one at startup."""
from __future__ import annotations

import asyncio
import contextlib
import logging

from .. import config
from .base import AudioChunk, SdrDevice
from .mock import MockDevice
from .rtltcp import RtltcpDevice
from .sdrplay import SdrplayDevice

log = logging.getLogger(__name__)

__all__ = [
    "AudioChunk", "SdrDevice", "MockDevice", "RtltcpDevice", "SdrplayDevice",
    "create_device",
]


def _sdrplay_device() -> SdrplayDevice:
    return SdrplayDevice(
        sample_rate=config.SDRPLAY_SAMPLE_RATE,
        gain=config.RTL_GAIN,
        serial=config.SDRPLAY_SERIAL,
        ppm=config.SDRPLAY_PPM,
    )


async def create_device(kind: str | None = None) -> SdrDevice:
    """Build a device according to ``SDRSCAN_BACKEND``.

    auto    -> try rtl_tcp for 1.5 s, then SDRplay API, fall back to mock
    mock    -> synthetic signals, no hardware needed
    rtltcp  -> connect to a running rtl_tcp server
    sdrplay -> native SDRplay RSP API (3.x)
    """
    kind = (kind or config.BACKEND).strip().lower()

    if kind == "mock":
        log.info("using mock SDR backend")
        device = MockDevice()
        if config.RTL_GAIN is not None:
            await device.set_gain(config.RTL_GAIN)
        return device

    if kind == "sdrplay":
        device = _sdrplay_device()
        # Stay alive even when the API/driver/device is not available yet:
        # the scan engine reconnects in the background (_ensure_open).
        try:
            await device.open()
            log.info("connected to SDRplay API: %s", device.info.name)
        except Exception as exc:  # noqa: BLE001
            log.warning("SDRplay not available yet (%s); waiting for device", exc)
            with contextlib.suppress(Exception):
                await device.close()
        return device

    gain = int(round(config.RTL_GAIN * 10)) if config.RTL_GAIN is not None else None
    device = RtltcpDevice(
        config.RTL_TCP_HOST,
        config.RTL_TCP_PORT,
        sample_rate=config.RTL_SAMPLE_RATE,
        gain=gain,
    )

    if kind == "rtltcp":
        # Stay alive even when rtl_tcp / the dongle is not available yet:
        # the scan engine reconnects in the background (_ensure_open), so the
        # server waits for the dongle and resumes automatically.
        try:
            await device.open()
            log.info("connected to rtl_tcp at %s:%s", config.RTL_TCP_HOST, config.RTL_TCP_PORT)
        except Exception as exc:  # noqa: BLE001
            log.warning("rtl_tcp not available yet (%s); waiting for dongle", exc)
            with contextlib.suppress(Exception):
                await device.close()
        return device

    # auto: RTL-SDR (rtl_tcp) first, then native SDRplay, then demo mock.
    try:
        await asyncio.wait_for(device.open(), timeout=1.5)
        log.info("rtl_tcp found at %s:%s", config.RTL_TCP_HOST, config.RTL_TCP_PORT)
        return device
    except Exception as rtl_exc:  # noqa: BLE001 - any failure means "no dongle"
        log.warning("rtl_tcp not available (%s)", rtl_exc)
        await device.close()

    sdrplay = _sdrplay_device()
    try:
        await asyncio.wait_for(sdrplay.open(), timeout=3.0)
        log.info("SDRplay found: %s", sdrplay.info.name)
        return sdrplay
    except Exception as exc:  # noqa: BLE001
        log.warning("SDRplay not available (%s); falling back to mock backend", exc)
        with contextlib.suppress(Exception):
            await sdrplay.close()
        return MockDevice()
