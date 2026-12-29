# SPDX-License-Identifier: GPL-3.0-or-later
"""Signal classifier tests, including short Fobos SDR audio blocks."""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "core"))

from app import analysis  # noqa: E402


class ShortBlockClassifierTests(unittest.TestCase):
    def _pcm(self, samples: np.ndarray) -> bytes:
        return np.clip(np.rint(samples), -32768, 32767).astype("<i2").tobytes()

    def test_fobos_sized_voice_block_is_not_silence(self) -> None:
        # Fobos SDR: ~13 ms audio at 16 kHz = ~210 samples (~420 bytes).
        t = np.arange(210) / 16000.0
        tone = 9000.0 * np.sin(2.0 * math.pi * 1000.0 * t)
        pcm = self._pcm(tone)
        self.assertEqual(len(pcm), 420)
        rms, flatness, tonality, _zcr = analysis.features(pcm)
        self.assertGreater(rms, analysis.SILENCE_RMS)
        self.assertIn(analysis.classify(pcm), ("voice", "tone"))

    def test_short_silence_still_rejected(self) -> None:
        pcm = self._pcm(np.zeros(210))
        self.assertEqual(analysis.classify(pcm), "silence")

    def test_audio_window_rejects_streamed_noise_in_short_blocks(self) -> None:
        rng = np.random.default_rng(5)
        # Low-pass shaped noise similar to WFM-demodulated static.
        white = rng.standard_normal(16000 * 2)
        shaped = np.convolve(white, np.ones(8) / 8.0, mode="same")
        pcm = self._pcm(shaped * 4000.0)
        gate = analysis.AudioWindow()
        kinds: list[str] = []
        for offset in range(0, len(pcm), 420):
            kind = gate.push(pcm[offset:offset + 420])
            if gate.ready:
                kinds.append(kind)
        self.assertGreater(len(kinds), 50)
        self.assertFalse(
            any(analysis.is_signal(kind) for kind in kinds),
            f"noise blocks falsely accepted: {set(kinds)}",
        )

    def test_audio_window_accepts_streamed_tone_in_short_blocks(self) -> None:
        t = np.arange(16000) / 16000.0
        pcm = self._pcm(9000.0 * np.sin(2.0 * math.pi * 1000.0 * t))
        gate = analysis.AudioWindow()
        kinds: list[str] = []
        for offset in range(0, len(pcm), 420):
            kind = gate.push(pcm[offset:offset + 420])
            if gate.ready:
                kinds.append(kind)
        self.assertTrue(gate.ready)
        self.assertTrue(any(analysis.is_signal(kind) for kind in kinds))

    def test_too_tiny_block_is_safe_silence(self) -> None:
        rms, flatness, tonality, _zcr = analysis.features(b"\x00" * 32)
        self.assertEqual(rms, 0.0)
        self.assertEqual(flatness, 1.0)
        self.assertEqual(tonality, 0.0)

    def _stream_kinds(self, samples: np.ndarray, sr: int = 16000) -> list[str]:
        pcm = self._pcm(samples)
        gate = analysis.AudioWindow(sample_rate=sr)
        kinds: list[str] = []
        for offset in range(0, len(pcm), 420):
            gate.push(pcm[offset:offset + 420])
            if gate.ready:
                kinds.append(gate.kind)
        return kinds

    def test_audio_window_rejects_static_with_clock_spur(self) -> None:
        # Reproduces the false recordings: WFM-demodulated static plus the
        # steady ~616 Hz receiver spur (6.49 ppm of 94.4 MHz).  The spur held
        # 40-90 % of the power, fooling the old tonality rule into "tone".
        rng = np.random.default_rng(11)
        sr = 16000
        t = np.arange(sr * 8) / sr
        white = rng.standard_normal(t.size)
        static = np.convolve(white, np.ones(4) / 4.0, mode="same")
        static = static / float(np.std(static)) * 6000.0
        for tone_share in (0.36, 0.60, 0.80):
            spur = (
                math.sqrt(tone_share) * math.sqrt(2.0) * 6000.0
                * np.sin(2.0 * math.pi * 616.4 * t)
            )
            noise = static * math.sqrt(1.0 - tone_share)
            kinds = self._stream_kinds(spur + noise, sr)
            self.assertGreater(len(kinds), 300)
            self.assertFalse(
                any(analysis.is_signal(kind) for kind in kinds),
                f"static+tone (share {tone_share}) falsely accepted: "
                f"{set(kinds)}",
            )

    def test_audio_window_accepts_modulated_audio(self) -> None:
        # Syllabically modulated (speech/music-like) audio must pass even
        # though its average spectrum is noise-like.
        rng = np.random.default_rng(12)
        sr = 16000
        t = np.arange(sr * 8) / sr
        white = rng.standard_normal(t.size)
        static = np.convolve(white, np.ones(4) / 4.0, mode="same")
        envelope = (0.5 + 0.5 * np.sin(2.0 * math.pi * 4.0 * t) + 0.5) ** 2
        kinds = self._stream_kinds(static * envelope * 6000.0, sr)
        self.assertGreater(len(kinds), 300)
        voice = kinds.count("voice")
        self.assertGreater(voice, len(kinds) // 2)

    def test_audio_window_accepts_speech_like_harmonics(self) -> None:
        rng = np.random.default_rng(13)
        sr = 16000
        t = np.arange(sr * 6) / sr
        # Gliding pitch + drifting formant profile + syllable envelope.
        f0 = 140.0 + 25.0 * np.sin(2.0 * math.pi * 1.3 * t)
        phase = 2.0 * math.pi * np.cumsum(f0) / sr
        voice = np.zeros_like(t)
        for harmonic in range(1, 18):
            formant = 1.0 / (1.0 + ((harmonic * 140.0 - 650.0) / 260.0) ** 2)
            voice += formant * np.sin(harmonic * phase + 0.7 * harmonic)
        syllables = np.clip(np.sin(2.0 * math.pi * 3.4 * t), 0.0, 1.0) ** 2
        samples = voice * (0.15 + 0.85 * syllables) * 2500.0
        samples += rng.normal(0.0, 150.0, t.size)
        kinds = self._stream_kinds(samples, sr)
        self.assertGreater(kinds.count("voice"), len(kinds) // 3)

    def test_audio_window_rejects_plain_static(self) -> None:
        rng = np.random.default_rng(14)
        sr = 16000
        t = np.arange(sr * 5) / sr
        white = rng.standard_normal(t.size)
        static = np.convolve(white, np.ones(6) / 6.0, mode="same") * 5000.0
        kinds = self._stream_kinds(static, sr)
        self.assertGreater(len(kinds), 200)
        self.assertFalse(any(analysis.is_signal(kind) for kind in kinds))

    def test_audio_window_rejects_static_burst_after_quiet_carrier(self) -> None:
        # Recorded empty NFM channels start with low-level hiss and then jump
        # into loud static.  That single level step used to look like syllabic
        # modulation for a whole 320 ms window and opened a recording on 100 %
        # noise (e.g. 145.375 MHz).  Neither the strict nor the default preset
        # may call this voice.
        rng = np.random.default_rng(31)
        quiet = rng.standard_normal(int(16000 * 0.35)) * 100.0
        loud = rng.standard_normal(int(16000 * 2.0)) * 6000.0
        samples = np.concatenate([quiet, loud])
        for params in (
            analysis.builtin_record_filters()["strict"],
            analysis.builtin_record_filters()["balanced"],
        ):
            pcm = self._pcm(samples)
            gate = analysis.AudioWindow(sample_rate=16000, filter_params=params)
            kinds: list[str] = []
            for offset in range(0, len(pcm), 420):
                gate.push(pcm[offset:offset + 420])
                if gate.ready and gate.kind != "silence":
                    kinds.append(gate.kind)
            self.assertGreater(len(kinds), 100)
            self.assertFalse(
                any(analysis.is_signal(kind) for kind in kinds),
                f"static step falsely accepted: {set(kinds)}",
            )

    def test_audio_window_rejects_buzzing_static_despite_loudness_swings(self) -> None:
        # Pulsing/buzzing interference (a digital carrier or a power supply in
        # an empty channel) swings the 20 ms loudness by many dB - the old
        # voice rule accepted it for seconds.  It has no speech spectrum and
        # its envelope energy is not at the syllable rate.
        rng = np.random.default_rng(32)
        sr = 16000
        t = np.arange(sr * 4) / sr
        carrier = (np.sin(2.0 * math.pi * 12.5 * t) >= 0.0).astype(float)
        carrier = np.convolve(carrier, np.ones(64) / 64.0, mode="same")
        envelope = (0.12 + 0.88 * carrier) * (0.75 + 0.25 * np.sin(2.0 * math.pi * 0.6 * t))
        samples = rng.standard_normal(t.size) * envelope * 5000.0
        pcm = self._pcm(samples)
        for params in (
            analysis.builtin_record_filters()["strict"],
            analysis.builtin_record_filters()["balanced"],
        ):
            gate = analysis.AudioWindow(sample_rate=sr, filter_params=params)
            kinds: list[str] = []
            loud_swings_while_noise = 0
            for offset in range(0, len(pcm), 420):
                gate.push(pcm[offset:offset + 420])
                if not gate.ready:
                    continue
                kinds.append(gate.kind)
                if (
                    gate.kind == "noise"
                    and gate.env_std is not None
                    and gate.env_jitter is not None
                    and gate.env_std >= analysis.ENV_STD_DB
                    and gate.env_jitter >= analysis.ENV_JITTER_DB
                ):
                    loud_swings_while_noise += 1
            self.assertGreater(len(kinds), 200)
            self.assertGreater(loud_swings_while_noise, 100)
            self.assertFalse(
                any(analysis.is_signal(kind) for kind in kinds),
                f"buzzing static falsely accepted: {set(kinds)}",
            )

    def test_audio_window_rejects_tone_buried_in_equal_static(self) -> None:
        rng = np.random.default_rng(15)
        sr = 16000
        t = np.arange(sr * 4) / sr
        static = rng.standard_normal(t.size) * 4500.0
        tone = 3000.0 * math.sqrt(2.0) * np.sin(2.0 * math.pi * 750.0 * t)
        kinds = self._stream_kinds(static + tone, sr)
        self.assertFalse(any(analysis.is_signal(kind) for kind in kinds))

    def test_audio_window_catches_faint_voice_in_loud_static(self) -> None:
        # Weak speech/music buried in loud static: the full-band envelope is
        # too diluted for the strong loudness-modulation rule, but all voice
        # sub-bands co-modulate with the syllables.  This is what the 91.5 MHz
        # "voice in the noise" signal looks like.
        rng = np.random.default_rng(21)
        sr = 16000
        t = np.arange(sr * 8) / sr

        def shaped_noise(scale: float) -> np.ndarray:
            white = rng.standard_normal(t.size)
            out = np.convolve(white, np.ones(4) / 4.0, mode="same")
            return out / float(np.std(out)) * scale

        syllables = np.clip(np.sin(2.0 * math.pi * 3.4 * t), 0.0, 1.0) ** 1.5
        static = shaped_noise(6000.0)
        faint_voice = shaped_noise(6000.0) * (0.25 + 0.75 * syllables)
        pcm = self._pcm(static + faint_voice)
        gate = analysis.AudioWindow(sample_rate=sr)
        kinds: list[str] = []
        weak_voice = 0
        strong_voice = 0
        for offset in range(0, len(pcm), 420):
            kind = gate.push(pcm[offset:offset + 420])
            if not gate.ready:
                continue
            kinds.append(kind)
            if kind == "voice":
                strong = (
                    gate.env_std is not None
                    and gate.env_jitter is not None
                    and gate.env_std >= analysis.ENV_STD_DB
                    and gate.env_jitter >= analysis.ENV_JITTER_DB
                )
                if strong:
                    strong_voice += 1
                else:
                    weak_voice += 1
        self.assertGreater(len(kinds), 500)
        self.assertGreater(weak_voice, len(kinds) // 4)
        self.assertEqual(strong_voice, 0)

    def test_record_filter_normalization_and_builtins(self) -> None:
        norm = analysis.normalize_record_filter({
            "voice_std_db": 99.0,
            "weak_min_share": -5.0,
            "tone_enabled": "off",
            "confirm_percent": 1,
            "unknown_key": 123,
            "voice_jitter_db": "oops",
        })
        self.assertEqual(norm["voice_std_db"], 12.0)
        self.assertEqual(norm["weak_min_share"], 0.0)
        self.assertFalse(norm["tone_enabled"])
        self.assertEqual(norm["confirm_percent"], 10)
        self.assertEqual(norm["voice_jitter_db"], analysis.RECORD_FILTER_DEFAULTS["voice_jitter_db"])
        self.assertNotIn("unknown_key", norm)
        # Partial merge keeps the rest of the base values.
        merged = analysis.normalize_record_filter({"weak_enabled": False}, base=norm)
        self.assertFalse(merged["weak_enabled"])
        self.assertEqual(merged["voice_std_db"], 12.0)
        builtins = analysis.builtin_record_filters()
        self.assertEqual(set(builtins), {"weak_am", "sensitive", "balanced", "strict"})
        self.assertTrue(builtins["weak_am"]["tone_enabled"])
        self.assertLess(builtins["weak_am"]["confirm_percent"], builtins["balanced"]["confirm_percent"])
        self.assertTrue(builtins["balanced"]["weak_enabled"])
        self.assertTrue(builtins["balanced"]["trim_lead"])
        self.assertTrue(builtins["balanced"]["auto_weak"])
        self.assertFalse(builtins["strict"]["weak_enabled"])
        self.assertLess(builtins["sensitive"]["weak_min_corr"], builtins["balanced"]["weak_min_corr"])
        # SNR/mode-aware relaxation: weak narrow-band at 8 dB, strict/WFM untouched.
        relaxed = analysis.effective_record_filter(builtins["balanced"], "am", 8.0)
        self.assertLessEqual(relaxed["voice_std_db"], 2.2)
        self.assertLessEqual(relaxed["weak_min_share"], 0.30)
        strict_same = analysis.effective_record_filter(builtins["strict"], "am", 8.0)
        self.assertEqual(strict_same["voice_std_db"], builtins["strict"]["voice_std_db"])
        wfm_same = analysis.effective_record_filter(builtins["balanced"], "wfm", 8.0)
        self.assertEqual(wfm_same["voice_std_db"], builtins["balanced"]["voice_std_db"])
        strong_same = analysis.effective_record_filter(builtins["balanced"], "am", 20.0)
        self.assertEqual(strong_same["voice_std_db"], builtins["balanced"]["voice_std_db"])
        no_auto_base = dict(builtins["balanced"], auto_weak=False)
        no_auto = analysis.effective_record_filter(no_auto_base, "am", 8.0)
        self.assertEqual(no_auto["voice_std_db"], builtins["balanced"]["voice_std_db"])

    def test_record_filter_can_disable_types(self) -> None:
        t = np.arange(16000) / 16000.0
        tone_pcm = self._pcm(9000.0 * np.sin(2.0 * math.pi * 1000.0 * t))

        def run(filter_params: dict) -> str:
            gate = analysis.AudioWindow(filter_params=filter_params)
            for offset in range(0, len(tone_pcm), 420):
                gate.push(tone_pcm[offset:offset + 420])
            return gate.kind

        self.assertEqual(run({}), "tone")
        self.assertEqual(
            run({"tone_enabled": False, "voice_enabled": False, "weak_enabled": False}),
            "noise",
        )
        self.assertEqual(run({"tone_enabled": False}), "noise")

    def test_record_filter_weak_voice_switches_and_level(self) -> None:
        rng = np.random.default_rng(21)
        sr = 16000
        t = np.arange(sr * 8) / sr

        def shaped_noise(scale: float) -> np.ndarray:
            white = rng.standard_normal(t.size)
            out = np.convolve(white, np.ones(4) / 4.0, mode="same")
            return out / float(np.std(out)) * scale

        syllables = np.clip(np.sin(2.0 * math.pi * 3.4 * t), 0.0, 1.0) ** 1.5
        samples = shaped_noise(6000.0) + shaped_noise(6000.0) * (0.25 + 0.75 * syllables)
        pcm = self._pcm(samples)

        def kinds(filter_params: dict) -> list[str]:
            gate = analysis.AudioWindow(sample_rate=sr, filter_params=filter_params)
            out: list[str] = []
            for offset in range(0, len(pcm), 420):
                gate.push(pcm[offset:offset + 420])
                if gate.ready:
                    out.append(gate.kind)
            return out

        self.assertGreater(kinds({}).count("voice"), 100)
        self.assertEqual(kinds({"weak_enabled": False}).count("voice"), 0)
        # The synthetic mix sits around -19 dBFS; a -5 dBFS floor rejects it.
        self.assertEqual(kinds({"weak_min_level_dbfs": -5.0}).count("voice"), 0)
        self.assertEqual(kinds({"weak_min_corr": 0.6}).count("voice"), 0)

    def test_audio_window_accepts_compressed_harmonic_music(self) -> None:
        # Heavily processed FM broadcast music: loudness swings are small
        # (std ~1.4 dB, jitter ~0.7 dB), below the speech thresholds, but the
        # spectrum is strongly harmonic and the envelope follows the rhythm.
        # It must be recorded continuously (one file), not chopped after
        # hang_ms.  Static/buzzing interference has a flat spectrum and is
        # still rejected by the other tests.
        sr = 16000
        t = np.arange(sr * 6) / sr
        music = np.zeros_like(t)
        for ratio, amp in ((1.0, 1.0), (1.25, 0.8)):
            f0 = 220.0 * ratio * (1.0 + 0.004 * np.sin(2.0 * math.pi * 0.7 * t))
            phase = 2.0 * math.pi * np.cumsum(f0) / sr
            for harmonic in range(1, 10):
                music += amp / harmonic ** 0.7 * np.sin(harmonic * phase + 0.3 * harmonic)
        envelope = (
            1.0
            + 0.20 * np.sin(2.0 * math.pi * 3.5 * t)
            + 0.10 * np.sin(2.0 * math.pi * 1.7 * t)
        )
        pcm = self._pcm(music * envelope * 1400.0)
        for params in (
            analysis.builtin_record_filters()["strict"],
            analysis.builtin_record_filters()["balanced"],
        ):
            gate = analysis.AudioWindow(sample_rate=sr, filter_params=params)
            kinds: list[str] = []
            for offset in range(0, len(pcm), 416):
                gate.push(pcm[offset:offset + 416])
                if gate.ready:
                    kinds.append(gate.kind)
            self.assertGreater(len(kinds), 300)
            self.assertGreater(kinds.count("voice"), len(kinds) // 2)

    def test_audio_window_rejects_modulated_whistle_with_dominant_line(self) -> None:
        # A strong adjacent-channel/overload whistle (mostly one narrow line
        # with loudness ripple) used to pass the sustained-harmonic music rule
        # and produced junk files such as 98.425 MHz.
        rng = np.random.default_rng(33)
        sr = 16000
        t = np.arange(sr * 6) / sr
        tone = 9000.0 * np.sin(2.0 * math.pi * 1150.0 * t) * (
            1.0
            + 0.20 * np.sin(2.0 * math.pi * 3.2 * t)
            + 0.10 * np.sin(2.0 * math.pi * 7.1 * t)
        )
        noise = np.convolve(rng.standard_normal(t.size), np.ones(4) / 4.0, mode="same")
        noise = noise / float(np.std(noise)) * 4500.0
        pcm = self._pcm(tone + noise)
        for params in (
            analysis.builtin_record_filters()["strict"],
            analysis.builtin_record_filters()["balanced"],
        ):
            gate = analysis.AudioWindow(sample_rate=sr, filter_params=params)
            kinds: list[str] = []
            for offset in range(0, len(pcm), 416):
                gate.push(pcm[offset:offset + 416])
                if gate.ready:
                    kinds.append(gate.kind)
            self.assertGreater(len(kinds), 300)
            self.assertFalse(
                any(analysis.is_signal(kind) for kind in kinds),
                f"dominant-line whistle falsely accepted: {set(kinds)}",
            )

    def test_pure_tone_is_still_a_signal(self) -> None:
        t = np.arange(16000 * 2) / 16000.0
        tone = 9000.0 * np.sin(2.0 * math.pi * 1000.0 * t)
        kinds = self._stream_kinds(tone)
        self.assertTrue(any(kind == "tone" for kind in kinds))


if __name__ == "__main__":
    unittest.main()
