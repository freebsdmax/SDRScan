// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import android.graphics.Bitmap
import android.media.MediaPlayer
import android.os.Environment
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Checkbox
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ColorFilter
import androidx.compose.ui.graphics.ColorMatrix
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.clipRect
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.net.URL
import java.util.Locale
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.cos
import kotlin.math.floor
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.min
import kotlin.math.round
import kotlin.math.roundToInt
import kotlin.math.sqrt

private val AnaBg = Color(0xFF0E151D)
private val AnaPanel = Color(0xFF141C26)
private val AnaText = Color(0xFFE6EDF3)
private val AnaMuted = Color(0xFF8B98A5)
private val AnaLine = Color(0xFF2A3948)

private const val TV_ANALYSIS_PREFS_KEY = "audio_filter"
private val TV_ANALYSIS_FFTS = listOf(256, 512, 1024, 2048)
private val TV_ANALYSIS_FPS = listOf(5, 10, 15, 20, 30)
private val TV_ANALYSIS_AVGS = listOf(1, 2, 3, 4, 6, 8, 10, 12)
private val TV_EMPTY_PCM = ShortArray(0)

private data class TvAnalysisSource(
    val key: String,
    val label: String,
    val url: String?,
    val path: String?,
)

private class TvAnalysisPlayer {
    private var mp: MediaPlayer? = null
    private var loop = false
    private var volume = 1f

    fun setLooping(enabled: Boolean) {
        loop = enabled
        try { mp?.isLooping = enabled } catch (_: Exception) { }
    }

    fun setVolume(v: Float) {
        volume = v.coerceIn(0f, 1f)
        try { mp?.setVolume(volume, volume) } catch (_: Exception) { }
    }

    fun load(path: String, positionMs: Int, play: Boolean) {
        release()
        try {
            val player = MediaPlayer()
            player.setDataSource(path)
            player.prepare()
            try { player.isLooping = loop } catch (_: Exception) { }
            try { player.setVolume(volume, volume) } catch (_: Exception) { }
            val duration = player.duration
            if (positionMs in 1 until duration) player.seekTo(positionMs)
            if (play) player.start()
            mp = player
        } catch (_: Exception) { mp = null }
    }

    fun isPlaying(): Boolean = try { mp?.isPlaying == true } catch (_: Exception) { false }
    fun durationMs(): Int = try { mp?.duration ?: 0 } catch (_: Exception) { 0 }
    fun positionMs(): Int = try { mp?.currentPosition ?: 0 } catch (_: Exception) { 0 }
    fun start() { try { mp?.start() } catch (_: Exception) { } }
    fun pause() { try { if (mp?.isPlaying == true) mp?.pause() } catch (_: Exception) { } }
    fun seekTo(ms: Int) { try { mp?.seekTo(ms) } catch (_: Exception) { } }

    fun release() {
        try { mp?.release() } catch (_: Exception) { }
        mp = null
    }
}

private fun tvFmtTime(seconds: Float): String {
    val s = max(0f, seconds)
    val total = s.toInt()
    val minutes = total / 60
    val secs = s - minutes * 60
    return String.format(Locale.US, "%d:%04.1f", minutes, secs)
}

private fun tvFmtNum(value: Double): String {
    val r = round(value * 1000.0) / 1000.0
    return if (r == round(r)) r.toInt().toString() else String.format(Locale.US, "%.3f", r).trimEnd('0').trimEnd('.')
}

private fun tvDenoiseLabel(value: Double): String {
    val level = when {
        value < 0.34 -> "м’яко"
        value < 0.67 -> "середньо"
        else -> "сильно"
    }
    return "сила: $level (${round(value * 100).toInt()}%)"
}

private fun tvLoadFilterSettings(prefs: android.content.SharedPreferences): AudioFilterSettings {
    val raw = prefs.getString(TV_ANALYSIS_PREFS_KEY, null) ?: return AudioFilterSettings().normalized()
    return try {
        AudioFilterSettings.fromJson(org.json.JSONObject(raw)).normalized()
    } catch (_: Exception) {
        AudioFilterSettings().normalized()
    }
}

private fun tvBuildPalette(): IntArray {
    val stops = arrayOf(
        0 to intArrayOf(6, 10, 26),
        55 to intArrayOf(14, 44, 116),
        105 to intArrayOf(0, 132, 205),
        150 to intArrayOf(30, 200, 160),
        190 to intArrayOf(240, 220, 60),
        225 to intArrayOf(255, 112, 22),
        248 to intArrayOf(255, 255, 255),
        255 to intArrayOf(255, 255, 255),
    )
    val out = IntArray(256)
    for (v in 0 until 256) {
        var i = 1
        while (i < stops.size - 1 && stops[i].first < v) i++
        val (pa, ca) = stops[i - 1]
        val (pb, cb) = stops[i]
        val span = max(1, pb - pa)
        val t = ((v - pa).toFloat() / span).coerceIn(0f, 1f)
        val r = round(ca[0] + (cb[0] - ca[0]) * t).toInt()
        val g = round(ca[1] + (cb[1] - ca[1]) * t).toInt()
        val b = round(ca[2] + (cb[2] - ca[2]) * t).toInt()
        out[v] = (0xFF shl 24) or (r shl 16) or (g shl 8) or b
    }
    return out
}

private val TV_ANALYSIS_PALETTE = tvBuildPalette()

private fun tvWaveformColumns(samples: ShortArray, columns: Int): FloatArray {
    val out = FloatArray(columns * 2)
    val n = samples.size
    if (n == 0 || columns <= 0) return out
    for (x in 0 until columns) {
        val a = (x.toLong() * n / columns).toInt().coerceIn(0, n - 1)
        var b = ((x + 1).toLong() * n / columns).toInt().coerceIn(0, n)
        if (b <= a) b = min(n, a + 1)
        var lo = Short.MAX_VALUE.toInt()
        var hi = Short.MIN_VALUE.toInt()
        for (i in a until b) {
            val v = samples[i].toInt()
            if (v < lo) lo = v
            if (v > hi) hi = v
        }
        out[x * 2] = lo / 32768f
        out[x * 2 + 1] = hi / 32768f
    }
    return out
}

private fun tvSpectrogramBitmap(samples: ShortArray, fftSizeIn: Int, width: Int, height: Int): ImageBitmap? {
    if (width <= 0 || height <= 0) return null
    val fftSize = if (fftSizeIn > 0 && (fftSizeIn and (fftSizeIn - 1)) == 0) fftSizeIn else 1024
    val pixels = IntArray(width * height)
    val bg = (0xFF shl 24) or (10 shl 16) or (15 shl 8) or 23
    pixels.fill(bg)
    val n = samples.size
    if (n == 0) return Bitmap.createBitmap(pixels, width, height, Bitmap.Config.ARGB_8888).asImageBitmap()
    val halfBins = fftSize / 2
    val window = DoubleArray(fftSize) { 0.5 - 0.5 * cos(2.0 * PI * it / max(1, fftSize - 1)) }
    var cg = 0.0
    for (w in window) cg += w
    cg = max(1.0, cg)
    val rowLo = IntArray(height)
    val rowHi = IntArray(height)
    for (y in 0 until height) {
        val fHigh = (height - y) / height.toDouble() * halfBins
        val fLow = (height - y - 1) / height.toDouble() * halfBins
        val k0 = floor(fLow).toInt()
        var k1 = ceil(fHigh).toInt() - 1
        if (k1 < k0) k1 = k0
        rowLo[y] = k0.coerceIn(0, halfBins - 1)
        rowHi[y] = k1.coerceIn(0, halfBins - 1)
    }
    val hop = max(1, n / width)
    val re = DoubleArray(fftSize)
    val im = DoubleArray(fftSize)
    val loDb = -95.0
    val dbRange = 90.0
    for (x in 0 until width) {
        val start = x * hop - fftSize / 2
        for (i in 0 until fftSize) {
            val idx = start + i
            re[i] = if (idx in 0 until n) samples[idx] / 32768.0 * window[i] else 0.0
            im[i] = 0.0
        }
        AudioFilter.fftRadix2(re, im)
        for (y in 0 until height) {
            var maxMag = 0.0
            for (k in rowLo[y]..rowHi[y]) {
                val mag = sqrt(re[k] * re[k] + im[k] * im[k])
                if (mag > maxMag) maxMag = mag
            }
            val amp = 2.0 * maxMag / cg
            val db = 20.0 * log10(amp + 1e-12)
            val sv = ((db - loDb) / dbRange * 255.0).let {
                if (it < 0.0) 0 else if (it > 255.0) 255 else round(it).toInt()
            }
            pixels[y * width + x] = TV_ANALYSIS_PALETTE[sv]
        }
    }
    return Bitmap.createBitmap(pixels, width, height, Bitmap.Config.ARGB_8888).asImageBitmap()
}

@Composable
private fun TvVerticalSlider(
    label: String,
    value: Float,
    range: ClosedFloatingPointRange<Float>,
    valueText: String,
    onChange: (Float) -> Unit,
) {
    Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.fillMaxWidth()) {
        Text(valueText, color = Accent, fontSize = 9.sp, maxLines = 1)
        Slider(
            value = value.coerceIn(range.start, range.endInclusive),
            onValueChange = onChange,
            valueRange = range,
            colors = SliderDefaults.colors(
                thumbColor = Accent,
                activeTrackColor = Accent,
                inactiveTrackColor = Color(0xFF3A4A5A),
                disabledInactiveTrackColor = Color(0xFF2A3948),
            ),
            modifier = Modifier.fillMaxWidth().height(26.dp),
        )
        Text(label, color = AnaMuted, fontSize = 9.sp, maxLines = 1)
    }
}

@Composable
private fun AnalysisCheckRow(label: String, checked: Boolean, onChange: (Boolean) -> Unit) {
    Row(
        Modifier.fillMaxWidth().clickable { onChange(!checked) },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Checkbox(checked = checked, onCheckedChange = onChange, modifier = Modifier.size(22.dp))
        Text(label, color = AnaText, fontSize = 9.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun NumberCell(
    label: String,
    value: Double,
    modifier: Modifier = Modifier,
    onChange: (Double) -> Unit,
) {
    var text by remember(value) { mutableStateOf(tvFmtNum(value)) }
    Column(modifier) {
        if (label.isNotEmpty()) Text(label, color = AnaMuted, fontSize = 8.sp, maxLines = 1)
        CompactField(
            value = text,
            onChange = { raw ->
                text = raw
                val parsed = raw.trim().replace(',', '.').toDoubleOrNull()
                if (parsed != null && parsed.isFinite()) onChange(parsed)
            },
            modifier = Modifier.fillMaxWidth(),
            fontSize = 9,
        )
    }
}

@Composable
private fun NumberRow(label: String, value: Double, onChange: (Double) -> Unit) {
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        Text(label, color = AnaMuted, fontSize = 9.sp, modifier = Modifier.weight(1f), maxLines = 1)
        NumberCell("", value, Modifier.width(54.dp), onChange)
    }
}

@Composable
fun TvAnalysisTab(signals: List<Recording>, local: List<LocalRecording>) {
    val context = LocalContext.current
    val prefs = remember { context.getSharedPreferences("sdrscan", android.content.Context.MODE_PRIVATE) }
    val baseUrl by SdrState.baseUrl.collectAsState()
    val scope = rememberCoroutineScope()
    val iqRecordings by SdrState.iqRecordings.collectAsState()
    val player = remember {
        TvAnalysisPlayer().also { it.setLooping(prefs.getBoolean("analysis_loop", false)) }
    }
    DisposableEffect(Unit) { onDispose { player.release() } }

    var loop by remember { mutableStateOf(prefs.getBoolean("analysis_loop", false)) }
    LaunchedEffect(loop) {
        player.setLooping(loop)
        prefs.edit().putBoolean("analysis_loop", loop).apply()
    }

    val sources = remember(signals, local, baseUrl) {
        val out = ArrayList<TvAnalysisSource>()
        signals.forEach { rec ->
            if (baseUrl.isNotBlank()) {
                out.add(
                    TvAnalysisSource(
                        key = "srv:${rec.id}",
                        label = "[сервер] ${rec.display()}",
                        url = "$baseUrl/api/recordings/${rec.id}/audio",
                        path = null,
                    )
                )
            }
        }
        local.forEach { rec ->
            if (rec.path.isNotBlank() && File(rec.path).exists()) {
                out.add(
                    TvAnalysisSource(
                        key = "loc:${rec.id}",
                        label = "[локально] ${rec.display()}",
                        url = null,
                        path = rec.path,
                    )
                )
            }
        }
        out
    }

    var selectedWavKey by remember { mutableStateOf<String?>(null) }
    var showWavPicker by remember { mutableStateOf(false) }
    var showIqDialog by remember { mutableStateOf(false) }
    var showIqManager by remember { mutableStateOf(false) }
    var showIqDirInfo by remember { mutableStateOf(false) }
    var selectedIqId by remember { mutableStateOf<String?>(null) }
    var iqFormat by remember { mutableStateOf("cu8") }
    var iqFs by remember { mutableStateOf("2.4") }
    var iqCenter by remember { mutableStateOf("0") }
    var iqScan by remember { mutableStateOf("") }
    var iqMode by remember { mutableStateOf("nfm") }
    var iqBw by remember { mutableStateOf("12.5") }
    var iqVfo by remember { mutableStateOf("0.0") }
    var iqInfoMessage by remember { mutableStateOf("") }

    LaunchedEffect(sources) {
        if (selectedWavKey == null || sources.none { it.key == selectedWavKey }) {
            selectedWavKey = sources.firstOrNull()?.key
        }
    }
    LaunchedEffect(Unit) {
        SdrService.send(context, SdrService.ACTION_IQ_REFRESH)
    }
    val selectedWav = sources.firstOrNull { it.key == selectedWavKey }

    // ---- WAV pipeline ------------------------------------------------------
    var wav by remember { mutableStateOf<WavData?>(null) }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf("") }
    var status by remember { mutableStateOf("Виберіть WAV-файл запису або IQ-файл для аналізу") }
    var settings by remember { mutableStateOf(tvLoadFilterSettings(prefs)) }
    LaunchedEffect(settings) {
        prefs.edit().putString(TV_ANALYSIS_PREFS_KEY, settings.normalized().toJson().toString()).apply()
    }
    var noiseProfile by remember { mutableStateOf<DoubleArray?>(null) }
    var noiseLabel by remember { mutableStateOf("авто (тихі кадри)") }
    var selection by remember { mutableStateOf<Pair<Float, Float>?>(null) }
    var processed by remember { mutableStateOf<ProcessedAudio?>(null) }
    var specBefore by remember { mutableStateOf<DoubleArray?>(null) }
    var specAfter by remember { mutableStateOf<DoubleArray?>(null) }
    var isPlaying by remember { mutableStateOf(false) }
    var positionSec by remember { mutableStateOf(0f) }
    var fftSize by remember { mutableStateOf(1024) }
    var fps by remember { mutableStateOf(15) }
    var timeZoom by remember { mutableStateOf(1f) }
    var contrast by remember { mutableStateOf(1f) }
    var offset by remember { mutableStateOf(0f) }
    var volume by remember { mutableStateOf(100f) }
    var wavAvg by remember { mutableStateOf(1) }
    var wavFlatten by remember { mutableStateOf(true) }

    LaunchedEffect(volume) {
        player.setVolume(volume / 100f)
    }

    LaunchedEffect(selectedWavKey) {
        val src = sources.firstOrNull { it.key == selectedWavKey } ?: return@LaunchedEffect
        player.release()
        isPlaying = false
        wav = null
        processed = null
        specBefore = null
        specAfter = null
        selection = null
        noiseProfile = null
        noiseLabel = "авто (тихі кадри)"
        positionSec = 0f
        error = ""
        status = "Читання запису…"
        loading = true
        try {
            val data = withContext(Dispatchers.IO) {
                val bytes = if (src.path != null) File(src.path).readBytes()
                else URL(src.url!!).openStream().use { it.readBytes() }
                readWavBytes(bytes)
            }
            wav = data
            status = "Завантажено: ${src.label}"
        } catch (e: Exception) {
            error = e.message ?: e.toString()
            status = "Помилка читання: $error"
        }
        loading = false
    }

    LaunchedEffect(wav, settings, noiseProfile) {
        val data = wav ?: return@LaunchedEffect
        val s = settings.normalized()
        val wasPlaying = player.isPlaying()
        val posMs = player.positionMs()
        try {
            val result = withContext(Dispatchers.Default) {
                val p = AudioFilter.processPcm16(data.pcm, data.sampleRate, s, noiseProfile)
                val before = specBefore ?: AudioFilter.computeAverageSpectrum(data.pcm, data.sampleRate, 256)
                val after = if (s.bypass) before
                else AudioFilter.computeAverageSpectrum(p.pcm, data.sampleRate, 256)
                Triple(p, before, after)
            }
            processed = result.first
            specBefore = result.second
            specAfter = result.third
            val file = withContext(Dispatchers.IO) {
                val f = File(context.cacheDir, "analysis_preview.wav")
                f.writeBytes(writeWavBytes(data.sampleRate, result.first.pcm))
                f
            }
            val shouldPlay = isPlaying
            val endPos = if (isPlaying) player.positionMs() else posMs
            player.load(file.absolutePath, endPos, shouldPlay)
            isPlaying = shouldPlay
            if (!shouldPlay) positionSec = (posMs / 1000f).coerceIn(0f, data.durationS)
            else positionSec = (endPos / 1000f).coerceIn(0f, data.durationS)
        } catch (e: Exception) {
            error = e.message ?: e.toString()
            status = "Обробка: $error"
        }
    }

    val durationSec = wav?.durationS ?: 0f
    val displayPcm: ShortArray = if (!settings.bypass && processed != null && wav != null) {
        processed!!.pcm
    } else {
        wav?.pcm ?: TV_EMPTY_PCM
    }
    val metrics = processed?.metrics

    LaunchedEffect(isPlaying, wav, fps) {
        while (isPlaying && wav != null) {
            positionSec = player.positionMs() / 1000f
            if (!player.isPlaying()) {
                isPlaying = false
                positionSec = durationSec
            }
            delay((1000 / fps.coerceAtLeast(1)).toLong().coerceIn(30L, 300L))
        }
    }

    val waveCols by produceState<FloatArray?>(null, displayPcm) {
        value = if (displayPcm.isEmpty()) null
        else withContext(Dispatchers.Default) { tvWaveformColumns(displayPcm, 700) }
    }
    val specBitmap by produceState<ImageBitmap?>(null, displayPcm, fftSize) {
        value = if (displayPcm.isEmpty()) null
        else withContext(Dispatchers.Default) { tvSpectrogramBitmap(displayPcm, fftSize, 640, 180) }
    }

    fun updateSettings(next: AudioFilterSettings) {
        settings = next.normalized()
    }
    fun exportCopy() {
        val data = wav ?: return
        val pcm = displayPcm
        if (pcm.isEmpty()) return
        val name = "analysis_" + System.currentTimeMillis() + "_filtered.wav"
        val dir = context.getExternalFilesDir(Environment.DIRECTORY_MUSIC) ?: context.filesDir
        status = "Експорт копії…"
        scope.launch {
            try {
                val file = withContext(Dispatchers.IO) {
                    dir.mkdirs()
                    val out = File(dir, name)
                    out.writeBytes(writeWavBytes(data.sampleRate, pcm))
                    out
                }
                status = "Експортовано копію: ${file.absolutePath}"
            } catch (e: Exception) {
                status = "Експорт: ${e.message ?: e}"
            }
        }
    }
    fun captureNoise() {
        val data = wav ?: return
        val sel = selection
        status = "Зняття профілю шуму…"
        scope.launch {
            try {
                val profile = withContext(Dispatchers.Default) {
                    if (sel != null) AudioFilter.captureNoiseProfile(data.pcm, data.sampleRate, sel.first.toDouble(), sel.second.toDouble())
                    else AudioFilter.captureNoiseProfile(data.pcm, data.sampleRate, null, null)
                }
                noiseProfile = profile
                noiseLabel = if (sel != null) String.format(Locale.US, "знято %.2f–%.2f с", sel.first, sel.second)
                else "тихі кадри (авто)"
                status = if (sel != null) "Профіль шуму знято з виділеного фрагмента"
                else "Профіль шуму знято з найтемніших кадрів"
            } catch (e: Exception) {
                status = "Профіль шуму: ${e.message ?: e}"
            }
        }
    }

    val filterColorFilter = remember(contrast, offset) {
        val c = contrast.coerceIn(0.1f, 4f)
        val cm = ColorMatrix(
            floatArrayOf(
                c, 0f, 0f, 0f, -c * offset * 255f,
                0f, c, 0f, 0f, -c * offset * 255f,
                0f, 0f, c, 0f, -c * offset * 255f,
                0f, 0f, 0f, 1f, 0f,
            )
        )
        ColorFilter.colorMatrix(cm)
    }

    Row(Modifier.fillMaxSize(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
    Column(Modifier.weight(1f).fillMaxHeight(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
        // ---- Row 1: WAV source --------------------------------------------
        Row(
            Modifier.fillMaxWidth().height(30.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(5.dp),
        ) {
            TvButton("📂 Відкрити WAV…", { showWavPicker = true }, primary = true, fontSize = 10)
            Text("або локальний запис", color = AnaMuted, fontSize = 9.sp)
            Box(Modifier.width(360.dp)) {
                TvMenuButton(
                    selectedWav?.label ?: if (sources.isEmpty()) "Немає доступних записів" else "Виберіть запис",
                    sources.map { it.key to it.label },
                    onSelect = { selectedWavKey = it },
                    modifier = Modifier.fillMaxWidth(),
                    fontSize = 9,
                )
            }
            Text(
                when {
                    loading -> "Читання…"
                    wav != null -> "${wav!!.sampleRate} Гц · ${wav!!.channels} кан. · ${String.format(Locale.US, "%.1f", durationSec)} с"
                    else -> status
                },
                color = if (error.isNotBlank()) Color(0xFFFFB020) else AnaMuted,
                fontSize = 9.sp,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
        }

        // ---- Row 2: IQ source ---------------------------------------------
        Row(
            Modifier.fillMaxWidth().height(30.dp).horizontalScroll(rememberScrollState()),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(5.dp),
        ) {
            TvButton("📡 Відкрити IQ…", { showIqDialog = true }, fontSize = 10)
            Text("або IQ-запис", color = AnaMuted, fontSize = 9.sp)
            Box(Modifier.width(300.dp)) {
                TvMenuButton(
                    iqRecordings.firstOrNull { it.id == selectedIqId }?.let { "[сервер] ${it.display()}" }
                        ?: if (iqRecordings.isEmpty()) "IQ-записів немає" else "Виберіть IQ-запис",
                    iqRecordings.map { it.id to "[сервер] ${it.display()}" },
                    onSelect = { id -> selectedIqId = id; iqInfoMessage = "Вибрано IQ-запис; натисніть «Відкрити IQ…» для аналізу" },
                    modifier = Modifier.fillMaxWidth(),
                    fontSize = 9,
                )
            }
            TvButton("🗂 Керувати…", { showIqManager = true }, fontSize = 10)
            TvButton("📁 Тека IQ…", { showIqDirInfo = true }, fontSize = 10)
        }

        // ---- Row 3: IQ demod + format/Fs/center/scan -----------------------
        Row(
            Modifier.fillMaxWidth().height(28.dp).horizontalScroll(rememberScrollState()),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Text("Демодуляція", color = AnaMuted, fontSize = 9.sp)
            Box(Modifier.width(68.dp)) {
                TvMenuButton(iqMode, listOf("am", "nfm", "wfm", "usb", "lsb", "p25", "dmr", "nxdn", "nxdn96").map { it to it }, { iqMode = it }, Modifier.fillMaxWidth(), fontSize = 9)
            }
            Text("Смуга, кГц", color = AnaMuted, fontSize = 9.sp)
            CompactField(iqBw, { iqBw = it }, Modifier.width(48.dp), fontSize = 9)
            Text("VFO", color = AnaMuted, fontSize = 9.sp)
            CompactField(iqVfo, { iqVfo = it }, Modifier.width(64.dp), fontSize = 9)
            Text("кГц від центру", color = AnaMuted, fontSize = 9.sp)
            if (iqInfoMessage.isNotBlank()) {
                Text(iqInfoMessage, color = Color(0xFF8BC7FF), fontSize = 9.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            Text("Формат", color = AnaMuted, fontSize = 9.sp)
            Box(Modifier.width(62.dp)) {
                TvMenuButton(iqFormat, listOf("cu8" to "cu8", "sc16" to "sc16"), { iqFormat = it }, Modifier.fillMaxWidth(), fontSize = 9)
            }
            Text("Fs, МГц", color = AnaMuted, fontSize = 9.sp)
            CompactField(iqFs, { iqFs = it }, Modifier.width(44.dp), fontSize = 9)
            Text("Центр, МГц", color = AnaMuted, fontSize = 9.sp)
            CompactField(iqCenter, { iqCenter = it }, Modifier.width(56.dp), fontSize = 9)
            TvButton("🔍 Сканувати файл", {
                if (selectedIqId == null) iqInfoMessage = "Виберіть IQ-запис"
                else iqInfoMessage = "Сканування виконується в IQ-аналізі (відкрийте «Відкрити IQ…»)"
            }, fontSize = 9)
            Box(Modifier.width(140.dp)) {
                TvMenuButton(iqScan.ifBlank { "Результати сканування" }, listOf("" to "Результати сканування"), { iqScan = it }, Modifier.fillMaxWidth(), fontSize = 9)
            }
        }

        // ---- Center: graphs + transport + right display panel -------------
        Row(Modifier.weight(1f).fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Column(Modifier.weight(1f).fillMaxHeight(), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                // Waveform
                Box(
                    Modifier.fillMaxWidth().weight(1f)
                        .clip(RoundedCornerShape(8.dp)).background(AnaBg),
                ) {
                    if (wav == null) {
                        Text(
                            if (error.isNotBlank()) "Не вдалося прочитати запис: $error"
                            else "Виберіть WAV-файл для аналізу або відкрийте IQ-запис",
                            color = AnaMuted,
                            fontSize = 10.sp,
                            modifier = Modifier.align(Alignment.Center),
                        )
                    } else {
                        val cols = waveCols
                        Canvas(
                            Modifier.fillMaxSize().pointerInput(displayPcm, durationSec, timeZoom) {
                                val widthPx = size.width.coerceAtLeast(1)
                                awaitEachGesture {
                                    val down = awaitFirstDown(requireUnconsumed = false)
                                    if (durationSec <= 0f) return@awaitEachGesture
                                    val z = timeZoom.coerceIn(1f, 8f)
                                    val viewSpan = durationSec / z
                                    val viewStart = ((positionSec - viewSpan / 2f).coerceIn(0f, max(0f, durationSec - viewSpan)))
                                    val startX = down.position.x
                                    val anchor = viewStart + (startX / widthPx).coerceIn(0f, 1f) * viewSpan
                                    var lastX = startX
                                    var dragging = false
                                    while (true) {
                                        val event = awaitPointerEvent()
                                        val change = event.changes.firstOrNull { it.id == down.id } ?: break
                                        if (!change.pressed) break
                                        lastX = change.position.x
                                        if (!dragging && abs(lastX - startX) > 16f) dragging = true
                                        if (dragging) {
                                            val t = viewStart + (lastX / widthPx).coerceIn(0f, 1f) * viewSpan
                                            selection = min(anchor, t) to max(anchor, t)
                                            change.consume()
                                        }
                                    }
                                    if (!dragging) {
                                        val t = viewStart + (startX / widthPx).coerceIn(0f, 1f) * viewSpan
                                        selection = null
                                        positionSec = t
                                        player.seekTo((t * 1000f).toInt())
                                    }
                                }
                            },
                        ) {
                            val w = size.width
                            val h = size.height
                            drawLine(Color(0xFF20303F), Offset(0f, h / 2f), Offset(w, h / 2f), 1f)
                            val z = timeZoom.coerceIn(1f, 8f)
                            val viewSpan = durationSec / z
                            val viewStart = ((positionSec - viewSpan / 2f).coerceIn(0f, max(0f, durationSec - viewSpan)))
                            if (cols != null && cols.size >= 2 && durationSec > 0f) {
                                val count = cols.size / 2
                                val half = h / 2f * 0.92f
                                for (px in 0 until w.toInt()) {
                                    val t = viewStart + px / w * viewSpan
                                    val ci = ((t / durationSec) * count).toInt().coerceIn(0, count - 1)
                                    val lo = cols[ci * 2]
                                    val hi = cols[ci * 2 + 1]
                                    drawLine(Accent, Offset(px.toFloat(), h / 2f - hi * half), Offset(px.toFloat(), h / 2f - lo * half), 1f)
                                }
                            }
                            if (durationSec > 0f) {
                                selection?.let { sel ->
                                    val x0 = ((sel.first - viewStart) / viewSpan * w).toFloat()
                                    val x1 = ((sel.second - viewStart) / viewSpan * w).toFloat()
                                    if (x1 > 0f && x0 < w) {
                                        val cx0 = x0.coerceIn(0f, w)
                                        val cx1 = x1.coerceIn(0f, w)
                                        drawRect(Accent.copy(alpha = 0.18f), Offset(cx0, 0f), Size(cx1 - cx0, h))
                                        drawRect(Accent.copy(alpha = 0.8f), Offset(cx0, 0f), Size(cx1 - cx0, h), style = Stroke(1f))
                                    }
                                }
                                val cx = ((positionSec - viewStart) / viewSpan * w).toFloat()
                                if (cx in 0f..w) drawLine(Accent, Offset(cx, 0f), Offset(cx, h), 1.5f)
                            }
                        }
                        Text(
                            "осцилограма" + if (selection != null) " · виділено фрагмент" else "",
                            color = AnaMuted,
                            fontSize = 9.sp,
                            modifier = Modifier.align(Alignment.TopStart).padding(5.dp),
                        )
                    }
                }

                // Spectrogram
                Box(
                    Modifier.fillMaxWidth().weight(1f)
                        .clip(RoundedCornerShape(8.dp)).background(Color(0xFF0A0F17)),
                ) {
                    val bmp = specBitmap
                    if (bmp != null && durationSec > 0f) {
                        Canvas(Modifier.fillMaxSize()) {
                            val w = size.width
                            val h = size.height
                            val z = timeZoom.coerceIn(1f, 8f)
                            val viewSpan = durationSec / z
                            val viewStart = ((positionSec - viewSpan / 2f).coerceIn(0f, max(0f, durationSec - viewSpan)))
                            val fracStart = (viewStart / durationSec).coerceIn(0f, 1f)
                            val fracW = (1f / z).coerceIn(0.01f, 1f)
                            val srcX = (fracStart * bmp.width).toInt().coerceIn(0, bmp.width - 1)
                            val srcW = (fracW * bmp.width).toInt().coerceIn(1, bmp.width - srcX)
                            drawImage(
                                image = bmp,
                                srcOffset = IntOffset(srcX, 0),
                                srcSize = IntSize(srcW, bmp.height),
                                dstOffset = IntOffset.Zero,
                                dstSize = IntSize(w.toInt().coerceAtLeast(1), h.toInt().coerceAtLeast(1)),
                                colorFilter = filterColorFilter,
                            )
                            selection?.let { sel ->
                                val x0 = ((sel.first - viewStart) / viewSpan * w).toFloat()
                                val x1 = ((sel.second - viewStart) / viewSpan * w).toFloat()
                                if (x1 > 0f && x0 < w) {
                                    val cx0 = x0.coerceIn(0f, w)
                                    val cx1 = x1.coerceIn(0f, w)
                                    drawRect(Accent.copy(alpha = 0.18f), Offset(cx0, 0f), Size(cx1 - cx0, h))
                                    drawRect(Accent.copy(alpha = 0.8f), Offset(cx0, 0f), Size(cx1 - cx0, h), style = Stroke(1f))
                                }
                            }
                            val cx = ((positionSec - viewStart) / viewSpan * w).toFloat()
                            if (cx in 0f..w) drawLine(Accent, Offset(cx, 0f), Offset(cx, h), 1.5f)
                        }
                    }
                    Text("спектрограма", color = AnaMuted, fontSize = 9.sp, modifier = Modifier.align(Alignment.TopStart).padding(5.dp))
                    Text(
                        "0 … ${String.format(Locale.US, "%.1f", (wav?.sampleRate ?: 0) / 2000.0)} кГц",
                        color = AnaMuted,
                        fontSize = 9.sp,
                        modifier = Modifier.align(Alignment.BottomEnd).padding(5.dp),
                    )
                }

                // Transport
                Row(
                    Modifier.fillMaxWidth().height(30.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(5.dp),
                ) {
                    TvButton(if (isPlaying) "⏸ Пауза" else "▶ Відтворити", {
                        if (wav == null) return@TvButton
                        if (isPlaying) {
                            player.pause(); isPlaying = false; positionSec = player.positionMs() / 1000f
                        } else {
                            if (positionSec >= durationSec - 0.05f) {
                                positionSec = 0f
                                player.seekTo(0)
                            }
                            player.start(); isPlaying = true
                        }
                    }, primary = true, fontSize = 10)
                    TvButton("■ Стоп", {
                        player.pause(); player.seekTo(0); positionSec = 0f; isPlaying = false
                    }, fontSize = 10)
                    TvButton(if (loop) "🔁 По колу ✓" else "🔁 По колу", { loop = !loop }, fontSize = 10, danger = false)
                    Text("${tvFmtTime(positionSec)} / ${tvFmtTime(durationSec)}", color = AnaMuted, fontSize = 9.sp)
                    Text("FFT", color = AnaMuted, fontSize = 9.sp)
                    Box(Modifier.width(64.dp)) {
                        TvMenuButton(fftSize.toString(), TV_ANALYSIS_FFTS.map { it.toString() to it.toString() }, { fftSize = it.toIntOrNull() ?: 1024 }, Modifier.fillMaxWidth(), fontSize = 9)
                    }
                    Text("FPS", color = AnaMuted, fontSize = 9.sp)
                    Box(Modifier.width(54.dp)) {
                        TvMenuButton(fps.toString(), TV_ANALYSIS_FPS.map { it.toString() to it.toString() }, { fps = it.toIntOrNull() ?: 15 }, Modifier.fillMaxWidth(), fontSize = 9)
                    }
                    Slider(
                        value = positionSec.coerceIn(0f, max(0.01f, durationSec)),
                        onValueChange = {
                            positionSec = it
                            player.seekTo((it * 1000f).toInt())
                        },
                        valueRange = 0f..max(0.01f, durationSec),
                        modifier = Modifier.weight(1f),
                    )
                }
            }

        }

        // ---- Bottom: filter spectrum --------------------------------------
        Row(Modifier.fillMaxWidth().height(98.dp), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            Column(
                Modifier.weight(1f).fillMaxHeight().clip(RoundedCornerShape(8.dp)).background(AnaBg).padding(4.dp),
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("Спектр до / після фільтрів", color = AnaMuted, fontSize = 9.sp, modifier = Modifier.weight(1f))
                    Text("— до   — після", color = AnaMuted, fontSize = 8.sp)
                }
                Canvas(Modifier.fillMaxSize()) {
                    val before = specBefore
                    val after = specAfter
                    fun yOf(db: Double): Float {
                        val v = ((db + 100.0) / 100.0).coerceIn(0.0, 1.0).toFloat()
                        return size.height - v * size.height
                    }
                    val grid = Color(0xFF1A2430)
                    for (db in listOf(-20.0, -40.0, -60.0, -80.0)) {
                        val y = yOf(db)
                        drawLine(grid, Offset(0f, y), Offset(size.width, y), 1f)
                    }
                    val nyquist = (wav?.sampleRate ?: 8000) / 2.0
                    var f = 1000.0
                    while (f < nyquist) {
                        val x = (f / nyquist * size.width).toFloat()
                        drawLine(grid, Offset(x, 0f), Offset(x, size.height), 1f)
                        f += 1000.0
                    }
                    fun curve(values: DoubleArray?, color: Color, stroke: Float) {
                        if (values == null || values.size < 2) return
                        val path = Path()
                        for (px in 0 until size.width.toInt()) {
                            val pos = px / max(1f, size.width - 1f) * (values.size - 1)
                            val lo = pos.toInt().coerceIn(0, values.size - 1)
                            val hi = (lo + 1).coerceIn(0, values.size - 1)
                            val frac = pos - pos.toInt()
                            val db = values[lo] + (values[hi] - values[lo]) * frac
                            val y = yOf(db)
                            if (px == 0) path.moveTo(px.toFloat(), y) else path.lineTo(px.toFloat(), y)
                        }
                        drawPath(path, color, style = Stroke(stroke))
                    }
                    curve(before, Color(0xFF8B98A5), 1.3f)
                    curve(after, Accent, 1.6f)
                }
                val metricsInfo = metrics?.let { m ->
                    val bypassed = settings.bypass || !m.active
                    val info = if (bypassed) {
                        String.format(Locale.US, "Обхід: пік %.1f dBFS · RMS %.1f dBFS · кліп входу: %d", m.peakInDb, m.rmsInDb, m.clipIn)
                    } else {
                        String.format(Locale.US, "Фільтри: пік %.1f dBFS · RMS %.1f dBFS · тріскоту: %d · лімітер: %d", m.peakOutDb, m.rmsOutDb, m.clicks, m.limited)
                    }
                    info + if (m.clippedOut > 0) " · ⚠ Кліпінг виходу: ${m.clippedOut}" else " · ✓ Перевантаження немає"
                }
                Text(metricsInfo ?: status, color = if (metrics?.clippedOut ?: 0 > 0) Danger else AnaMuted, fontSize = 8.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }

        }
    }

            // Right display panel
            Column(
                Modifier.width(96.dp).fillMaxHeight().verticalScroll(rememberScrollState()).padding(end = 2.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text("ВИГЛЯД", color = AnaMuted, fontSize = 9.sp, fontWeight = FontWeight.SemiBold)
                TvVerticalSlider("Зум", timeZoom, 1f..8f, String.format(Locale.US, "×%.2f", timeZoom)) {
                    timeZoom = it.coerceIn(1f, 8f)
                }
                TvVerticalSlider("Контраст", contrast, 0.5f..4f, String.format(Locale.US, "%.2f", contrast)) {
                    contrast = it.coerceIn(0.5f, 4f)
                }
                TvVerticalSlider("Зсув", offset, -0.5f..0.9f, String.format(Locale.US, "%+.2f", offset)) {
                    offset = it.coerceIn(-0.5f, 0.9f)
                }
                TvVerticalSlider("Гучність", volume, 0f..100f, "${volume.roundToIntSafe()}%") {
                    volume = it.coerceIn(0f, 100f)
                }
                Spacer(Modifier.height(2.dp))
                Box(Modifier.fillMaxWidth().height(1.dp).background(AnaLine))
                Spacer(Modifier.height(2.dp))
                Text("Усередн.", color = AnaMuted, fontSize = 8.sp)
                TvMenuButton(
                    wavAvg.toString(),
                    TV_ANALYSIS_AVGS.map { it.toString() to it.toString() },
                    { wavAvg = it.toIntOrNull() ?: 1 },
                    Modifier.fillMaxWidth(),
                    fontSize = 9,
                )
                AnalysisCheckRow("Рівний шум", wavFlatten) { wavFlatten = it }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                    TvButton("Авто", {
                        val before = specBefore
                        if (before != null && before.isNotEmpty()) {
                            val sorted = before.sorted()
                            val noiseDb = sorted[(sorted.size * 0.35).toInt().coerceIn(0, sorted.size - 1)]
                            val peakDb = sorted[((sorted.size - 1) * 0.995).toInt().coerceIn(0, sorted.size - 1)]
                            val noiseFrac = ((noiseDb + 95.0) / 90.0).coerceIn(0.0, 1.0).toFloat()
                            val peakFrac = ((peakDb + 95.0) / 90.0).coerceIn(0.0, 1.0).toFloat()
                            if (peakFrac - noiseFrac > 0.02f) {
                                contrast = (0.88f / (peakFrac - noiseFrac)).coerceIn(0.5f, 4f)
                                offset = (noiseFrac - 0.04f / contrast).coerceIn(-0.5f, 0.9f)
                            }
                        }
                    }, Modifier.weight(1f), fontSize = 8)
                    TvButton("Скинути", {
                        timeZoom = 1f; contrast = 1f; offset = 0f; volume = 100f
                    }, Modifier.weight(1f), fontSize = 8)
                }
                Text(
                    "Зум — час; контраст, зсув, усередн. і шум — IQ-водоспад; гучність — звук.",
                    color = AnaMuted,
                    fontSize = 7.sp,
                    lineHeight = 9.sp,
                    modifier = Modifier.padding(top = 2.dp),
                )
            }
            // Sound filters panel
            Column(
                Modifier.width(210.dp).fillMaxHeight()
                    .clip(RoundedCornerShape(8.dp)).background(AnaPanel)
                    .verticalScroll(rememberScrollState()).padding(horizontal = 8.dp, vertical = 5.dp),
                verticalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                Text("ФІЛЬТРИ ЗВУКУ", color = Accent, fontSize = 10.sp, fontWeight = FontWeight.Bold)
                AnalysisCheckRow("Обхід (без фільтрів)", settings.bypass) { updateSettings(settings.copy(bypass = it)) }
                val presetLabel = FILTER_PRESETS.firstOrNull { it.key == settings.preset }?.label ?: FILTER_PRESETS[0].label
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text("Пресет", color = AnaMuted, fontSize = 9.sp, modifier = Modifier.width(44.dp))
                    TvMenuButton(
                        presetLabel,
                        FILTER_PRESETS.map { it.key to it.label },
                        onSelect = { key ->
                            val band = AudioFilter.presetBand(key)
                            updateSettings(
                                if (band != null) settings.copy(preset = key, highpassHz = band.first, lowpassHz = band.second)
                                else settings.copy(preset = key)
                            )
                        },
                        modifier = Modifier.weight(1f),
                        fontSize = 9,
                    )
                }
                Row(horizontalArrangement = Arrangement.spacedBy(4.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text("HP, Гц", color = AnaMuted, fontSize = 9.sp, modifier = Modifier.width(40.dp))
                    NumberCell("", settings.highpassHz, Modifier.width(52.dp)) { updateSettings(settings.copy(highpassHz = it, preset = "custom")) }
                    Text("LP, Гц", color = AnaMuted, fontSize = 9.sp)
                    NumberCell("", settings.lowpassHz, Modifier.width(52.dp)) { updateSettings(settings.copy(lowpassHz = it, preset = "custom")) }
                }
                AnalysisCheckRow("Notch 50 Гц + гармоніки", settings.notch50) { updateSettings(settings.copy(notch50 = it)) }
                AnalysisCheckRow("Notch 60 Гц + гармоніки", settings.notch60) { updateSettings(settings.copy(notch60 = it)) }
                AnalysisCheckRow("Видалення тріскоту (de-click)", settings.declick) { updateSettings(settings.copy(declick = it)) }
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    AnalysisCheckRow("Вузький notch", settings.toneNotch) { updateSettings(settings.copy(toneNotch = it)) }
                    NumberCell("Гц", settings.toneNotchHz, Modifier.width(50.dp)) { updateSettings(settings.copy(toneNotchHz = it)) }
                    NumberCell("Q", settings.toneNotchQ, Modifier.width(38.dp)) { updateSettings(settings.copy(toneNotchQ = it)) }
                }
                Box(Modifier.fillMaxWidth().height(1.dp).background(AnaLine))
                AnalysisCheckRow("Шумозаглушення (STFT-гейт)", settings.denoise) { updateSettings(settings.copy(denoise = it)) }
                Text(tvDenoiseLabel(settings.denoiseStrength), color = Accent, fontSize = 9.sp)
                Slider(
                    value = settings.denoiseStrength.toFloat(),
                    onValueChange = { updateSettings(settings.copy(denoiseStrength = it.toDouble())) },
                    valueRange = 0f..1f,
                    modifier = Modifier.fillMaxWidth().height(26.dp),
                )
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text("м’яко", color = AnaMuted, fontSize = 8.sp)
                    Text("середньо", color = AnaMuted, fontSize = 8.sp)
                    Text("сильно", color = AnaMuted, fontSize = 8.sp)
                }
                Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    TvButton("Запам’ятати шум", { captureNoise() }, fontSize = 9)
                    TvButton("Авто", { noiseProfile = null; noiseLabel = "авто (тихі кадри)" }, fontSize = 9)
                }
                Text("профіль шуму: $noiseLabel", color = AnaMuted, fontSize = 8.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text(
                    selection?.let { String.format(Locale.US, "Виділено %.2f–%.2f с", it.first, it.second) }
                        ?: "Виділіть мишею/пальцем фрагмент шуму на графіку",
                    color = AnaMuted,
                    fontSize = 8.sp,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Box(Modifier.fillMaxWidth().height(1.dp).background(AnaLine))
                AnalysisCheckRow("AGC / нормалізатор гучності", settings.agc) { updateSettings(settings.copy(agc = it)) }
                NumberRow("Ціль, dBFS", settings.agcTargetDb) { updateSettings(settings.copy(agcTargetDb = it)) }
                AnalysisCheckRow("Пік до −1 dBFS", settings.normalize) { updateSettings(settings.copy(normalize = it)) }
                Box(Modifier.fillMaxWidth().height(1.dp).background(AnaLine))
                Text("Еквалайзер, ±12 дБ", color = AnaMuted, fontSize = 9.sp)
                for (i in EQ_FREQS.indices) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                        Text(EQ_LABELS[i], color = AnaMuted, fontSize = 8.sp, modifier = Modifier.width(30.dp))
                        Slider(
                            value = settings.eq.getOrElse(i) { 0.0 }.toFloat(),
                            onValueChange = { value ->
                                val eq = settings.eq.toMutableList()
                                while (eq.size < EQ_BANDS) eq.add(0.0)
                                eq[i] = value.toDouble()
                                updateSettings(settings.copy(eq = eq))
                            },
                            valueRange = -12f..12f,
                            modifier = Modifier.weight(1f).height(20.dp),
                        )
                        Text(String.format(Locale.US, "%+.0f", settings.eq.getOrElse(i) { 0.0 }), color = Accent, fontSize = 8.sp, modifier = Modifier.width(22.dp))
                    }
                }
                TvButton("Рівний EQ", { updateSettings(settings.copy(eq = List(EQ_BANDS) { 0.0 })) }, fontSize = 9)
                Box(Modifier.fillMaxWidth().height(1.dp).background(AnaLine))
                Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    TvButton("💾 Експорт копії…", { exportCopy() }, primary = true, fontSize = 9)
                    TvButton("Скинути фільтри", {
                        noiseProfile = null
                        noiseLabel = "авто (тихі кадри)"
                        updateSettings(AudioFilterSettings().normalized())
                    }, fontSize = 9)
                }
                Text("Фільтри: ${status}", color = AnaMuted, fontSize = 8.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
            }

    }

    if (showWavPicker) {
        AlertDialog(
            onDismissRequest = { showWavPicker = false },
            title = { Text("Відкрити WAV") },
            text = {
                Column(Modifier.width(620.dp).heightIn(420.dp).verticalScroll(rememberScrollState())) {
                    if (sources.isEmpty()) {
                        Text("Немає доступних записів (потрібен сервер або локальний WAV).", color = AnaMuted, fontSize = 10.sp)
                    }
                    sources.forEach { src ->
                        Text(
                            src.label,
                            color = if (src.key == selectedWavKey) Accent else AnaText,
                            fontSize = 10.sp,
                            modifier = Modifier.fillMaxWidth()
                                .clickable { selectedWavKey = src.key; showWavPicker = false }
                                .padding(vertical = 5.dp),
                        )
                    }
                }
            },
            confirmButton = { androidx.compose.material3.Button(onClick = { showWavPicker = false }) { Text("Закрити") } },
        )
    }

    if (showIqDialog) {
        AlertDialog(
            onDismissRequest = { showIqDialog = false },
            title = { Text("IQ-аналіз") },
            text = {
                Box(Modifier.width(900.dp).height(520.dp)) {
                    IqAnalysisTab()
                }
            },
            confirmButton = {
                androidx.compose.material3.Button(onClick = {
                    showIqDialog = false
                    SdrService.send(context, SdrService.ACTION_IQ_REFRESH)
                }) { Text("Закрити") }
            },
        )
    }

    if (showIqDirInfo) {
        val dir = remember { iqClientDir(context).absolutePath }
        AlertDialog(
            onDismissRequest = { showIqDirInfo = false },
            title = { Text("Тека IQ-записів") },
            text = {
                Column(Modifier.width(620.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    Text("Локальна тека IQ-записів клієнта:", color = AnaMuted, fontSize = 10.sp)
                    Text(dir, color = AnaText, fontSize = 10.sp)
                    Text("Файли в цій теці використовуються для синхронізації та локального аналізу.", color = AnaMuted, fontSize = 9.sp)
                }
            },
            confirmButton = { androidx.compose.material3.Button(onClick = { showIqDirInfo = false }) { Text("Готово") } },
        )
    }

    if (showIqManager) {
        val currentBase = baseUrl
        IqManagerDialog(
            baseUrl = currentBase,
            onDismiss = {
                showIqManager = false
                SdrService.send(context, SdrService.ACTION_IQ_REFRESH)
            },
            onChanged = { SdrService.send(context, SdrService.ACTION_IQ_REFRESH) },
            onDeleteRequested = { kind, target ->
                scope.launch {
                    val msg = deleteIqRows(currentBase, kind, target, iqClientDir(context))
                    status = msg
                    iqInfoMessage = msg
                    SdrService.send(context, SdrService.ACTION_IQ_REFRESH)
                }
            },
        )
    }
}

private fun Float.roundToIntSafe(): Int = if (isFinite()) roundToInt() else 0
