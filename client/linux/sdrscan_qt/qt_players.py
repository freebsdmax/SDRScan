# SPDX-License-Identifier: GPL-3.0-or-later
"""QtMultimedia playback helpers for the SDR Scan Qt analysis panel.

Drop-in replacement for the GTK client's GStreamer ``players.py``:

* :class:`FilePlayer`   -- WAV playback via ``QMediaPlayer`` (play/pause/seek/
  position/volume/EOS), used for local recordings and filtered previews.
* :class:`StreamPlayer` -- live PCM16 mono 16 kHz playback via ``QAudioSink``
  in push mode, used for IQ demodulation audio.

Nothing here imports GStreamer or PyGObject.  QtMultimedia is imported lazily so
the module can be imported (and the rest of the Analysis tab used) even when
the multimedia backend is missing; in that case ``play()`` / ``start()`` raise
``RuntimeError`` with a user-readable message.
"""
from __future__ import annotations

__all__ = ["FilePlayer", "StreamPlayer"]


def _load_multimedia():
    from PySide6.QtMultimedia import (
        QAudioFormat, QAudioOutput, QAudioSink, QMediaDevices, QMediaPlayer,
    )
    return QAudioFormat, QAudioOutput, QAudioSink, QMediaDevices, QMediaPlayer


def _clamp01(value: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    if v != v:  # NaN
        return 0.0
    return max(0.0, min(1.0, v))


class FilePlayer:
    """Play a WAV file through QMediaPlayer with pause/seek/position/volume."""

    def __init__(self) -> None:
        self._player = None
        self._output = None
        self.volume = 1.0
        self.eos = False
        self.error = ""
        self._pending_start: float | None = None
        self._ready = False
        self._source = ""

    @property
    def playing(self) -> bool:
        return self._player is not None and bool(self._source)

    # -- internals -------------------------------------------------------
    def _ensure(self) -> bool:
        if self._player is not None:
            return True
        try:
            _fmt, QAudioOutput, _sink, _dev, QMediaPlayer = _load_multimedia()
            from PySide6.QtCore import QUrl  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError("QtMultimedia недоступний") from exc
        try:
            output = QAudioOutput()
            output.setVolume(_clamp01(self.volume))
            player = QMediaPlayer()
            player.setAudioOutput(output)
            player.mediaStatusChanged.connect(self._on_media_status)
            player.errorOccurred.connect(self._on_error)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"QtMultimedia: {exc}") from exc
        self._output = output
        self._player = player
        return True

    def _apply_pending_start(self) -> None:
        if self._pending_start is None or self._player is None:
            return
        start = self._pending_start
        self._pending_start = None
        if start > 0.01:
            try:
                self._player.setPosition(int(round(start * 1000.0)))
            except Exception:  # noqa: BLE001
                pass

    def _on_media_status(self, status) -> None:
        try:
            from PySide6.QtMultimedia import QMediaPlayer
            S = QMediaPlayer.MediaStatus
        except Exception:  # noqa: BLE001
            return
        if not self._source:
            return
        if status in (S.LoadedMedia, S.BufferedMedia, S.BufferingMedia):
            self._apply_pending_start()
            if status in (S.LoadedMedia, S.BufferedMedia):
                self._ready = True
        elif status == S.EndOfMedia:
            self._ready = True
            self.eos = True
        elif status == S.InvalidMedia:
            self._ready = True
            self.eos = True
            self.error = "не вдалося відтворити файл"

    def _on_error(self, *_args) -> None:
        if not self._source:
            return
        try:
            message = str(self._player.errorString() or "") if self._player is not None else ""
        except Exception:  # noqa: BLE001
            message = ""
        # An error must never leave the UI waiting for EOS forever.
        self.error = message or "помилка відтворення"
        self._ready = True
        self.eos = True

    # -- public API (mirrors the GTK FilePlayer) -------------------------
    def play(self, path: str, start: float = 0.0) -> None:
        self.stop()
        self._ensure()
        from PySide6.QtCore import QUrl
        self._source = str(path)
        self._pending_start = max(0.0, float(start))
        self._ready = False
        self.eos = False
        self.error = ""
        try:
            self._output.setVolume(_clamp01(self.volume))
        except Exception:  # noqa: BLE001
            pass
        self._player.setSource(QUrl.fromLocalFile(self._source))
        self._player.play()

    def seek(self, seconds: float) -> None:
        if self._player is None:
            return
        target = max(0.0, float(seconds))
        if not self._ready:
            self._pending_start = target
            return
        try:
            if self.eos:
                self.eos = False
                self._player.setPosition(int(round(target * 1000.0)))
                self._player.play()
            else:
                self._player.setPosition(int(round(target * 1000.0)))
        except Exception:  # noqa: BLE001
            pass

    def pause(self) -> None:
        if self._player is not None:
            try:
                self._player.pause()
            except Exception:  # noqa: BLE001
                pass

    def resume(self) -> None:
        if self._player is not None:
            try:
                self._player.play()
            except Exception:  # noqa: BLE001
                pass

    def set_volume(self, value: float) -> None:
        self.volume = _clamp01(value)
        if self._output is not None:
            try:
                self._output.setVolume(self.volume)
            except Exception:  # noqa: BLE001
                pass

    def poll_eos(self) -> bool:
        return bool(self.eos)

    def position(self) -> float | None:
        if self._player is None or not self._ready:
            return None
        try:
            return max(0.0, float(self._player.position()) / 1000.0)
        except Exception:  # noqa: BLE001
            return None

    def stop(self) -> None:
        self._source = ""
        self._pending_start = None
        self._ready = False
        self.error = ""
        if self._player is not None:
            try:
                from PySide6.QtCore import QUrl
                self._player.stop()
                self._player.setSource(QUrl())
            except Exception:  # noqa: BLE001
                pass
        self.eos = False

    def shutdown(self) -> None:
        self.stop()


class StreamPlayer:
    """PCM16 mono 16 kHz live playback through QAudioSink (push mode)."""

    SAMPLE_RATE = 16000
    BUFFER_BYTES = 64000      # ~2 s cushion, same idea as the GTK appsrc queue
    MAX_PENDING = 96000       # extra backlog kept in Python (~3 s)

    def __init__(self) -> None:
        self._sink = None
        self._io = None
        self._timer = None
        self._pending = bytearray()
        self.volume = 1.0

    @property
    def active(self) -> bool:
        return self._sink is not None

    def start(self) -> None:
        self.stop()
        try:
            QAudioFormat, _out, QAudioSink, QMediaDevices, _player = _load_multimedia()
            from PySide6.QtCore import QTimer
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError("QtMultimedia недоступний") from exc
        fmt = QAudioFormat()
        fmt.setSampleRate(self.SAMPLE_RATE)
        fmt.setChannelCount(1)
        fmt.setSampleFormat(QAudioFormat.SampleFormat.Int16)
        try:
            device = QMediaDevices.defaultAudioOutput()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"Аудіовихід: {exc}") from exc
        if device is None or device.isNull():
            raise RuntimeError("Немає доступного аудіовиходу")
        try:
            sink = QAudioSink(device, fmt)
            sink.setBufferSize(self.BUFFER_BYTES)
            sink.setVolume(_clamp01(self.volume))
            io = sink.start()
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"Аудіовихід: {exc}") from exc
        if io is None:
            try:
                sink.stop()
            except Exception:  # noqa: BLE001
                pass
            raise RuntimeError("Не вдалося відкрити аудіовихід")
        self._sink = sink
        self._io = io
        self._pending = bytearray()
        timer = QTimer()
        timer.setInterval(20)
        timer.timeout.connect(self._flush)
        timer.start()
        self._timer = timer

    def push(self, pcm: bytes) -> None:
        if not pcm or self._sink is None:
            return
        self._pending.extend(pcm)
        if len(self._pending) > self.MAX_PENDING:
            del self._pending[: len(self._pending) - self.MAX_PENDING]
        self._flush()

    def _flush(self) -> None:
        sink = self._sink
        io = self._io
        if sink is None or io is None or not self._pending:
            return
        try:
            free = int(sink.bytesFree())
            if free <= 0:
                return
            n = min(free, len(self._pending))
            chunk = bytes(self._pending[:n])
            del self._pending[:n]
            written = io.write(chunk)
            if written is None or written < 0:
                return
            written = int(written)
            if written == 0:
                self._pending[:0] = chunk
            elif written < n:
                self._pending[:0] = chunk[written:]
        except Exception:  # noqa: BLE001
            pass

    def set_volume(self, value: float) -> None:
        self.volume = _clamp01(value)
        if self._sink is not None:
            try:
                self._sink.setVolume(self.volume)
            except Exception:  # noqa: BLE001
                pass

    def stop(self) -> None:
        timer = self._timer
        self._timer = None
        if timer is not None:
            try:
                timer.stop()
                timer.deleteLater()
            except Exception:  # noqa: BLE001
                pass
        sink = self._sink
        self._sink = None
        self._io = None
        self._pending = bytearray()
        if sink is not None:
            try:
                sink.stop()
                sink.deleteLater()
            except Exception:  # noqa: BLE001
                pass

    def shutdown(self) -> None:
        self.stop()
