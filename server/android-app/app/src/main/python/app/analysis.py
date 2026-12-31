# SPDX-License-Identifier: GPL-3.0-or-later
"""Signal classification for the scanner: voice/tone vs noise/static.

The demodulated audio is 16-bit mono PCM (16 kHz for Fobos / streaming
SDRs).  Empty channels do not stay quiet: FM demodulation turns receiver
noise into loud static, and the receiver clock/LO offset adds a steady,
very narrow audio whistle (measured at ~6.49 ppm of the channel frequency,
e.g. 616 Hz on 94.4 MHz).  That "static + steady tone" used to pass the old
per-window tonality rule and was recorded for the whole max duration.

Two robust properties separate the cases:

* a real ``tone`` (CW carrier, beacon, test tone) is practically a pure
  sine: almost all of its power sits in one narrow spectral peak and its
  spectral flatness is tiny.  Static plus a receiver spur is nowhere near
  that pure unless the spur itself dominates completely.
* ``voice``/music/keyed CW are *modulated*: over a few hundred ms their
  loudness swings by several dB from syllable to syllable (3-10 Hz), while
  static plus a spur is stationary or fades slowly.  The gate therefore
  looks at the standard deviation and frame-to-frame jitter of 20 ms
  loudness frames over the last ~0.4-0.5 s, not just one 100 ms spectrum.

A block is accepted only when one of these holds; ``noise`` and ``silence``
never open or keep a recording.
"""
from __future__ import annotations

import math
from collections import deque

import numpy as np

SILENCE_RMS = 45.0
# Kept for callers/tests that import the old constants.
NOISE_FLATNESS = 0.42
VOICE_TONALITY = 0.15
TONE_RATIO = 0.94
# A "tone" must be an essentially pure sine: at least 94 % of the (DC-free)
# power inside +-4 FFT bins of the strongest peak and a very low flatness.
# WFM static + clock spur stays at <= 0.92 / >= 0.029 and is rejected; a
# clean sine at >= 15 dB audio SNR scores >= 0.97 / <= 0.019.
TONE_FLATNESS = 0.025
TONE_PURITY = TONE_RATIO
TONE_PEAK_BINS = 4
# Envelope-modulation gate (speech/music/CW keying).
ENV_FRAME_MS = 20
ENV_WINDOW_MS = 500
# Frames used for the modulation statistics: 16 frames = 320 ms keeps the
# gate responsive while rejecting slow spur fades that fooled longer windows.
ENV_STAT_FRAMES = 16
ENV_MIN_FRAMES = 8
ENV_STD_DB = 3.2
ENV_JITTER_DB = 1.8
ENV_ACTIVE_DB = -60.0
# A single loudness jump (open-carrier hiss -> strong static burst, or the
# reverse) produces the same std/jitter as syllabic modulation for up to one
# window period.  Windows containing such a step are split at it and only the
# side that actually keeps modulating is considered voice.
VOICE_STEP_DB = 6.0
# Loudness modulation alone is not enough: random/periodic static bursts and
# buzz (e.g. wideband FM noise at moderate level, digital interference) swing
# by several dB too.  Real speech/music additionally has (a) a non-flat
# spectrum with formants/harmonics and (b) modulation concentrated at the
# syllable rate (2-8.5 Hz), not at slow fading or buzzing.
VOICE_MAX_FLATNESS = 0.40
VOICE_MOD_FRAMES = 16
VOICE_MOD_RATE_LO = 2.0
VOICE_MOD_RATE_HI = 8.5
VOICE_MIN_MOD_SHARE = 0.40
WEAK_MIN_MOD_SHARE = 0.40
# Heavily processed FM broadcast music is dynamically flat (loudness std
# ~1-2 dB, jitter ~0.6-1.5 dB, below the speech thresholds) yet strongly
# harmonic and rhythmically modulated.  Sustained tonal content with that
# rhythm counts as music/voice too; static/buzzing interference has a flat
# spectrum (flatness > 0.2) and remains rejected.
VOICE_HARMONIC_MAX_FLATNESS = 0.10
# 1.0 dB let band-limited WFM static/hiss on HackRF pass the "processed
# music" rule in short bursts (false voice -> noise recordings).  Real
# compressed music sits around 1.4-2 dB, strong voice/music 3-6 dB, while
# hiss is ~1.2-1.3 dB; the candidate check also requires a sustained share.
VOICE_HARMONIC_MIN_STD_DB = 1.3
VOICE_HARMONIC_MIN_JITTER_DB = 0.6
VOICE_HARMONIC_MIN_MOD_SHARE = 0.35
# Music has distinct harmonic/formant lines (the strongest FFT line holds a
# noticeable share); shaped noise modulated like speech has no such line.
# If one narrow line dominates (> ~45 %), it is a whistle/carrier/overload
# product rather than music and must stay rejected (e.g. the 98.425 MHz
# adjacent-channel whistle that used to be recorded).
VOICE_HARMONIC_MIN_PEAK_SHARE = 0.14
VOICE_HARMONIC_MAX_PEAK_SHARE = 0.45
# Faint-voice detector ("voice in loud static"): speech formants in
# 300-3600 Hz rise and fall together across sub-bands at the syllable rate,
# while static/band noise fluctuates independently in every sub-band.  A
# fading receiver spur also modulates several bands at once (its harmonics /
# FM capture), so windows dominated by one narrow line (peak_fraction above
# COMD_MAX_PEAK_SHARE) are excluded from this rule.
COMD_BANDS_HZ = (
    (300, 450), (450, 650), (650, 900), (900, 1250),
    (1250, 1700), (1700, 2300), (2300, 3000), (3000, 3600),
)
COMD_WINDOW_FRAMES = 38        # ~0.76 s of 20 ms frames
COMD_MIN_CORR = 0.10           # mean pairwise band-envelope correlation
COMD_MIN_PAIR_SHARE = 0.50     # share of band pairs with corr >= 0.15
COMD_PAIR_CORR = 0.15
COMD_MIN_STD_DB = 1.2          # mean residual envelope std per sub-band
COMD_MAX_PEAK_SHARE = 0.30     # reject tone/spur-dominated windows
COMD_PEAK_LO_HZ = 100.0
COMD_PEAK_HI_HZ = 6000.0
COMD_PEAK_HALF_BINS = 2


# ---------------------------------------------------------------------------
# User-configurable recording filter ("Фільтр запису…" in the client).
# The values live in config.json ("record_filter", "record_filter_presets")
# and are read live by every AudioWindow.  Defaults reproduce the tuned
# behaviour described above.
# ---------------------------------------------------------------------------
RECORD_FILTER_DEFAULTS: dict = {
    "voice_enabled": True,
    "voice_std_db": ENV_STD_DB,
    "voice_jitter_db": ENV_JITTER_DB,
    "voice_window_ms": float(ENV_STAT_FRAMES * ENV_FRAME_MS),
    "weak_enabled": True,
    "weak_min_corr": COMD_MIN_CORR,
    "weak_min_share": COMD_MIN_PAIR_SHARE,
    "weak_window_ms": float(COMD_WINDOW_FRAMES * ENV_FRAME_MS),
    "weak_max_peak": COMD_MAX_PEAK_SHARE,
    "weak_min_std_db": COMD_MIN_STD_DB,
    "weak_wait_ms": 1300.0,
    "weak_min_level_dbfs": 0.0,        # < 0 enables the "too quiet" limit
    "tone_enabled": True,
    "tone_purity": TONE_PURITY,
    "tone_flatness": TONE_FLATNESS,
    "confirm_percent": 33,             # share of blocks needed to confirm
    "trim_lead": True,                 # cut leading silence from confirmed clips
    "auto_weak": True,                 # SNR/mode-aware relaxation (weak <= 14 dB)
}
_RECORD_FILTER_BOOLS = (
    "voice_enabled", "weak_enabled", "tone_enabled", "trim_lead", "auto_weak",
)
_RECORD_FILTER_RANGES: dict[str, tuple[float, float]] = {
    "voice_std_db": (0.5, 12.0),
    "voice_jitter_db": (0.2, 10.0),
    "voice_window_ms": (100.0, 1500.0),
    "weak_min_corr": (0.0, 0.95),
    "weak_min_share": (0.0, 1.0),
    "weak_window_ms": (300.0, 2000.0),
    "weak_max_peak": (0.02, 1.0),
    "weak_min_std_db": (0.0, 8.0),
    "weak_wait_ms": (300.0, 5000.0),
    "weak_min_level_dbfs": (-80.0, 0.0),
    "tone_purity": (0.50, 0.999),
    "tone_flatness": (0.001, 0.30),
    "confirm_percent": (10, 90),
}


def _filter_bool(raw, default: bool) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    text = str(raw).strip().lower()
    if text in ("1", "true", "yes", "on", "так"):
        return True
    if text in ("0", "false", "no", "off", "ні"):
        return False
    return default


def normalize_record_filter(data: object, base: dict | None = None) -> dict:
    """Merge ``data`` over ``base`` (defaults) and clamp every value."""
    source = base if isinstance(base, dict) else RECORD_FILTER_DEFAULTS
    out: dict = {}
    for key, default in RECORD_FILTER_DEFAULTS.items():
        out[key] = source.get(key, default) if isinstance(source, dict) else default
    if isinstance(data, dict):
        for key in RECORD_FILTER_DEFAULTS:
            if key in data and data[key] is not None:
                out[key] = data[key]
    for key in _RECORD_FILTER_BOOLS:
        out[key] = _filter_bool(out.get(key), bool(RECORD_FILTER_DEFAULTS[key]))
    for key, (lo, hi) in _RECORD_FILTER_RANGES.items():
        raw = out.get(key)
        try:
            value = float(raw) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else float(str(raw).replace(",", "."))
        except (TypeError, ValueError):
            value = float(RECORD_FILTER_DEFAULTS[key])
        if not math.isfinite(value):
            value = float(RECORD_FILTER_DEFAULTS[key])
        out[key] = max(float(lo), min(float(hi), value))
    out["confirm_percent"] = int(round(out["confirm_percent"]))
    return out


def effective_record_filter(base: dict, mode: str, snr_db: float) -> dict:
    """Return a copy of the record filter relaxed for weak narrow-band voice.

    This only relaxes filters that already enable the weak-voice detector and
    voice detection (so the "strict" preset stays strict).  WFM/music and
    strong signals (>14 dB) keep the configured thresholds unchanged.
    """
    if not isinstance(base, dict) or not base.get("weak_enabled", True):
        return base
    if not base.get("auto_weak", True):
        return base
    if not base.get("voice_enabled", True):
        return base
    if str(mode or "").strip().lower() not in ("am", "nfm", "usb", "lsb"):
        return base
    try:
        snr = float(snr_db)
    except (TypeError, ValueError):
        return base
    if not math.isfinite(snr) or snr >= 14.0:
        return base
    out = dict(base)
    out["voice_std_db"] = min(
        float(out.get("voice_std_db", ENV_STD_DB)), 2.2
    )
    out["voice_jitter_db"] = min(
        float(out.get("voice_jitter_db", ENV_JITTER_DB)), 1.2
    )
    out["weak_min_corr"] = min(
        float(out.get("weak_min_corr", COMD_MIN_CORR)), 0.06
    )
    out["weak_min_share"] = min(
        float(out.get("weak_min_share", COMD_MIN_PAIR_SHARE)), 0.30
    )
    out["weak_min_std_db"] = min(
        float(out.get("weak_min_std_db", COMD_MIN_STD_DB)), 0.8
    )
    return out


def builtin_record_filters() -> dict[str, dict]:
    """Shipped presets; clients show localised labels for these keys."""
    return {
        "weak_am": normalize_record_filter({
            "confirm_percent": 15,
            "voice_std_db": 2.2,
            "voice_jitter_db": 1.2,
            "weak_min_corr": 0.06,
            "weak_min_share": 0.30,
            "weak_min_std_db": 0.8,
            "weak_wait_ms": 1800.0,
            "tone_enabled": True,
        }),
        "sensitive": normalize_record_filter({
            "voice_std_db": 2.8,
            "voice_jitter_db": 1.5,
            "weak_min_corr": 0.08,
            "weak_min_share": 0.42,
            "weak_min_std_db": 1.1,
            "weak_wait_ms": 1600.0,
            "confirm_percent": 30,
        }),
        "balanced": normalize_record_filter({}),
        "strict": normalize_record_filter({
            "weak_enabled": False,
            "voice_std_db": 3.6,
            "voice_jitter_db": 2.0,
            "tone_purity": 0.95,
            "tone_flatness": 0.02,
        }),
    }


def record_filter_share(params: dict) -> float:
    """Confirm share as a fraction (e.g. 0.33 for the default 33 %)."""
    return float(params.get("confirm_percent", 33)) / 100.0


_HANN_CACHE: dict[int, np.ndarray] = {}


def _hann(n: int) -> np.ndarray:
    window = _HANN_CACHE.get(n)
    if window is None:
        window = np.hanning(n).astype(np.float32)
        if len(_HANN_CACHE) > 64:
            _HANN_CACHE.clear()
        _HANN_CACHE[n] = window
    return window


def _features_full(
    pcm: bytes, max_samples: int = 0
) -> tuple[float, float, float, float, float]:
    """Return (rms, spectral_flatness, tonality, zcr, peak_fraction).

    ``peak_fraction`` is the share of power inside +-TONE_PEAK_BINS FFT bins
    of the strongest spectral line; the Hann main lobe of a pure sine fits
    there, so a clean tone scores ~1 while noise/spur mixtures score low.
    """
    if len(pcm) < 128:
        return 0.0, 1.0, 0.0, 1.0, 0.0

    usable = len(pcm) - (len(pcm) & 1)
    audio = np.frombuffer(pcm[:usable], dtype=np.int16).astype(np.float32)
    if max_samples and audio.size > max_samples:
        audio = audio[:max_samples]
    audio = audio - float(np.mean(audio))
    rms = float(np.sqrt(np.mean(audio * audio)))
    if rms < 1.0:
        return rms, 1.0, 0.0, 1.0, 0.0

    signs = audio[:-1] * audio[1:]
    zcr = float(np.mean(signs < 0.0))

    window = _hann(audio.size)
    spectrum = np.fft.rfft(audio * window)
    # Drop DC and the lowest bins: they are dominated by the demodulator, not
    # by the signal we want to classify.
    power = (spectrum.real * spectrum.real + spectrum.imag * spectrum.imag)[2:]
    total = float(np.sum(power))
    mean = float(np.mean(power)) if power.size else 0.0
    if mean <= 0.0 or total <= 0.0:
        return rms, 1.0, 0.0, zcr, 0.0

    flatness = float(np.exp(np.mean(np.log(power + 1e-12))) / mean)
    peak = int(np.argmax(power))
    tonality = float(power[peak] / total)
    lo = max(0, peak - TONE_PEAK_BINS)
    hi = min(power.size, peak + TONE_PEAK_BINS + 1)
    peak_fraction = float(np.sum(power[lo:hi]) / total)
    return rms, flatness, tonality, zcr, peak_fraction


def features(pcm: bytes, max_samples: int = 4096) -> tuple[float, float, float, float]:
    """Return (rms, spectral_flatness, tonality, zero_crossing_rate)."""
    rms, flatness, tonality, zcr, _pf = _features_full(pcm, max_samples)
    return rms, flatness, tonality, zcr


def peak_fraction(pcm: bytes, max_samples: int = 4096) -> float:
    """Share of power in the strongest spectral peak (+-TONE_PEAK_BINS)."""
    return _features_full(pcm, max_samples)[4]


def classify(pcm: bytes) -> str:
    """Classify one short PCM window as silence / noise / tone / voice.

    This single-window view has no loudness history, so "voice" here only
    means a voice-like, non-carrier spectrum.  The scanner uses
    :class:`AudioWindow`, which also requires real envelope modulation and
    therefore rejects stationary static even when it carries a spur.
    """
    rms, flatness, tonality, _zcr, pf = _features_full(pcm, 0)
    if rms < SILENCE_RMS:
        return "silence"
    if pf >= TONE_PURITY and flatness <= TONE_FLATNESS:
        return "tone"
    if (
        flatness < NOISE_FLATNESS
        and tonality >= VOICE_TONALITY
        and pf < 0.6
    ):
        return "voice"
    return "noise"


def is_signal(kind: str) -> bool:
    return kind in ("voice", "tone")


class AudioWindow:
    """Streaming signal gate over short (Fobos-sized) audio blocks.

    Two sliding views of the stream are kept:

    * the last ~100 ms of PCM -> spectral check whether the window is an
      almost pure tone (single narrow line, tiny flatness);
    * the last ~320 ms of 20 ms frame loudness (dBFS) -> modulation depth
      (standard deviation) and frame-to-frame jitter.

    ``push`` returns:

    * ``"silence"`` until the first 100 ms window is filled and for quiet
      audio;
    * ``"tone"`` for a nearly pure carrier / test tone;
    * ``"voice"`` when the loudness is genuinely modulated (speech, music,
      keyed CW) **or** when sub-band envelopes co-modulate like speech even
      under loud static (faint voice in noise); the latter needs ~0.76 s of
      audio and is skipped for windows dominated by a single narrow line;
    * ``"noise"`` otherwise - this includes loud static and static plus a
      steady receiver spur, which is the case that must never be recorded.
    """

    def __init__(
        self,
        window_ms: int = 100,
        sample_rate: int = 16_000,
        env_window_ms: int = ENV_WINDOW_MS,
        filter_params: dict | None = None,
        filter_getter=None,
    ) -> None:
        sr = max(4_000, int(sample_rate or 16_000))
        self._target = max(256, int(sr * window_ms / 1000.0) * 2)
        self._env_frame = max(128, int(sr * ENV_FRAME_MS / 1000.0) * 2)
        # Voice window is configurable up to 1.5 s and the weak-voice window
        # up to 2 s; keep enough history for both.
        self._env_maxlen = max(105, int(round(env_window_ms / ENV_FRAME_MS)))
        self._filter = normalize_record_filter(filter_params or {})
        self._filter_getter = filter_getter
        self._env: deque[float] = deque(maxlen=self._env_maxlen)
        self._env_acc = bytearray()
        self._buf = bytearray()
        self._kind = "silence"
        self._env_std: float | None = None
        self._env_jitter: float | None = None
        self._voice_mod_share: float | None = None
        self.ready = False
        # Re-evaluate the spectral/co-modulation rules every ~45 ms of new
        # audio instead of on every 13 ms block: the 100 ms window and the
        # 0.76 s co-modulation window do not change that fast, and this keeps
        # 10 wideband channels cheap on the CPU.
        self._eval_step = max(1, int(sr * 0.045) * 2)
        self._since_eval = 0
        self._evaluated = False
        # Co-modulation analysis: one 20 ms frame -> power in COMD_BANDS_HZ.
        frame_samples = self._env_frame // 2
        self._frame_win = _hann(frame_samples)
        freqs = np.fft.rfftfreq(frame_samples, 1.0 / sr)
        self._band_bins: list[tuple[int, int]] = []
        for lo_hz, hi_hz in COMD_BANDS_HZ:
            lo = int(np.searchsorted(freqs, lo_hz))
            hi = int(np.searchsorted(freqs, hi_hz))
            hi = max(hi, lo + 1)
            self._band_bins.append((lo, hi))
        self._peak_lo = int(np.searchsorted(freqs, COMD_PEAK_LO_HZ))
        self._peak_hi = max(self._peak_lo + 1, int(np.searchsorted(freqs, COMD_PEAK_HI_HZ)))
        # Weak window is configurable up to 2 s (100 frames) + margin.
        self._band_db: deque[tuple[float, ...]] = deque(maxlen=105)
        self._band_pf: deque[float] = deque(maxlen=105)
        self._comod_corr: float | None = None
        self._comod_share: float | None = None

    def set_filter(self, filter_params: object | None = None, *, filter_getter=None) -> None:
        """Replace the recording-filter values (or the live getter)."""
        if filter_params is not None:
            self._filter = normalize_record_filter(filter_params)
        if filter_getter is not None:
            self._filter_getter = filter_getter

    def _p(self) -> dict:
        getter = self._filter_getter
        if getter is not None:
            try:
                data = getter()
                if isinstance(data, dict):
                    return data
            except Exception:  # noqa: BLE001
                pass
        return self._filter

    def reset(self) -> None:
        self._env.clear()
        self._env_acc.clear()
        self._buf.clear()
        self._band_db.clear()
        self._band_pf.clear()
        self._kind = "silence"
        self._env_std = None
        self._env_jitter = None
        self._voice_mod_share = None
        self._comod_corr = None
        self._comod_share = None
        self._since_eval = 0
        self._evaluated = False
        self.ready = False

    @property
    def kind(self) -> str:
        return self._kind if self.ready else "silence"

    @property
    def env_std(self) -> float | None:
        """Standard deviation (dB) of the recent 20 ms loudness frames."""
        return self._env_std

    @property
    def env_jitter(self) -> float | None:
        """Frame-to-frame loudness jitter (dB) of the recent 20 ms frames."""
        return self._env_jitter

    @property
    def voice_mod_share(self) -> float | None:
        """Share of envelope modulation energy at the syllable rate (2-8.5 Hz)."""
        return self._voice_mod_share

    @property
    def comod_corr(self) -> float | None:
        """Mean cross-band envelope correlation of the latest co-mod window."""
        return self._comod_corr

    @property
    def comod_share(self) -> float | None:
        """Share of band pairs co-modulating in the latest co-mod window."""
        return self._comod_share

    def _push_envelope(self, pcm: bytes) -> None:
        self._env_acc.extend(pcm)
        frame = self._env_frame
        while len(self._env_acc) >= frame:
            raw = bytes(self._env_acc[:frame])
            del self._env_acc[:frame]
            samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
            rms = float(np.sqrt(np.mean(samples * samples)))
            if rms < 1.0:
                continue
            db = 20.0 * math.log10(rms / 32768.0)
            if db < ENV_ACTIVE_DB:
                # Digital-silence gaps are not part of the loudness envelope;
                # counting them would turn a step from silence to steady
                # static into fake "modulation".
                continue
            self._env.append(db)
            spectrum = np.fft.rfft(samples * self._frame_win)
            power = spectrum.real * spectrum.real + spectrum.imag * spectrum.imag
            self._band_db.append(tuple(
                float(10.0 * math.log10(float(power[lo:hi].sum()) + 1e-9))
                for lo, hi in self._band_bins
            ))
            band = power[self._peak_lo:self._peak_hi]
            total = float(band.sum()) + 1e-20
            peak = int(np.argmax(band))
            lo = max(0, peak - COMD_PEAK_HALF_BINS)
            hi = min(band.size, peak + COMD_PEAK_HALF_BINS + 1)
            self._band_pf.append(float(band[lo:hi].sum() / total))

    def _weak_voice(self, params: dict, rms: float) -> bool:
        """Speech-like cross-band co-modulation under loud static."""
        self._comod_corr = None
        self._comod_share = None
        min_level = float(params.get("weak_min_level_dbfs", 0.0))
        if min_level < 0.0:
            level_db = 20.0 * math.log10(rms / 32768.0) if rms > 0.0 else -120.0
            if level_db < min_level:
                return False
        n = max(10, int(round(float(params.get("weak_window_ms", 760.0)) / ENV_FRAME_MS)))
        if len(self._band_db) < n:
            return False
        # A level step inside the observation window (quiet carrier -> loud
        # static / noise) makes every sub-band jump together and yields a
        # near-perfect false co-modulation.  Real faint speech in steady static
        # changes smoothly from frame to frame, so exclude step windows.
        if len(self._env) >= 2:
            recent_env = np.fromiter(
                tuple(self._env)[-n:], dtype=np.float64,
                count=min(n, len(self._env)),
            )
            if recent_env.size >= 2 and float(
                np.max(np.abs(np.diff(recent_env)))
            ) > VOICE_STEP_DB:
                return False
        # Faint speech under static still co-modulates at the syllable rate;
        # slow fading static (below ~2 Hz) is excluded without rejecting real
        # voice in noise.
        weak_mod = self._envelope_mod_share(n)
        if weak_mod is None or weak_mod < WEAK_MIN_MOD_SHARE:
            return False
        pf_tail = np.fromiter(tuple(self._band_pf)[-n:], dtype=np.float64, count=n)
        if float(np.median(pf_tail)) >= float(
            params.get("weak_max_peak", COMD_MAX_PEAK_SHARE)
        ):
            # Dominated by one narrow line (tone / receiver spur whose fades
            # and harmonics fake co-modulation) - not a faint voice window.
            return False
        x = np.asarray(tuple(self._band_db)[-n:], dtype=np.float64)
        t = np.arange(n, dtype=np.float64)
        t -= t.mean()
        slope = (t @ x) / float(t @ t)
        resid = x - np.outer(t, slope)
        resid -= resid.mean(axis=0)
        sd = resid.std(axis=0)
        if float(sd.mean()) < float(params.get("weak_min_std_db", COMD_MIN_STD_DB)):
            return False
        norm = resid / (sd + 1e-9)
        corr = (norm.T @ norm) / float(n)
        off = corr[np.triu_indices(corr.shape[0], 1)]
        self._comod_corr = float(off.mean())
        self._comod_share = float(np.mean(off >= COMD_PAIR_CORR))
        return (
            self._comod_corr >= float(params.get("weak_min_corr", COMD_MIN_CORR))
            and self._comod_share >= float(params.get("weak_min_share", COMD_MIN_PAIR_SHARE))
        )

    def _envelope_mod_share(self, frames: int = VOICE_MOD_FRAMES) -> float | None:
        """Syllable-rate share (2-8.5 Hz) of the detrended loudness envelope."""
        if frames < 6 or len(self._env) < frames:
            return None
        values = np.fromiter(
            tuple(self._env)[-frames:], dtype=np.float64, count=frames
        )
        t = np.arange(frames, dtype=np.float64)
        values = values - np.polyval(np.polyfit(t, values, 1), t)
        spectrum = np.fft.rfft(values * np.hanning(frames))
        power = spectrum.real * spectrum.real + spectrum.imag * spectrum.imag
        freqs = np.fft.rfftfreq(frames, ENV_FRAME_MS / 1000.0)
        span = (freqs >= 1.2) & (freqs <= 20.0)
        syllable = (freqs >= VOICE_MOD_RATE_LO) & (freqs <= VOICE_MOD_RATE_HI)
        total = float(power[span].sum())
        if total <= 1e-12:
            return 0.0
        return float(power[syllable].sum()) / total

    def _evaluate(self) -> str:
        params = self._p()
        rms, flatness, _tonality, _zcr, pf = _features_full(bytes(self._buf), 0)
        wframes = max(
            ENV_MIN_FRAMES,
            int(round(float(params.get("voice_window_ms", 320.0)) / ENV_FRAME_MS)),
        )
        tail = np.asarray(self._env, dtype=np.float64)
        if tail.size > wframes:
            tail = tail[-wframes:]
        self._env_std = None
        self._env_jitter = None
        self._voice_mod_share = None
        if tail.size >= ENV_MIN_FRAMES:
            # A single level step (quiet carrier -> loud static) looks like a
            # huge loudness swing until the step leaves the window.  Split at
            # the largest jump and keep the side that keeps modulating; if
            # neither side has enough frames, this window is not voice yet.
            segment = tail
            if tail.size >= 2:
                diffs = np.abs(np.diff(tail))
                jump = int(np.argmax(diffs))
                if float(diffs[jump]) > VOICE_STEP_DB:
                    parts = [
                        part for part in (tail[: jump + 1], tail[jump + 1:])
                        if part.size >= ENV_MIN_FRAMES
                    ]
                    segment = (
                        max(parts, key=lambda part: float(np.std(part)))
                        if parts else np.zeros(0, dtype=np.float64)
                    )
            if segment.size >= ENV_MIN_FRAMES:
                self._env_std = float(np.std(segment))
                self._env_jitter = float(np.std(np.diff(segment)))
        if rms < SILENCE_RMS:
            self._comod_corr = None
            self._comod_share = None
            return "silence"
        if (
            bool(params.get("tone_enabled", True))
            and pf >= float(params.get("tone_purity", TONE_PURITY))
            and flatness <= float(params.get("tone_flatness", TONE_FLATNESS))
        ):
            return "tone"
        self._voice_mod_share = self._envelope_mod_share()
        voice_enabled = bool(params.get("voice_enabled", True))
        harmonic_sustained = (
            voice_enabled
            and flatness <= VOICE_HARMONIC_MAX_FLATNESS
            and self._env_std is not None
            and self._env_jitter is not None
            and self._env_std >= VOICE_HARMONIC_MIN_STD_DB
            and self._env_jitter >= VOICE_HARMONIC_MIN_JITTER_DB
            and self._voice_mod_share is not None
            and self._voice_mod_share >= VOICE_HARMONIC_MIN_MOD_SHARE
            and VOICE_HARMONIC_MIN_PEAK_SHARE <= pf <= VOICE_HARMONIC_MAX_PEAK_SHARE
        )
        envelope_modulated = (
            tail.size >= ENV_MIN_FRAMES
            and self._env_std is not None
            and self._env_jitter is not None
            and self._env_std >= float(params.get("voice_std_db", ENV_STD_DB))
            and self._env_jitter >= float(params.get("voice_jitter_db", ENV_JITTER_DB))
        )
        if envelope_modulated:
            # Strong loudness swings: require a speech/music-like spectrum and
            # syllable rhythm.  Flickering static / buzz is loudness-modulated
            # just as much, so it must not fall through to the weak detector.
            if (
                voice_enabled
                and flatness <= VOICE_MAX_FLATNESS
                and self._voice_mod_share is not None
                and self._voice_mod_share >= VOICE_MIN_MOD_SHARE
            ):
                return "voice"
            if harmonic_sustained:
                return "voice"
            self._comod_corr = None
            self._comod_share = None
            return "noise"
        if harmonic_sustained:
            return "voice"
        if bool(params.get("weak_enabled", True)) and self._weak_voice(params, rms):
            return "voice"
        return "noise"

    def push(self, pcm: bytes) -> str:
        if not pcm:
            return self.kind
        self._push_envelope(pcm)
        self._buf.extend(pcm)
        if len(self._buf) >= self._target:
            if len(self._buf) > self._target:
                del self._buf[: len(self._buf) - self._target]
            self.ready = True
            self._since_eval += len(pcm)
            if not self._evaluated or self._since_eval >= self._eval_step:
                self._since_eval = 0
                self._evaluated = True
                self._kind = self._evaluate()
        return self.kind
