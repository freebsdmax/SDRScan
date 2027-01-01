// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import android.graphics.Paint
import android.graphics.Typeface
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.FilterQuality
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.clipRect
import androidx.compose.ui.graphics.nativeCanvas
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.util.Locale
import kotlin.math.abs
import kotlin.math.ceil
import kotlin.math.floor
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.min
import kotlin.math.pow
import kotlin.math.roundToInt
import kotlin.math.roundToLong

private val SpecBg = Color(0xFF0E151D)
private val SpecPanel = Color(0xFF141C26)
private val SpecText = Color(0xFFE6EDF3)
private val SpecLabel = Color(0xFFB8C7D6)
private val SpecLine = Color(0xFF2A3948)

private val SPEC_MODES = listOf("nfm", "wfm", "am", "usb", "lsb", "p25", "dmr", "nxdn", "nxdn96")
internal val SPEC_BW_CHOICES: Map<String, List<Double>> = mapOf(
    "nfm" to listOf(6.25, 10.0, 12.5, 15.0, 25.0),
    "am" to listOf(4.0, 6.0, 9.0, 12.0),
    "usb" to listOf(2.4, 3.0, 4.0),
    "lsb" to listOf(2.4, 3.0, 4.0),
    "wfm" to listOf(120.0, 150.0, 200.0),
    "p25" to listOf(6.25, 8.0, 10.0, 12.5, 15.0),
    "dmr" to listOf(6.25, 8.0, 10.0, 12.5, 15.0),
    "nxdn" to listOf(5.0, 6.25, 8.0, 10.0),
    "nxdn96" to listOf(8.0, 10.0, 12.5, 15.0),
)
private val SPEC_DEFAULT_BW: Map<String, Double> = mapOf(
    "nfm" to 12.5, "wfm" to 200.0, "am" to 9.0, "usb" to 3.0, "lsb" to 3.0,
    "p25" to 12.5, "dmr" to 12.5, "nxdn" to 8.0, "nxdn96" to 12.5,
)
private val SPEC_FILTER_WINDOWS = listOf(
    "blackman-harris-4" to "Blackman-Harris 4",
    "blackman-harris-7" to "Blackman-Harris 7",
    "blackman" to "Blackman",
    "hamming" to "Hamming",
    "hann" to "Hann",
    "none" to "Без вікна",
)
private val SPEC_FILTER_ORDERS = listOf(
    0 to "Авто", 250 to "250", 500 to "500", 1000 to "1000", 2000 to "2000",
)
private val SPEC_FFT_VALUES = listOf(256, 512, 1024, 2048)
private val SPEC_AVG_VALUES = listOf(1, 2, 3, 4, 6, 8, 10, 12)
private val SPEC_FPS_VALUES = listOf("auto", "5", "10", "12", "15", "20", "30")

private val SpecBoldTypeface: Typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
private val SpecNormalTypeface: Typeface = Typeface.DEFAULT

private fun normalizeFps(raw: String?): String {
    val text = (raw ?: "").trim().lowercase(Locale.US)
    if (text.isEmpty() || text == "auto" || text == "0" || text == "none" || text == "off") return "auto"
    val value = text.toDoubleOrNull() ?: return "auto"
    if (!value.isFinite() || value <= 0.0) return "auto"
    val rounded = Math.round(value).toString()
    return if (rounded in listOf("5", "10", "12", "15", "20", "30")) rounded else "auto"
}

private fun fpsLabel(value: String): String = if (value == "auto") "Авто" else value

private fun trimNum(value: Double, minDecimals: Int, maxDecimals: Int = 3): String {
    if (!value.isFinite()) return "-"
    var text = String.format(Locale.US, "%.${maxDecimals}f", value)
    if (maxDecimals > minDecimals && text.contains('.')) {
        text = text.trimEnd('0')
        val dot = text.indexOf('.')
        var keep = if (dot >= 0) text.length - dot - 1 else 0
        if (keep < minDecimals) {
            if (dot < 0) text += "."
            while (keep < minDecimals) {
                text += "0"
                keep++
            }
        }
        if (text.endsWith(".")) text = text.dropLast(1)
    }
    return text
}

internal fun formatMhz4(hz: Double): String = String.format(Locale.US, "%.4f", hz / 1e6)
internal fun formatMhzTrim(hz: Double, minDecimals: Int, maxDecimals: Int = 3): String =
    trimNum(hz / 1e6, minDecimals, maxDecimals)

internal fun formatSpan(hz: Double): String {
    val v = abs(hz)
    return if (v >= 1e6) "${trimNum(v / 1e6, 0, 2)} МГц" else "${trimNum(v / 1e3, 0, 2)} кГц"
}

internal fun rangeDecimals(spanHz: Double): Int = when {
    spanHz >= 2e6 -> 1
    spanHz >= 0.2e6 -> 2
    else -> 3
}

internal fun formatMhzRange(loHz: Double, hiHz: Double): String {
    val decimals = rangeDecimals(abs(hiHz - loHz))
    val fmt = "%.${decimals}f"
    return String.format(Locale.US, fmt, loHz / 1e6) + "-" + String.format(Locale.US, fmt, hiHz / 1e6) + " МГц"
}

private data class ScanTileBounds(
    val lo: Double,
    val hi: Double,
    val center: Double,
    val width: Double,
)

private fun scanTileBounds(tile: ScanTileInfo): ScanTileBounds? {
    var lo = min(tile.lowHz, tile.highHz)
    var hi = max(tile.lowHz, tile.highHz)
    val center = if (tile.centerHz > 0) tile.centerHz.toDouble() else (tile.entryFreq ?: 0L).toDouble()
    val span = if (tile.spanHz > 0) tile.spanHz else 0.0
    if (!(hi > lo) || !lo.isFinite() || !hi.isFinite()) {
        if (!(span > 0) || !(center > 0)) return null
        lo = center - span / 2.0
        hi = center + span / 2.0
    }
    return ScanTileBounds(lo, hi, center, hi - lo)
}

private fun scanTileInfoText(tile: ScanTileInfo): String? {
    val b = scanTileBounds(tile) ?: return null
    if (tile.bandSearch) {
        val entry = tile.entryFreq?.takeIf { it > 0 }?.toDouble() ?: b.center
        return "Пошук по смузі: ${formatMhzTrim(entry, 1)} МГц ±${formatSpan(b.width / 2.0)} (${formatMhzRange(b.lo, b.hi)})"
    }
    val decimals = rangeDecimals(b.width)
    return "Смуга сканування: ${formatMhzRange(b.lo, b.hi)} (центр ${formatMhzTrim(b.center, decimals)} МГц, ${formatSpan(b.width)})"
}

private fun joinChannelFreqs(channels: List<ActiveChannelInfo>, maxCount: Int): String {
    val shown = channels.take(maxCount).joinToString(", ") { formatMhzTrim(it.freq.toDouble(), 1) }
    val suffix = if (channels.size > maxCount) " … (+${channels.size - maxCount})" else ""
    return "$shown МГц$suffix"
}

internal fun formatChannelSnr(snr: Double?): String =
    if (snr != null && snr.isFinite() && snr > 0.05) " · SNR ${String.format(Locale.US, "%.1f", snr)} дБ" else ""

private fun candidateDisplaySnr(ch: ActiveChannelInfo): Double? =
    ch.spectralSnr?.takeIf { it.isFinite() } ?: ch.snr?.takeIf { it.isFinite() }

private fun formatChannelLabel(ch: ActiveChannelInfo, recording: Boolean): String {
    val freq = formatMhzTrim(ch.freq.toDouble(), 1)
    return if (recording) "● ЗАПИС $freq${formatChannelSnr(ch.snr)}"
    else "Кандидат $freq${formatChannelSnr(candidateDisplaySnr(ch))}"
}

private fun DrawScope.nativeLabel(
    paint: Paint,
    text: String,
    x: Float,
    y: Float,
    color: Color,
    sizePx: Float,
    bold: Boolean = false,
    align: Paint.Align = Paint.Align.LEFT,
) {
    paint.color = color.toArgb()
    paint.textSize = sizePx
    paint.textAlign = align
    paint.typeface = if (bold) SpecBoldTypeface else SpecNormalTypeface
    drawContext.canvas.nativeCanvas.drawText(text, x, y, paint)
}

private fun DrawScope.drawPillLabel(
    paint: Paint,
    text: String,
    preferredX: Float,
    baselineY: Float,
    color: Color,
    sizePx: Float,
    bold: Boolean,
    maxX: Float,
) {
    paint.textSize = sizePx
    paint.typeface = if (bold) SpecBoldTypeface else SpecNormalTypeface
    val tw = paint.measureText(text)
    val px = preferredX.coerceIn(2.dp.toPx(), maxOf(2.dp.toPx(), maxX - tw))
    drawRect(
        Color(0xEB0B1016),
        topLeft = Offset(px - 2.dp.toPx(), baselineY - sizePx - 3.dp.toPx()),
        size = Size(tw + 4.dp.toPx(), sizePx + 5.dp.toPx()),
    )
    nativeLabel(paint, text, px, baselineY, color, sizePx, bold)
}

@Composable
private fun SpecVerticalSlider(
    label: String,
    value: Float,
    range: ClosedFloatingPointRange<Float>,
    valueText: String,
    onChange: (Float) -> Unit,
    onChangeFinished: () -> Unit,
) {
    Column(horizontalAlignment = Alignment.CenterHorizontally, modifier = Modifier.fillMaxWidth()) {
        Text(valueText, color = Accent, fontSize = 9.sp, maxLines = 1)
        Slider(
            value = value.coerceIn(range.start, range.endInclusive),
            onValueChange = onChange,
            onValueChangeFinished = onChangeFinished,
            valueRange = range,
            colors = SliderDefaults.colors(
                thumbColor = Accent,
                activeTrackColor = Accent,
                inactiveTrackColor = Color(0xFF3A4A5A),
                disabledInactiveTrackColor = Color(0xFF2A3948),
            ),
            modifier = Modifier.fillMaxWidth().height(26.dp),
        )
        Text(label, color = Muted, fontSize = 9.sp, maxLines = 1)
    }
}

@Composable
private fun SpecCheckRow(text: String, checked: Boolean, onChange: (Boolean) -> Unit) {
    Row(
        Modifier.fillMaxWidth().clickable { onChange(!checked) },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Checkbox(
            checked = checked,
            onCheckedChange = onChange,
            modifier = Modifier.size(22.dp),
        )
        Text(text, color = SpecText, fontSize = 9.sp, maxLines = 2)
    }
}

@Composable
private fun TvSpectrumViewport(
    modifier: Modifier,
    status: Status,
    profile: Profile,
    span: Int,
    bandwidthHz: Int,
    onBandwidthChange: (Int) -> Unit,
    zoom: Float,
    contrast: Float,
    offset: Float,
    spectrumHeightDp: Float,
    onHeightChange: (Float) -> Unit,
    phoneLayout: Boolean,
) {
    val density = LocalDensity.current
    val cfg = LocalConfiguration.current
    val liveOnBw = rememberUpdatedState(onBandwidthChange)
    val liveOnHeight = rememberUpdatedState(onHeightChange)
    AndroidView(
        factory = { ctx ->
            SpectrumSurfaceView(ctx).apply {
                this.onBandwidthChange = { liveOnBw.value(it) }
                this.onHeightChange = { liveOnHeight.value(it) }
            }
        },
        update = { v ->
            v.status = status
            v.profile = profile
            v.spanHz = span
            v.bandwidthHz = bandwidthHz
            v.zoom = zoom
            v.contrast = contrast
            v.offset = offset
            v.heightDp = spectrumHeightDp
            v.uiDensity = density.density
            v.fontScale = cfg.fontScale
            v.phoneLayout = phoneLayout
            v.syncSquelch(status.squelchDb ?: profile.squelchDb)
            v.requestDraw()
        },
        modifier = modifier,
    )
}

@Composable
fun SpectrumTab(status: Status, profile: Profile) {
    val context = LocalContext.current
    val prefs = remember { context.getSharedPreferences("sdrscan", android.content.Context.MODE_PRIVATE) }
    val tabletLayout = LocalConfiguration.current.screenWidthDp >= 700

    val live by SdrState.live.collectAsState()
    val iqActive by SdrState.iqActive.collectAsState()
    val iqBusy by SdrState.iqBusy.collectAsState()
    val iqDevices by SdrState.iqDevices.collectAsState()

    // ---- live (client-side) audio filter ----------------------------------
    var liveAudioFilter by remember {
        mutableStateOf(normalizeLiveMode(prefs.getString("live_filter", "off")))
    }
    var showLiveCustomDialog by remember { mutableStateOf(false) }
    var liveCustomSettings by remember { mutableStateOf(loadLiveCustomSettings(prefs)) }
    LaunchedEffect(liveCustomSettings) {
        if (liveAudioFilter == "custom") {
            kotlinx.coroutines.delay(90)
            SdrService.send(context, SdrService.ACTION_LIVE_FILTER) {
                putExtra(SdrService.EXTRA_MODE, "custom")
            }
        }
    }

    // ---- server receiver settings (synced from state) ---------------------
    var fft by remember { mutableStateOf(status.fft ?: 1024) }
    var avg by remember { mutableStateOf(status.spectrumAvg ?: 8) }
    var flatten by remember { mutableStateOf(status.spectrumFlatten ?: false) }
    var filterWindow by remember {
        mutableStateOf(status.channelFilterWindow ?: prefs.getString("spec_filter_window", "blackman-harris-4") ?: "blackman-harris-4")
    }
    var filterOrder by remember {
        mutableStateOf(status.channelFilterOrder ?: prefs.getInt("spec_filter_order", 0))
    }
    var filterAudio by remember {
        mutableStateOf(status.filterAudio ?: prefs.getBoolean("spec_filter_audio", true))
    }
    var spectrumFps by remember { mutableStateOf(normalizeFps(status.spectrumFps)) }
    var span by remember { mutableStateOf(status.sampleRate ?: 2400000) }
    var overlapPercent by remember { mutableStateOf(status.multiOverlapPercent ?: 25.0) }

    // ---- tuning state -----------------------------------------------------
    var mode by remember { mutableStateOf(status.mode.takeIf { it in SPEC_MODES } ?: "nfm") }
    var bandwidthHz by remember {
        mutableStateOf(status.bandwidthHz ?: (((SPEC_DEFAULT_BW[status.mode] ?: 12.5) * 1000.0).roundToInt()))
    }
    var stepKhz by remember { mutableStateOf(prefs.getString("spec_step", "5.0") ?: "5.0") }
    var freqText by remember {
        mutableStateOf(if (status.freq > 0) formatMhz4(status.freq.toDouble()) else "103.8856")
    }
    var freqFocused by remember { mutableStateOf(false) }

    // ---- display state ----------------------------------------------------
    var zoom by remember { mutableStateOf(prefs.getFloat("spec_zoom", 1f).coerceIn(1f, 8f)) }
    var contrast by remember { mutableStateOf(prefs.getFloat("spec_contrast", 2.342857f).coerceIn(0.5f, 4f)) }
    var offset by remember { mutableStateOf(prefs.getFloat("spec_offset", 0.285714f).coerceIn(-0.5f, 0.9f)) }
    var spectrumHeightDp by remember {
        mutableStateOf(
            prefs.getFloat("spec_height", if (tabletLayout) 122f else 175f)
                .coerceIn(60f, 420f)
        )
    }
    var gain by remember { mutableStateOf(status.gainDb) }
    val gainMax = status.gainMaxDb.coerceIn(1.0, 100.0).toFloat()

    // ---- sync from server state -------------------------------------------
    LaunchedEffect(status.freq, freqFocused, status.state) {
        if (!freqFocused && status.freq > 0) freqText = formatMhz4(status.freq.toDouble())
    }
    // Only react when the server value really changes; old in-flight state
    // messages keep the same keys and must not revert optimistic edits.
    LaunchedEffect(status.mode, status.bandwidthHz, status.bandwidthByMode) {
        val m = status.mode
        if (m in SPEC_MODES) {
            if (mode != m) mode = m
        }
        val bw = status.bandwidthHz
        if (bw != null && bw > 0 && bw != bandwidthHz) bandwidthHz = bw
    }
    LaunchedEffect(status.fft) { status.fft?.let { if (it > 0) fft = it } }
    LaunchedEffect(status.spectrumAvg) { status.spectrumAvg?.let { if (it > 0) avg = it } }
    LaunchedEffect(status.spectrumFlatten) { status.spectrumFlatten?.let { flatten = it } }
    LaunchedEffect(status.channelFilterWindow) { status.channelFilterWindow?.let { filterWindow = it } }
    LaunchedEffect(status.channelFilterOrder) { status.channelFilterOrder?.let { filterOrder = it } }
    LaunchedEffect(status.filterAudio) { status.filterAudio?.let { filterAudio = it } }
    LaunchedEffect(status.spectrumFps) { status.spectrumFps?.let { spectrumFps = normalizeFps(it) } }
    LaunchedEffect(status.sampleRate) { status.sampleRate?.takeIf { it > 0 }?.let { span = it } }
    LaunchedEffect(status.multiOverlapPercent) {
        status.multiOverlapPercent?.let { overlapPercent = it }
    }
    LaunchedEffect(status.gainDb, status.gainMaxDb) {
        val value = status.gainDb
        gain = if (value != null && value > status.gainMaxDb) status.gainMaxDb else value
    }

    // ---- actions ----------------------------------------------------------
    fun persistDisplay() {
        prefs.edit()
            .putFloat("spec_zoom", zoom)
            .putFloat("spec_contrast", contrast)
            .putFloat("spec_offset", offset)
            .putString("spec_filter_window", filterWindow)
            .putInt("spec_filter_order", filterOrder)
            .putBoolean("spec_filter_audio", filterAudio)
            .apply()
    }

    fun pushSpectrumConfig() {
        SdrService.send(context, SdrService.ACTION_SPECTRUM_CONFIG) {
            putExtra(SdrService.EXTRA_FFT, fft)
            putExtra(SdrService.EXTRA_AVG, avg)
            putExtra(SdrService.EXTRA_FLATTEN, flatten)
            putExtra(SdrService.EXTRA_FPS, spectrumFps)
            putExtra(SdrService.EXTRA_WINDOW, filterWindow)
            putExtra(SdrService.EXTRA_ORDER, filterOrder)
            putExtra(SdrService.EXTRA_AUDIO, filterAudio)
        }
        persistDisplay()
    }

    fun applyFreqText() {
        val mhz = freqText.trim().replace(',', '.').toDoubleOrNull()
        if (mhz == null || !mhz.isFinite() || mhz < 0.1 || mhz > 9000.0) {
            if (status.freq > 0) freqText = formatMhz4(status.freq.toDouble())
            return
        }
        val formatted = String.format(Locale.US, "%.4f", mhz)
        freqText = formatted
        SdrService.send(context, SdrService.ACTION_TUNE) {
            putExtra(SdrService.EXTRA_FREQ, (mhz * 1e6).roundToLong())
            putExtra(SdrService.EXTRA_MODE, mode)
        }
    }

    fun tuneByStep(direction: Int) {
        val current = freqText.trim().replace(',', '.').toDoubleOrNull()
            ?: status.freq.toDouble().takeIf { it > 0 }?.div(1e6)
            ?: return
        val step = stepKhz.trim().replace(',', '.').toDoubleOrNull()?.takeIf { it > 0 } ?: 5.0
        val mhz = (current + direction * step / 1000.0).coerceIn(0.1, 9000.0)
        freqText = String.format(Locale.US, "%.4f", mhz)
        SdrService.send(context, SdrService.ACTION_TUNE) {
            putExtra(SdrService.EXTRA_FREQ, (mhz * 1e6).roundToLong())
            putExtra(SdrService.EXTRA_MODE, mode)
        }
    }

    fun changeMode(newMode: String) {
        mode = newMode
        SdrService.send(context, SdrService.ACTION_MODE) {
            putExtra(SdrService.EXTRA_MODE, newMode)
        }
        val hz = status.bandwidthByMode[newMode]?.takeIf { it > 0 }
            ?: (((SPEC_DEFAULT_BW[newMode] ?: 12.5) * 1000.0).roundToInt())
        bandwidthHz = hz
        SdrService.send(context, SdrService.ACTION_BANDWIDTH) {
            putExtra(SdrService.EXTRA_MODE, newMode)
            putExtra(SdrService.EXTRA_HZ, hz)
        }
    }

    fun setBandwidth(hz: Int) {
        bandwidthHz = hz
        SdrService.send(context, SdrService.ACTION_BANDWIDTH) {
            putExtra(SdrService.EXTRA_MODE, mode)
            putExtra(SdrService.EXTRA_HZ, hz)
        }
    }

    val spanMenuResult = buildSpanMenu(status, span, overlapPercent)
    val spanItems = spanMenuResult.first
    val spanSelected = spanMenuResult.second.coerceIn(0, (spanItems.size - 1).coerceAtLeast(0))
    val spanLabel = spanItems.getOrNull(spanSelected)?.label ?: formatSpanRateLabel(span)
    val bwOptions = SPEC_BW_CHOICES[mode] ?: SPEC_BW_CHOICES["nfm"]!!

    // ======================================================================
    // Toolbar
    // ======================================================================
    val toolbarContent: @Composable () -> Unit = {
        Row(
            Modifier
                .fillMaxWidth()
                .height(56.dp)
                .horizontalScroll(rememberScrollState())
                .padding(horizontal = 8.dp, vertical = 3.dp),
            verticalAlignment = Alignment.Bottom,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Column {
                Text("Частота, MHz", color = Muted, fontSize = 9.sp, maxLines = 1)
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(2.dp)) {
                    CompactField(
                        value = freqText,
                        onChange = { freqText = it },
                        modifier = Modifier.width(94.dp),
                        fontSize = 12,
                        onEnter = { applyFreqText() },
                        onFocusChanged = { freqFocused = it },
                    )
                    TvButton("▲", { tuneByStep(+1) }, Modifier.width(20.dp), fontSize = 9)
                    TvButton("▼", { tuneByStep(-1) }, Modifier.width(20.dp), fontSize = 9)
                }
            }
            Column {
                Text("Крок, кГц", color = Muted, fontSize = 9.sp, maxLines = 1)
                CompactField(
                    value = stepKhz,
                    onChange = {
                        stepKhz = it
                        prefs.edit().putString("spec_step", it).apply()
                    },
                    modifier = Modifier.width(56.dp),
                    fontSize = 11,
                )
            }
            Column {
                Text("Режим", color = Muted, fontSize = 9.sp, maxLines = 1)
                TvMenuButton(
                    mode,
                    SPEC_MODES.map { it to it },
                    onSelect = { changeMode(it) },
                    modifier = Modifier.width(64.dp),
                )
            }
            Column {
                Text("Смуга, кГц", color = Muted, fontSize = 9.sp, maxLines = 1)
                TvMenuButton(
                    fmtNum(bandwidthHz / 1000.0),
                    bwOptions.map { fmtNum(it) to fmtNum(it) },
                    onSelect = { label ->
                        label.toDoubleOrNull()?.let { khz ->
                            setBandwidth((khz * 1000.0).roundToInt())
                        }
                    },
                    modifier = Modifier.width(64.dp),
                )
            }
            Column {
                Text("Фільтр", color = Muted, fontSize = 9.sp, maxLines = 1)
                TvMenuButton(
                    SPEC_FILTER_WINDOWS.firstOrNull { it.first == filterWindow }?.second ?: filterWindow,
                    SPEC_FILTER_WINDOWS.map { it.first to it.second },
                    onSelect = {
                        filterWindow = it
                        pushSpectrumConfig()
                    },
                    modifier = Modifier.width(140.dp),
                )
            }
            Column {
                Text("Порядок", color = Muted, fontSize = 9.sp, maxLines = 1)
                TvMenuButton(
                    SPEC_FILTER_ORDERS.firstOrNull { it.first == filterOrder }?.second ?: filterOrder.toString(),
                    SPEC_FILTER_ORDERS.map { it.first.toString() to it.second },
                    onSelect = {
                        filterOrder = it.toIntOrNull() ?: 0
                        pushSpectrumConfig()
                    },
                    modifier = Modifier.width(64.dp),
                )
            }
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Spacer(Modifier.height(11.dp))
                TvButton("Налаштувати", { applyFreqText() }, fontSize = 10)
            }
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Spacer(Modifier.height(11.dp))
                TvButton(
                    if (live) "🔊 Live" else "🔇 Live",
                    {
                        SdrService.send(
                            context,
                            if (live) SdrService.ACTION_LIVE_OFF else SdrService.ACTION_LIVE_ON,
                        )
                    },
                    fontSize = 10,
                )
            }
            Column {
                Text("Фільтр звуку", color = Muted, fontSize = 9.sp, maxLines = 1)
                TvMenuButton(
                    LIVE_MODES.firstOrNull { it.key == liveAudioFilter }?.label ?: "Вимкнено",
                    LIVE_MODES.map { it.key to it.label },
                    onSelect = { key ->
                        if (key == "custom") {
                            liveAudioFilter = "custom"
                            prefs.edit().putString("live_filter", "custom").apply()
                            showLiveCustomDialog = true
                            SdrService.send(context, SdrService.ACTION_LIVE_FILTER) {
                                putExtra(SdrService.EXTRA_MODE, "custom")
                            }
                        } else {
                            liveAudioFilter = key
                            prefs.edit().putString("live_filter", key).apply()
                            SdrService.send(context, SdrService.ACTION_LIVE_FILTER) {
                                putExtra(SdrService.EXTRA_MODE, key)
                            }
                        }
                    },
                    modifier = Modifier.width(196.dp),
                )
            }
            Column(horizontalAlignment = Alignment.CenterHorizontally) {
                Spacer(Modifier.height(11.dp))
                TvButton(
                    if (iqActive) "■ Стоп IQ" else "⏺ IQ",
                    { SdrService.send(context, SdrService.ACTION_IQ_TOGGLE) },
                    fontSize = 10,
                    enabled = !iqBusy,
                )
            }
            Column {
                Text("FFT", color = Muted, fontSize = 9.sp, maxLines = 1)
                TvMenuButton(
                    fft.toString(),
                    SPEC_FFT_VALUES.map { it.toString() to it.toString() },
                    onSelect = {
                        fft = it.toIntOrNull() ?: 1024
                        pushSpectrumConfig()
                    },
                    modifier = Modifier.width(64.dp),
                )
            }
            Column {
                Text("Огляд", color = Muted, fontSize = 9.sp, maxLines = 1)
                TvMenuButton(
                    spanLabel,
                    spanItems.mapIndexed { index, item -> index.toString() to item.label },
                    onSelect = { idx ->
                        val option = idx.toIntOrNull()?.let { spanItems.getOrNull(it) }
                        if (option != null) {
                            span = option.hz
                            when (option.kind) {
                                "overlap" -> {
                                    val percent = option.overlapPercent
                                    if (percent != null) {
                                        overlapPercent = percent
                                        SdrService.send(context, SdrService.ACTION_MULTI_OVERLAP) {
                                            putExtra(SdrService.EXTRA_PERCENT, percent)
                                        }
                                    }
                                }
                                "rate" -> {
                                    SdrService.send(context, SdrService.ACTION_SAMPLE_RATE) {
                                        putExtra(SdrService.EXTRA_HZ, option.hz)
                                    }
                                }
                            }
                        }
                    },
                    modifier = Modifier.width(118.dp),
                )
            }
        }
    }

    // ======================================================================
    // Right display panel (Windows "ВИГЛЯД")
    // ======================================================================
    val displayPanel: @Composable ColumnScope.() -> Unit = {
        Text(
            "ВИГЛЯД",
            color = Muted,
            fontSize = 9.sp,
            fontWeight = FontWeight.SemiBold,
            modifier = Modifier.fillMaxWidth(),
            textAlign = TextAlign.Center,
        )
        SpecVerticalSlider(
            "Зум", zoom, 1f..8f,
            String.format(Locale.US, "×%.2f", zoom),
            onChange = { zoom = it.coerceIn(1f, 8f) },
            onChangeFinished = { prefs.edit().putFloat("spec_zoom", zoom).apply() },
        )
        SpecVerticalSlider(
            "Контраст", contrast, 0.5f..4f,
            String.format(Locale.US, "%.2f", contrast),
            onChange = { contrast = it.coerceIn(0.5f, 4f) },
            onChangeFinished = { prefs.edit().putFloat("spec_contrast", contrast).apply() },
        )
        SpecVerticalSlider(
            "Зсув", offset, -0.5f..0.9f,
            String.format(Locale.US, "%+.2f", offset),
            onChange = { offset = it.coerceIn(-0.5f, 0.9f) },
            onChangeFinished = { prefs.edit().putFloat("spec_offset", offset).apply() },
        )
        Spacer(Modifier.height(2.dp))
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text("RF gain", color = Muted, fontSize = 8.sp, modifier = Modifier.weight(1f), maxLines = 1)
            TvButton("Авто", {
                gain = null
                SdrService.send(context, SdrService.ACTION_GAIN) {
                    putExtra(SdrService.EXTRA_DB, Double.NaN)
                }
            }, fontSize = 8)
        }
        Text(
            if (gain == null) "авто" else String.format(Locale.US, "%.1f дБ", gain ?: 0.0),
            color = Accent,
            fontSize = 9.sp,
            maxLines = 1,
            modifier = Modifier.fillMaxWidth(),
            textAlign = TextAlign.Center,
        )
        Slider(
            value = (gain ?: 0.0).toFloat().coerceIn(0f, gainMax),
            onValueChange = { gain = it.toDouble().coerceIn(0.0, gainMax.toDouble()) },
            onValueChangeFinished = {
                gain?.let { g ->
                    SdrService.send(context, SdrService.ACTION_GAIN) {
                        putExtra(SdrService.EXTRA_DB, g.coerceAtMost(status.gainMaxDb))
                    }
                }
            },
            valueRange = 0f..gainMax,
            colors = SliderDefaults.colors(
                thumbColor = Accent,
                activeTrackColor = Accent,
                inactiveTrackColor = Color(0xFF3A4A5A),
                disabledInactiveTrackColor = Color(0xFF2A3948),
            ),
            modifier = Modifier.fillMaxWidth().height(26.dp),
        )
        Text(
            "RF gain",
            color = Muted,
            fontSize = 8.sp,
            maxLines = 1,
            modifier = Modifier.fillMaxWidth(),
            textAlign = TextAlign.Center,
        )
        Spacer(Modifier.height(3.dp))
        Text("Усередн.", color = Muted, fontSize = 8.sp, maxLines = 1)
        TvMenuButton(
            avg.toString(),
            SPEC_AVG_VALUES.map { it.toString() to it.toString() },
            onSelect = {
                avg = it.toIntOrNull() ?: 8
                pushSpectrumConfig()
            },
            modifier = Modifier.fillMaxWidth(),
            fontSize = 9,
        )
        SpecCheckRow("Рівний шум", flatten) {
            flatten = it
            pushSpectrumConfig()
        }
        SpecCheckRow("Фільтр аудіо", filterAudio) {
            filterAudio = it
            pushSpectrumConfig()
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(3.dp)) {
            TvButton("Авто", {
                val sorted = SdrState.spectrum.value?.data?.map { it.toInt() and 0xFF }?.sorted()
                if (sorted != null && sorted.isNotEmpty()) {
                    val noise = sorted[(sorted.size * 0.35).toInt().coerceIn(0, sorted.size - 1)] / 255.0
                    val peak = sorted[((sorted.size - 1) * 0.995).toInt().coerceIn(0, sorted.size - 1)] / 255.0
                    if (peak - noise > 0.02) {
                        contrast = ((0.92 - 0.04) / (peak - noise)).toFloat().coerceIn(0.5f, 4f)
                        offset = (noise - 0.04 / contrast).toFloat().coerceIn(-0.5f, 0.9f)
                        persistDisplay()
                    }
                }
            }, Modifier.weight(1f), fontSize = 9)
            TvButton("Скинути", {
                zoom = 1f
                contrast = 2.342857f
                offset = 0.285714f
                persistDisplay()
            }, Modifier.weight(1f), fontSize = 9)
        }
        Spacer(Modifier.height(3.dp))
        Box(Modifier.fillMaxWidth().height(1.dp).background(SpecLine))
        Spacer(Modifier.height(3.dp))
        Text("Кадри/с", color = Muted, fontSize = 8.sp, maxLines = 1)
        TvMenuButton(
            fpsLabel(spectrumFps),
            SPEC_FPS_VALUES.map { it to fpsLabel(it) },
            onSelect = {
                spectrumFps = normalizeFps(it)
                pushSpectrumConfig()
            },
            modifier = Modifier.fillMaxWidth(),
            fontSize = 9,
        )
        Spacer(Modifier.height(6.dp))
    }

    // ======================================================================
    // Layout
    // ======================================================================
    if (tabletLayout) {
        Column(Modifier.fillMaxSize()) {
            toolbarContent()
            Row(Modifier.weight(1f).fillMaxWidth()) {
                TvSpectrumViewport(
                    modifier = Modifier.weight(1f).fillMaxHeight(),
                    status = status,
                    profile = profile,
                    span = span,
                    bandwidthHz = bandwidthHz,
                    onBandwidthChange = { bandwidthHz = it },
                    zoom = zoom,
                    contrast = contrast,
                    offset = offset,
                    spectrumHeightDp = spectrumHeightDp,
                    onHeightChange = {
                        spectrumHeightDp = it
                        prefs.edit().putFloat("spec_height", it).apply()
                    },
                    phoneLayout = false,
                )
                Column(
                    Modifier
                        .width(96.dp)
                        .fillMaxHeight()
                        .verticalScroll(rememberScrollState())
                        .padding(top = 2.dp, end = 4.dp, bottom = 4.dp),
                    content = displayPanel,
                )
            }
        }
    } else {
        Column(
            Modifier.fillMaxSize().verticalScroll(rememberScrollState()),
        ) {
            toolbarContent()
            TvSpectrumViewport(
                modifier = Modifier
                    .fillMaxWidth()
                    .height((spectrumHeightDp + 7f + 210f + 70f).dp),
                status = status,
                profile = profile,
                span = span,
                bandwidthHz = bandwidthHz,
                onBandwidthChange = { bandwidthHz = it },
                zoom = zoom,
                contrast = contrast,
                offset = offset,
                spectrumHeightDp = spectrumHeightDp,
                onHeightChange = {
                    spectrumHeightDp = it
                    prefs.edit().putFloat("spec_height", it).apply()
                },
                phoneLayout = true,
            )
            Column(
                Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 8.dp, vertical = 4.dp),
                content = displayPanel,
            )
        }
    }

    if (iqDevices != null && !iqDevices.isNullOrEmpty()) {
        val dialogDevices = iqDevices ?: emptyList()
        val checks = remember(dialogDevices) {
            mutableStateListOf<Boolean>().apply {
                addAll(dialogDevices.mapIndexed { index, _ -> index == 0 })
            }
        }
        AlertDialog(
            onDismissRequest = { SdrState.iqDevices.value = null },
            title = { Text("Вибір приймачів для запису IQ") },
            text = {
                Column(Modifier.verticalScroll(rememberScrollState())) {
                    Text(
                        "Позначте один або кілька приймачів — кожен писатиме власний сирий IQ " +
                            "(cu8) у файл із діапазоном частот у назві:",
                        fontSize = 11.sp,
                        color = Muted,
                    )
                    Spacer(Modifier.height(6.dp))
                    dialogDevices.forEachIndexed { index, dev ->
                        val checked = checks.getOrElse(index) { false }
                        Row(
                            Modifier.fillMaxWidth()
                                .clickable { checks[index] = !checked }
                                .padding(vertical = 1.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Checkbox(
                                checked = checked,
                                onCheckedChange = { checks[index] = it },
                            )
                            Column(Modifier.padding(start = 2.dp)) {
                                Text(
                                    dev.name.ifBlank { dev.id },
                                    fontSize = 12.sp,
                                    fontWeight = FontWeight.SemiBold,
                                )
                                Text(dev.display(), fontSize = 10.sp, color = Muted)
                            }
                        }
                    }
                    TextButton(onClick = {
                        for (index in checks.indices) checks[index] = true
                    }) { Text("Усі приймачі") }
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    val ids = dialogDevices.mapIndexedNotNull { index, dev ->
                        if (checks.getOrElse(index) { false } && dev.id.isNotBlank()) dev.id else null
                    }
                    if (ids.isNotEmpty()) {
                        SdrService.send(context, SdrService.ACTION_IQ_START) {
                            putExtra(SdrService.EXTRA_IDS, ids.joinToString(","))
                        }
                        SdrState.iqDevices.value = null
                    }
                }) { Text("Почати запис IQ") }
            },
            dismissButton = {
                TextButton(onClick = { SdrState.iqDevices.value = null }) { Text("Скасувати") }
            },
        )
    }

    if (showLiveCustomDialog) {
        LiveFilterCustomDialog(
            initial = liveCustomSettings,
            onSettingsChange = { settings ->
                liveCustomSettings = normalizeLiveCustomSettings(settings)
                prefs.edit()
                    .putString("live_filter_custom", liveCustomSettings.toJson().toString())
                    .putString("live_filter", "custom")
                    .apply()
            },
            onDismiss = {
                showLiveCustomDialog = false
                SdrService.send(context, SdrService.ACTION_LIVE_FILTER) {
                    putExtra(SdrService.EXTRA_MODE, "custom")
                }
            },
        )
    }
}
