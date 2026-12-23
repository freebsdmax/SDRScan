// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.util.Random
import kotlin.math.PI
import kotlin.math.log10
import kotlin.math.round
import kotlin.math.sin
import kotlin.math.sqrt

class LiveFilterTest {
    private val sr = LiveAudioFilter.SAMPLE_RATE

    private fun stream(mode: String, pcm: ShortArray): ShortArray {
        val filter = LiveAudioFilter(mode)
        val bytes = ByteArray(pcm.size * 2)
        for (i in pcm.indices) {
            bytes[2 * i] = (pcm[i].toInt() and 0xff).toByte()
            bytes[2 * i + 1] = ((pcm[i].toInt() shr 8) and 0xff).toByte()
        }
        val out = java.io.ByteArrayOutputStream()
        var pos = 0
        while (pos < bytes.size) {
            val len = minOf(1280, bytes.size - pos)
            out.write(filter.processPcm16(bytes.copyOfRange(pos, pos + len)))
            pos += len
        }
        val data = out.toByteArray()
        val result = ShortArray(data.size / 2)
        for (i in result.indices) {
            val lo = data[2 * i].toInt() and 0xff
            val hi = data[2 * i + 1].toInt()
            result[i] = ((hi shl 8) or lo).toShort()
        }
        return result
    }

    private fun rmsDb(pcm: ShortArray, from: Int = 0): Double {
        var sum = 0.0
        for (i in from until pcm.size) {
            val v = pcm[i] / 32768.0
            sum += v * v
        }
        return 20.0 * log10(sqrt(sum / maxOf(1, pcm.size - from)) + 1e-9)
    }

    @Test
    fun defaultModeIsOffAndPassThrough() {
        assertEquals("off", LIVE_MODES.first().key)
        assertEquals("Вимкнено", LIVE_MODES.first().label)
        assertEquals("off", normalizeLiveMode(null))
        assertEquals("off", normalizeLiveMode("bogus"))
        val pcm = shortArrayOf(100, -200, 300, -400)
        val filter = LiveAudioFilter()
        val bytes = byteArrayOf(100, 0, 0x38, 0xff.toByte())
        assertArrayEquals(bytes, filter.processPcm16(bytes))
        assertEquals(4, pcm.size)
    }

    @Test
    fun speechGateSuppressesStationaryNoise() {
        val rng = Random(5)
        val n = sr * 2
        val pcm = ShortArray(n) {
            round(0.05 * rng.nextGaussian() * 32768.0).toInt().coerceIn(-32768, 32767).toShort()
        }
        val out = stream("speech", pcm)
        assertEquals(n, out.size)
        assertTrue("tail rms=${rmsDb(out, sr)}", rmsDb(out, sr) < -45.0)
    }

    @Test
    fun customModeStreamsWithSettings() {
        val rng = Random(3)
        val n = sr * 2
        val pcm = ShortArray(n) {
            round(0.05 * rng.nextGaussian() * 32768.0).toInt().coerceIn(-32768, 32767).toShort()
        }
        val cfg = AudioFilterSettings(
            preset = "custom",
            highpassHz = 180.0,
            lowpassHz = 3200.0,
            notch50 = true,
            toneNotch = true,
            toneNotchHz = 2500.0,
            declick = true,
            denoise = true,
            denoiseStrength = 0.7,
            agc = true,
            agcTargetDb = -18.0,
            eq = listOf(4.0, -3.0, 0.0, 2.0, 0.0, 1.0, 0.0, -2.0, 0.0, 0.0),
        )
        val f = LiveAudioFilter("custom", cfg)
        assertEquals("custom", f.mode)
        val bytes = ByteArray(n * 2)
        for (i in 0 until n) {
            val v = pcm[i].toInt()
            bytes[2 * i] = (v and 0xff).toByte()
            bytes[2 * i + 1] = ((v shr 8) and 0xff).toByte()
        }
        val out = java.io.ByteArrayOutputStream()
        var pos = 0
        while (pos < bytes.size) {
            val len = minOf(1280, bytes.size - pos)
            out.write(f.processPcm16(bytes.copyOfRange(pos, pos + len)))
            pos += len
        }
        assertEquals(bytes.size, out.size())
        f.setCustomSettings(cfg.copy(denoise = false))
        assertEquals("custom", f.mode)
        assertEquals(false, f.customSettings.denoise)
    }

    @Test
    fun voiceBandFiltersLiveStream() {
        val n = sr
        val low = ShortArray(n) {
            round(0.3 * sin(2.0 * PI * 100.0 * it / sr) * 32767.0).toInt().toShort()
        }
        val mid = ShortArray(n) {
            round(0.3 * sin(2.0 * PI * 1000.0 * it / sr) * 32767.0).toInt().toShort()
        }
        val lowDb = rmsDb(stream("voice", low), (0.3 * sr).toInt())
        val midDb = rmsDb(stream("voice", mid), (0.3 * sr).toInt())
        assertTrue("low=$lowDb mid=$midDb", lowDb < midDb - 15.0)
    }
}
