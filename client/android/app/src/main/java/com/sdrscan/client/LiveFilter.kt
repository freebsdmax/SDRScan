// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.cos
import kotlin.math.exp
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.round
import kotlin.math.sin
import kotlin.math.sqrt
import kotlin.math.tanh

data class LiveFilterMode(val key: String, val label: String)

val LIVE_MODES = listOf(
    LiveFilterMode("off", "Вимкнено"),
    LiveFilterMode("speech", "Очищення мовлення (як в аналізі)"),
    LiveFilterMode("voice", "Голос / рація (300–3400 Гц)"),
    LiveFilterMode("air", "Авіа / AM (150–3500 Гц)"),
    LiveFilterMode("fm", "FM-мовлення (30–15000 Гц)"),
    LiveFilterMode("custom", "Користувацький…"),
)
val LIVE_MODE_KEYS = LIVE_MODES.map { it.key }
val LIVE_MODE_LABELS = LIVE_MODES.map { it.label }

fun normalizeLiveMode(mode: String?): String {
    val value = (mode ?: "off").trim().lowercase()
    return if (value in LIVE_MODE_KEYS) value else "off"
}

/** Neutral custom filter: selecting Custom changes nothing until configured. */
fun defaultLiveCustomSettings(): AudioFilterSettings = AudioFilterSettings(
    bypass = false,
    preset = "custom",
    highpassHz = 0.0,
    lowpassHz = 0.0,
    notch50 = false,
    notch60 = false,
    toneNotch = false,
    toneNotchHz = 3200.0,
    toneNotchQ = 30.0,
    denoise = false,
    denoiseStrength = 0.6,
    agc = false,
    agcTargetDb = -16.0,
    normalize = false,
    declick = false,
    eq = List(EQ_BANDS) { 0.0 },
).normalized()

/** Sanitise saved custom live settings; migrate an untouched analysis-default copy. */
fun normalizeLiveCustomSettings(settings: AudioFilterSettings?): AudioFilterSettings {
    if (settings == null) return defaultLiveCustomSettings()
    val s = settings.normalized()
    val untouchedDefault = s.preset == "custom" &&
        abs(s.highpassHz - 120.0) < 0.01 &&
        abs(s.lowpassHz - 3700.0) < 0.01 &&
        s.denoise && abs(s.denoiseStrength - 0.6) < 0.01 &&
        s.normalize &&
        !s.notch50 && !s.notch60 && !s.toneNotch && !s.declick && !s.agc &&
        s.eq.all { abs(it) < 0.01 }
    return if (untouchedDefault) defaultLiveCustomSettings() else s
}

/**
 * Streaming cleanup for live Spectrum audio (16 kHz mono PCM16).
 * Mirrors client/linux/sdrscan_gtk/live_filter.py and Windows LiveFilter.cs.
 */
class LiveAudioFilter(mode: String? = "off", custom: AudioFilterSettings? = null) {
    companion object {
        const val SAMPLE_RATE = 16000
        private const val GATE_STRENGTH = 0.6
        private const val LIMITER_KNEE = 0.75
        private const val LIMITER_CEIL = 0.95
        private const val RING_FRAMES = 125
        private const val PROFILE_UPDATE_FRAMES = 16
        private const val AGC_BLOCK = 320
        private val AGC_ATTACK = exp(-0.02 / 0.02)
        private val AGC_RELEASE = exp(-0.02 / 0.25)
        private val BUTTER_Q = doubleArrayOf(0.541196100146197, 1.306562964876377)
        private const val NOTCH_Q_MAINS = 20.0
        private const val EQ_Q = 1.41
        private val BANDS = mapOf(
            "speech" to (120.0 to 3700.0),
            "voice" to (300.0 to 3400.0),
            "air" to (150.0 to 3500.0),
            "fm" to (30.0 to 15000.0),
        )
    }

    private class Stage(
        val b0: Double, val b1: Double, val b2: Double,
        val a1: Double, val a2: Double,
    ) {
        var s1 = 0.0
        var s2 = 0.0
    }

    var mode: String = "off"
        private set
    var customSettings: AudioFilterSettings = defaultLiveCustomSettings()
        private set

    private val stages = ArrayList<Stage>()
    private val nperseg: Int
    private val hop: Int
    private val bins: Int
    private val window: DoubleArray
    private val norm: DoubleArray
    private val inHist: DoubleArray
    private val ola: DoubleArray
    private val prevRaw: DoubleArray
    private val ringMags: Array<DoubleArray>
    private val ringEnergies: DoubleArray
    private val pending = ArrayList<Double>()
    private var gateStrength = GATE_STRENGTH
    private var alpha = 0.0
    private var floorGain = 0.0
    private var ringCount = 0
    private var ringPos = 0
    private var profileAge = 0
    private var noiseProfile: DoubleArray? = null
    private var gate = false
    private var declickOn = false
    private var agcOn = false
    private var customBypass = false
    private var agcTarget = 1.0
    private var dcPrev2 = 0.0
    private var dcPrev1 = 0.0
    private var dcEma = 0.001
    private var agcPos = 0
    private var agcSum = 0.0
    private var agcFrom = 1.0
    private var agcTo = 1.0

    init {
        if (custom != null) customSettings = normalizeLiveCustomSettings(custom)
        val (n, h) = AudioFilter.stftParams(SAMPLE_RATE)
        nperseg = n
        hop = h
        bins = nperseg / 2 + 1
        window = DoubleArray(nperseg) { i ->
            0.5 - 0.5 * cos(2.0 * PI * i / max(1, nperseg - 1))
        }
        norm = DoubleArray(hop)
        for (j in 0 until 4) {
            for (i in 0 until hop) {
                val w = window[j * hop + i]
                norm[i] += w * w
            }
        }
        for (i in 0 until hop) norm[i] = max(norm[i], 1e-9)
        inHist = DoubleArray(nperseg)
        ola = DoubleArray(nperseg)
        prevRaw = DoubleArray(bins)
        ringMags = Array(RING_FRAMES) { DoubleArray(bins) }
        ringEnergies = DoubleArray(RING_FRAMES)
        setMode(mode)
    }

    fun setCustomSettings(settings: AudioFilterSettings) {
        customSettings = normalizeLiveCustomSettings(settings)
        if (mode == "custom") setMode("custom")
    }

    fun setMode(modeIn: String?, custom: AudioFilterSettings? = null) {
        if (custom != null) customSettings = normalizeLiveCustomSettings(custom)
        val m = normalizeLiveMode(modeIn)
        mode = m
        stages.clear()
        declickOn = false
        agcOn = false
        customBypass = false
        gate = false
        resetStreamState()
        if (m == "off") return

        val sr = SAMPLE_RATE.toDouble()
        val limit = sr * 0.49
        if (m == "custom") {
            val s = customSettings
            customBypass = s.bypass
            buildCustomStages(s, sr, limit)
            declickOn = s.declick
            gateStrength = s.denoiseStrength
            gate = s.denoise
            agcOn = s.agc
            agcTarget = 10.0.pow(s.agcTargetDb / 20.0)
            resetGateBuffers()
            return
        }
        val (hp, lp) = BANDS[m] ?: (20.0 to 0.0)
        if (hp > 0.0 && hp < limit) for (q in BUTTER_Q) stages.add(makeStage('h', hp, sr, q))
        if (lp > 0.0 && lp < limit) for (q in BUTTER_Q) stages.add(makeStage('l', lp, sr, q))
        gateStrength = GATE_STRENGTH
        resetGateBuffers()
        gate = m == "speech"
    }

    private fun buildCustomStages(s: AudioFilterSettings, sr: Double, limit: Double) {
        if (s.highpassHz > 0.0 && s.highpassHz < limit) {
            for (q in BUTTER_Q) stages.add(makeStage('h', s.highpassHz, sr, q))
        }
        if (s.lowpassHz > 0.0 && s.lowpassHz < limit) {
            for (q in BUTTER_Q) stages.add(makeStage('l', s.lowpassHz, sr, q))
        }
        if (s.notch50) {
            for (h in 1..4) {
                val f = 50.0 * h
                if (f < limit) {
                    stages.add(makeStage('n', f, sr, NOTCH_Q_MAINS))
                    stages.add(makeStage('n', f, sr, NOTCH_Q_MAINS))
                }
            }
        }
        if (s.notch60) {
            for (h in 1..4) {
                val f = 60.0 * h
                if (f < limit) {
                    stages.add(makeStage('n', f, sr, NOTCH_Q_MAINS))
                    stages.add(makeStage('n', f, sr, NOTCH_Q_MAINS))
                }
            }
        }
        if (s.toneNotch && s.toneNotchHz >= 10.0 && s.toneNotchHz < limit) {
            val q = max(1.0, min(200.0, s.toneNotchQ))
            stages.add(makeStage('n', s.toneNotchHz, sr, q))
            stages.add(makeStage('n', s.toneNotchHz, sr, q))
        }
        for (i in EQ_FREQS.indices) {
            val gain = s.eq.getOrElse(i) { 0.0 }
            if (abs(gain) >= 0.05 && EQ_FREQS[i] < limit) {
                stages.add(makeStage('p', EQ_FREQS[i], sr, EQ_Q, gain))
            }
        }
    }

    private fun resetStreamState() {
        pending.clear()
        dcPrev2 = 0.0
        dcPrev1 = 0.0
        dcEma = 0.001
        agcPos = 0
        agcSum = 0.0
        agcFrom = 1.0
        agcTo = 1.0
    }

    private fun resetGateBuffers() {
        inHist.fill(0.0)
        ola.fill(0.0)
        prevRaw.fill(0.0)
        for (row in ringMags) row.fill(0.0)
        ringEnergies.fill(0.0)
        ringCount = 0
        ringPos = 0
        profileAge = PROFILE_UPDATE_FRAMES
        noiseProfile = null
        val strength = max(0.0, min(1.0, gateStrength))
        alpha = 1.0 + 2.0 * strength
        floorGain = max(0.02, 0.12 - 0.10 * strength)
    }

    private fun makeStage(kind: Char, f0: Double, sr: Double, q: Double, gainDb: Double = 0.0): Stage {
        val w0 = 2.0 * PI * f0 / sr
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
                val a = sinw / (2.0 * q)
                b0 = (1.0 + cosw) * 0.5; b1 = -(1.0 + cosw); b2 = (1.0 + cosw) * 0.5
                a0 = 1.0 + a; a1 = -2.0 * cosw; a2 = 1.0 - a
            }
            'l' -> {
                val a = sinw / (2.0 * q)
                b0 = (1.0 - cosw) * 0.5; b1 = 1.0 - cosw; b2 = (1.0 - cosw) * 0.5
                a0 = 1.0 + a; a1 = -2.0 * cosw; a2 = 1.0 - a
            }
            'n' -> {
                val a = sinw / (2.0 * q)
                b0 = 1.0; b1 = -2.0 * cosw; b2 = 1.0
                a0 = 1.0 + a; a1 = -2.0 * cosw; a2 = 1.0 - a
            }
            else -> {
                val lin = 10.0.pow(gainDb / 40.0)
                val a = sinw / (2.0 * EQ_Q)
                b0 = 1.0 + a * lin; b1 = -2.0 * cosw; b2 = 1.0 - a * lin
                a0 = 1.0 + a / lin; a1 = -2.0 * cosw; a2 = 1.0 - a / lin
            }
        }
        return Stage(b0 / a0, b1 / a0, b2 / a0, a1 / a0, a2 / a0)
    }

    private fun runBiquads(xIn: DoubleArray): DoubleArray {
        var x = xIn
        for (st in stages) {
            val y = DoubleArray(x.size)
            var s1 = st.s1
            var s2 = st.s2
            for (i in x.indices) {
                val v = x[i]
                val o = st.b0 * v + s1
                s1 = st.b1 * v - st.a1 * o + s2
                s2 = st.b2 * v - st.a2 * o
                y[i] = o
            }
            st.s1 = s1
            st.s2 = s2
            x = y
        }
        return x
    }

    private fun declickChunk(x: DoubleArray): DoubleArray {
        val y = DoubleArray(x.size)
        for (i in x.indices) {
            val v = x[i]
            val center = dcPrev1
            val d2 = center - 0.5 * (dcPrev2 + v)
            val threshold = max(0.03, 6.0 * 1.4826 * dcEma)
            if (abs(d2) > threshold) {
                y[i] = 0.5 * (dcPrev2 + v)
            } else {
                y[i] = center
                dcEma = dcEma * 0.98 + abs(d2) * 0.02
            }
            dcPrev2 = center
            dcPrev1 = v
        }
        return y
    }

    private fun agcChunk(x: DoubleArray): DoubleArray {
        val y = DoubleArray(x.size)
        for (i in x.indices) {
            val v = x[i]
            val frac = (agcPos + 0.5) / AGC_BLOCK
            val gain = agcFrom + (agcTo - agcFrom) * frac
            y[i] = v * gain
            agcSum += v * v
            agcPos++
            if (agcPos >= AGC_BLOCK) {
                val rms = sqrt(agcSum / AGC_BLOCK)
                var desired = agcTarget / max(rms, 1e-9)
                desired = max(0.05, min(50.0, desired))
                val coef = if (desired < agcTo) AGC_ATTACK else AGC_RELEASE
                val newGain = coef * agcTo + (1.0 - coef) * desired
                agcFrom = agcTo
                agcTo = newGain
                agcPos = 0
                agcSum = 0.0
            }
        }
        return y
    }

    private fun fftInverse(re: DoubleArray, im: DoubleArray) {
        val n = re.size
        for (i in 0 until n) im[i] = -im[i]
        AudioFilter.fftRadix2(re, im)
        val inv = 1.0 / n
        for (i in 0 until n) {
            re[i] *= inv
            im[i] = -im[i] * inv
        }
    }

    private fun updateNoiseProfile() {
        val n = ringCount
        val energies = DoubleArray(n)
        var maxEnergy = 0.0
        for (i in 0 until n) {
            energies[i] = ringEnergies[i]
            if (energies[i] > maxEnergy) maxEnergy = energies[i]
        }
        val active = ArrayList<Int>(n)
        if (maxEnergy <= 1e-12) {
            for (i in 0 until n) active.add(i)
        } else {
            val threshold = max(1e-12, maxEnergy * 1e-10)
            for (i in 0 until n) if (energies[i] > threshold) active.add(i)
            if (active.isEmpty()) for (i in 0 until n) active.add(i)
        }
        val nActive = active.size
        var count = if (nActive >= 8) max(3, ceil(nActive * 0.25).toInt()) else max(1, nActive / 5)
        count = max(1, min(count, nActive))
        active.sortWith(compareBy<Int>({ energies[it] }, { it }))
        val profile = DoubleArray(bins)
        val vals = DoubleArray(count)
        for (b in 0 until bins) {
            for (i in 0 until count) vals[i] = ringMags[active[i]][b]
            vals.sort()
            val mid = count / 2
            profile[b] = if (count % 2 == 1) vals[mid] else 0.5 * (vals[mid - 1] + vals[mid])
        }
        noiseProfile = profile
        profileAge = 0
    }

    private fun gateChunk(x: DoubleArray): DoubleArray {
        val outs = ArrayList<Double>()
        for (v in x) {
            pending.add(v)
            while (pending.size >= hop) {
                val n = nperseg
                for (i in 0 until n - hop) inHist[i] = inHist[i + hop]
                for (j in 0 until hop) inHist[n - hop + j] = pending[j]
                pending.subList(0, hop).clear()

                val re = DoubleArray(n)
                val im = DoubleArray(n)
                for (k in 0 until n) re[k] = inHist[k] * window[k]
                AudioFilter.fftRadix2(re, im)
                val mag = DoubleArray(bins)
                var energy = 0.0
                for (k in 0 until bins) {
                    mag[k] = sqrt(re[k] * re[k] + im[k] * im[k])
                    if (k >= 2) energy += mag[k] * mag[k]
                }
                val pos = ringPos
                System.arraycopy(mag, 0, ringMags[pos], 0, bins)
                ringEnergies[pos] = energy
                ringPos = (pos + 1) % RING_FRAMES
                ringCount = min(RING_FRAMES, ringCount + 1)
                profileAge++
                if (ringCount >= 4 && (noiseProfile == null || profileAge >= PROFILE_UPDATE_FRAMES)) {
                    updateNoiseProfile()
                }
                val raw = DoubleArray(bins)
                val noise = noiseProfile
                for (k in 0 until bins) {
                    val mg = mag[k]
                    val threshold = if (noise != null) alpha * noise[k] else 0.0
                    raw[k] = min(1.0, max(0.0, (mg - threshold) / max(mg, 1e-12)))
                }
                val smooth = DoubleArray(bins)
                for (k in 0 until bins) {
                    var prevSum = 0.0
                    var curSum = 0.0
                    for (d in -1..1) {
                        val kk = max(0, min(bins - 1, k + d))
                        prevSum += prevRaw[kk]
                        curSum += raw[kk]
                    }
                    smooth[k] = max(floorGain, min(1.0, (prevSum + 2.0 * curSum) / 9.0))
                }
                System.arraycopy(raw, 0, prevRaw, 0, bins)
                val yRe = DoubleArray(n)
                val yIm = DoubleArray(n)
                for (k in 0 until bins) {
                    val g = smooth[k]
                    yRe[k] = re[k] * g
                    yIm[k] = im[k] * g
                    if (k != 0 && k != n / 2) {
                        yRe[n - k] = yRe[k]
                        yIm[n - k] = -yIm[k]
                    }
                }
                fftInverse(yRe, yIm)
                for (k in 0 until n) ola[k] += yRe[k] * window[k]
                for (k in 0 until hop) outs.add(ola[k] / norm[k])
                for (i in 0 until n - hop) ola[i] = ola[i + hop]
                for (i in n - hop until n) ola[i] = 0.0
            }
        }
        return outs.toDoubleArray()
    }

    /** Filters 16 kHz mono PCM16 bytes; non-aligned lengths are preserved by hopping. */
    fun processPcm16(pcm: ByteArray): ByteArray {
        if (mode == "off" || (mode == "custom" && customBypass) || pcm.size < 2) return pcm
        if (mode == "custom" && stages.isEmpty() && !declickOn && !gate && !agcOn) return pcm
        val usable = pcm.size - (pcm.size % 2)
        val n = usable / 2
        var x = DoubleArray(n) { i ->
            val lo = pcm[2 * i].toInt() and 0xff
            val hi = pcm[2 * i + 1].toInt()
            ((hi shl 8) or lo).toShort() / 32768.0
        }
        if (mode == "custom" && declickOn) x = declickChunk(x)
        x = runBiquads(x)
        if (gate) {
            x = gateChunk(x)
            if (x.isEmpty()) return ByteArray(0)
        }
        if (mode == "custom" && agcOn) x = agcChunk(x)
        val span = LIMITER_CEIL - LIMITER_KNEE
        val out = ByteArray(x.size * 2)
        for (i in x.indices) {
            var v = x[i]
            val a = abs(v)
            if (a > LIMITER_KNEE) {
                val comp = LIMITER_KNEE + span * tanh((a - LIMITER_KNEE) / span)
                v = if (v < 0) -comp else comp
            }
            v = max(-0.999969, min(0.999969, v))
            val s = round(v * 32767.0).toInt().toShort()
            out[2 * i] = (s.toInt() and 0xff).toByte()
            out[2 * i + 1] = ((s.toInt() shr 8) and 0xff).toByte()
        }
        return out
    }
}
