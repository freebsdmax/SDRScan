// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import android.content.Context
import android.content.SharedPreferences
import android.graphics.Bitmap
import android.media.MediaPlayer
import android.os.Environment
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExposedDropdownMenuBox
import androidx.compose.material3.ExposedDropdownMenuDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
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
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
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
import kotlin.math.sqrt

private val AnAccent = Color(0xFF39D98A)
private val AnMuted = Color(0xFF8B98A5)
private val AnBg = Color(0xFF0B1016)
private val AnPanel = Color(0xFF0E151D)
private val AnBorder = Color(0xFF1B2532)
private val AnWarn = Color(0xFFFFB020)
private val AnDanger = Color(0xFFFF5D5D)

private const val ANALYSIS_PREFS_KEY = "audio_filter"
private const val FILTER_SPEC_POINTS = 256
private val ANALYSIS_FFTS = listOf(256, 512, 1024, 2048)
private val EMPTY_PCM = ShortArray(0)

private data class AnalysisSource(
    val key: String,
    val label: String,
    val url: String?,
    val path: String?,
)

private fun isLegacyDefaultFilter(json: JSONObject): Boolean {
    return try {
        if (json.optBoolean("bypass", false)) return false
        if (json.optString("preset", "") != "wide") return false
        if (abs(json.optDouble("highpass_hz", 20.0) - 20.0) > 0.01) return false
        if (abs(json.optDouble("lowpass_hz", 0.0)) > 0.01) return false
        if (json.optBoolean("notch50", false) || json.optBoolean("notch60", false) ||
            json.optBoolean("tone_notch", false) || json.optBoolean("denoise", false) ||
            json.optBoolean("agc", false) || json.optBoolean("normalize", false) ||
            json.optBoolean("declick", false)
        ) return false
        if (abs(json.optDouble("denoise_strength", 0.6) - 0.6) > 0.01) return false
        val eq = json.optJSONArray("eq") ?: return false
        if (eq.length() != EQ_BANDS) return false
        for (i in 0 until eq.length()) if (abs(eq.optDouble(i, 0.0)) > 0.01) return false
        true
    } catch (_: Exception) {
        false
    }
}

private fun loadFilterSettings(prefs: SharedPreferences): AudioFilterSettings {
    val raw = prefs.getString(ANALYSIS_PREFS_KEY, null) ?: return AudioFilterSettings().normalized()
    return try {
        val json = JSONObject(raw)
        if (isLegacyDefaultFilter(json)) AudioFilterSettings().normalized()
        else AudioFilterSettings.fromJson(json).normalized()
    } catch (_: Exception) {
        AudioFilterSettings().normalized()
    }
}

private class AnalysisPlayer {
    private var mp: MediaPlayer? = null
    private var loopEnabled: Boolean = false

    fun setLooping(enabled: Boolean) {
        loopEnabled = enabled
        try {
            mp?.isLooping = enabled
        } catch (_: Exception) {
        }
    }

    fun load(path: String, positionMs: Int, play: Boolean) {
        release()
        val player = MediaPlayer()
        player.setDataSource(path)
        player.prepare()
        try {
            player.isLooping = loopEnabled
        } catch (_: Exception) {
        }
        val duration = player.duration
        if (positionMs in 1 until duration) player.seekTo(positionMs)
        if (play) player.start()
        mp = player
    }

    fun isPlaying(): Boolean = try {
        mp?.isPlaying == true
    } catch (_: Exception) {
        false
    }

    fun positionMs(): Int = try {
        mp?.currentPosition ?: 0
    } catch (_: Exception) {
        0
    }

    fun start() {
        try {
            mp?.start()
        } catch (_: Exception) {
        }
    }

    fun pause() {
        try {
            if (mp?.isPlaying == true) mp?.pause()
        } catch (_: Exception) {
        }
    }

    fun seekTo(ms: Int) {
        try {
            mp?.seekTo(ms)
        } catch (_: Exception) {
        }
    }

    fun release() {
        try {
            mp?.release()
        } catch (_: Exception) {
        }
        mp = null
    }
}

private fun fmtNumber(value: Double): String {
    val rounded = round(value * 1000.0) / 1000.0
    return if (rounded == round(rounded)) rounded.toInt().toString()
    else String.format(Locale.US, "%.3f", rounded).trimEnd('0').trimEnd('.')
}

private fun denoiseLabel(value: Double): String {
    val level = when {
        value < 0.34 -> "м’яко"
        value < 0.67 -> "середньо"
        else -> "сильно"
    }
    return "сила: $level (${round(value * 100).toInt()}%)"
}

private fun fftNumber(value: String, fallback: Double): Double =
    value.trim().replace(',', '.').toDoubleOrNull()?.takeIf { it.isFinite() } ?: fallback

/* ---------------------------------------------------------------------- */
/* Analysis tab                                                            */
/* ---------------------------------------------------------------------- */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AnalysisTab(signals: List<Recording>, local: List<LocalRecording>) {
    val context = LocalContext.current
    val prefs = remember { context.getSharedPreferences("sdrscan", Context.MODE_PRIVATE) }
    val baseUrl by SdrState.baseUrl.collectAsState()
    val scope = rememberCoroutineScope()
    val player = remember {
        AnalysisPlayer().also { it.setLooping(prefs.getBoolean("analysis_loop", false)) }
    }
    DisposableEffect(Unit) {
        onDispose { player.release() }
    }
    var loop by remember { mutableStateOf(prefs.getBoolean("analysis_loop", false)) }
    LaunchedEffect(loop) {
        player.setLooping(loop)
        prefs.edit().putBoolean("analysis_loop", loop).apply()
    }

    val sources = remember(signals, local, baseUrl) {
        val out = ArrayList<AnalysisSource>()
        signals.forEach { rec ->
            if (baseUrl.isNotBlank()) {
                out.add(
                    AnalysisSource(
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
                    AnalysisSource(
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

    var selectedKey by remember { mutableStateOf<String?>(null) }
    var sourceMenu by remember { mutableStateOf(false) }
    LaunchedEffect(sources) {
        if (selectedKey == null || sources.none { it.key == selectedKey }) {
            selectedKey = sources.firstOrNull()?.key
        }
    }
    val selected = sources.firstOrNull { it.key == selectedKey }

    var wav by remember { mutableStateOf<WavData?>(null) }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf("") }
    var status by remember { mutableStateOf("Виберіть запис для аналізу") }

    var settings by remember { mutableStateOf(loadFilterSettings(prefs)) }
    LaunchedEffect(settings) {
        prefs.edit().putString(ANALYSIS_PREFS_KEY, settings.normalized().toJson().toString()).apply()
    }
    var noiseProfile by remember { mutableStateOf<DoubleArray?>(null) }
    var noiseLabel by remember { mutableStateOf("авто (тихі кадри)") }
    var selection by remember { mutableStateOf<Pair<Float, Float>?>(null) }
    var uiRevision by remember { mutableStateOf(0) }

    var processed by remember { mutableStateOf<ProcessedAudio?>(null) }
    var specBefore by remember { mutableStateOf<DoubleArray?>(null) }
    var specAfter by remember { mutableStateOf<DoubleArray?>(null) }
    var processing by remember { mutableStateOf(false) }

    var isPlaying by remember { mutableStateOf(false) }
    var positionSec by remember { mutableStateOf(0f) }
    var fftSize by remember { mutableStateOf(512) }

    // load selected recording
    LaunchedEffect(selectedKey) {
        val src = sources.firstOrNull { it.key == selectedKey } ?: return@LaunchedEffect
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

    // process filters whenever input / settings / noise profile changes
    LaunchedEffect(wav, settings, noiseProfile) {
        val data = wav ?: return@LaunchedEffect
        val s = settings.normalized()
        val wasPlaying = player.isPlaying()
        val posMs = player.positionMs()
        processing = true
        try {
            val result = withContext(Dispatchers.Default) {
                val p = AudioFilter.processPcm16(data.pcm, data.sampleRate, s, noiseProfile)
                val before = specBefore ?: AudioFilter.computeAverageSpectrum(data.pcm, data.sampleRate, FILTER_SPEC_POINTS)
                val after = if (s.bypass) before
                else AudioFilter.computeAverageSpectrum(p.pcm, data.sampleRate, FILTER_SPEC_POINTS)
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
        processing = false
    }

    val durationSec = wav?.durationS ?: 0f
    val displayPcm: ShortArray = if (!settings.bypass && processed != null && wav != null) {
        processed!!.pcm
    } else {
        // Keep a single empty-array instance: a fresh ShortArray(0) on every
        // recomposition would restart both produceState blocks endlessly.
        wav?.pcm ?: EMPTY_PCM
    }
    val metrics = processed?.metrics

    // position poller
    LaunchedEffect(isPlaying, wav) {
        while (isPlaying && wav != null) {
            positionSec = player.positionMs() / 1000f
            if (!player.isPlaying()) {
                isPlaying = false
                positionSec = durationSec
            }
            delay(150)
        }
    }

    // derived images
    val waveCols by produceState<FloatArray?>(null, displayPcm) {
        value = if (displayPcm.isEmpty()) null
        else withContext(Dispatchers.Default) { waveformColumns(displayPcm, 600) }
    }
    val specBitmap by produceState<ImageBitmap?>(null, displayPcm, fftSize) {
        value = if (displayPcm.isEmpty()) null
        else withContext(Dispatchers.Default) {
            buildSpectrogramBitmap(displayPcm, fftSize, 512, 180)
        }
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
                    if (sel != null) {
                        AudioFilter.captureNoiseProfile(data.pcm, data.sampleRate, sel.first.toDouble(), sel.second.toDouble())
                    } else {
                        AudioFilter.captureNoiseProfile(data.pcm, data.sampleRate, null, null)
                    }
                }
                noiseProfile = profile
                noiseLabel = if (sel != null) {
                    String.format(Locale.US, "знято %.2f–%.2f с", sel.first, sel.second)
                } else {
                    "тихі кадри (авто)"
                }
                status = if (sel != null) "Профіль шуму знято з виділеного фрагмента"
                else "Профіль шуму знято з найтемніших кадрів (виділіть фрагмент для точнішого результату)"
            } catch (e: Exception) {
                status = "Профіль шуму: ${e.message ?: e}"
            }
        }
    }

    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(bottom = 16.dp),
    ) {
        // source chooser
        ExposedDropdownMenuBox(
            expanded = sourceMenu,
            onExpandedChange = { sourceMenu = !sourceMenu },
            modifier = Modifier.fillMaxWidth().padding(top = 6.dp),
        ) {
            OutlinedTextField(
                value = selected?.label ?: if (sources.isEmpty()) "Немає доступних записів" else "Виберіть запис",
                onValueChange = {},
                readOnly = true,
                singleLine = true,
                label = { Text("Запис для аналізу", fontSize = 11.sp) },
                textStyle = MaterialTheme.typography.bodySmall,
                trailingIcon = { ExposedDropdownMenuDefaults.TrailingIcon(expanded = sourceMenu) },
                modifier = Modifier.fillMaxWidth().menuAnchor(),
            )
            ExposedDropdownMenu(expanded = sourceMenu, onDismissRequest = { sourceMenu = false }) {
                if (sources.isEmpty()) {
                    DropdownMenuItem(text = { Text("Немає записів (потрібен сервер або локальний WAV)") }, onClick = { sourceMenu = false })
                }
                sources.forEach { src ->
                    DropdownMenuItem(
                        text = { Text(src.label, fontSize = 12.sp) },
                        onClick = {
                            selectedKey = src.key
                            sourceMenu = false
                        },
                    )
                }
            }
        }

        Text(
            when {
                loading -> "Читання…"
                processing -> "обробка фільтрів…"
                wav != null -> "${wav!!.sampleRate} Гц · ${wav!!.channels} кан. · ${"%.1f".format(durationSec)} с"
                else -> status
            },
            color = AnMuted,
            fontSize = 10.sp,
            modifier = Modifier.padding(top = 3.dp),
        )

        if (wav == null) {
            Box(
                Modifier.fillMaxWidth().height(220.dp).padding(top = 12.dp).background(AnPanel, RoundedCornerShape(10.dp)),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    if (error.isNotBlank()) "Не вдалося прочитати запис: $error"
                    else "Виберіть запис на сервері або локальний WAV-файл",
                    color = AnMuted,
                    fontSize = 12.sp,
                    modifier = Modifier.padding(16.dp),
                )
            }
        } else {
        // waveform + selection (tap = seek, drag = select fragment)
        Box(
            Modifier.fillMaxWidth().height(96.dp).padding(top = 6.dp)
                .background(AnPanel, RoundedCornerShape(10.dp)),
        ) {
            Canvas(
                Modifier.fillMaxSize()
                    .pointerInput(displayPcm, durationSec) {
                        val widthPx = size.width.coerceAtLeast(1)
                        awaitEachGesture {
                            val down = awaitFirstDown(requireUnconsumed = false)
                            if (durationSec <= 0f) return@awaitEachGesture
                            val startX = down.position.x
                            val anchor = (startX / widthPx).coerceIn(0f, 1f) * durationSec
                            var lastX = startX
                            var dragging = false
                            while (true) {
                                val event = awaitPointerEvent()
                                val change = event.changes.firstOrNull { it.id == down.id } ?: break
                                if (!change.pressed) break
                                lastX = change.position.x
                                if (!dragging && abs(lastX - startX) > 16f) dragging = true
                                if (dragging) {
                                    val t = (lastX / widthPx).coerceIn(0f, 1f) * durationSec
                                    selection = min(anchor, t) to max(anchor, t)
                                    change.consume()
                                }
                            }
                            if (!dragging) {
                                val t = (startX / widthPx).coerceIn(0f, 1f) * durationSec
                                selection = null
                                positionSec = t
                                player.seekTo((t * 1000f).toInt())
                            }
                        }
                    },
            ) {
                val w = size.width
                val h = size.height
                drawLine(Color(0xFF20303F), Offset(0f, h / 2f), Offset(w, h / 2f), strokeWidth = 1f)
                val cols = waveCols
                if (cols != null && cols.size >= 2) {
                    val count = cols.size / 2
                    val half = h / 2f * 0.92f
                    for (px in 0 until w.toInt()) {
                        val ci = ((px / w) * count).toInt().coerceIn(0, count - 1)
                        val lo = cols[ci * 2]
                        val hi = cols[ci * 2 + 1]
                        drawLine(
                            AnAccent,
                            Offset(px.toFloat(), h / 2f - hi * half),
                            Offset(px.toFloat(), h / 2f - lo * half),
                            strokeWidth = 1f,
                        )
                    }
                }
                if (durationSec > 0f) {
                    val sel = selection
                    if (sel != null) {
                        val x0 = sel.first / durationSec * w
                        val x1 = sel.second / durationSec * w
                        drawRect(AnAccent.copy(alpha = 0.18f), Offset(x0, 0f), Size(x1 - x0, h))
                        drawRect(AnAccent.copy(alpha = 0.8f), Offset(x0, 0f), Size(x1 - x0, h), style = Stroke(1f))
                    }
                    val cx = (positionSec / durationSec).coerceIn(0f, 1f) * w
                    drawLine(AnAccent, Offset(cx, 0f), Offset(cx, h), strokeWidth = 1.5f)
                }
            }
            Text("Осцилограма" + if (!settings.bypass && processed != null) " · після фільтрів" else "",
                color = AnMuted, fontSize = 9.sp, modifier = Modifier.padding(5.dp))
        }

        // spectrogram + selection overlay
        Box(
            Modifier.fillMaxWidth().height(170.dp).padding(top = 5.dp)
                .background(Color(0xFF0A0F17), RoundedCornerShape(10.dp)),
        ) {
            val bmp = specBitmap
            if (bmp != null) {
                Image(
                    bitmap = bmp,
                    contentDescription = null,
                    contentScale = ContentScale.FillBounds,
                    modifier = Modifier.fillMaxSize(),
                )
            }
            Canvas(Modifier.matchParentSize()) {
                if (durationSec > 0f) {
                    val sel = selection
                    if (sel != null) {
                        val x0 = sel.first / durationSec * size.width
                        val x1 = sel.second / durationSec * size.width
                        drawRect(AnAccent.copy(alpha = 0.18f), Offset(x0, 0f), Size(x1 - x0, size.height))
                        drawRect(AnAccent.copy(alpha = 0.8f), Offset(x0, 0f), Size(x1 - x0, size.height), style = Stroke(1f))
                    }
                    val cx = (positionSec / durationSec).coerceIn(0f, 1f) * size.width
                    drawLine(AnAccent, Offset(cx, 0f), Offset(cx, size.height), strokeWidth = 1.5f)
                }
            }
            Text("Спектрограма", color = AnMuted, fontSize = 9.sp, modifier = Modifier.padding(5.dp))
        }

        // transport rows
        Row(
            Modifier.fillMaxWidth().padding(top = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Button(onClick = {
                if (isPlaying) {
                    player.pause()
                    isPlaying = false
                    positionSec = player.positionMs() / 1000f
                } else {
                    if (positionSec >= durationSec - 0.05f) {
                        positionSec = 0f
                        player.seekTo(0)
                    }
                    player.start()
                    isPlaying = true
                }
            }) { Text(if (isPlaying) "⏸ Пауза" else "▶ Відтворити", fontSize = 12.sp) }
            OutlinedButton(onClick = {
                player.pause()
                player.seekTo(0)
                positionSec = 0f
                isPlaying = false
            }) { Text("■ Стоп", fontSize = 12.sp) }
            OutlinedButton(
                onClick = { loop = !loop },
                border = BorderStroke(1.dp, if (loop) AnAccent else AnBorder),
            ) { Text(if (loop) "🔁 По колу ✓" else "🔁 По колу", fontSize = 11.sp, color = if (loop) AnAccent else AnMuted) }
            Text("${fmtTime(positionSec)} / ${fmtTime(durationSec)}", color = AnMuted, fontSize = 11.sp)
        }
        Row(
            Modifier.fillMaxWidth().padding(top = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("FFT", color = AnMuted, fontSize = 10.sp)
            Row(Modifier.horizontalScroll(rememberScrollState())) {
                ANALYSIS_FFTS.forEach { size ->
                    TextButton(onClick = { fftSize = size }) {
                        Text(
                            size.toString(),
                            fontSize = 10.sp,
                            color = if (fftSize == size) AnAccent else AnMuted,
                            fontWeight = if (fftSize == size) FontWeight.Bold else FontWeight.Normal,
                        )
                    }
                }
            }
        }
        Slider(
            value = positionSec.coerceIn(0f, max(0.01f, durationSec)),
            onValueChange = {
                positionSec = it
                player.seekTo((it * 1000f).toInt())
            },
            valueRange = 0f..max(0.01f, durationSec),
            modifier = Modifier.fillMaxWidth(),
        )

        // filter metrics / clip indicator
        if (metrics != null) {
            val bypassed = settings.bypass || !metrics.active
            val info = if (bypassed) {
                String.format(
                    Locale.US,
                    "Обхід: звук без обробки · пік %.1f dBFS · RMS %.1f dBFS · кліп входу: %d",
                    metrics.peakInDb, metrics.rmsInDb, metrics.clipIn,
                )
            } else {
                String.format(
                    Locale.US,
                    "Фільтри увімкнено · пік %.1f dBFS · RMS %.1f dBFS · тріскоту: %d · лімітер: %d",
                    metrics.peakOutDb, metrics.rmsOutDb, metrics.clicks, metrics.limited,
                )
            }
            Text(info, color = AnMuted, fontSize = 10.sp, modifier = Modifier.padding(top = 2.dp))
            val warnings = ArrayList<String>()
            if (metrics.clipIn > 0) warnings.add("⚠ Кліпінг входу: ${metrics.clipIn} семп.")
            if (metrics.limited > 0) warnings.add("⚠ Лімітер: ${metrics.limited} семп.")
            if (metrics.clippedOut > 0) warnings.add("⚠ Кліпінг виходу: ${metrics.clippedOut} семп.")
            Text(
                if (warnings.isEmpty()) "✓ Перевантаження немає" else warnings.joinToString(" · "),
                color = if (metrics.clippedOut > 0) AnDanger else if (warnings.isNotEmpty()) AnWarn else AnMuted,
                fontSize = 10.sp,
                fontWeight = FontWeight.SemiBold,
                modifier = Modifier.padding(top = 2.dp),
            )
        }

        // before / after spectrum
        Box(
            Modifier.fillMaxWidth().height(92.dp).padding(top = 6.dp)
                .background(AnPanel, RoundedCornerShape(10.dp)),
        ) {
            val before = specBefore
            val after = specAfter
            Canvas(Modifier.matchParentSize().padding(top = 14.dp, bottom = 4.dp)) {
                val top = 0f
                val bottom = size.height
                fun yOf(db: Double): Float {
                    val v = ((db + 100.0) / 100.0).coerceIn(0.0, 1.0).toFloat()
                    return bottom - v * (bottom - top)
                }
                val grid = Color(0xFF1A2430)
                for (db in listOf(-20.0, -40.0, -60.0, -80.0)) {
                    val y = yOf(db)
                    drawLine(grid, Offset(0f, y), Offset(size.width, y), strokeWidth = 1f)
                }
                val nyquist = (wav?.sampleRate ?: 8000) / 2.0
                var f = 1000.0
                while (f < nyquist) {
                    val x = (f / nyquist * size.width).toFloat()
                    drawLine(grid, Offset(x, 0f), Offset(x, size.height), strokeWidth = 1f)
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
                curve(after, AnAccent, 1.6f)
            }
            Text("Спектр до / після фільтрів", color = AnMuted, fontSize = 9.sp, modifier = Modifier.padding(5.dp))
            Text("— до   — після", color = AnMuted, fontSize = 9.sp, modifier = Modifier.align(Alignment.TopEnd).padding(5.dp))
        }

        // filter controls card
        Column(
            Modifier.fillMaxWidth().padding(top = 8.dp)
                .background(AnPanel, RoundedCornerShape(10.dp)).padding(8.dp),
            verticalArrangement = Arrangement.spacedBy(3.dp),
        ) {
            Text("ФІЛЬТРИ ЗВУКУ", color = AnAccent, fontSize = 11.sp, fontWeight = FontWeight.Bold)
            CheckRow("Обхід (без фільтрів)", settings.bypass) {
                updateSettings(settings.copy(bypass = it))
            }

            var presetExpanded by remember { mutableStateOf(false) }
            val presetLabel = FILTER_PRESETS.firstOrNull { it.key == settings.preset }?.label ?: FILTER_PRESETS[0].label
            ExposedDropdownMenuBox(
                expanded = presetExpanded,
                onExpandedChange = { presetExpanded = !presetExpanded },
                modifier = Modifier.fillMaxWidth(),
            ) {
                OutlinedTextField(
                    value = presetLabel,
                    onValueChange = {},
                    readOnly = true,
                    singleLine = true,
                    label = { Text("Пресет", fontSize = 10.sp) },
                    textStyle = MaterialTheme.typography.bodySmall,
                    trailingIcon = { ExposedDropdownMenuDefaults.TrailingIcon(expanded = presetExpanded) },
                    modifier = Modifier.fillMaxWidth().menuAnchor(),
                )
                ExposedDropdownMenu(expanded = presetExpanded, onDismissRequest = { presetExpanded = false }) {
                    FILTER_PRESETS.forEach { preset ->
                        DropdownMenuItem(
                            text = { Text(preset.label, fontSize = 12.sp) },
                            onClick = {
                                presetExpanded = false
                                val band = AudioFilter.presetBand(preset.key)
                                val next = if (band != null) {
                                    settings.copy(preset = preset.key, highpassHz = band.first, lowpassHz = band.second)
                                } else {
                                    settings.copy(preset = preset.key)
                                }
                                updateSettings(next)
                                uiRevision++
                            },
                        )
                    }
                }
            }

            Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                NumberField("HP, Гц", settings.highpassHz, Modifier.weight(1f)) {
                    updateSettings(settings.copy(highpassHz = it, preset = "custom"))
                }
                NumberField("LP, Гц", settings.lowpassHz, Modifier.weight(1f)) {
                    updateSettings(settings.copy(lowpassHz = it, preset = "custom"))
                }
            }
            CheckRow("Notch 50 Гц + гармоніки", settings.notch50) { updateSettings(settings.copy(notch50 = it)) }
            CheckRow("Notch 60 Гц + гармоніки", settings.notch60) { updateSettings(settings.copy(notch60 = it)) }
            CheckRow("Видалення тріскоту (de-click)", settings.declick) { updateSettings(settings.copy(declick = it)) }
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                CheckRow("Вузький notch", settings.toneNotch, Modifier.weight(1f)) {
                    updateSettings(settings.copy(toneNotch = it))
                }
                NumberField("Гц", settings.toneNotchHz, Modifier.width(92.dp)) {
                    updateSettings(settings.copy(toneNotchHz = it))
                }
                NumberField("Q", settings.toneNotchQ, Modifier.width(70.dp)) {
                    updateSettings(settings.copy(toneNotchQ = it))
                }
            }

            FilterDivider()
            CheckRow("Шумозаглушення (STFT-гейт)", settings.denoise) { updateSettings(settings.copy(denoise = it)) }
            Text(denoiseLabel(settings.denoiseStrength), color = AnAccent, fontSize = 10.sp)
            Slider(
                value = settings.denoiseStrength.toFloat(),
                onValueChange = { updateSettings(settings.copy(denoiseStrength = it.toDouble())) },
                valueRange = 0f..1f,
                modifier = Modifier.fillMaxWidth(),
            )
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                Text("м’яко", color = AnMuted, fontSize = 9.sp)
                Text("середньо", color = AnMuted, fontSize = 9.sp)
                Text("сильно", color = AnMuted, fontSize = 9.sp)
            }
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                OutlinedButton(onClick = { captureNoise() }, contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 8.dp, vertical = 4.dp)) {
                    Text("Запам’ятати шум", fontSize = 11.sp)
                }
                OutlinedButton(onClick = {
                    noiseProfile = null
                    noiseLabel = "авто (тихі кадри)"
                }, contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 8.dp, vertical = 4.dp)) {
                    Text("Авто", fontSize = 11.sp)
                }
            }
            Text("профіль шуму: $noiseLabel", color = AnMuted, fontSize = 10.sp)
            val sel = selection
            Text(
                if (sel != null) String.format(Locale.US, "Виділено %.2f–%.2f с — можна «Запам’ятати шум»", sel.first, sel.second)
                else "Виділіть пальцем фрагмент шуму на осцилограмі",
                color = AnMuted,
                fontSize = 9.sp,
            )

            FilterDivider()
            CheckRow("AGC / нормалізатор гучності", settings.agc) { updateSettings(settings.copy(agc = it)) }
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Text("Ціль, dBFS", color = AnMuted, fontSize = 10.sp, modifier = Modifier.width(82.dp))
                NumberField("", settings.agcTargetDb, Modifier.width(90.dp)) {
                    updateSettings(settings.copy(agcTargetDb = it))
                }
            }
            CheckRow("Пік до −1 dBFS", settings.normalize) { updateSettings(settings.copy(normalize = it)) }

            FilterDivider()
            Text("Еквалайзер, ±12 дБ", color = AnMuted, fontSize = 10.sp)
            for (i in EQ_FREQS.indices) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(EQ_LABELS[i], color = AnMuted, fontSize = 10.sp, modifier = Modifier.width(30.dp))
                    Slider(
                        value = settings.eq.getOrElse(i) { 0.0 }.toFloat(),
                        onValueChange = { value ->
                            val eq = settings.eq.toMutableList()
                            while (eq.size < EQ_BANDS) eq.add(0.0)
                            eq[i] = value.toDouble()
                            updateSettings(settings.copy(eq = eq))
                        },
                        valueRange = -12f..12f,
                        modifier = Modifier.weight(1f),
                    )
                    Text(
                        String.format(Locale.US, "%+.0f", settings.eq.getOrElse(i) { 0.0 }),
                        color = AnAccent,
                        fontSize = 10.sp,
                        modifier = Modifier.width(32.dp),
                    )
                }
            }
            TextButton(onClick = { updateSettings(settings.copy(eq = List(EQ_BANDS) { 0.0 })) }) {
                Text("Рівний EQ", fontSize = 11.sp)
            }

            FilterDivider()
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Button(onClick = { exportCopy() }) { Text("💾 Експорт копії…", fontSize = 11.sp) }
                OutlinedButton(onClick = {
                    noiseProfile = null
                    noiseLabel = "авто (тихі кадри)"
                    updateSettings(AudioFilterSettings().normalized())
                    uiRevision++
                }) { Text("Скинути фільтри", fontSize = 11.sp) }
            }
            Text(status, color = AnMuted, fontSize = 10.sp, modifier = Modifier.padding(top = 3.dp))
        }
        }
    }
}

@Composable
private fun CheckRow(
    label: String,
    checked: Boolean,
    modifier: Modifier = Modifier,
    onChange: (Boolean) -> Unit,
) {
    Row(
        modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Checkbox(checked = checked, onCheckedChange = onChange)
        Text(label, fontSize = 11.sp, modifier = Modifier.weight(1f))
    }
}

@Composable
private fun NumberField(
    label: String,
    value: Double,
    modifier: Modifier = Modifier,
    onValue: (Double) -> Unit,
) {
    var text by remember(value) { mutableStateOf(fmtNumber(value)) }
    OutlinedTextField(
        value = text,
        onValueChange = { raw ->
            text = raw
            val parsed = raw.trim().replace(',', '.').toDoubleOrNull()
            if (parsed != null && parsed.isFinite()) onValue(parsed)
        },
        singleLine = true,
        label = if (label.isNotEmpty()) ({ Text(label, fontSize = 10.sp) }) else null,
        textStyle = MaterialTheme.typography.bodySmall,
        modifier = modifier,
    )
}

@Composable
private fun FilterDivider() {
    Box(Modifier.fillMaxWidth().height(1.dp).background(AnBorder).padding(vertical = 3.dp))
}

private fun fmtTime(seconds: Float): String {
    val s = max(0f, seconds)
    val total = s.toInt()
    val minutes = total / 60
    val secs = s - minutes * 60
    return String.format(Locale.US, "%d:%04.1f", minutes, secs)
}

/* ---------------------------------------------------------------------- */
/* Local rendering helpers (same visuals as desktop)                      */
/* ---------------------------------------------------------------------- */
private fun waveformColumns(samples: ShortArray, columns: Int): FloatArray {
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

private fun buildPalette(): IntArray {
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

private val ANALYSIS_PALETTE = buildPalette()

private fun buildSpectrogramBitmap(samples: ShortArray, fftSizeIn: Int, width: Int, height: Int): ImageBitmap? {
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
            pixels[y * width + x] = ANALYSIS_PALETTE[sv]
        }
    }
    return Bitmap.createBitmap(pixels, width, height, Bitmap.Config.ARGB_8888).asImageBitmap()
}
