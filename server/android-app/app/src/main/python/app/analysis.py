# SPDX-License-Identifier: GPL-3.0-or-later
"""Signal classification for the scanner: voice/tonе vs noise.

The demodulated audio is 16-bit mono PCM at 16 kHz.  White noise has a flat
spectrum, speech and music have formants/harmonics, and CW (Morse) is a narrow
tone.  Spectral flatness plus tonality separate these cases well enough for a
scanner gate without a neural network.
"""
from __future__ import annotations

import numpy as np

SILENCE_RMS = 45.0
# Band-limited demodulated noise often has flatness ~0.4-0.5; keep voice
# below it so static does not open the squelch (and does not keep a recording
# alive).  Morse/CW carriers are narrow tones, so accept a lower peak ratio
# than before to catch keyed tones with pauses.
NOISE_FLATNESS = 0.42
VOICE_TONALITY = 0.15
TONE_FLATNESS = 0.25
TONE_RATIO = 0.18


def features(pcm: bytes, max_samples: int = 4096) -> tuple[float, float, float, float]:
    """Return (rms, spectral_flatness, tonality, zero_crossing_rate)."""
    if len(pcm) < 512:
        return 0.0, 1.0, 0.0, 1.0

    audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    if audio.size > max_samples:
        audio = audio[:max_samples]
    audio = audio - float(np.mean(audio))
    rms = float(np.sqrt(np.mean(audio * audio)))
    if rms < 1.0:
        return rms, 1.0, 0.0, 1.0

    signs = audio[:-1] * audio[1:]
    zcr = float(np.mean(signs < 0.0))

    window = np.hanning(audio.size)
    spectrum = np.abs(np.fft.rfft(audio * window)) + 1e-9
    power = spectrum * spectrum
    # Drop DC and the lowest bins: they are dominated by the demodulator, not
    # by the signal we want to classify.
    power = power[2:]
    total = float(np.sum(power))
    mean = float(np.mean(power))
    if mean <= 0.0 or total <= 0.0:
        return rms, 1.0, 0.0, zcr

    flatness = float(np.exp(np.mean(np.log(power))) / mean)
    tonality = float(np.max(power) / total)
    return rms, flatness, tonality, zcr


def classify(pcm: bytes) -> str:
    """Return one of: silence, noise, tone, voice."""
    rms, flatness, tonality, _zcr = features(pcm)
    if rms < SILENCE_RMS:
        return "silence"
    if tonality >= TONE_RATIO and flatness <= TONE_FLATNESS:
        return "tone"
    if flatness >= NOISE_FLATNESS or tonality < VOICE_TONALITY:
        # Band-limited static can have low flatness but no dominant
        # harmonic peak; it must not be treated as voice.
        return "noise"
    return "voice"


def is_signal(kind: str) -> bool:
    return kind in ("voice", "tone")
