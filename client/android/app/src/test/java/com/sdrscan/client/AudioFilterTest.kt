// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.log10
import kotlin.math.round
import kotlin.math.sin
import kotlin.math.sqrt

class AudioFilterTest {
    private val sr = 8000

    private fun signalPcm(): ShortArray {
        val n = sr * 2
        val pcm = ShortArray(n)
        for (i in 0 until n) {
            val t = i.toDouble() / sr
            var v = 0.25 * sin(2.0 * PI * 1000.0 * t) +
                0.15 * sin(2.0 * PI * 50.0 * t) +
                0.05 * sin(2.0 * PI * 3200.0 * t) +
                0.03 * sin(2.0 * PI * 500.0 * t)
            if (i == 3000 || i == 9000) v += 0.7
            val value = round(v * 32767.0).coerceIn(-32768.0, 32767.0).toInt()
            pcm[i] = value.toShort()
        }
        return pcm
    }

    private fun signalSettings(): AudioFilterSettings = AudioFilterSettings(
        preset = "custom",
        highpassHz = 120.0,
        lowpassHz = 3400.0,
        notch50 = true,
        notch60 = false,
        toneNotch = true,
        toneNotchHz = 3200.0,
        toneNotchQ = 30.0,
        denoise = true,
        denoiseStrength = 0.6,
        agc = true,
        agcTargetDb = -16.0,
        normalize = true,
        declick = true,
        eq = listOf(3.0, -2.0, 0.0, 0.0, 1.5, 0.0, -4.0, 0.0, 0.0, 0.0),
    )

    @Test
    fun complexChainMatchesPythonReference() {
        val pcm = signalPcm()
        val cfg = signalSettings()
        val profile = AudioFilter.captureNoiseProfile(pcm, sr, 0.0, 0.2)
        val expectedProfile = doubleArrayOf(
            1.432398226, 7.60878766, 8.603796225, 0.006062049, 15.936882563, 0.000196696, 9.8185e-05,
        )
        val profileIndices = intArrayOf(0, 1, 2, 10, 32, 64, 128)
        for ((i, idx) in profileIndices.withIndex()) {
            assertEquals("profile[$idx]", expectedProfile[i], profile[idx], 1e-6)
        }

        val processed = AudioFilter.processPcm16(pcm, sr, cfg, profile)
        val metrics = processed.metrics
        assertTrue(metrics.active)
        assertEquals(2, metrics.clicks)
        assertEquals(5, metrics.limited)
        assertEquals(0, metrics.clippedOut)
        assertEquals(0, metrics.clipIn)
        assertEquals(-17.169017755361008, metrics.rmsOutDb, 1e-6)
        assertEquals(-1.0024459095140312, metrics.peakOutDb, 1e-6)
        assertEquals(-13.540096184679108, metrics.rmsInDb, 1e-6)

        val idx = intArrayOf(0, 100, 1000, 2999, 3000, 3001, 6000, 9000, 12000, 15999)
        val expected = intArrayOf(904, 884, -812, 7509, 10375, -16840, -359, 12537, -362, -18553)
        for ((i, at) in idx.withIndex()) {
            assertTrue(
                "pcm[$at] = ${processed.pcm[at]} expected ${expected[i]}",
                abs(processed.pcm[at].toInt() - expected[i]) <= 1,
            )
        }

        val spectrum = AudioFilter.computeAverageSpectrum(pcm, sr, 32)
        val expectedSpec = doubleArrayOf(
            -17.43528268, -63.938284749, -63.71057604, -30.519653836, -30.519653836, -63.057600234,
        )
        for (i in expectedSpec.indices) assertEquals(expectedSpec[i], spectrum[i], 1e-4)
    }

    @Test
    fun bypassIsBitExact() {
        val pcm = signalPcm()
        val processed = AudioFilter.processPcm16(
            pcm, sr, AudioFilterSettings(bypass = true, normalize = true), null,
        )
        assertArrayEquals(pcm, processed.pcm)
        assertTrue(!processed.metrics.active)
    }

    @Test
    fun declickRemovesImpulses() {
        val pcm = signalPcm()
        val processed = AudioFilter.processPcm16(
            pcm, sr,
            AudioFilterSettings(
                declick = true, highpassHz = 0.0, lowpassHz = 0.0,
                denoise = false, normalize = false,
            ),
            null,
        )
        assertEquals(2, processed.metrics.clicks)
        var peak = 0
        for (v in processed.pcm) peak = maxOf(peak, abs(v.toInt()))
        assertTrue(peak < 16000)
    }

    @Test
    fun autoProfileIgnoresDigitalSilence() {
        val rng = java.util.Random(11)
        val half = sr / 2
        val noise = ShortArray(half) {
            (round(0.08 * rng.nextGaussian() * 32767.0)).coerceIn(-32768.0, 32767.0).toInt().toShort()
        }
        val tone = ShortArray(half) {
            (round(0.2 * sin(2.0 * PI * 1000.0 * it / sr) * 32767.0)).coerceIn(-32768.0, 32767.0).toInt().toShort()
        }
        val x = ShortArray(sr * 2)  // leading/trailing digital silence
        for (i in 0 until half) {
            x[half + i] = noise[i]
            x[half + half + i] = (noise[i] + tone[i]).toInt().coerceIn(-32768, 32767).toShort()
        }
        val cfg = AudioFilterSettings(
            highpassHz = 0.0, lowpassHz = 0.0, denoise = true, denoiseStrength = 0.6, normalize = false,
        )
        val out = AudioFilter.processPcm16(x, sr, cfg, null).pcm
        var sumSq = 0.0
        var count = 0
        val from = (sr * 0.62).toInt()
        val to = (sr * 0.95).toInt()
        for (i in from until to) {
            val v = out[i] / 32768.0
            sumSq += v * v
            count++
        }
        val rmsDb = 20.0 * kotlin.math.log10(sqrt(sumSq / count) + 1e-9)
        assertTrue("gated noise rms=$rmsDb", rmsDb < -35.0)
    }

    @Test
    fun wavRoundTrip() {
        val pcm = signalPcm().copyOfRange(0, 4000)
        val bytes = writeWavBytes(sr, pcm)
        val back = readWavBytes(bytes)
        assertEquals(sr, back.sampleRate)
        assertEquals(1, back.channels)
        assertArrayEquals(pcm, back.pcm)
        assertEquals(0.5f, back.durationS, 1e-4f)
    }

    @Test
    fun settingsJsonRoundTrip() {
        val cfg = signalSettings()
        val back = AudioFilterSettings.fromJson(cfg.toJson())
        assertEquals(cfg, back)
        val defaulted = AudioFilterSettings.fromJson(null).normalized()
        assertEquals(120.0, defaulted.highpassHz, 1e-9)
        assertEquals(3700.0, defaulted.lowpassHz, 1e-9)
        assertTrue(defaulted.denoise)
        assertEquals(0.6, defaulted.denoiseStrength, 1e-9)
        assertTrue(defaulted.normalize)
        assertEquals(10, defaulted.eq.size)
        assertEquals("custom", defaulted.preset)
    }
}
