# SPDX-License-Identifier: GPL-3.0-or-later
"""The scanning engine.

One engine owns one SDR.  It walks the frequency plan, measures the noise
level, and when a signal breaks the squelch it records audio to disk and
streams it to every connected client.  It runs even with zero clients
("shadow mode"), which is what lets the server fill the gaps when a client
disconnects.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import inspect
import logging
import math
import re
import time
import uuid
from collections import deque
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable

from . import analysis, config, iq as iq_engine, uvd as uvd_engine, wideband
from .decoder import DsdFmeDecoder, find_dsd_fme
from .models import RecordingInfo, ScanProfile, public_recording
from .recorder import WavWriter
from .storage import Storage
from .tuners.base import (
    DEFAULT_BANDWIDTHS,
    DIGITAL_MODES,
    SPECTRUM_BINS,
    SPECTRUM_HI_DB,
    SPECTRUM_LO_DB,
    AudioChunk,
    SdrDevice,
)

log = logging.getLogger(__name__)

PublishJson = Callable[[dict], Awaitable[None]]
PublishAudio = Callable[[dict, bytes], Awaitable[None]]

# Once a recording has started, keep it alive by SNR with 2 dB hysteresis.
# The audio classifier ("Фільтр запису") gates STARTING/confirming a channel;
# using it on every active block chopped continuous stations when speech or
# music briefly looked noise-like.  hang_ms closes the file when the signal
# really disappears.
RECORD_HOLD_HYSTERESIS_DB = 2.0
# Minimum gate-evaluated audio before trusting the signal share in the
# sequential measurement window (prevents one short false "voice" burst in
# static noise from confirming a candidate).
SEQUENTIAL_EVIDENCE_S = 0.25


def _allocate_scan_shards(
    ranges: list[list[tuple[int, str, str | None]]],
    freqs: list[list[tuple[int, str, str | None]]],
    max_scanners: int,
) -> list[list[tuple[int, str, str | None]]]:
    """Assign whole profile entries to scanner receivers.

    * Each range entry is scanned by one dongle and never split.  If there
      are fewer/equal ranges than scanner dongles, each of the first ranges
      gets its own dedicated dongle; remaining dongles stay free.
    * Single-frequency entries are assigned only to those free dongles (not
      the ones busy scanning a range, and never the waterfall receiver).
    * If ranges exceed the available scanner dongles they are balanced by
      number of steps, and frequencies fall back to all scanner dongles so
      no configured frequency is skipped.
    """
    count = max(1, int(max_scanners))
    shards: list[list[tuple[int, str, str | None]]] = [[] for _ in range(count)]
    loads = [0] * count
    busy = 0
    if ranges:
        if len(ranges) <= count:
            for idx, group in enumerate(ranges):
                shards[idx].extend(group)
                loads[idx] += len(group)
            busy = len(ranges)
        else:
            for group in sorted(ranges, key=len, reverse=True):
                target = min(range(count), key=lambda idx: loads[idx])
                shards[target].extend(group)
                loads[target] += len(group)
            busy = count
    if freqs:
        targets = list(range(busy, count)) if busy < count else list(range(count))
        for group in sorted(freqs, key=len, reverse=True):
            target = min(targets, key=lambda idx: loads[idx])
            shards[target].extend(group)
            loads[target] += len(group)
    return shards


class _ActivityGuard:
    """Clears ``scan_tile`` + ``active_channels`` on every exit path."""

    def __init__(self, engine: "ScanEngine") -> None:
        self._engine = engine

    def __enter__(self) -> "_ActivityGuard":
        return self

    def __exit__(self, *_exc) -> bool:
        self._engine.clear_activity()
        return False


class ScanEngine:
    def __init__(
        self,
        device: SdrDevice,
        storage: Storage,
        publish_json: PublishJson,
        publish_audio: PublishAudio,
    ) -> None:
        self.device = device
        self.storage = storage
        self.publish_json = publish_json
        self.publish_audio = publish_audio
        uvd_publisher = getattr(self.device, "set_uvd_publisher", None)
        if callable(uvd_publisher):
            with contextlib.suppress(Exception):
                uvd_publisher(publish_json)

        self.profile = ScanProfile()
        self.state = "idle"
        self.current_freq = 0
        self.current_mode = "nfm"
        self.rssi = -100.0
        self.snr = 0.0
        self.noise_floor = -80.0

        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._scan_paused = False
        self._manual: tuple[int, str] | None = None
        self._reload = False
        self._plan_override: list[tuple[int, str, str | None]] | None = None
        self._opened = False
        self._floor_init = False
        self._pre: deque[tuple[float, bytes, float]] = deque(maxlen=30)
        self._gate = analysis.AudioWindow(filter_getter=config.record_filter)
        self._manual_record = False
        self._manual_wav: WavWriter | None = None
        self._manual_info: RecordingInfo | None = None
        self._manual_path: Path | None = None
        self._manual_bytes = 0
        # client-tunable waterfall and demodulator settings, shared across
        # clients and persisted on the server (config.json)
        saved = config.receiver_settings()
        self.spectrum_bins = saved["fft"]
        self.bandwidth_hz: int | None = None
        self.bandwidth_by_mode: dict[str, int] = dict(saved["bandwidth_by_mode"])
        self.spectrum_avg = saved["avg"]
        self.spectrum_flatten = saved["flatten"]
        self.spectrum_fps = config.normalize_spectrum_fps(saved.get("spectrum_fps", "30"))
        self.filter_window = config.normalize_filter_window(
            saved.get("filter_window", "blackman-harris-4")
        )
        self.filter_order = config.normalize_filter_order(saved.get("filter_order", 0))
        self.filter_audio = bool(saved.get("filter_audio", True))
        fps_setter = getattr(self.device, "set_spectrum_fps", None)
        if callable(fps_setter):
            with contextlib.suppress(Exception):
                fps_setter(self.spectrum_fps)
        filter_setter = getattr(self.device, "set_channel_filter", None)
        if callable(filter_setter):
            with contextlib.suppress(Exception):
                filter_setter(
                    window=self.filter_window,
                    order=self.filter_order,
                    audio=self.filter_audio,
                )
        self._saved_sample_rate = int(saved["sample_rate"])
        self._sample_rate_applied = False
        # hardware centre (waterfall centre) and software VFO offset
        self.lo_freq = 0
        self._offset_hz = 0
        self._gain_save_handle: asyncio.TimerHandle | None = None
        self._tune_save_handle: asyncio.TimerHandle | None = None
        self._last_tune_payload: tuple[int, float, str] | None = None
        self._listen_started_at = 0.0
        # Digital voice decoder (DSD-FME) is started lazily on the first
        # digital-mode chunk and restarted when the mode changes.
        self._decoder: DsdFmeDecoder | None = None
        self._decoder_key: tuple[str, bool] | None = None
        self._decoder_checked = False
        self._decoder_available = False
        self._decoder_warned: set[str] = set()
        self._listen_active = False
        # live IQ recording (raw cu8 from one or several receivers)
        self._iq_recorders: dict[str, iq_engine.IqRecorder] = {}
        self._iq_record_seconds: float | None = None
        self._iq_record_started_mono = 0.0
        self._iq_pump_task: asyncio.Task | None = None
        self._iq_uses_tap = False
        self._last_pano_emit = 0.0
        self._pano_loop_active = False
        # Live scanner activity exposed in the status snapshot: the tuning
        # tile / pass being scanned and the wideband candidates/recordings.
        self._scan_tile_info: dict | None = None
        self._active_channels_info: list[dict] = []
        self._activity_last_emit = 0.0

    # -- digital decoder ------------------------------------------------
    def _decoder_snapshot(self) -> dict:
        if self._decoder is not None:
            return self._decoder.info()
        if not self._decoder_checked:
            self._decoder_available = bool(find_dsd_fme())
            self._decoder_checked = True
        return {
            "available": self._decoder_available,
            "running": False,
            "mode": "",
            "trunking": False,
            "sync": False,
            "tg": None,
            "src": None,
            "nac": None,
            "ran": None,
            "cc": None,
            "slot": None,
        }

    async def _ensure_decoder(self, mode: str, trunking: bool) -> bool:
        if mode not in DIGITAL_MODES:
            return False
        want_trunk = bool(trunking and config.DSD_TRUNKING)
        key = (mode, want_trunk)
        decoder = self._decoder
        if decoder is not None and self._decoder_key == key and decoder.alive:
            return True
        await self._stop_decoder()
        self._decoder_checked = True
        if not find_dsd_fme():
            self._decoder_available = False
            if mode not in self._decoder_warned:
                self._decoder_warned.add(mode)
                await self.publish_json({
                    "type": "warn",
                    "message": f"DSD-FME decoder not found: mode {mode.upper()} unavailable",
                })
            return False
        self._decoder_available = True
        decoder = DsdFmeDecoder(
            mode,
            trunking=want_trunk,
            on_tune=self._on_decoder_tune,
            get_freq=lambda: self.current_freq,
        )
        try:
            await decoder.start()
        except Exception as exc:  # noqa: BLE001
            log.warning("cannot start DSD-FME decoder (%s): %s", mode, exc)
            with contextlib.suppress(Exception):
                await decoder.stop()
            if mode not in self._decoder_warned:
                self._decoder_warned.add(mode)
                await self.publish_json({
                    "type": "warn",
                    "message": f"DSD-FME decoder failed: {exc}",
                })
            return False
        self._decoder = decoder
        self._decoder_key = key
        return True

    async def _stop_decoder(self) -> None:
        decoder, self._decoder = self._decoder, None
        self._decoder_key = None
        if decoder is not None:
            with contextlib.suppress(Exception):
                await decoder.stop()

    async def _on_decoder_tune(self, freq: int) -> bool:
        """RIGCTL request from DSD-FME trunking: move VFO to a voice channel."""
        if self._manual is None or not self._listen_active:
            return False
        mode = self._manual[1]
        if mode not in DIGITAL_MODES:
            return False
        if freq < 100_000 or freq > 9_000_000_000:
            return False
        info = self.device.info
        if freq < int(getattr(info, "min_freq", 0) or 0):
            return False
        max_freq = int(getattr(info, "max_freq", 9_000_000_000) or 9_000_000_000)
        if freq > max_freq:
            return False
        limit = int(getattr(self.device, "sample_rate", 240_000) or 240_000) * 0.47
        lo = self.lo_freq or self.current_freq
        if lo and abs(freq - lo) <= limit:
            setter = getattr(self.device, "set_offset", None)
            if not callable(setter) or not setter(freq - lo):
                return False
            self._offset_hz = freq - lo
        else:
            try:
                await self.device.tune(freq, mode)
            except Exception as exc:  # noqa: BLE001
                log.warning("trunking retune to %s failed: %s", freq, exc)
                return False
            setter = getattr(self.device, "set_offset", None)
            if callable(setter):
                setter(0)
            self.lo_freq = freq
            self._offset_hz = 0
        self.current_freq = freq
        log.info("trunking: VFO -> %.4f MHz", freq / 1e6)
        await self._emit_state()
        return True

    async def _read(self) -> AudioChunk:
        """Read one block; digital modes are decoded to 16 kHz voice here."""
        chunk = await self.device.read()
        if not self._iq_uses_tap:
            self._record_iq_chunk(chunk)
        if chunk.digital_pcm is None:
            return chunk
        mode = chunk.digital_mode or self.current_mode
        target = len(chunk.digital_pcm) // 3
        target -= target % 2
        pcm = bytes(target)
        if mode in DIGITAL_MODES:
            if await self._ensure_decoder(mode, self._manual is not None):
                decoder = self._decoder
                if decoder is not None:
                    decoder.feed(chunk.digital_pcm)
                    pcm = await decoder.read_pcm16(target)
        return replace(chunk, pcm=pcm, digital_pcm=None, digital_mode=None)

    # -- scanner activity (status overlay) -------------------------------
    def set_scan_tile(self, info: dict | None) -> None:
        """Publish the tuning tile / band-search pass being scanned now."""
        self._scan_tile_info = dict(info) if info else None

    def clear_activity(self) -> None:
        """Clear the current tile and every active candidate/recording."""
        self._scan_tile_info = None
        self._active_channels_info = []

    def update_active_channels(self, channels: list[dict]) -> bool:
        """Replace the live wideband candidate/recording list.

        Returns True when the visible set changed (frequency/mode/name/
        state/kind), False for SNR-only refreshes so state broadcasts are
        not spammed.
        """
        ordered = sorted(
            (dict(item) for item in channels),
            key=lambda c: (
                int(c.get("freq", 0) or 0),
                str(c.get("mode") or ""),
                str(c.get("state") or ""),
            ),
        )

        def _sig(items: list[dict]) -> list[tuple]:
            return sorted(
                (
                    int(c.get("freq", 0) or 0),
                    str(c.get("mode") or ""),
                    str(c.get("name") or ""),
                    str(c.get("state") or ""),
                    bool(c.get("band_search")),
                    str(c.get("kind") or ""),
                )
                for c in items
            )

        changed = _sig(self._active_channels_info) != _sig(ordered)
        self._active_channels_info = ordered
        return changed

    def activity_emit_due(self, min_interval: float = 0.15) -> bool:
        """True when an activity-triggered state broadcast is allowed now."""
        now = time.monotonic()
        if now - self._activity_last_emit >= float(min_interval):
            self._activity_last_emit = now
            return True
        return False

    # -- public control -------------------------------------------------
    def gain_max_db(self) -> float:
        """Full RF gain ceiling of the active receiver(s), dB."""
        getter = getattr(self.device, "gain_max_db", None)
        try:
            value = float(getter()) if callable(getter) else float(getter)
        except Exception:  # noqa: BLE001
            value = 50.0
        return value if math.isfinite(value) and value > 0 else 50.0

    def snapshot(self) -> dict:
        device_rate = int(getattr(self.device.info, "sample_rate", 0) or 0)
        gain_max = round(self.gain_max_db(), 1)
        return {
            "sdr": self.device.info.id,
            "state": self.state,
            "freq": self.current_freq,
            "mode": self.current_mode,
            "rssi": round(self.rssi, 1),
            "snr": round(self.snr, 1),
            "noise_floor": round(self.noise_floor, 1),
            "profile": self.profile.name,
            "device": {
                **self.device.info.model_dump(),
                "gain_max_db": gain_max,
            },
            "gain_max_db": gain_max,
            "manual_record": self._manual_record,
            "fft": self.spectrum_bins,
            "bandwidth_hz": self.bandwidth_hz
            or int(DEFAULT_BANDWIDTHS.get(self.current_mode, 12_500)),
            "bandwidth_by_mode": {k: int(v) for k, v in self.bandwidth_by_mode.items()},
            "sample_rate": int(getattr(self.device.info, "sample_rate", 0) or 0),
            "spectrum_avg": self.spectrum_avg,
            "spectrum_flatten": self.spectrum_flatten,
            "spectrum_fps": self.spectrum_fps,
            "channel_filter_window": self.filter_window,
            "channel_filter_order": self.filter_order,
            "filter_audio": self.filter_audio,
            "wideband_scan_channels": int(config.WIDEBAND_SCAN_CHANNELS),
            "wideband_scan_dwell_ms": int(config.WIDEBAND_SCAN_DWELL_MS),
            "wideband_peak_scan": bool(config.WIDEBAND_PEAK_SCAN),
            "wideband_peak_observe_ms": int(config.WIDEBAND_PEAK_OBSERVE_MS),
            "wideband_tile_percent": float(
                getattr(config, "WIDEBAND_TILE_PERCENT", 0.0) or 0.0
            ),
            "wideband_nearest_peak": bool(
                getattr(config, "WIDEBAND_NEAREST_PEAK", False)
            ),
            "wideband_tile_hz": float(
                wideband.tile_width_hz(float(max(240_000, device_rate)))
            ),
            "squelch_db": round(float(self.profile.squelch_db), 1),
            "noise_gate": bool(config.NOISE_GATE),
            "lo_freq": self.lo_freq,
            "offset_hz": self._offset_hz,
            "scan_tile": dict(self._scan_tile_info) if self._scan_tile_info else None,
            "active_channels": [dict(item) for item in self._active_channels_info],
            "decoder": self._decoder_snapshot(),
            "uvd": self.uvd_snapshot(),
            **self.devices_snapshot(),
        }

    def uvd_snapshot(self) -> dict:
        """Current UVD 740 MHz decoder status and recent messages."""
        getter = getattr(self.device, "uvd_snapshot", None)
        if callable(getter):
            try:
                return getter()
            except Exception:  # noqa: BLE001
                log.debug("cannot build UVD snapshot", exc_info=True)
        return {
            "selected": False,
            "running": False,
            "status": "Сканер не вибраний",
            "scanner_id": None,
            "scanner_name": None,
            "freq_hz": uvd_engine.UVD_FREQ_HZ,
            "sample_rate": 0,
            "messages": [],
            "messages_total": 0,
            "last_message_ts": None,
        }

    def _decorate_snapshot(self, result: dict) -> dict:
        devices = result.get("devices") or []
        result["connected_devices"] = sum(1 for d in devices if d.get("connected"))
        result["multi_overlap_percent"] = round(config.multi_overlap_fraction() * 100.0, 2)
        chooser = getattr(self.device, "span_choices", None)
        try:
            result["span_choices"] = chooser() if callable(chooser) else []
        except Exception:  # noqa: BLE001
            result["span_choices"] = []
        slices_fn = getattr(self.device, "panorama_slices", None)
        try:
            result["panorama_slices"] = slices_fn() if callable(slices_fn) else []
        except Exception:  # noqa: BLE001
            result["panorama_slices"] = []
        for item in devices:
            if not isinstance(item, dict):
                continue
            item.setdefault("work_role", "both")
            item.setdefault("active", bool(item.get("connected")))
            item.setdefault("scan_active", False)
            item.setdefault("in_panorama", bool(item.get("connected")))
            item.setdefault("desired_rate", int(item.get("sample_rate") or 0))
            item.setdefault("rate_choices", [])
            item.setdefault("gain_max_db", 50.0)
            if not item.get("connected"):
                activity = "waiting"
            elif item.get("work_role") == "uvd":
                activity = "uvd"
            elif self.state in ("scanning", "recording") and item.get("scan_active"):
                activity = self.state
            elif self.state == "listening" and item.get("active"):
                activity = "listening"
            elif item.get("in_panorama"):
                activity = "spectrum"
            elif item.get("work_role") in ("scan", "both"):
                activity = "scan_ready"
            else:
                activity = "standby"
            item["activity"] = activity
        return result

    def devices_snapshot(self) -> dict:
        describe = getattr(self.device, "describe_devices", None)
        if callable(describe):
            try:
                devices = describe()
                return self._decorate_snapshot({"devices": devices, "multi": len(devices) > 1})
            except Exception:  # noqa: BLE001
                log.debug("cannot describe SDR devices", exc_info=True)
        info = self.device.info.model_dump()
        connected = bool(info.get("connected", True))
        span = float(
            getattr(self.device, "sample_rate", 0)
            or info.get("sample_rate", 0)
            or 0
        )
        gain_profile = getattr(self.device, "gain_profile", None)
        if callable(gain_profile):
            try:
                prof = gain_profile()
                if isinstance(prof, dict):
                    info.update(prof)
            except Exception:  # noqa: BLE001
                pass
        hardware_options = getattr(self.device, "hardware_options", None)
        if callable(hardware_options):
            try:
                opts = hardware_options()
                if isinstance(opts, dict):
                    info.update(opts)
            except Exception:  # noqa: BLE001
                pass
        info.update(
            {
                "role": "active" if connected else "waiting",
                "connected": connected,
                "error": str(getattr(self.device, "last_error", "") or ""),
                "center_hz": int(self.lo_freq or self.current_freq or 0) if connected else 0,
                "slice_offset_hz": 0.0,
                "span_hz": round(span, 1),
                "usable_hz": round(span, 1),
                "gain_max_db": round(self.gain_max_db(), 1),
                "psd_age_ms": None,
            }
        )
        return self._decorate_snapshot({"devices": [info], "multi": False})

    async def set_multi_overlap(self, percent: object) -> bool:
        """Live-selectable two-receiver overlap percentage (0..50)."""
        setter = getattr(self.device, "set_overlap", None)
        if not callable(setter):
            return False
        try:
            value = float(str(percent).replace(",", "."))
        except (TypeError, ValueError):
            return False
        if not math.isfinite(value) or value < 0.0 or value > 50.0:
            return False
        result = setter(value)
        if inspect.isawaitable(result):
            result = await result
        return bool(result)

    def set_spectrum_bins(self, bins: int) -> bool:
        """Waterfall FFT size requested by the client (power of two)."""
        try:
            value = int(bins)
        except (TypeError, ValueError):
            return False
        if value < 128 or value > 4096 or (value & (value - 1)) != 0:
            return False
        self.spectrum_bins = value
        setter = getattr(self.device, "set_spectrum_bins", None)
        if callable(setter):
            setter(value)
        config.save_receiver_settings({"spectrum_fft": value})
        return True

    def set_waterfall_config(self, avg: object = None, flatten: object = None) -> None:
        """Temporal averaging frames (1..12) and per-bin noise-floor flattening."""
        changed = False
        if avg is not None:
            try:
                value = max(1, min(12, int(float(avg))))
            except (TypeError, ValueError):
                value = None
            if value is not None and value != self.spectrum_avg:
                self.spectrum_avg = value
                changed = True
                config.save_receiver_settings({"spectrum_avg": value})
        if flatten is not None:
            value = bool(flatten)
            if value != self.spectrum_flatten:
                self.spectrum_flatten = value
                changed = True
                config.save_receiver_settings({"spectrum_flatten": value, "spectrum_flatten_ver": 2})
        if changed:
            setter = getattr(self.device, "set_waterfall_config", None)
            if callable(setter):
                try:
                    setter(avg=self.spectrum_avg, flatten=self.spectrum_flatten)
                except Exception:  # noqa: BLE001
                    log.exception("cannot apply waterfall config")

    def set_spectrum_fps(self, fps: object) -> bool:
        """Waterfall frame rate: auto or one of the stable presets."""
        value = config.normalize_spectrum_fps(fps)
        if value == self.spectrum_fps:
            return True
        self.spectrum_fps = value
        setter = getattr(self.device, "set_spectrum_fps", None)
        if callable(setter):
            try:
                setter(value)
            except Exception:  # noqa: BLE001
                log.exception("cannot apply waterfall fps")
                return False
        config.save_receiver_settings({"spectrum_fps": value})
        return True

    def set_channel_filter(
        self,
        window: object = None,
        order: object = None,
        audio: object = None,
    ) -> bool:
        """Channel FIR window/order and post-demod audio low-pass."""
        changed = False
        new_window = self.filter_window
        if window is not None:
            new_window = config.normalize_filter_window(window)
            if new_window != self.filter_window:
                self.filter_window = new_window
                changed = True
        new_order = self.filter_order
        if order is not None:
            new_order = config.normalize_filter_order(order)
            if new_order != self.filter_order:
                self.filter_order = new_order
                changed = True
        new_audio = self.filter_audio
        if audio is not None:
            new_audio = bool(audio)
            if new_audio != self.filter_audio:
                self.filter_audio = new_audio
                changed = True
        setter = getattr(self.device, "set_channel_filter", None)
        if callable(setter):
            try:
                setter(window=new_window, order=new_order, audio=new_audio)
            except Exception:  # noqa: BLE001
                log.exception("cannot apply channel filter")
                return False
        if changed:
            config.save_receiver_settings(
                {
                    "channel_filter_window": self.filter_window,
                    "channel_filter_order": self.filter_order,
                    "filter_audio": self.filter_audio,
                }
            )
        return True

    def set_bandwidth(self, hz: int, mode: object = None) -> bool:
        """Demodulator channel bandwidth requested by the client (Hz)."""
        try:
            value = int(hz)
        except (TypeError, ValueError):
            return False
        if value < 500 or value > 250_000:
            return False
        mode_key = str(mode).strip().lower() if mode else (self.current_mode or "nfm")
        self.bandwidth_by_mode[mode_key] = value
        config.save_receiver_settings({"bandwidth_by_mode": dict(self.bandwidth_by_mode)})
        # Changes for another mode are stored for later tuning; only the
        # currently active mode may update the live demodulator filter and
        # the snapshot's bandwidth_hz.
        if mode_key == (self.current_mode or "nfm"):
            self.bandwidth_hz = value
            setter = getattr(self.device, "set_bandwidth", None)
            if callable(setter):
                setter(value)
        return True

    def _apply_mode_bandwidth(self, mode: str) -> None:
        """Use the saved channel bandwidth for this mode (or the default)."""
        saved = self.bandwidth_by_mode.get(mode)
        self.bandwidth_hz = int(saved) if saved else None
        setter = getattr(self.device, "set_bandwidth", None)
        if callable(setter):
            try:
                setter(int(saved) if saved else None)
            except Exception:  # noqa: BLE001
                log.exception("cannot apply bandwidth for mode %s", mode)

    def is_ignored_freq(self, freq: object) -> bool:
        try:
            value = int(freq)
        except (TypeError, ValueError):
            return False
        try:
            ignored = {int(item) for item in (self.profile.ignored_freqs or [])}
        except Exception:  # noqa: BLE001
            return False
        return value in ignored

    def set_ignored_freq(self, freq: object, ignored: bool = True) -> bool:
        """Add/remove an exact frequency from the no-record skip list."""
        try:
            value = int(freq)
        except (TypeError, ValueError):
            return False
        if value <= 0:
            return False
        current = []
        with contextlib.suppress(Exception):
            current = sorted({int(item) for item in (self.profile.ignored_freqs or [])})
        if ignored:
            if value not in current:
                current.append(value)
                current.sort()
        else:
            current = [item for item in current if item != value]
        self.profile.ignored_freqs = current
        return True

    def set_wideband_config(
        self,
        channels: object = None,
        dwell_ms: object = None,
        tile_percent: object = None,
        nearest_peak: object = None,
    ) -> bool:
        """Change the wideband recorder channel limit / idle dwell / tile width live."""
        changed = False
        patch: dict[str, object] = {}
        if nearest_peak is not None:
            if isinstance(nearest_peak, str):
                text = nearest_peak.strip().lower()
                if text in ("1", "true", "yes", "on"):
                    value = True
                elif text in ("0", "false", "no", "off"):
                    value = False
                else:
                    return False
            elif isinstance(nearest_peak, (bool, int, float)):
                value = bool(nearest_peak)
            else:
                return False
            if value != bool(getattr(config, "WIDEBAND_NEAREST_PEAK", False)):
                config.WIDEBAND_NEAREST_PEAK = value
                patch["wideband_nearest_peak"] = value
                changed = True
        if tile_percent is not None:
            try:
                raw_pct = (
                    float(str(tile_percent).replace(",", "."))
                    if isinstance(tile_percent, str)
                    else float(tile_percent)
                )
            except (TypeError, ValueError):
                return False
            if not math.isfinite(raw_pct) or raw_pct < 0.0 or raw_pct > 100.0:
                return False
            pct = config.normalize_tile_percent(raw_pct)
            current_pct = float(getattr(config, "WIDEBAND_TILE_PERCENT", 0.0) or 0.0)
            if abs(pct - current_pct) > 1e-9:
                config.WIDEBAND_TILE_PERCENT = pct
                patch["wideband_tile_percent"] = pct
                changed = True
        if channels is not None:
            try:
                value = max(1, min(32, int(float(channels))))
            except (TypeError, ValueError):
                return False
            if value != int(config.WIDEBAND_SCAN_CHANNELS):
                config.WIDEBAND_SCAN_CHANNELS = value
                patch["wideband_scan_channels"] = value
                changed = True
        if dwell_ms is not None:
            try:
                dwell = max(50, min(10_000, int(float(dwell_ms))))
            except (TypeError, ValueError):
                return False
            if dwell != int(config.WIDEBAND_SCAN_DWELL_MS):
                config.WIDEBAND_SCAN_DWELL_MS = dwell
                patch["wideband_scan_dwell_ms"] = dwell
                changed = True
        if patch:
            config.save_receiver_settings(patch)
            self._reload = True
        return changed

    async def set_sample_rate(self, hz: int) -> bool:
        """Dongle IQ sample rate requested by the client (waterfall span)."""
        try:
            value = int(hz)
        except (TypeError, ValueError):
            return False
        max_rate = int(getattr(self.device.info, "max_sample_rate", 0) or 3_200_000)
        limit_fn = getattr(self.device, "sample_rate_limit", None)
        if callable(limit_fn):
            try:
                max_rate = max(max_rate, int(limit_fn()))
            except Exception:  # noqa: BLE001
                pass
        max_rate = max(3_200_000, max_rate)
        if value < 240_000 or value > max_rate:
            return False
        setter = getattr(self.device, "set_sample_rate", None)
        if not callable(setter):
            return False
        result = setter(value)
        if inspect.isawaitable(result):
            result = await result
        if not result:
            return False
        if getattr(self.device, "is_multi", False):
            # config.json always keeps a per-receiver rate; the stitched total
            # is derived automatically from the connected receivers.
            saved_rate = int(getattr(self.device, "base_sample_rate", 0) or value)
        else:
            saved_rate = value
        self._saved_sample_rate = saved_rate
        self._sample_rate_applied = True
        config.save_receiver_settings({"sample_rate": saved_rate})
        return True

    async def set_offset(self, hz: int) -> bool:
        """Move the software VFO inside the visible panorama.

        The dongle centre (and therefore the waterfall) stays where it is; only
        the demodulator / pass-band marker moves to the clicked frequency.
        """
        try:
            value = int(hz)
        except (TypeError, ValueError):
            return False
        if (
            not self._scan_paused
            and self.state in ("scanning", "recording")
        ):
            # Clicking/dragging inside the waterfall while scanning must not
            # turn the receiver into manual listening and stop the scanner.
            log.debug("offset ignored while scanner is active")
            return False
        setter = getattr(self.device, "set_offset", None)
        if not callable(setter):
            return False
        limit = int(getattr(self.device.info, "sample_rate", 240_000) * 0.47)
        value = max(-limit, min(limit, value))
        if not setter(value):
            return False
        self._offset_hz = value
        if self._manual is None:
            lo = self.lo_freq or self.current_freq or 145_500_000
            self.lo_freq = lo
            self._manual = (lo, self.current_mode)
            self.current_freq = int(round(lo + value))
        else:
            self.lo_freq = self._manual[0]
            self.current_freq = int(round(self._manual[0] + value))
            await self._emit_state()
        self._schedule_tune_save()
        return True

    async def set_gain(self, db: float | None) -> bool:
        """Set RF gain of the dongle in dB (None = automatic gain)."""
        if db is None or (isinstance(db, str) and db.strip().lower() in ("", "auto")):
            value: float | None = None
        else:
            try:
                value = float(db)
            except (TypeError, ValueError):
                return False
            if not math.isfinite(value):
                return False
            # Clamp to the receiver's real ceiling (B200mini 76 dB, others
            # 50 dB; multi-SDR exposes the smallest connected maximum).
            limit = 50.0
            get_limit = getattr(self.device, "gain_max_db", None)
            if callable(get_limit):
                try:
                    raw_limit = float(get_limit())
                    if math.isfinite(raw_limit) and raw_limit > 0.0:
                        limit = raw_limit
                except (TypeError, ValueError):
                    pass
            value = max(0.0, min(limit, value))
        setter = getattr(self.device, "set_gain", None)
        if not callable(setter):
            return False
        result = setter(value)
        if inspect.isawaitable(result):
            result = await result
        if not result:
            return False
        # Persist the chosen gain into config.json after the slider settles.
        if self._gain_save_handle is not None:
            self._gain_save_handle.cancel()
        loop = asyncio.get_running_loop()
        self._gain_save_handle = loop.call_later(0.6, config.save_gain, value)
        return True

    async def set_mode(self, mode: object) -> bool:
        """Switch the demodulation mode without retuning frequency or VFO offset."""
        value = str(mode or "").strip().lower()
        if value not in ("nfm", "am", "usb", "lsb", "wfm", *DIGITAL_MODES):
            return False
        if self._manual is not None:
            lo, old_mode = self._manual
            if value != old_mode:
                # Keep (LO, offset): _listen() restarts on the same centre and
                # applies the new mode; its loop exits because the tuple changed.
                self._manual = (lo, value)
                self.current_mode = value
                self.current_freq = int(round(lo + self._offset_hz))
                self._apply_mode_bandwidth(value)
                self._schedule_tune_save()
                await self._emit_state()
            return True
        self.current_mode = value
        self._apply_mode_bandwidth(value)
        await self._emit_state()
        return True

    async def set_device_config(
        self, dev_id: object = None, *, role: object = None, sample_rate: object = None
    ) -> bool:
        """Configure one receiver's role / IQ rate (multi-SDR panel)."""
        setter = getattr(self.device, "set_device_config", None)
        if callable(setter):
            try:
                result = setter(dev_id, role=role, sample_rate=sample_rate)
                if inspect.isawaitable(result):
                    result = await result
            except Exception as exc:  # noqa: BLE001
                log.warning("device_config failed: %s", exc)
                return False
            if result:
                await self._emit_state()
            return bool(result)
        if sample_rate is not None and (not dev_id or str(dev_id) == str(self.device.info.id)):
            ok = await self.set_sample_rate(int(sample_rate))
            if ok:
                await self._emit_state()
            return ok
        return False

    def set_profile(self, profile: ScanProfile) -> None:
        self.profile = profile
        self._reload = True

    def restore_last_tune(self) -> bool:
        """Restore the manual tuning saved before the last shutdown."""
        data = config.load_last_tune()
        if not data:
            return False
        try:
            lo = int(data.get("lo", 0))
            offset = float(data.get("offset", 0.0))
            mode = str(data.get("mode", "nfm"))
        except (TypeError, ValueError):
            return False
        if lo < 100_000 or lo > 9_000_000_000:
            return False
        if offset < -32_000_000 or offset > 32_000_000:
            offset = 0.0
        if mode not in ("nfm", "am", "usb", "lsb", "wfm", *DIGITAL_MODES):
            mode = "nfm"
        self._manual = (lo, mode)
        self._offset_hz = offset
        self.lo_freq = lo
        self.current_freq = int(round(lo + offset))
        self.current_mode = mode
        self._reload = False
        log.info("restoring last tune: %.4f MHz %s", self.current_freq / 1e6, mode.upper())
        return True

    def _schedule_tune_save(self) -> None:
        if self._manual is None:
            return
        payload = (int(self._manual[0]), float(self._offset_hz), str(self._manual[1]))
        self._last_tune_payload = payload
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            config.save_last_tune(*payload)
            return
        if self._tune_save_handle is not None:
            self._tune_save_handle.cancel()
        self._tune_save_handle = loop.call_later(0.35, self._write_last_tune)

    def _write_last_tune(self) -> None:
        payload = self._last_tune_payload
        if payload is not None:
            config.save_last_tune(*payload)

    def _flush_last_tune(self) -> None:
        if self._tune_save_handle is not None:
            self._tune_save_handle.cancel()
            self._tune_save_handle = None
        self._write_last_tune()

    async def start(self, clear_manual: bool = True) -> None:
        was_paused = self._scan_paused
        self._scan_paused = False
        if clear_manual:
            # "Scan" must leave manual listening even though the engine task
            # itself is already running for the whole server lifetime.
            self._manual = None
            self._last_tune_payload = None
            if self._tune_save_handle is not None:
                self._tune_save_handle.cancel()
                self._tune_save_handle = None
            config.clear_last_tune()
        if self._task is not None and not self._task.done():
            if was_paused:
                self._reload = True
            return
        self._apply_device_receiver_settings()
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._run(), name=f"scan-{self.device.info.id}")

    async def stop_scan(self) -> bool:
        """Stop frequency scanning only; keep the SDR open for the waterfall.

        The engine task stays alive in an idle spectrum-streaming mode.  If the
        scanner is not running (idle or manual listening), this is a no-op.
        """
        if self._scan_paused:
            return False
        if self._task is None or self._task.done():
            return False
        if self.state not in ("scanning", "recording"):
            return False
        self._scan_paused = True
        self._reload = True
        for _ in range(100):
            if self.state == "idle":
                break
            await asyncio.sleep(0.02)
        return True

    async def stop(self) -> None:
        self._scan_paused = False
        self._stop.set()
        if self._tune_save_handle is not None:
            self._tune_save_handle.cancel()
            self._tune_save_handle = None
        self._write_last_tune()
        self._manual = None
        task, self._task = self._task, None
        if task is not None:
            try:
                await asyncio.wait_for(task, timeout=5.0)
            except asyncio.TimeoutError:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        await self._safe_close()
        self.stop_iq_recording()
        self.state = "idle"
        await self._emit_state()

    # -- live IQ recording ----------------------------------------------
    def iq_record_devices(self) -> list[dict]:
        """Receivers currently available for a live raw-IQ recording."""
        getter = getattr(self.device, "iq_record_devices", None)
        if callable(getter):
            try:
                items = getter()
                return [dict(item) for item in (items or []) if isinstance(item, dict)]
            except Exception:  # noqa: BLE001
                return []
        info = self.device.info
        driver = str(getattr(info, "driver", "") or "").lower()
        if driver in ("rtltcp", "rtlsdr", "sdrplay", "fobos", "hackrf", "b200"):
            rate = float(
                getattr(self.device, "sample_rate", 0)
                or getattr(info, "sample_rate", 0)
                or 0
            )
            center = float(self.lo_freq or self.current_freq or 0)
            return [{
                "id": str(info.id),
                "name": str(getattr(info, "name", "") or info.id),
                "driver": driver,
                "sample_rate": rate,
                "center_hz": center,
            }]
        if getattr(self.device, "is_multi", False):
            checker = getattr(self.device, "iq_capable", None)
            if callable(checker):
                try:
                    if checker():
                        rate = float(
                            getattr(self.device, "sample_rate", 0)
                            or getattr(info, "sample_rate", 0)
                            or 0
                        )
                        center = float(self.lo_freq or self.current_freq or 0)
                        return [{
                            "id": str(info.id),
                            "name": str(getattr(info, "name", "") or info.id),
                            "driver": "multi",
                            "sample_rate": rate,
                            "center_hz": center,
                        }]
                except Exception:  # noqa: BLE001
                    pass
        return []

    def _iq_auto_stop_due(self) -> bool:
        return (
            self._iq_record_seconds is not None
            and bool(self._iq_recorders)
            and time.monotonic() - self._iq_record_started_mono >= self._iq_record_seconds
        )

    def _log_iq_saved(self, meta: dict | None) -> None:
        if meta:
            log.info(
                "IQ recording saved: %s (%.2f s, %.1f MB)",
                meta.get("name"),
                float(meta.get("duration_s") or 0.0),
                float(meta.get("size_bytes") or 0.0) / 1e6,
            )

    def _write_iq_raw(self, raw: bytes, device_id: str | None = None) -> None:
        if raw and self._iq_recorders:
            rec = self._iq_recorders.get(str(device_id)) if device_id else None
            if rec is None and len(self._iq_recorders) == 1:
                rec = next(iter(self._iq_recorders.values()))
            if rec is not None:
                rec.write(raw)
        if self._iq_auto_stop_due():
            self.stop_iq_recordings()

    def _record_iq_chunk(self, chunk: AudioChunk) -> None:
        if self._iq_uses_tap:
            return
        raw = chunk.iq_cu8
        if raw:
            self._write_iq_raw(raw)
        elif self._iq_auto_stop_due():
            self.stop_iq_recordings()

    async def _iq_pump_loop(self) -> None:
        tagged_getter = getattr(self.device, "iq_read_tagged_chunk", None)
        while self._iq_recorders and self._iq_uses_tap:
            try:
                if callable(tagged_getter):
                    item = await tagged_getter(timeout=0.5)
                    if item is None:
                        if self._iq_auto_stop_due():
                            break
                        continue
                    dev_id, raw = item
                    if raw:
                        self._write_iq_raw(raw, dev_id)
                else:
                    raw = await self.device.iq_read_chunk(timeout=0.5)
                    if raw:
                        self._write_iq_raw(raw)
                    elif self._iq_auto_stop_due():
                        break
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("IQ tap stopped: %s", exc)
                break
            if not self._iq_recorders or not self._iq_uses_tap:
                break
        if self._iq_auto_stop_due():
            self.stop_iq_recordings()

    def iq_recording_status(self) -> dict:
        recs = [rec.status() for rec in self._iq_recorders.values()]
        if not recs:
            return {"active": False, "recording": None, "recordings": []}
        status: dict = {
            "active": True,
            "recording": recs[0],
            "recordings": recs,
        }
        if self._iq_record_seconds:
            elapsed = time.monotonic() - self._iq_record_started_mono
            status["remaining_s"] = max(0.0, self._iq_record_seconds - elapsed)
        error = next(
            (rec.error for rec in self._iq_recorders.values() if rec.error), None
        )
        if error:
            status["error"] = error
        return status

    def _resolve_iq_selection(
        self,
        device_id: str | None,
        device_ids: list[str] | tuple[str, ...] | str | None,
    ) -> list[dict]:
        devices = self.iq_record_devices()
        if device_ids is not None:
            if isinstance(device_ids, str):
                tokens = [part.strip() for part in device_ids.split(",") if part.strip()]
            else:
                tokens = [str(part).strip() for part in device_ids if str(part).strip()]
        elif device_id:
            tokens = [str(device_id).strip()]
        else:
            tokens = []
        if any(token.lower() in ("all", "*") for token in tokens):
            return devices
        if not tokens:
            if len(devices) == 1:
                return devices
            if len(devices) > 1:
                raise ValueError(
                    "Підключено кілька приймачів — виберіть приймач для запису IQ"
                )
            return []
        by_id = {str(d.get("id", "")): d for d in devices}
        selected: list[dict] = []
        seen: set[str] = set()
        for token in tokens:
            if token in seen:
                continue
            found = by_id.get(token)
            if found is None:
                raise ValueError(
                    "Вибраний приймач не знайдено або він не підтримує запис IQ"
                )
            seen.add(token)
            selected.append(found)
        return selected

    def start_iq_recording(
        self,
        seconds: float | None = None,
        device_id: str | None = None,
        device_ids: list[str] | tuple[str, ...] | str | None = None,
    ) -> dict:
        if self._iq_recorders:
            return self.iq_recording_status()
        selected = self._resolve_iq_selection(device_id, device_ids)
        if not selected:
            raise ValueError(
                "Немає підключеного приймача, який підтримує запис IQ (не mock)"
            )
        uses_tap = False
        tap_check = getattr(self.device, "iq_tap_available", None)
        if callable(tap_check):
            try:
                uses_tap = bool(tap_check())
            except Exception:  # noqa: BLE001
                uses_tap = False
        mode = self.current_mode or "nfm"
        bandwidth = float(
            self.bandwidth_hz or int(DEFAULT_BANDWIDTHS.get(mode, 12_500))
        )
        default_rate = float(
            getattr(self.device, "sample_rate", 0)
            or self.device.info.sample_rate
            or 0
        )
        is_multi = bool(getattr(self.device, "is_multi", False))
        recorders: dict[str, iq_engine.IqRecorder] = {}
        for selected_dev in selected:
            selected_id = str(selected_dev.get("id") or "")
            selected_name = str(selected_dev.get("name") or selected_id)
            sample_rate = float(selected_dev.get("sample_rate") or 0.0) or default_rate
            center = float(selected_dev.get("center_hz") or 0.0)
            if center <= 0 and not (uses_tap and is_multi):
                center = float(self.lo_freq or self.current_freq or 0)
            if sample_rate <= 0:
                for prev in recorders.values():
                    with contextlib.suppress(Exception):
                        prev.stop()
                raise ValueError("некоректна частота дискретизації для запису IQ")
            offset_hz = float(self._offset_hz or 0.0)
            if uses_tap and center > 0 and self.current_freq:
                off = float(self.current_freq - center)
                if abs(off) < sample_rate * 0.5:
                    offset_hz = off
            try:
                rec = iq_engine.IqRecorder(
                    config.DATA_DIR, sample_rate, center, mode,
                    offset_hz=offset_hz,
                    bandwidth_hz=bandwidth,
                    fft=int(self.spectrum_bins or 1024),
                    avg=int(self.spectrum_avg or 8),
                    flatten=bool(self.spectrum_flatten),
                    directory=config.IQ_RECORDINGS_DIR,
                    device_id=selected_id,
                    device_name=selected_name,
                )
            except Exception:
                for prev in recorders.values():
                    with contextlib.suppress(Exception):
                        prev.stop()
                raise
            if selected_id in recorders:
                with contextlib.suppress(Exception):
                    rec.stop()
                continue
            recorders[selected_id] = rec
        self._iq_recorders = recorders
        self._iq_uses_tap = uses_tap
        selected_ids = list(recorders.keys())
        if uses_tap:
            setter = getattr(self.device, "set_iq_recording_enabled", None)
            if callable(setter):
                try:
                    if len(selected_ids) == 1:
                        setter(True, selected_ids[0])
                    else:
                        setter(True, None, device_ids=selected_ids)
                except TypeError:
                    setter(True, selected_ids[0] if len(selected_ids) == 1 else None)
            try:
                self._iq_pump_task = asyncio.create_task(self._iq_pump_loop())
            except RuntimeError:
                self._iq_pump_task = None
        else:
            self._set_iq_recording_enabled(True)
        # Safety ceiling when a client disconnects without pressing Stop.
        self._iq_record_seconds = 300.0
        if seconds is not None:
            try:
                value = float(seconds)
                if value > 0:
                    self._iq_record_seconds = min(value, 3600.0)
            except (TypeError, ValueError):
                pass
        self._iq_record_started_mono = time.monotonic()
        for rec in recorders.values():
            log.info(
                "IQ recording started: %s (%s, %.3f MS/s, center %.4f MHz)",
                rec.path.name,
                rec.device_name,
                rec.sample_rate / 1e6,
                rec.center_freq / 1e6,
            )
        return self.iq_recording_status()

    def _set_iq_recording_enabled(self, enabled: bool) -> None:
        """Tell the receiver whether raw cu8 IQ conversion is needed per block."""
        multi_setter = getattr(self.device, "set_iq_recording_enabled", None)
        if callable(multi_setter):
            with contextlib.suppress(Exception):
                multi_setter(bool(enabled))
            return
        devices = [self.device]
        for slot in getattr(self.device, "slots", []) or []:
            sub = getattr(slot, "device", None)
            if sub is not None:
                devices.append(sub)
        for dev in devices:
            setter = getattr(dev, "set_iq_recording_enabled", None)
            if callable(setter):
                with contextlib.suppress(Exception):
                    setter(bool(enabled))

    def stop_iq_recordings(self) -> list[dict]:
        task, self._iq_pump_task = self._iq_pump_task, None
        if task is not None:
            current = None
            with contextlib.suppress(RuntimeError):
                current = asyncio.current_task()
            if task is not current:
                task.cancel()
        uses_tap = self._iq_uses_tap
        self._iq_uses_tap = False
        recs = list(self._iq_recorders.values())
        self._iq_recorders = {}
        self._iq_record_seconds = None
        if uses_tap:
            setter = getattr(self.device, "set_iq_recording_enabled", None)
            if callable(setter):
                try:
                    setter(False, None)
                except TypeError:
                    setter(False)
                except Exception:
                    self._set_iq_recording_enabled(False)
        else:
            self._set_iq_recording_enabled(False)
        metas: list[dict] = []
        for rec in recs:
            meta = rec.stop()
            if meta:
                self._log_iq_saved(meta)
                metas.append(meta)
        return metas

    def stop_iq_recording(self) -> dict | None:
        metas = self.stop_iq_recordings()
        return metas[0] if metas else None

    async def tune(self, freq: int, mode: str = "nfm") -> None:
        if self._task is None or self._task.done():
            await self.start(clear_manual=False)
        if (
            not self._scan_paused
            and self.state in ("scanning", "recording")
        ):
            # Moving/dragging the waterfall while the scanner is running must
            # not abandon the sweep or switch the receiver to manual listen.
            log.debug("tune ignored while scanner is active")
            return
        self._scan_paused = False
        was_same = self._manual == (freq, mode)
        self._offset_hz = 0
        self._manual = (freq, mode)
        self.lo_freq = freq
        self.current_freq = freq
        self.current_mode = mode
        self._schedule_tune_save()
        if was_same and self.state == "listening":
            # Already listening on this LO/mode: reset a software VFO offset
            # in place instead of waiting for the listen loop to restart.
            setter = getattr(self.device, "set_offset", None)
            if callable(setter):
                setter(0)
            await self._emit_state()

    async def set_manual_record(self, on: bool) -> None:
        """Start/stop recording the manually tuned frequency."""
        if on:
            if self._manual is None:
                await self.publish_json(
                    {"type": "warn", "message": "manual record: tune a frequency first"}
                )
                return
            if self._manual_record:
                return
            self._manual_record = True
            await self._open_manual_record()
        else:
            if not self._manual_record:
                return
            self._manual_record = False
            await self._close_manual_record()
        await self._emit_state()

    async def _open_manual_record(self) -> None:
        mode = self._manual[1] if self._manual else self.current_mode
        freq = self.current_freq or (self._manual[0] if self._manual else 0)
        rec_id = uuid.uuid4().hex[:16]
        started = datetime.now(timezone.utc)
        path = self._path_for(started, rec_id, freq, None)
        self._manual_wav = WavWriter(path, sample_rate=config.AUDIO_SR)
        self._manual_path = path
        self._manual_bytes = 0
        self._manual_info = RecordingInfo(
            id=rec_id,
            sdr=self.device.info.id,
            freq=freq,
            mode=mode,
            name=None,
            started_at=started,
            rssi=round(self.rssi, 1),
            peak_snr=round(self.snr, 1),
            sample_rate=config.AUDIO_SR,
            path=str(path),
        )
        await self.publish_json(
            {"type": "signal_start", "recording": public_recording(self._manual_info)}
        )

    async def _close_manual_record(self) -> None:
        wav, info, path = self._manual_wav, self._manual_info, self._manual_path
        self._manual_wav = None
        self._manual_info = None
        self._manual_path = None
        if wav is None or info is None:
            return

        size = wav.close()
        info.ended_at = datetime.now(timezone.utc)
        info.duration_ms = int(size / 2 / config.AUDIO_SR * 1000)
        info.size_bytes = size + 44
        if info.duration_ms < 200:
            if path is not None:
                path.unlink(missing_ok=True)
            await self.publish_json({"type": "signal_discard", "rec_id": info.id})
            return

        self.storage.add(info)
        await self.publish_json(
            {"type": "signal_end", "recording": public_recording(info)}
        )

    # -- lifecycle ------------------------------------------------------
    def _apply_device_receiver_settings(self) -> None:
        """Push saved FFT / waterfall settings into the device."""
        setter = getattr(self.device, "set_spectrum_bins", None)
        if callable(setter):
            with contextlib.suppress(Exception):
                setter(self.spectrum_bins)
        setter = getattr(self.device, "set_waterfall_config", None)
        if callable(setter):
            with contextlib.suppress(Exception):
                setter(avg=self.spectrum_avg, flatten=self.spectrum_flatten)

    async def _apply_pending_sample_rate(self) -> None:
        if self._sample_rate_applied:
            return
        self._sample_rate_applied = True
        if getattr(self.device, "is_multi", False):
            # MultiDevice.open() already configured each receiver from the
            # saved per-receiver rate and computed the stitched span.
            return
        hz = int(self._saved_sample_rate or 0)
        if hz < 240_000:
            return
        setter = getattr(self.device, "set_sample_rate", None)
        if not callable(setter):
            return
        try:
            result = setter(hz)
            if inspect.isawaitable(result):
                result = await result
            if result:
                log.info("restored saved waterfall span %s Hz", hz)
        except Exception as exc:  # noqa: BLE001
            log.warning("cannot restore saved sample rate %s: %s", hz, exc)

    async def _ensure_open(self) -> None:
        if self._opened:
            return

        warned = False
        last_notify = 0.0
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(
                    self.device.open(),
                    timeout=8.0 if getattr(self.device, "is_multi", False) else 5.0,
                )
                self._opened = True
                self.device.info.connected = True
                with contextlib.suppress(Exception):
                    setattr(self.device, "last_error", "")
                self._apply_device_receiver_settings()
                await self._apply_pending_sample_rate()
                if warned:
                    log.info("SDR connection restored")
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                with contextlib.suppress(Exception):
                    await self.device.close()
                self.device.info.connected = False
                with contextlib.suppress(Exception):
                    setattr(self.device, "last_error", str(exc))
                notify = getattr(self.device, "notify_failure", None)
                if callable(notify):
                    now = time.monotonic()
                    is_multi = bool(getattr(self.device, "is_multi", False))
                    # A multi-SDR open failure means every receiver's helper
                    # (e.g. rtl_tcp stuck after its single client closed) may
                    # need a restart.  Throttle so a missing dongle does not
                    # churn processes, but do not wait forever.
                    if not is_multi or now - last_notify >= 5.0:
                        last_notify = now
                        with contextlib.suppress(Exception):
                            notify()
                if not warned:
                    # rtl_tcp serves one client and needs a moment to return to
                    # accept() after the previous connection closes, so the first
                    # reconnect attempt can be refused.  Retry quietly.
                    log.warning("SDR connection failed (%s); retrying", exc)
                    self.state = "error"
                    await self._emit_state()
                    warned = True
                await asyncio.sleep(1.0)

        raise asyncio.CancelledError()

    async def _safe_close(self) -> None:
        self._opened = False
        self._set_scanning(False)
        await self._stop_decoder()
        with contextlib.suppress(Exception):
            await self.device.close()

    def _set_scanning(self, active: bool) -> None:
        """Notify a multi-SDR device that the engine is scanning (or listening)."""
        setter = getattr(self.device, "set_scanning", None)
        if callable(setter):
            with contextlib.suppress(Exception):
                setter(bool(active))

    async def _run(self) -> None:
        try:
            while not self._stop.is_set():
                try:
                    await self._ensure_open()

                    if self._manual:
                        await self._listen(*self._manual)
                        continue

                    if self._scan_paused:
                        # Scanner stopped by the user: keep the receiver open
                        # and stream spectrum frames for the waterfall until
                        # Start is pressed again.
                        self._reload = False
                        if self.state != "idle":
                            self.state = "idle"
                            await self._emit_state()
                        await self._idle_waterfall()
                        continue

                    plan = self._build_plan()
                    band_tiles = self._build_band_search_tiles()
                    if not plan and not band_tiles:
                        # Clear the reload flag here too: set_profile() sets it
                        # at startup, and with an empty profile it must not make
                        # the idle loop spin without yielding.
                        self._reload = False
                        self.clear_activity()
                        if self.state != "idle":
                            self.state = "idle"
                            await self._emit_state()
                        await self._idle_keepalive()
                        continue

                    self._reload = False
                    self.state = "scanning"
                    self.clear_activity()
                    await self._emit_state()
                    self._set_scanning(True)
                    listen_task = None
                    if self._separate_listen_available():
                        listen_task = asyncio.create_task(
                            self._forward_separate_listen(),
                            name=f"scan-listen-{self.device.info.id}",
                        )
                    pano_task = None
                    if self._separate_panorama_available():
                        self._pano_loop_active = True
                        pano_task = asyncio.create_task(
                            self._forward_separate_panorama(),
                            name=f"scan-pano-{self.device.info.id}",
                        )
                    extra_workers: list[ScanEngine] = []
                    try:
                        wideband_multi = False
                        wb_slot_entries: list[tuple[object, object]] = []
                        if config.WIDEBAND_SCAN_CHANNELS >= 2:
                            wb_slot_entries = wideband.wideband_slots(self.device)
                            wideband_multi = (
                                self._plan_override is None
                                and len(wb_slot_entries) >= 2
                            )
                        entry_tasks = None
                        extra_views: list = []
                        if wideband_multi:
                            # Several wideband-capable dongles: form groups
                            # with the widest span, then assign whole groups
                            # to dongles that can cover them and run them
                            # concurrently (each dongle still records several
                            # virtual channels inside its group).
                            spans = [
                                wideband.wideband_span_hz(src, self)
                                for _slot, src in wb_slot_entries
                            ]
                            shards = wideband.plan_slot_shards(
                                plan, spans, config.WIDEBAND_SCAN_CHANNELS
                            )
                            if shards:
                                plan = shards[0]
                            for index in range(1, len(shards)):
                                shard = shards[index]
                                if not shard:
                                    continue
                                slot, _src = wb_slot_entries[index]
                                view = wideband.slot_view(self.device, slot)
                                if view is None:
                                    continue
                                extra_workers.append(
                                    await self._start_scan_worker(view, shard)
                                )
                        else:
                            entry_tasks = (
                                None if self._plan_override is not None
                                else self._build_entry_tasks()
                            )
                            extra_views = self._extra_scan_views() if entry_tasks else []
                            if entry_tasks and extra_views:
                                # Ranges get dedicated dongles (one entry per
                                # dongle); discrete frequencies are spread only
                                # over scanner dongles that are not busy with a
                                # range.  The waterfall/spectrum receiver never
                                # participates because it has role=spectrum.
                                range_groups = [items for kind, items in entry_tasks if kind == "range"]
                                freq_groups = [items for kind, items in entry_tasks if kind != "range"]
                                shards = _allocate_scan_shards(
                                    range_groups, freq_groups, len(extra_views) + 1
                                )
                                if len(shards) > 1:
                                    plan = shards[0]
                                    for view, shard in zip(extra_views, shards[1:]):
                                        if shard:
                                            extra_workers.append(
                                                await self._start_scan_worker(view, shard)
                                            )
                        # No wideband-capable receiver (mock backend, etc.):
                        # band-search entries gracefully fall back to normal
                        # single-channel scans at their configured frequency.
                        wb_source = wideband.wideband_source(self)
                        if wb_source is None and band_tiles:
                            for tile in band_tiles:
                                plan.append((tile.freq, tile.mode, tile.name))
                            band_tiles = []
                        wb_span = (
                            wideband.wideband_span_hz(wb_source, self)
                            if wb_source is not None
                            else 0
                        )
                        wideband_groups: list[object] | None = None
                        if (
                            plan
                            and (not extra_workers or wideband_multi)
                            and config.WIDEBAND_SCAN_CHANNELS >= 2
                            and wb_source is not None
                        ):
                            wideband_groups = wideband.tile_groups(
                                plan, config.WIDEBAND_SCAN_CHANNELS, wb_span
                            )
                            unique_tiles = len({g.center_hz for g in wideband_groups})
                            log.info(
                                "wideband scan: up to %d channel(s), %d batch(es) "
                                "of profile freqs in %d tuning tile(s), span %.2f MHz",
                                config.WIDEBAND_SCAN_CHANNELS,
                                len(wideband_groups),
                                unique_tiles,
                                wb_span / 1e6,
                            )
                        if band_tiles:
                            log.info(
                                "band search: %d full-span tile(s) of %.2f MHz",
                                len(band_tiles),
                                wb_span / 1e6,
                            )

                        # One sweep over all tiles: normal wideband/sequential
                        # entries and band-search passes are visited in
                        # ascending center order.
                        work: list[tuple[int, str, object]] = []
                        normal_tiles = 0
                        if wideband_groups is not None:
                            normal_tiles = len(
                                {g.center_hz for g in wideband_groups}
                            )
                            index = 0
                            while index < len(wideband_groups):
                                wb_group = wideband_groups[index]
                                tile_batches: list[object] = []
                                while (
                                    index < len(wideband_groups)
                                    and wideband_groups[index].center_hz
                                    == wb_group.center_hz
                                ):
                                    tile_batches.append(wideband_groups[index])
                                    index += 1
                                work.append((
                                    int(wb_group.center_hz),
                                    "tile",
                                    (wb_group.center_hz, [
                                        item.items for item in tile_batches
                                    ]),
                                ))
                        else:
                            for item in plan:
                                work.append((int(item[0]), "seq", item))
                        for tile in band_tiles:
                            work.append((int(tile.freq), "band", tile))
                        normal_units = normal_tiles if wideband_groups is not None else (
                            1 if plan else 0
                        )
                        total_tiles = normal_units + len(band_tiles)
                        single_tile = total_tiles <= 1
                        normal_persistent = (
                            single_tile
                            and not band_tiles
                            and normal_tiles <= 1
                        )
                        normal_visit = (
                            None
                            if normal_persistent or normal_tiles <= 0
                            else max(1.0, min(1.5, 4.0 / normal_tiles))
                        )
                        band_visit = (
                            None
                            if single_tile
                            else max(1.5, min(2.0, 4.0 / max(1, total_tiles)))
                        )
                        work.sort(key=lambda entry: entry[0])
                        for _center, work_kind, payload in work:
                            # A manual tune (or the waterfall click) must
                            # interrupt the sweep right away, not after the
                            # whole plan.
                            if (
                                self._stop.is_set()
                                or self._reload
                                or self._manual is not None
                            ):
                                break
                            if work_kind == "band":
                                await wideband.scan_band_search(
                                    self,
                                    payload,
                                    persistent=single_tile,
                                    visit_seconds=band_visit,
                                )
                            elif work_kind == "tile":
                                tile_center, tile_batches = payload
                                if (
                                    len(tile_batches) == 1
                                    and len(tile_batches[0]) <= 1
                                ):
                                    await self._channel(*tile_batches[0][0])
                                else:
                                    await wideband.scan_tile(
                                        self,
                                        tile_batches,
                                        center_hz=tile_center,
                                        persistent=normal_persistent,
                                        visit_seconds=normal_visit,
                                    )
                            else:
                                await self._channel(*payload)
                    finally:
                        if pano_task is not None:
                            pano_task.cancel()
                            with contextlib.suppress(asyncio.CancelledError, Exception):
                                await pano_task
                        self._pano_loop_active = False
                        if listen_task is not None:
                            listen_task.cancel()
                            with contextlib.suppress(asyncio.CancelledError, Exception):
                                await listen_task
                        await self._stop_scan_workers(extra_workers)
                        self._set_scanning(False)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - keep the engine alive
                    if isinstance(exc, (ConnectionError, OSError, asyncio.IncompleteReadError)):
                        log.warning("SDR connection lost (%s); reconnecting", exc)
                    else:
                        log.exception("scan loop error")
                    self.state = "error"
                    await self.publish_json({"type": "error", "message": str(exc)})
                    notify = getattr(self.device, "notify_failure", None)
                    if callable(notify):
                        with contextlib.suppress(Exception):
                            notify()
                    await self._safe_close()
                    await asyncio.sleep(3.0)
        except asyncio.CancelledError:
            pass
        finally:
            if self._manual_record:
                self._manual_record = False
                with contextlib.suppress(Exception):
                    await self._close_manual_record()
            await self._safe_close()
            self.state = "idle"

    # -- scan step ------------------------------------------------------
    def _mode_bandwidth_hz(self, mode: str) -> int:
        saved = self.bandwidth_by_mode.get(mode)
        if saved:
            return int(saved)
        return int(DEFAULT_BANDWIDTHS.get(mode, 12_500))

    def _range_step(self, entry) -> int:
        """Effective range step never leaves gaps between channel passbands.

        A user-chosen step (for example 50 or 100 kHz) is treated as a maximum:
        if the demodulator channel is narrower, intermediate frequencies are
        visited too, otherwise signals between the grid points are skipped.
        """
        bandwidth = self._mode_bandwidth_hz(entry.mode)
        safe = max(1_000, bandwidth // 2)
        return max(1_000, min(int(entry.step), safe))

    def _entry_plan(self, entry) -> list[tuple[int, str, str | None]]:
        items: list[tuple[int, str, str | None]] = []
        if (
            entry.kind == "freq"
            and entry.freq is not None
            and not bool(getattr(entry, "band_search", False))
        ):
            items.append((entry.freq, entry.mode, entry.name))
        elif entry.kind == "range" and entry.start is not None and entry.end is not None:
            freq = entry.start
            step = self._range_step(entry)
            while freq <= entry.end and len(items) < 20_000:
                items.append((freq, entry.mode, entry.name))
                freq += step
        return items

    def _build_entry_tasks(self) -> list[tuple[str, list[tuple[int, str, str | None]]]]:
        """Enabled profile entries as separate scan tasks (a range stays whole)."""
        tasks: list[tuple[str, list[tuple[int, str, str | None]]]] = []
        total = 0
        for entry in self.profile.entries:
            if not entry.enabled or total >= 20_000:
                continue
            items = self._entry_plan(entry)
            if not items:
                continue
            if total + len(items) > 20_000:
                items = items[: 20_000 - total]
            tasks.append((str(entry.kind), items))
            total += len(items)
        return tasks

    def _build_entry_plans(self) -> list[list[tuple[int, str, str | None]]]:
        return [items for _kind, items in self._build_entry_tasks()]

    def _build_plan(self) -> list[tuple[int, str, str | None]]:
        override = getattr(self, "_plan_override", None)
        if override is not None:
            return list(override)
        plan: list[tuple[int, str, str | None]] = []
        for group in self._build_entry_plans():
            plan.extend(group)
        return plan

    def _build_band_search_tiles(self) -> list[wideband.BandSearchTile]:
        """Enabled single-frequency entries with ``band_search: true``.

        Range entries ignore the flag.  Worker engines with an override plan
        have none.
        """
        if getattr(self, "_plan_override", None) is not None:
            return []
        tiles: list[wideband.BandSearchTile] = []
        for entry in self.profile.entries:
            if (
                not entry.enabled
                or entry.kind != "freq"
                or not bool(getattr(entry, "band_search", False))
            ):
                continue
            if entry.freq is None:
                continue
            tiles.append(
                wideband.BandSearchTile(
                    int(entry.freq),
                    str(entry.mode or "nfm"),
                    entry.name,
                )
            )
            if len(tiles) >= 64:
                break
        return tiles

    def _extra_scan_views(self) -> list:
        getter = getattr(self.device, "extra_scan_views", None)
        if not callable(getter):
            return []
        try:
            return list(getter() or [])
        except Exception:  # noqa: BLE001
            log.exception("cannot enumerate extra scan receivers")
            return []

    async def _start_scan_worker(self, view, shard: list[tuple[int, str, str | None]]):
        """Run an independent channel scanner on one extra scan-role receiver."""

        async def _publish(payload: dict) -> None:
            kind = payload.get("type")
            if kind in ("signal_start", "signal_end", "signal_discard"):
                await self.publish_json(payload)

        async def _noop(*_args, **_kwargs) -> None:
            return None

        worker = ScanEngine(view, self.storage, _publish, self.publish_audio)
        worker.profile = self.profile
        worker.bandwidth_hz = self.bandwidth_hz
        worker.bandwidth_by_mode = dict(self.bandwidth_by_mode)
        worker.spectrum_bins = self.spectrum_bins
        worker.spectrum_fps = self.spectrum_fps
        worker.channel_filter_window = self.filter_window
        worker.channel_filter_order = self.filter_order
        worker.filter_audio = self.filter_audio
        worker._plan_override = list(shard)
        # Only the main engine owns the panorama/live stream and public state.
        worker._emit_state = _noop
        worker._emit_spectrum = _noop
        await worker.start(clear_manual=False)
        return worker

    async def _stop_scan_workers(self, workers: list["ScanEngine"]) -> None:
        for worker in workers:
            worker._stop.set()
            worker._reload = True
        for worker in workers:
            task, worker._task = worker._task, None
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task

    async def _flush_stale_iq(self) -> None:
        """Drop IQ buffered for the previous frequency after retuning.

        rtl_tcp keeps streaming while the engine sleeps for ``settle_ms`` and
        the dongle/USB pipeline adds a little latency; discarding just one
        block can leave part of the old channel in the measurement window.
        With a 50/100 kHz retune that old channel no longer overlaps the new
        one, which made the scanner miss signals.  ``drain()`` consumes the
        socket until it catches up with the live stream.
        """
        drain = getattr(self.device, "drain", None)
        if callable(drain):
            try:
                result = drain(quiet=0.015, budget=0.08)
                if inspect.isawaitable(result):
                    await result
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.debug("drain after tune failed: %s", exc)
        # Fallback for devices without a raw drain hook (e.g. mock).
        with contextlib.suppress(Exception):
            await self._read()

    async def _wait_hang(self, peak: float, last_signal_at: float) -> tuple[bool, float]:
        """Keep the receiver on this frequency after a signal disappears.

        Wait up to ``hang_ms`` since the last valid signal block.  If the
        signal comes back during that window, report it so recording can
        start without leaving the frequency.
        """
        if self.profile.hang_ms <= 0:
            return False, peak
        digital = self.current_mode in DIGITAL_MODES
        last_emit = time.monotonic()
        while not self._stop.is_set() and self._manual is None and not self._reload:
            if (time.monotonic() - last_signal_at) * 1000.0 >= self.profile.hang_ms:
                break
            chunk = await self._read()
            if not chunk.pcm:
                continue
            self._pre.append((chunk.ts, chunk.pcm, chunk.rssi))
            self.rssi = chunk.rssi
            peak = max(peak, chunk.rssi)
            snr_chunk, noise_est = self._chunk_snr(chunk)
            if noise_est is not None:
                self.noise_floor = self.noise_floor * 0.88 + noise_est * 0.12
            else:
                self._update_floor(chunk.rssi)
            self.snr = max(0.0, snr_chunk)
            await self._emit_spectrum(chunk)
            now = time.monotonic()
            if now - last_emit >= 0.2:
                last_emit = now
                await self._emit_state()
            if snr_chunk >= self.profile.squelch_db and (
                    digital or not config.NOISE_GATE
                    or analysis.is_signal(self._gate.push(chunk.pcm))):
                await self._emit_state()
                return True, peak
        return False, peak

    def _chunk_snr(self, chunk: AudioChunk) -> tuple[float, float | None]:
        """Signal-to-noise estimate and optional noise floor for a block."""
        if chunk.noise_db is not None and math.isfinite(chunk.noise_db):
            noise = max(-130.0, min(-20.0, float(chunk.noise_db)))
            return max(0.0, chunk.rssi - noise), noise
        return chunk.rssi - self.noise_floor, None

    async def _channel(self, freq: int, mode: str, name: str | None) -> None:
        """Legacy single-channel step: publishes the scan tile, then clears it."""
        with _ActivityGuard(self):
            tile_mode = str(mode or "nfm")
            device_rate = int(getattr(self.device.info, "sample_rate", 0) or 0)
            span_hz = float(max(240_000, device_rate))
            bw_hz = float(max(1, self._mode_bandwidth_hz(tile_mode)))
            self.set_scan_tile({
                "center_hz": int(freq),
                "span_hz": span_hz,
                "low_hz": max(0.0, float(freq) - bw_hz / 2.0),
                "high_hz": float(freq) + bw_hz / 2.0,
                "band_search": False,
                "entry_freq": int(freq),
                "name": name,
                "mode": tile_mode,
            })
            await self._channel_step(freq, mode, name)

    async def _channel_step(self, freq: int, mode: str, name: str | None) -> None:
        self.current_freq = freq
        self.lo_freq = freq
        self._offset_hz = 0
        self.current_mode = mode
        self._pre.clear()
        digital = mode in DIGITAL_MODES
        if digital:
            await self._ensure_decoder(mode, False)
        self._apply_mode_bandwidth(mode)

        await self.device.tune(freq, mode)
        await asyncio.sleep(self.profile.settle_ms / 1000.0)
        self._pre.clear()

        rf = config.record_filter() if (config.NOISE_GATE and not digital) else None
        confirm_pct = int(rf.get("confirm_percent", 33)) if rf is not None else 33
        measure_s = max(0.08, self.profile.measure_ms / 1000.0)
        gate_wait = 0.0
        if rf is not None:
            # The clear-voice detector needs its loudness/modulation window
            # (320 ms by default) plus the 100 ms spectral buffer and block
            # rounding; a faint voice buried in loud static only shows up
            # through the co-modulation window (weak_window_ms), so give the
            # channel that long to reveal it when the weak detector is on.
            voice_wait = (
                float(rf.get("voice_window_ms", 320.0)) / 1000.0 + 0.5
                if rf.get("voice_enabled", True) else 0.0
            )
            measure_s = max(measure_s, 0.30, voice_wait)
            if rf.get("weak_enabled", True):
                gate_wait = max(0.40, float(rf.get("weak_wait_ms", 1300.0)) / 1000.0)
        started = time.monotonic()
        deadline = started + measure_s
        weak_deadline = started + max(measure_s, gate_wait) if gate_wait else deadline
        hard_deadline = weak_deadline + 0.25
        peak = -120.0
        chunks = 0
        eval_chunks = 0
        signal_chunks = 0
        eval_time_s = 0.0
        signal_time_s = 0.0
        noise_values: list[float] = []
        last_signal_at: float | None = None

        def _recent_ok() -> bool:
            return (
                eval_time_s >= SEQUENTIAL_EVIDENCE_S
                and signal_time_s > 0.0
                and signal_time_s * 100.0 >= eval_time_s * confirm_pct
            )
        # Flush IQ buffered for the previous frequency before measuring and
        # reset the stable classification window (short Fobos blocks must be
        # accumulated for ~100 ms before the noise gate is meaningful).
        await self._flush_stale_iq()
        self._gate.reset()
        # Measure at least two audio blocks: one block (~68 ms) can be a
        # noisy or transitional fragment and miss a short transmission.
        while not self._stop.is_set():
            now = time.monotonic()
            if chunks >= 2 and eval_chunks >= 2 and now >= deadline:
                if not gate_wait or _recent_ok() or now >= weak_deadline:
                    break
            if now >= hard_deadline:
                break
            chunk = await self._read()
            if not chunk.pcm:
                continue
            self._pre.append((chunk.ts, chunk.pcm, chunk.rssi))
            self.rssi = chunk.rssi
            peak = max(peak, chunk.rssi)
            snr_chunk, noise_est = self._chunk_snr(chunk)
            if noise_est is not None:
                noise_values.append(noise_est)
            else:
                self._update_floor(chunk.rssi)
            # Keep the waterfall/spectrum alive while scanning: every step
            # sends its own spectrum frame so the client shows the band being
            # measured instead of a frozen picture.
            await self._emit_spectrum(chunk)

            chunks += 1
            if config.NOISE_GATE and not digital:
                kind = self._gate.push(chunk.pcm)
                if not self._gate.ready:
                    continue
                eval_chunks += 1
                block_s = (len(chunk.pcm) / 2.0) / float(config.AUDIO_SR)
                ok = snr_chunk >= self.profile.squelch_db and analysis.is_signal(kind)
                eval_time_s += block_s
                if ok:
                    signal_chunks += 1
                    signal_time_s += block_s
                    last_signal_at = time.monotonic()
            else:
                eval_chunks += 1
                ok = snr_chunk >= self.profile.squelch_db
                if ok:
                    signal_chunks += 1
                    last_signal_at = time.monotonic()

        if noise_values:
            self.noise_floor = sum(noise_values) / len(noise_values)
            self._floor_init = True
        self.snr = max(0.0, peak - self.noise_floor)
        await self._emit_state()
        if self.is_ignored_freq(freq):
            # Still tuned/measured and visible on the spectrum, just never
            # confirmed or recorded; move straight on to the next channel.
            return

        wanted = self.snr >= self.profile.squelch_db
        if wanted and config.NOISE_GATE and not digital:
            # At least a third of the recent classified blocks must look like
            # a real signal (voice/tone, including faint voice in static);
            # a single noise burst is not enough to start a recording.
            wanted = _recent_ok()

        if wanted and last_signal_at is None:
            last_signal_at = time.monotonic()

        # Second confirmation block: one noisy measurement window must not open
        # a recording by itself.
        if (wanted and not self._stop.is_set() and self._manual is None
                and not self._reload):
            confirm = await self._read()
            if confirm.pcm:
                if confirm.noise_db is not None and math.isfinite(confirm.noise_db):
                    noise = max(-130.0, min(-20.0, float(confirm.noise_db)))
                    self.noise_floor = self.noise_floor * 0.88 + noise * 0.12
                self.rssi = confirm.rssi
                peak = max(peak, confirm.rssi)
                self.snr = max(0.0, confirm.rssi - self.noise_floor)
                ok = self.snr >= self.profile.squelch_db
                if ok and config.NOISE_GATE and not digital:
                    ok = self._gate.ready and analysis.is_signal(
                        self._gate.push(confirm.pcm)
                    )
                if ok:
                    self._pre.append((confirm.ts, confirm.pcm, confirm.rssi))
                    last_signal_at = time.monotonic()
                else:
                    wanted = False
                await self._emit_spectrum(confirm)
            else:
                wanted = False
            await self._emit_state()

        if (wanted and not self._stop.is_set() and self._manual is None
                and not self._reload):
            await self._record(freq, mode, name, peak, last_signal_at)
            return

        # A signal was found here and disappeared (or failed confirmation):
        # stay on this frequency for the configured hang time and resume
        # recording if it comes back.
        if (last_signal_at is not None and not self._stop.is_set()
                and self._manual is None and not self._reload):
            restarted, peak = await self._wait_hang(peak, last_signal_at)
            if (restarted and not self._stop.is_set()
                    and self._manual is None and not self._reload):
                await self._record(freq, mode, name, peak, time.monotonic())

    # -- recording ------------------------------------------------------
    async def _record(self, freq: int, mode: str, name: str | None, peak: float,
                      last_signal_at: float | None = None) -> None:
        digital = mode in DIGITAL_MODES
        rec_id = uuid.uuid4().hex[:16]
        started = datetime.now(timezone.utc)
        path = self._path_for(started, rec_id, freq, name)
        wav = WavWriter(path, sample_rate=config.AUDIO_SR)

        info = RecordingInfo(
            id=rec_id,
            sdr=self.device.info.id,
            freq=freq,
            mode=mode,
            name=name,
            started_at=started,
            peak_snr=round(peak - self.noise_floor, 1),
            rssi=round(peak, 1),
            sample_rate=config.AUDIO_SR,
            path=str(path),
        )

        # include the pre-roll from the moment the signal actually appeared
        pre = list(self._pre)
        threshold = self.noise_floor + self.profile.squelch_db
        start_idx = 0
        for i, (_, _, rssi) in enumerate(pre):
            if rssi >= threshold:
                start_idx = i
                break
        for _, pcm, _ in pre[start_idx:]:
            wav.write(pcm)
        initial_tone = False
        if config.NOISE_GATE and not digital:
            pre_gate = analysis.AudioWindow(filter_getter=config.record_filter)
            for _, pcm, rssi in pre[start_idx:]:
                if rssi >= threshold and pre_gate.push(pcm) == "tone":
                    initial_tone = True
                    break

        # Optimistic recording (variant A): write the candidate to the WAV
        # file immediately, without announcing it, so no signal start is lost.
        # After ~0.3 s decide: voice/Morse -> publish it; noise -> stop, delete
        # the file and continue scanning.  Clients never see discarded noise.
        candidate_until = time.monotonic() + 0.30
        candidate_total = 0
        candidate_eval = 0
        candidate_signal = 0
        candidate_noise = 0
        while (time.monotonic() < candidate_until and not self._stop.is_set()
               and self._manual is None and not self._reload):
            chunk = await self._read()
            if not chunk.pcm:
                continue
            self.rssi = chunk.rssi
            peak = max(peak, chunk.rssi)
            if chunk.noise_db is not None and math.isfinite(chunk.noise_db):
                noise = max(-130.0, min(-20.0, float(chunk.noise_db)))
                self.noise_floor = self.noise_floor * 0.88 + noise * 0.12
            self.snr = max(0.0, chunk.rssi - self.noise_floor)
            kind = "voice"
            if config.NOISE_GATE and not digital:
                kind = self._gate.push(chunk.pcm)
                if self._gate.ready:
                    candidate_eval += 1
                if kind == "noise":
                    candidate_noise += 1
            if self.snr >= self.profile.squelch_db and (
                    digital or not config.NOISE_GATE or analysis.is_signal(kind)):
                candidate_signal += 1
            wav.write(chunk.pcm)
            await self._emit_spectrum(chunk)
            candidate_total += 1

        if digital:
            accept = candidate_signal >= 1
        elif config.NOISE_GATE:
            # Require a meaningful share of classified blocks to be real
            # voice/tone, not just one false-positive window in noise.
            pct = int(config.record_filter().get("confirm_percent", 33))
            accept = (
                candidate_signal >= 1
                and candidate_signal * 100 >= max(1, candidate_eval) * pct
            )
        else:
            accept = True
        if not accept:
            wav.close()
            path.unlink(missing_ok=True)
            if (last_signal_at is not None and not self._stop.is_set()
                    and self._manual is None and not self._reload):
                restarted, peak = await self._wait_hang(peak, last_signal_at)
                if (restarted and not self._stop.is_set()
                        and self._manual is None and not self._reload):
                    await self._record(freq, mode, name, peak, time.monotonic())
            return

        info.peak_snr = round(max(0.0, peak - self.noise_floor), 1)
        info.rssi = round(peak, 1)
        self.state = "recording"
        await self._emit_state()
        await self.publish_json({"type": "signal_start", "recording": public_recording(info)})

        last_active = time.monotonic()
        seq = 0
        recent: deque[bool] = deque(maxlen=16)
        while (not self._stop.is_set() and self._manual is None
               and not self._reload):
            chunk = await self._read()
            if not chunk.pcm:
                continue

            self.rssi = chunk.rssi
            if chunk.noise_db is not None and math.isfinite(chunk.noise_db):
                noise = max(-130.0, min(-20.0, float(chunk.noise_db)))
                self.noise_floor = self.noise_floor * 0.88 + noise * 0.12
            self.snr = chunk.rssi - self.noise_floor
            hold_threshold = max(
                0.0, float(self.profile.squelch_db) - RECORD_HOLD_HYSTERESIS_DB
            )
            is_signal = self.snr >= hold_threshold
            recent.append(is_signal)
            # Keep the recording alive only while the signal is reasonably
            # continuous; isolated noise spikes should not extend it.
            pct = int(config.record_filter().get("confirm_percent", 33))
            needed = max(1, int(len(recent) * pct / 100.0))
            if is_signal and sum(recent) >= needed:
                last_active = time.monotonic()

            wav.write(chunk.pcm)
            await self.publish_audio(
                {
                    "type": "audio",
                    "rec_id": rec_id,
                    "seq": seq,
                    "sr": config.AUDIO_SR,
                    "rssi": round(chunk.rssi, 1),
                },
                chunk.pcm,
            )
            await self._emit_spectrum(chunk)
            seq += 1

            if seq % 5 == 0:
                await self._emit_state()
            if (time.monotonic() - last_active) * 1000.0 >= self.profile.hang_ms:
                break
            if wav.data_bytes >= (self.profile.max_record_seconds or config.MAX_RECORD_SECONDS) * config.AUDIO_SR * 2:
                break

        size = wav.close()
        info.ended_at = datetime.now(timezone.utc)
        info.duration_ms = int(size / 2 / config.AUDIO_SR * 1000)
        info.size_bytes = size + 44

        if info.duration_ms < self.profile.min_signal_ms:
            path.unlink(missing_ok=True)
            await self.publish_json({"type": "signal_discard", "rec_id": rec_id})
        else:
            self.storage.add(info)
            await self.publish_json({"type": "signal_end", "recording": public_recording(info)})

        self.state = "scanning"
        await self._emit_state()

    # -- manual listening ----------------------------------------------
    async def _listen(self, freq: int, mode: str) -> None:
        await self._ensure_open()
        self._set_scanning(False)
        digital = mode in DIGITAL_MODES
        if digital:
            await self._ensure_decoder(mode, True)
        self.lo_freq = freq
        self.current_mode = mode
        self._pre.clear()
        self._apply_mode_bandwidth(mode)
        await self.device.tune(freq, mode)
        setter = getattr(self.device, "set_offset", None)
        if callable(setter) and self._offset_hz:
            setter(self._offset_hz)
        self.current_freq = int(round(freq + self._offset_hz))
        self.state = "listening"
        await self._emit_state()
        # Throw away IQ that piled up while nobody was reading the dongle;
        # otherwise the waterfall/audio gets flooded with stale frames.
        # Skip it during rapid consecutive retunes (dragging the panorama,
        # holding arrow keys): the stream was being read right until now, so
        # there is no backlog and draining would only add latency.
        now = time.monotonic()
        drain = getattr(self.device, "drain", None)
        if callable(drain) and now - self._listen_started_at > 0.25:
            try:
                result = drain()
                if inspect.isawaitable(result):
                    await result
            except Exception:  # noqa: BLE001
                pass
        self._listen_started_at = now

        errors = 0
        seq = 0
        last_emit = 0.0
        self._listen_active = True
        try:
            while self._manual == (freq, mode) and not self._stop.is_set():
                try:
                    chunk: AudioChunk = await self._read()
                    errors = 0
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    # Dead TCP stream / stalled rtl_tcp: close and reconnect right
                    # away instead of retrying a broken socket five times.
                    if isinstance(exc, (ConnectionError, OSError, asyncio.IncompleteReadError)):
                        raise
                    errors += 1
                    if errors > 5:
                        raise
                    await self.publish_json({"type": "warn", "message": f"read failed: {exc}"})
                    await asyncio.sleep(0.5)
                    continue

                if not chunk.pcm:
                    continue
                self.rssi = chunk.rssi
                if chunk.noise_db is not None and math.isfinite(chunk.noise_db):
                    # Real noise-density estimate from the dongle's FFT (does not
                    # chase a steady signal up to its own level).
                    noise = max(-130.0, min(-20.0, float(chunk.noise_db)))
                    if not self._floor_init:
                        self.noise_floor = noise
                        self._floor_init = True
                    else:
                        self.noise_floor = self.noise_floor * 0.88 + noise * 0.12
                    self.snr = max(0.0, chunk.rssi - self.noise_floor)
                else:
                    self._update_floor(chunk.rssi)
                    self.snr = chunk.rssi - self.noise_floor
                audio_id = (
                    self._manual_info.id
                    if self._manual_record and self._manual_info is not None
                    else "live"
                )
                await self.publish_audio(
                    {
                        "type": "audio",
                        "rec_id": audio_id,
                        "seq": seq,
                        "sr": config.AUDIO_SR,
                        "rssi": round(chunk.rssi, 1),
                    },
                    chunk.pcm,
                )
                await self._emit_spectrum(chunk)
                seq += 1

                if self._manual_record and self._manual_wav is not None:
                    self._manual_wav.write(chunk.pcm)
                    self._manual_bytes += len(chunk.pcm)
                    limit = (
                        self.profile.max_record_seconds or config.MAX_RECORD_SECONDS
                    ) * config.AUDIO_SR * 2
                    if self._manual_bytes >= limit:
                        await self.set_manual_record(False)

                now = time.time()
                if now - last_emit > 0.5:
                    last_emit = now
                    await self._emit_state()
        finally:
            self._listen_active = False
            if self._manual_record:
                self._manual_record = False
                with contextlib.suppress(Exception):
                    await self._close_manual_record()

    # -- helpers --------------------------------------------------------
    def _update_floor(self, rssi: float) -> None:
        if not self._floor_init:
            self.noise_floor = rssi
            self._floor_init = True
            return
        if rssi < self.noise_floor:
            self.noise_floor = self.noise_floor * 0.5 + rssi * 0.5
        elif rssi - self.noise_floor <= 3.0:
            # Only let the floor creep up when the level is close to the
            # floor (noise); a strong steady signal must not lift the floor
            # to itself and collapse the SNR to 0 dB.
            self.noise_floor += 0.02
        self.noise_floor = max(-130.0, min(-20.0, self.noise_floor))

    async def _emit_state(self) -> None:
        await self.publish_json({"type": "state", **self.snapshot()})

    async def _idle_waterfall(self) -> None:
        """Stream the panorama while scanning is paused (scanner Stop).

        Unlike _idle_keepalive (which only drains blocks), this keeps reading
        real spectrum frames so the waterfall continues to scroll with the
        receiver left on its current centre frequency.
        """
        self._set_scanning(False)
        last_state = 0.0
        while (
            not self._stop.is_set()
            and self._scan_paused
            and self._manual is None
        ):
            try:
                chunk = await asyncio.wait_for(self._read(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                raise
            if not chunk.spectrum and not chunk.pcm:
                continue
            await self._emit_spectrum(chunk)
            now = time.monotonic()
            if now - last_state >= 0.5:
                self.rssi = chunk.rssi
                await self._emit_state()
                last_state = now
            await asyncio.sleep(0)

    async def _idle_keepalive(self) -> None:
        """Consume and discard the IQ stream while nothing is tuned.

        Without this the dongle keeps pushing samples into the socket while
        the engine sleeps; when listening starts they are read as fast as
        possible and flood the client with stale frames (laggy waterfall).
        """
        self._set_scanning(False)
        skipper = getattr(self.device, "skip", None)
        if not callable(skipper):
            await asyncio.sleep(0.1)
            return
        deadline = time.monotonic() + 0.5
        consumed = False
        while time.monotonic() < deadline:
            if self._stop.is_set() or self._manual is not None or self._reload:
                break
            if self._build_plan():
                break
            try:
                if self._iq_recorders:
                    await asyncio.wait_for(self._read(), timeout=0.2)
                else:
                    await asyncio.wait_for(skipper(), timeout=0.2)
                consumed = True
            except asyncio.TimeoutError:
                break
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                break
        if not consumed:
            # Never return without yielding: the caller loops immediately.
            await asyncio.sleep(0.02)

    def _separate_listen_available(self) -> bool:
        checker = getattr(self.device, "listen_stream_separate", None)
        if not callable(checker):
            return False
        try:
            return bool(checker())
        except Exception:  # noqa: BLE001
            return False

    async def _forward_separate_listen(self) -> None:
        """Relay live VFO audio from the panorama receiver while another SDR scans."""
        reader = getattr(self.device, "listen_read", None)
        if not callable(reader):
            return
        seq = 0
        while not self._stop.is_set():
            try:
                chunk = await reader()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                await asyncio.sleep(0.05)
                continue
            if chunk is None:
                # Also yields when the separate-listen condition briefly
                # flips false inside listen_read(); otherwise this loop would
                # spin without ever returning to the event loop.
                await asyncio.sleep(0.01)
                continue
            if not chunk.pcm:
                await asyncio.sleep(0.005)
                continue
            await self.publish_audio(
                {
                    "type": "audio",
                    "rec_id": "live",
                    "seq": seq,
                    "sr": config.AUDIO_SR,
                    "rssi": round(chunk.rssi, 1),
                },
                chunk.pcm,
            )
            await asyncio.sleep(0)
            seq += 1

    def _separate_panorama_available(self) -> bool:
        checker = getattr(self.device, "spectrum_source_separate", None)
        if not callable(checker):
            return False
        try:
            return bool(checker())
        except Exception:  # noqa: BLE001
            return False

    def _panorama_interval(self) -> float:
        fps_text = str(getattr(self, "spectrum_fps", "30") or "30").strip().lower()
        if fps_text in ("", "auto"):
            return 0.066
        try:
            value = float(fps_text)
        except (TypeError, ValueError):
            return 0.066
        if value <= 0:
            return 0.066
        return max(0.02, min(0.25, 1.0 / value - 0.004))

    async def _publish_panorama_frame(self) -> bool:
        getter = getattr(self.device, "panorama_frame", None)
        if not callable(getter):
            return False
        frame = None
        with contextlib.suppress(Exception):
            frame = getter()
        if not frame or not frame.get("data"):
            return False
        self._last_pano_emit = time.monotonic()
        await self.publish_json(
            {
                "type": "spectrum",
                "freq": int(frame.get("freq") or 0),
                "tuned": int(frame.get("tuned") or frame.get("freq") or 0),
                "offset": float(frame.get("offset") or 0.0),
                "mode": str(frame.get("mode") or self.current_mode),
                "sr": round(float(frame.get("span_hz") or 0.0), 1),
                "bins": int(frame.get("bins") or 0),
                "lo": SPECTRUM_LO_DB,
                "hi": SPECTRUM_HI_DB,
                "squelch_db": round(float(self.profile.squelch_db), 1),
                "data": base64.b64encode(frame["data"]).decode("ascii"),
            }
        )
        return True

    async def _forward_separate_panorama(self) -> None:
        """Stream the panorama receiver at a steady FPS while another SDR scans.

        Previously panorama frames were only attached to scan-loop reads, so
        the waterfall stuttered with the scan step cadence (settle/measure
        waits).  This task keeps the spectrum smooth and independent of the
        frequency scanner.
        """
        next_at = time.monotonic()
        while not self._stop.is_set():
            try:
                await self._publish_panorama_frame()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                pass
            next_at += self._panorama_interval()
            delay = next_at - time.monotonic()
            if delay <= 0:
                next_at = time.monotonic()
                delay = 0.005
            await asyncio.sleep(delay)

    async def _emit_spectrum(self, chunk: AudioChunk) -> None:
        """Broadcast the RF panorama around the hardware centre frequency."""
        separate = False
        checker = getattr(self.device, "spectrum_source_separate", None)
        if callable(checker):
            with contextlib.suppress(Exception):
                separate = bool(checker())
        if separate:
            # A dedicated panorama receiver keeps producing frames while the
            # scanner tunes another dongle.  When the steady panorama task is
            # active it owns the stream; otherwise throttle fallback calls.
            if self._pano_loop_active:
                return
            now = time.monotonic()
            if now - self._last_pano_emit < self._panorama_interval():
                return
            await self._publish_panorama_frame()
            return
        if not chunk.spectrum or chunk.spectrum_bins <= 0:
            return
        # Throttle to the configured spectrum FPS (auto ~= 15): at high sample
        # rates chunks arrive every few ms and per-chunk panoramas flood the LAN.
        now = time.monotonic()
        if now - self._last_pano_emit < self._panorama_interval():
            return
        self._last_pano_emit = now
        await self.publish_json(
            {
                "type": "spectrum",
                "freq": self.lo_freq or self.current_freq,
                "tuned": self.current_freq,
                "offset": self._offset_hz,
                "mode": self.current_mode,
                "sr": round(float(chunk.spectrum_span_hz), 1),
                "bins": chunk.spectrum_bins,
                "lo": SPECTRUM_LO_DB,
                "hi": SPECTRUM_HI_DB,
                "squelch_db": round(float(self.profile.squelch_db), 1),
                "data": base64.b64encode(chunk.spectrum).decode("ascii"),
            }
        )

    @staticmethod
    def _path_for(started: datetime, rec_id: str, freq: int, name: str | None) -> Path:
        """Human readable file name: 2026-12-13_14-35-22_VHF-call.wav."""
        local = started.astimezone()
        stamp = local.strftime("%Y-%m-%d_%H-%M-%S")

        label = (name or "").strip()
        if label:
            label = re.sub(r"[^\w\-]+", "_", label, flags=re.UNICODE).strip("_")[:40]
        if not label:
            label = f"{freq / 1e6:.4f}MHz"

        folder = config.AUDIO_DIR / f"{local:%Y}" / f"{local:%m}" / f"{local:%d}"
        path = folder / f"{stamp}_{label}.wav"
        if path.exists():
            path = folder / f"{stamp}_{label}_{rec_id[:6]}.wav"
        return path
