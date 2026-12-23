# SPDX-License-Identifier: GPL-3.0-or-later
"""GStreamer playback helpers used by the Linux GTK client.

Kept free of GTK so they can be imported by the analysis panel and the main
window without circular imports.
"""
from __future__ import annotations

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst  # noqa: E402


class FilePlayer:
    """Play a WAV file through playbin with pause/seek/position and volume."""

    def __init__(self) -> None:
        self.playbin: Gst.Element | None = None
        self.volume = 1.0
        self.eos = False

    @property
    def playing(self) -> bool:
        return self.playbin is not None

    def play(self, path: str, start: float = 0.0) -> None:
        self.stop()
        playbin = Gst.ElementFactory.make("playbin", None)
        if playbin is None:
            raise RuntimeError("GStreamer playbin недоступний")
        playbin.set_property("uri", Gst.filename_to_uri(str(path)))
        try:
            playbin.set_property("volume", max(0.0, min(1.0, float(self.volume))))
        except Exception:  # noqa: BLE001
            pass
        self.playbin = playbin
        playbin.set_state(Gst.State.PLAYING)
        if start > 0.0:
            self.seek(start)
        self.eos = False

    def seek(self, seconds: float) -> None:
        if self.playbin is None:
            return
        try:
            self.playbin.seek_simple(
                Gst.Format.TIME,
                Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
                int(max(0.0, float(seconds)) * 1_000_000_000),
            )
        except Exception:  # noqa: BLE001
            pass

    def pause(self) -> None:
        if self.playbin is not None:
            self.playbin.set_state(Gst.State.PAUSED)

    def resume(self) -> None:
        if self.playbin is not None:
            self.playbin.set_state(Gst.State.PLAYING)

    def set_volume(self, value: float) -> None:
        self.volume = max(0.0, min(1.0, float(value)))
        if self.playbin is not None:
            try:
                self.playbin.set_property("volume", self.volume)
            except Exception:  # noqa: BLE001
                pass

    def poll_eos(self) -> bool:
        """Pop EOS/error messages; returns True once when playback finished."""
        if self.playbin is None:
            return False
        try:
            bus = self.playbin.get_bus()
            if bus is None:
                return False
            for message_type in (Gst.MessageType.EOS, Gst.MessageType.ERROR):
                while True:
                    message = bus.pop_filtered(message_type)
                    if message is None:
                        break
                    if message_type == Gst.MessageType.EOS:
                        self.eos = True
        except Exception:  # noqa: BLE001
            pass
        return self.eos

    def position(self) -> float | None:
        if self.playbin is None:
            return None
        self.poll_eos()
        try:
            result = self.playbin.query_position(Gst.Format.TIME)
            if isinstance(result, tuple):
                ok, value = result[0], result[1]
            else:
                ok, value = bool(result), 0
            if not ok or value is None or value < 0:
                return None
            return float(value) / 1_000_000_000.0
        except Exception:  # noqa: BLE001
            return None

    def stop(self) -> None:
        if self.playbin is not None:
            try:
                self.playbin.set_state(Gst.State.NULL)
            except Exception:  # noqa: BLE001
                pass
            self.playbin = None
        self.eos = False


class StreamPlayer:
    """appsrc -> autoaudiosink pipeline for PCM16 mono 16 kHz chunks."""

    SAMPLE_RATE = 16000

    def __init__(self) -> None:
        self.pipeline: Gst.Element | None = None
        self.appsrc: Gst.Element | None = None
        self.volume_element: Gst.Element | None = None
        self.volume = 1.0
        self.pts = 0

    def start(self) -> None:
        self.stop()
        self.pipeline = Gst.parse_launch(
            "appsrc name=src is-live=true format=time "
            "caps=audio/x-raw,format=S16LE,layout=interleaved,rate=16000,channels=1 ! "
            "audioconvert ! audioresample ! volume name=vol ! queue ! autoaudiosink"
        )
        self.appsrc = self.pipeline.get_by_name("src")
        self.volume_element = self.pipeline.get_by_name("vol")
        if self.volume_element is not None:
            try:
                self.volume_element.set_property("volume", self.volume)
            except Exception:  # noqa: BLE001
                pass
        self.pipeline.set_state(Gst.State.PLAYING)
        self.pts = 0

    def push(self, pcm: bytes) -> None:
        if self.pipeline is None or self.appsrc is None:
            self.start()
        if self.appsrc is None:
            return
        if not pcm:
            return
        buffer = Gst.Buffer.new_allocate(None, len(pcm), None)
        buffer.fill(0, pcm)
        buffer.pts = self.pts
        # PCM16LE mono at 16 kHz: 2 bytes per sample => 32000 bytes per second.
        buffer.duration = len(pcm) * (Gst.SECOND // (self.SAMPLE_RATE * 2))
        self.pts += buffer.duration
        try:
            self.appsrc.emit("push-buffer", buffer)
        except Exception:  # noqa: BLE001
            pass

    def set_volume(self, value: float) -> None:
        self.volume = max(0.0, min(1.0, float(value)))
        if self.volume_element is not None:
            try:
                self.volume_element.set_property("volume", self.volume)
            except Exception:  # noqa: BLE001
                pass

    def stop(self) -> None:
        if self.pipeline is not None:
            try:
                self.pipeline.set_state(Gst.State.NULL)
            except Exception:  # noqa: BLE001
                pass
        self.pipeline = None
        self.appsrc = None
        self.volume_element = None
        self.pts = 0


__all__ = ["FilePlayer", "StreamPlayer"]
