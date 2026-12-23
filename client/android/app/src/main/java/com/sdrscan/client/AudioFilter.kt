// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import org.json.JSONArray
import org.json.JSONObject
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.cos
import kotlin.math.exp
import kotlin.math.floor
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.round
import kotlin.math.sin
import kotlin.math.sqrt
import kotlin.math.tanh

private fun clampFilter(value: Double, lo: Double, hi: Double, fallback: Double): Double {
    val v = if (value.isNaN() || value.isInfinite()) fallback else value
    return max(lo, min(hi, v))
}

/** JSON-persisted playback filter settings (shared key names with desktop clients). */
data class AudioFilterSettings(
    val bypass: Boolean = false,
    val preset: String = "custom",
    val highpassHz: Double = 120.0,
    val lowpassHz: Double = 3700.0,
    val notch50: Boolean = false,
    val notch60: Boolean = false,
    val toneNotch: Boolean = false,
    val toneNotchHz: Double = 3200.0,
    val toneNotchQ: Double = 30.0,
    val denoise: Boolean = true,
    val denoiseStrength: Double = 0.6,
    val agc: Boolean = false,
    val agcTargetDb: Double = -16.0,
    val normalize: Boolean = true,
    val declick: Boolean = false,
    val eq: List<Double> = List(EQ_BANDS) { 0.0 },
) {
    fun normalized(): AudioFilterSettings {
        val safePreset = if (preset in PRESET_KEYS) preset else "custom"
        val safeEq = List(EQ_BANDS) { i -> clampFilter(eq.getOrElse(i) { 0.0 }, -12.0, 12.0, 0.0) }
        return copy(
            preset = safePreset,
            highpassHz = clampFilter(highpassHz, 0.0, 20000.0, 120.0),
            lowpassHz = clampFilter(lowpassHz, 0.0, 22000.0, 3700.0),
            toneNotchHz = clampFilter(toneNotchHz, 10.0, 22000.0, 3200.0),
            toneNotchQ = clampFilter(toneNotchQ, 1.0, 200.0, 30.0),
            denoiseStrength = clampFilter(denoiseStrength, 0.0, 1.0, 0.6),
            agcTargetDb = clampFilter(agcTargetDb, -40.0, -3.0, -16.0),
            eq = safeEq,
        )
    }

    fun toJson(): JSONObject {
        val s = normalized()
        return JSONObject()
            .put("bypass", s.bypass)
            .put("preset", s.preset)
            .put("highpass_hz", s.highpassHz)
            .put("lowpass_hz", s.lowpassHz)
            .put("notch50", s.notch50)
            .put("notch60", s.notch60)
            .put("tone_notch", s.toneNotch)
            .put("tone_notch_hz", s.toneNotchHz)
            .put("tone_notch_q", s.toneNotchQ)
            .put("denoise", s.denoise)
            .put("denoise_strength", s.denoiseStrength)
            .put("agc", s.agc)
            .put("agc_target_db", s.agcTargetDb)
            .put("normalize", s.normalize)
            .put("declick", s.declick)
            .put("eq", JSONArray(s.eq))
    }

    companion object {
        fun fromJson(json: JSONObject?): AudioFilterSettings {
            if (json == null) return AudioFilterSettings()
            val eqArray = json.optJSONArray("eq")
            val eq = List(EQ_BANDS) { i -> if (eqArray != null && i < eqArray.length()) eqArray.optDouble(i, 0.0) else 0.0 }
            return AudioFilterSettings(
                bypass = json.optBoolean("bypass", false),
                preset = json.optString("preset", "custom"),
                highpassHz = json.optDouble("highpass_hz", 120.0),
                lowpassHz = json.optDouble("lowpass_hz", 3700.0),
                notch50 = json.optBoolean("notch50", false),
                notch60 = json.optBoolean("notch60", false),
                toneNotch = json.optBoolean("tone_notch", false),
                toneNotchHz = json.optDouble("tone_notch_hz", 3200.0),
                toneNotchQ = json.optDouble("tone_notch_q", 30.0),
                denoise = json.optBoolean("denoise", true),
                denoiseStrength = json.optDouble("denoise_strength", 0.6),
                agc = json.optBoolean("agc", false),
                agcTargetDb = json.optDouble("agc_target_db", -16.0),
                normalize = json.optBoolean("normalize", true),
                declick = json.optBoolean("declick", false),
                eq = eq,
            ).normalized()
        }
    }
}

data class FilterMetrics(
    val active: Boolean = false,
    val clicks: Int = 0,
    val limited: Int = 0,
    val clippedOut: Int = 0,
    val clipIn: Int = 0,
    val peakInDb: Double = 0.0,
    val rmsInDb: Double = 0.0,
    val peakOutDb: Double = 0.0,
    val rmsOutDb: Double = 0.0,
)

data class ProcessedAudio(val pcm: ShortArray, val metrics: FilterMetrics)

data class FilterPreset(val key: String, val label: String, val highpassHz: Double, val lowpassHz: Double)

const val EQ_BANDS = 10
val EQ_FREQS = doubleArrayOf(31.0, 62.0, 125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0)
val EQ_LABELS = listOf("31", "62", "125", "250", "500", "1k", "2k", "4k", "8k", "16k")
val FILTER_PRESETS = listOf(
    FilterPreset("wide", "Широкий (20 Гц…)", 20.0, 0.0),
    FilterPreset("voice", "Голос / рація (300–3400 Гц)", 300.0, 3400.0),
    FilterPreset("air", "Авіа / AM (150–3500 Гц)", 150.0, 3500.0),
    FilterPreset("fm", "FM-мовлення (30–15000 Гц)", 30.0, 15000.0),
    FilterPreset("custom", "Власний", Double.NaN, Double.NaN),
)
val PRESET_KEYS = FILTER_PRESETS.map { it.key }

/** Offline playback filters; mirrors audio_filter.py and AudioFilter.cs. */
object AudioFilter {
    const val NORMALIZE_PEAK = 0.891
    private const val AGC_MIN_GAIN = 0.05
    private const val AGC_MAX_GAIN = 50.0
    private const val LIMITER_KNEE = 0.75
    private const val LIMITER_CEIL = 0.95
    private const val NOTCH_Q_MAINS = 20.0
    private const val EQ_Q = 1.41
    private const val DECLICK_MIN_THRESHOLD = 0.03
    private const val TWO_PI = 2.0 * PI
    private val BUTTER_Q = doubleArrayOf(0.541196100146197, 1.306562964876377)

    private data class Stage(val kind: Char, val f0: Double, val q: Double, val gainDb: Double)

    fun presetBand(key: String): Pair<Double, Double>? {
        val p = FILTER_PRESETS.firstOrNull { it.key == key } ?: return null
        if (p.highpassHz.isNaN() || p.lowpassHz.isNaN()) return null
        return p.highpassHz to p.lowpassHz
    }

    private fun clamp(value: Double, lo: Double, hi: Double, fallback: Double): Double {
        val v = if (value.isNaN() || value.isInfinite()) fallback else value
        return max(lo, min(hi, v))
    }

    fun median(values: DoubleArray): Double {
        if (values.isEmpty()) return 0.0
        val copy = values.clone()
        copy.sort()
        val mid = copy.size / 2
        return if (copy.size % 2 == 1) copy[mid] else 0.5 * (copy[mid - 1] + copy[mid])
    }

    private fun toFloat(pcm: ShortArray): DoubleArray = DoubleArray(pcm.size) { pcm[it] / 32768.0 }

    private fun toPcm(x: DoubleArray): ShortArray = ShortArray(x.size) {
        val v = max(-0.999969, min(0.999969, x[it]))
        round(v * 32767.0).toInt().toShort()
    }

    private fun stats(x: DoubleArray): Pair<Double, Double> {
        if (x.isEmpty()) return 0.0 to 0.0
        var peak = 0.0
        var sumSq = 0.0
        for (v in x) {
            val a = abs(v)
            if (a > peak) peak = a
            sumSq += v * v
        }
        return peak to sqrt(sumSq / x.size)
    }

    private fun toDb(linear: Double): Double = 20.0 * log10(linear + 1e-9)

    /* ------------------------------------------------------------ biquads */
    private class Biquad(val b0: Double, val b1: Double, val b2: Double, val a1: Double, val a2: Double)

    private fun coeffs(kind: Char, f0: Double, sr: Double, q: Double, gainDb: Double): Biquad {
        val w0 = TWO_PI * f0 / sr
        val cosw = cos(w0)
        val sinw = sin(w0)
        val b0: Double
        val b1: Double
        val b2: Double
        val a0: Double
        val a1: Double
        val a2: Double
        when (kind) {
            'h' -> {
                val alpha = sinw / (2.0 * q)
                b0 = (1.0 + cosw) * 0.5; b1 = -(1.0 + cosw); b2 = (1.0 + cosw) * 0.5
                a0 = 1.0 + alpha; a1 = -2.0 * cosw; a2 = 1.0 - alpha
            }
            'l' -> {
                val alpha = sinw / (2.0 * q)
                b0 = (1.0 - cosw) * 0.5; b1 = 1.0 - cosw; b2 = (1.0 - cosw) * 0.5
                a0 = 1.0 + alpha; a1 = -2.0 * cosw; a2 = 1.0 - alpha
            }
            'n' -> {
                val alpha = sinw / (2.0 * q)
                b0 = 1.0; b1 = -2.0 * cosw; b2 = 1.0
                a0 = 1.0 + alpha; a1 = -2.0 * cosw; a2 = 1.0 - alpha
            }
            else -> {
                val a = 10.0.pow(gainDb / 40.0)
                val alpha = sinw / (2.0 * EQ_Q)
                b0 = 1.0 + alpha * a; b1 = -2.0 * cosw; b2 = 1.0 - alpha * a
                a0 = 1.0 + alpha / a; a1 = -2.0 * cosw; a2 = 1.0 - alpha / a
            }
        }
        return Biquad(b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)
    }

    private fun applyBiquad(x: DoubleArray, c: Biquad): DoubleArray {
        val y = DoubleArray(x.size)
        var s1 = 0.0
        var s2 = 0.0
        for (i in x.indices) {
            val v = x[i]
            val o = c.b0 * v + s1
            s1 = c.b1 * v - c.a1 * o + s2
            s2 = c.b2 * v - c.a2 * o
            y[i] = o
        }
        return y
    }

    private fun filterStages(s: AudioFilterSettings, sr: Int): List<Stage> {
        val stages = ArrayList<Stage>()
        val limit = sr * 0.49
        if (s.highpassHz > 0.0 && s.highpassHz < limit)
            for (q in BUTTER_Q) stages.add(Stage('h', s.highpassHz, q, 0.0))
        if (s.lowpassHz > 0.0 && s.lowpassHz < limit)
            for (q in BUTTER_Q) stages.add(Stage('l', s.lowpassHz, q, 0.0))
        if (s.notch50) {
            for (h in 1..4) {
                val f = 50.0 * h
                if (f < limit) {
                    stages.add(Stage('n', f, NOTCH_Q_MAINS, 0.0))
                    stages.add(Stage('n', f, NOTCH_Q_MAINS, 0.0))
                }
            }
        }
        if (s.notch60) {
            for (h in 1..4) {
                val f = 60.0 * h
                if (f < limit) {
                    stages.add(Stage('n', f, NOTCH_Q_MAINS, 0.0))
                    stages.add(Stage('n', f, NOTCH_Q_MAINS, 0.0))
                }
            }
        }
        if (s.toneNotch && s.toneNotchHz >= 10.0 && s.toneNotchHz < limit) {
            val q = max(1.0, min(200.0, s.toneNotchQ))
            stages.add(Stage('n', s.toneNotchHz, q, 0.0))
            stages.add(Stage('n', s.toneNotchHz, q, 0.0))
        }
        for (i in EQ_FREQS.indices) {
            val g = s.eq.getOrElse(i) { 0.0 }
            if (abs(g) >= 0.05 && EQ_FREQS[i] < limit) stages.add(Stage('p', EQ_FREQS[i], EQ_Q, g))
        }
        return stages
    }

    /* ------------------------------------------------------------ declick */
    private fun declickThreshold(x: DoubleArray): Double {
        val n = x.size
        if (n < 3) return DECLICK_MIN_THRESHOLD
        val d2 = DoubleArray(n - 2)
        for (i in 1 until n - 1) d2[i - 1] = abs(x[i] - 0.5 * (x[i - 1] + x[i + 1]))
        return max(DECLICK_MIN_THRESHOLD, 6.0 * 1.4826 * median(d2))
    }

    private fun declick(xIn: DoubleArray, thresholdIn: Double? = null): Pair<DoubleArray, Int> {
        val n = xIn.size
        if (n < 5) return xIn.clone() to 0
        val threshold = thresholdIn ?: declickThreshold(xIn)
        val marks = BooleanArray(n)
        var any = false
        for (i in 1 until n - 1) {
            if (abs(xIn[i] - 0.5 * (xIn[i - 1] + xIn[i + 1])) > threshold) {
                marks[i] = true
                any = true
            }
        }
        if (!any) return xIn.clone() to 0
        val dil = marks.clone()
        for (i in 0 until n) {
            if (!marks[i]) continue
            if (i > 0) dil[i - 1] = true
            if (i + 1 < n) dil[i + 1] = true
        }
        val y = xIn.clone()
        var runs = 0
        var k = 0
        while (k < n) {
            if (!dil[k]) { k++; continue }
            val a = k
            while (k + 1 < n && dil[k + 1]) k++
            val b = k
            runs++
            val left = a - 1
            val right = b + 1
            if (left >= 0 && right < n) {
                val xl = y[left]
                val xr = y[right]
                for (j in a..b) y[j] = xl + (xr - xl) * (j - left) / (right - left).toDouble()
            } else if (left >= 0) {
                for (j in a..b) y[j] = y[left]
            } else if (right < n) {
                for (j in a..b) y[j] = y[right]
            } else {
                for (j in a..b) y[j] = 0.0
            }
            k++
        }
        return y to runs
    }

    /* --------------------------------------------------------------- FFT */
    private fun fft(re: DoubleArray, im: DoubleArray) {
        val n = re.size
        var j = 0
        for (i in 1 until n) {
            var bit = n shr 1
            while (j and bit != 0) {
                j = j xor bit
                bit = bit shr 1
            }
            j = j xor bit
            if (i < j) {
                val tr = re[i]; re[i] = re[j]; re[j] = tr
                val ti = im[i]; im[i] = im[j]; im[j] = ti
            }
        }
        var len = 2
        while (len <= n) {
            val angle = -TWO_PI / len
            val wRe = cos(angle)
            val wIm = sin(angle)
            var i = 0
            while (i < n) {
                var curRe = 1.0
                var curIm = 0.0
                val half = len shr 1
                for (k in 0 until half) {
                    val u = i + k
                    val v = u + half
                    val tRe = re[v] * curRe - im[v] * curIm
                    val tIm = re[v] * curIm + im[v] * curRe
                    re[v] = re[u] - tRe
                    im[v] = im[u] - tIm
                    re[u] += tRe
                    im[u] += tIm
                    val nextRe = curRe * wRe - curIm * wIm
                    curIm = curRe * wIm + curIm * wRe
                    curRe = nextRe
                }
                i += len
            }
            len = len shl 1
        }
    }

    fun fftRadix2(re: DoubleArray, im: DoubleArray) {
        fft(re, im)
    }

    private fun ifft(re: DoubleArray, im: DoubleArray) {
        val n = re.size
        for (i in 0 until n) im[i] = -im[i]
        fft(re, im)
        val inv = 1.0 / n
        for (i in 0 until n) {
            re[i] *= inv
            im[i] = -im[i] * inv
        }
    }

    /* -------------------------------------------------------------- STFT */
    fun stftParams(sr: Int): Pair<Int, Int> {
        val target = round(sr * 0.032).toInt()
        var nperseg = 128
        while (nperseg < target && nperseg < 1024) nperseg *= 2
        nperseg = max(128, min(1024, nperseg))
        return nperseg to max(1, nperseg / 4)
    }

    private fun hann(n: Int): DoubleArray {
        val w = DoubleArray(n)
        val denom = max(1, n - 1)
        for (i in 0 until n) w[i] = 0.5 - 0.5 * cos(TWO_PI * i / denom)
        return w
    }

    private class StftData(val mags: Array<DoubleArray>, val nperseg: Int, val hop: Int)

    private fun stftMagnitudes(x: DoubleArray, sr: Int): StftData {
        val (nperseg, hop) = stftParams(sr)
        val window = hann(nperseg)
        val pad = nperseg / 2
        val padded = DoubleArray(pad + x.size + pad)
        System.arraycopy(x, 0, padded, pad, x.size)
        val total = max(nperseg, padded.size)
        val nframes = 1 + (total - nperseg) / hop
        val bins = nperseg / 2 + 1
        val mags = Array(nframes) { DoubleArray(bins) }
        val re = DoubleArray(nperseg)
        val im = DoubleArray(nperseg)
        for (m in 0 until nframes) {
            val start = m * hop
            for (i in 0 until nperseg) {
                val idx = start + i
                re[i] = if (idx < padded.size) padded[idx] * window[i] else 0.0
                im[i] = 0.0
            }
            fft(re, im)
            for (k in 0 until bins) mags[m][k] = sqrt(re[k] * re[k] + im[k] * im[k])
        }
        return StftData(mags, nperseg, hop)
    }

    private fun medianPerBin(mags: Array<DoubleArray>, frames: List<Int>, bins: Int): DoubleArray {
        val profile = DoubleArray(bins)
        val vals = DoubleArray(max(1, frames.size))
        for (b in 0 until bins) {
            for ((i, m) in frames.withIndex()) vals[i] = mags[m][b]
            profile[b] = median(if (frames.size == vals.size) vals else vals.copyOf(frames.size))
        }
        return profile
    }

    private fun frameEnergies(mags: Array<DoubleArray>): DoubleArray = DoubleArray(mags.size) { m ->
        var sum = 0.0
        val row = mags[m]
        // skip DC and Hann leakage bins: constant offset/silence must not become the noise profile
        for (k in 2 until row.size) sum += row[k] * row[k]
        sum
    }

    private fun activeNoiseFrames(energies: DoubleArray): List<Int> {
        val n = energies.size
        var maxEnergy = 0.0
        for (e in energies) if (e > maxEnergy) maxEnergy = e
        if (maxEnergy <= 1e-12) return (0 until n).toList()
        val threshold = max(1e-12, maxEnergy * 1e-10)
        val active = ArrayList<Int>()
        for (i in 0 until n) if (energies[i] > threshold) active.add(i)
        return if (active.isEmpty()) (0 until n).toList() else active
    }

    fun estimateNoiseProfile(mags: Array<DoubleArray>, nperseg: Int): DoubleArray {
        val nframes = mags.size
        val bins = nperseg / 2 + 1
        if (nframes <= 0) return DoubleArray(bins)
        val energies = frameEnergies(mags)
        val active = activeNoiseFrames(energies)
        val order = active.sortedWith(compareBy<Int>({ energies[it] }, { it }))
        val nActive = order.size
        var count = if (nActive >= 8) max(3, ceil(nActive * 0.25).toInt()) else max(1, nActive / 5)
        count = max(1, min(count, nActive))
        return medianPerBin(mags, order.subList(0, count), bins)
    }

    fun captureNoiseProfile(pcm: ShortArray, sr: Int, startSec: Double? = null, endSec: Double? = null): DoubleArray {
        val x = toFloat(pcm)
        val stft = stftMagnitudes(x, sr)
        val mags = stft.mags
        val nperseg = stft.nperseg
        val hop = stft.hop
        val nframes = mags.size
        val bins = nperseg / 2 + 1
        if (nframes == 0) return DoubleArray(bins)
        val hasRange = startSec != null && endSec != null && !startSec.isNaN() && !endSec.isNaN() &&
            !startSec.isInfinite() && !endSec.isInfinite() && endSec - startSec > 0.01
        if (!hasRange) return estimateNoiseProfile(mags, nperseg)
        val lo = floor(max(0.0, startSec!!) * sr).toLong()
        val hi = ceil(endSec!! * sr).toLong()
        val frames = ArrayList<Int>()
        for (m in 0 until nframes) {
            val center = m.toLong() * hop
            if (center in lo..hi) frames.add(m)
        }
        if (frames.isEmpty()) {
            val near = round(max(0.0, startSec) * sr / hop).toInt()
            frames.add(max(0, min(nframes - 1, near)))
        }
        val energies = frameEnergies(mags)
        var maxEnergy = 0.0
        for (e in energies) if (e > maxEnergy) maxEnergy = e
        if (maxEnergy > 1e-12) {
            val threshold = max(1e-12, maxEnergy * 1e-10)
            val activeSelected = frames.filter { energies[it] > threshold }
            if (activeSelected.isNotEmpty()) {
                frames.clear()
                frames.addAll(activeSelected)
            }
        }
        return medianPerBin(mags, frames, bins)
    }

    private fun denoise(x: DoubleArray, sr: Int, strength: Double, noiseProfile: DoubleArray?): DoubleArray {
        val (nperseg, hop) = stftParams(sr)
        val window = hann(nperseg)
        val bins = nperseg / 2 + 1
        val s = max(0.0, min(1.0, strength))
        val alpha = 1.0 + 2.0 * s
        val floorGain = max(0.02, 0.12 - 0.10 * s)

        val pad = nperseg / 2
        val padded = DoubleArray(pad + x.size + pad + nperseg)
        System.arraycopy(x, 0, padded, pad, x.size)
        val total = max(nperseg, pad + x.size + pad)
        val nframes = 1 + (total - nperseg) / hop
        val specRe = Array(nframes) { DoubleArray(bins) }
        val specIm = Array(nframes) { DoubleArray(bins) }
        val mags = Array(nframes) { DoubleArray(bins) }
        val re = DoubleArray(nperseg)
        val im = DoubleArray(nperseg)
        for (m in 0 until nframes) {
            val start = m * hop
            for (i in 0 until nperseg) {
                val idx = start + i
                re[i] = if (idx < padded.size) padded[idx] * window[i] else 0.0
                im[i] = 0.0
            }
            fft(re, im)
            for (k in 0 until bins) {
                specRe[m][k] = re[k]
                specIm[m][k] = im[k]
                mags[m][k] = sqrt(re[k] * re[k] + im[k] * im[k])
            }
        }
        val noiseMag = if (noiseProfile != null && noiseProfile.size == bins) noiseProfile
        else estimateNoiseProfile(mags, nperseg)

        val gains = Array(nframes) { m ->
            DoubleArray(bins) { k ->
                val mg = mags[m][k]
                min(1.0, max(0.0, (mg - alpha * noiseMag[k]) / max(mg, 1e-12)))
            }
        }
        val outBuf = DoubleArray(padded.size)
        val wsum = DoubleArray(padded.size)
        val fullRe = DoubleArray(nperseg)
        val fullIm = DoubleArray(nperseg)
        for (m in 0 until nframes) {
            for (k in 0 until bins) {
                var sum = 0.0
                for (dy in -1..1) {
                    val mm = max(0, min(nframes - 1, m + dy))
                    val grow = gains[mm]
                    for (dx in -1..1) {
                        val kk = max(0, min(bins - 1, k + dx))
                        sum += grow[kk]
                    }
                }
                val g = max(floorGain, min(1.0, sum / 9.0))
                fullRe[k] = specRe[m][k] * g
                fullIm[k] = specIm[m][k] * g
                if (k != 0 && k != nperseg / 2) {
                    fullRe[nperseg - k] = fullRe[k]
                    fullIm[nperseg - k] = -fullIm[k]
                }
            }
            ifft(fullRe, fullIm)
            val start = m * hop
            for (i in 0 until nperseg) {
                val idx = start + i
                if (idx >= outBuf.size) break
                outBuf[idx] += fullRe[i] * window[i]
                wsum[idx] += window[i] * window[i]
            }
        }
        return DoubleArray(x.size) { i ->
            val idx = pad + i
            outBuf[idx] / max(wsum[idx], 1e-9)
        }
    }

    private fun agc(x: DoubleArray, sr: Int, targetDb: Double): Pair<DoubleArray, Int> {
        val n = x.size
        if (n == 0) return x to 0
        val target = 10.0.pow(targetDb / 20.0)
        val block = max(1, round(sr * 0.02).toInt())
        val nb = (n + block - 1) / block
        val desired = DoubleArray(nb)
        for (b in 0 until nb) {
            val a = b * block
            val e = min(n, a + block)
            var sum = 0.0
            for (i in a until e) sum += x[i] * x[i]
            val rms = if (e > a) sqrt(sum / (e - a)) else 0.0
            val g = target / max(rms, 1e-9)
            desired[b] = max(AGC_MIN_GAIN, min(AGC_MAX_GAIN, g))
        }
        val gains = DoubleArray(nb)
        var cur = desired[0]
        val dt = block / sr.toDouble()
        val attack = exp(-dt / 0.02)
        val release = exp(-dt / 0.25)
        for (b in 0 until nb) {
            val coef = if (desired[b] < cur) attack else release
            cur = coef * cur + (1.0 - coef) * desired[b]
            gains[b] = cur
        }
        val y = DoubleArray(n)
        var limited = 0
        val span = LIMITER_CEIL - LIMITER_KNEE
        for (i in 0 until n) {
            val pos = i / block.toDouble() - 0.5
            val b0 = floor(pos).toInt()
            val frac = pos - b0
            val g0 = gains[max(0, min(nb - 1, b0))]
            val g1 = gains[max(0, min(nb - 1, b0 + 1))]
            var v = x[i] * (g0 + (g1 - g0) * frac)
            val a = abs(v)
            if (a > LIMITER_KNEE) {
                limited++
                val comp = LIMITER_KNEE + span * tanh((a - LIMITER_KNEE) / span)
                v = if (v < 0) -comp else comp
            }
            y[i] = v
        }
        return y to limited
    }

    fun process(samplesIn: DoubleArray, sr: Int, settingsIn: AudioFilterSettings, noiseProfile: DoubleArray?): Pair<DoubleArray, FilterMetrics> {
        val s = settingsIn.normalized()
        var x = samplesIn.clone()
        var (inPeak, inRms) = stats(x)
        var metrics = FilterMetrics(
            active = false,
            peakInDb = toDb(inPeak), rmsInDb = toDb(inRms),
            peakOutDb = toDb(inPeak), rmsOutDb = toDb(inRms),
        )
        if (s.bypass || x.isEmpty()) return x to metrics
        metrics = metrics.copy(active = true)
        if (s.declick) {
            val (d, clicks) = declick(x)
            x = d
            metrics = metrics.copy(clicks = clicks)
        }
        var mean = 0.0
        for (v in x) mean += v
        mean /= x.size
        for (i in x.indices) x[i] -= mean
        for (st in filterStages(s, sr)) x = applyBiquad(x, coeffs(st.kind, st.f0, sr.toDouble(), st.q, st.gainDb))
        if (s.denoise) x = denoise(x, sr, s.denoiseStrength, noiseProfile)
        var limited = 0
        if (s.agc) {
            val (a, l) = agc(x, sr, s.agcTargetDb)
            x = a
            limited = l
        }
        metrics = metrics.copy(limited = limited)
        if (s.normalize) {
            val peak = stats(x).first
            if (peak > 1e-9) {
                val scale = NORMALIZE_PEAK / peak
                for (i in x.indices) x[i] *= scale
            }
        }
        val (outPeak, outRms) = stats(x)
        var clipped = 0
        for (i in x.indices) {
            if (abs(x[i]) > 1.0) {
                clipped++
                x[i] = max(-0.999969, min(0.999969, x[i]))
            }
        }
        metrics = metrics.copy(
            clippedOut = clipped,
            peakOutDb = toDb(outPeak),
            rmsOutDb = toDb(outRms),
        )
        return x to metrics
    }

    fun processPcm16(pcm: ShortArray, sr: Int, settingsIn: AudioFilterSettings, noiseProfile: DoubleArray?): ProcessedAudio {
        val s = settingsIn.normalized()
        var clipIn = 0
        for (v in pcm) if (v.toInt() >= 32767 || v.toInt() <= -32768) clipIn++
        val x = toFloat(pcm)
        val (y, metrics) = process(x, sr, s, noiseProfile)
        val out = if (s.bypass) pcm.clone() else toPcm(y)
        return ProcessedAudio(out, metrics.copy(clipIn = clipIn))
    }

    /** Mean power spectrum (peak per pixel column) in dBFS, 0..Nyquist. */
    fun computeAverageSpectrum(pcm: ShortArray, sr: Int, points: Int = 256): DoubleArray {
        val pts = max(2, points)
        val x = toFloat(pcm)
        val n = x.size
        val result = DoubleArray(pts) { -120.0 }
        if (n == 0) return result
        var fftSize = 1024
        if (n < fftSize) {
            fftSize = 32
            while (fftSize < n && fftSize < 1024) fftSize *= 2
        }
        val hop = max(1, fftSize / 2)
        val window = hann(fftSize)
        var cg = 0.0
        for (v in window) cg += v
        cg = max(1.0, cg)
        val bins = fftSize / 2 + 1
        val power = DoubleArray(bins)
        val nframes = if (n > fftSize) 1 + (n - fftSize + hop - 1) / hop else 1
        val re = DoubleArray(fftSize)
        val im = DoubleArray(fftSize)
        for (m in 0 until nframes) {
            val start = m * hop
            for (i in 0 until fftSize) {
                val idx = start + i
                re[i] = if (idx < n) x[idx] * window[i] else 0.0
                im[i] = 0.0
            }
            fft(re, im)
            for (k in 0 until bins) {
                val mag = sqrt(re[k] * re[k] + im[k] * im[k]) * (2.0 / cg)
                power[k] += mag * mag
            }
        }
        val framesDiv = max(1, nframes)
        for (k in 0 until bins) power[k] = power[k] / framesDiv
        for (px in 0 until pts) {
            var k0 = floor(px * bins.toDouble() / pts).toInt()
            var k1 = ceil((px + 1) * bins.toDouble() / pts).toInt()
            k0 = min(bins - 1, max(0, k0))
            k1 = min(bins, max(k0 + 1, k1))
            var best = 0.0
            for (k in k0 until k1) if (power[k] > best) best = power[k]
            result[px] = 10.0 * log10(best + 1e-12)
        }
        return result
    }
}

/* ---------------------------------------------------------------------- */
/* WAV helpers (PCM16 only, same rules as the desktop clients)            */
/* ---------------------------------------------------------------------- */
data class WavData(val pcm: ShortArray, val sampleRate: Int, val channels: Int) {
    val durationS: Float get() = if (sampleRate > 0) pcm.size / sampleRate.toFloat() else 0f
}

fun readWavBytes(bytes: ByteArray): WavData {
    if (bytes.size < 44 || String(bytes, 0, 4, Charsets.US_ASCII) != "RIFF" ||
        String(bytes, 8, 4, Charsets.US_ASCII) != "WAVE"
    ) throw IllegalArgumentException("не WAV-файл")
    val buf = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
    var pos = 12
    var audioFormat = -1
    var channels = 0
    var sampleRate = 0
    var bits = 0
    var dataOffset = -1
    var dataLength = 0
    while (pos + 8 <= bytes.size) {
        val id = String(bytes, pos, 4, Charsets.US_ASCII)
        val size = buf.getInt(pos + 4)
        val body = pos + 8
        if (size < 0 || body > bytes.size) break
        when (id) {
            "fmt " -> {
                if (size >= 16 && body + 16 <= bytes.size) {
                    audioFormat = buf.getShort(body).toInt() and 0xffff
                    channels = buf.getShort(body + 2).toInt() and 0xffff
                    sampleRate = buf.getInt(body + 4)
                    bits = buf.getShort(body + 14).toInt() and 0xffff
                }
            }
            "data" -> {
                dataOffset = body
                dataLength = min(size, bytes.size - body)
            }
        }
        pos = body + size + (size and 1)
        if (dataOffset >= 0 && audioFormat > 0) break
    }
    if (audioFormat != 1 || bits != 16) {
        throw IllegalArgumentException("підтримуються лише WAV PCM 16 біт (тут формат $audioFormat, $bits біт)")
    }
    if (channels < 1 || sampleRate <= 0 || dataOffset < 0) {
        throw IllegalArgumentException("пошкоджений WAV-заголовок")
    }
    val frames = dataLength / (2 * channels)
    val pcm = ShortArray(frames)
    var o = dataOffset
    for (i in 0 until frames) {
        var sum = 0
        for (c in 0 until channels) {
            val lo = bytes[o].toInt() and 0xff
            val hi = bytes[o + 1].toInt()
            val value = (hi shl 8) or lo
            sum += value.toShort().toInt()
            o += 2
        }
        pcm[i] = (sum / channels).toShort()
    }
    return WavData(pcm, sampleRate, channels)
}

fun writeWavBytes(sampleRate: Int, pcm: ShortArray): ByteArray {
    val dataLength = pcm.size * 2
    val out = ByteArray(44 + dataLength)
    val buf = ByteBuffer.wrap(out).order(ByteOrder.LITTLE_ENDIAN)
    fun ascii(s: String) { buf.put(s.toByteArray(Charsets.US_ASCII)) }
    ascii("RIFF")
    buf.putInt(36 + dataLength)
    ascii("WAVE")
    ascii("fmt ")
    buf.putInt(16)
    buf.putShort(1)
    buf.putShort(1)
    buf.putInt(sampleRate)
    buf.putInt(sampleRate * 2)
    buf.putShort(2)
    buf.putShort(16)
    ascii("data")
    buf.putInt(dataLength)
    for (sample in pcm) buf.putShort(sample)
    return out
}
