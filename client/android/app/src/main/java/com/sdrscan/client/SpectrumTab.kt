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
private val SPEC_BW_CHOICES: Map<String, List<Double>> = mapOf(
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

private fun formatMhz4(hz: Double): String = String.format(Locale.US, "%.4f", hz / 1e6)
private fun formatMhzTrim(hz: Double, minDecimals: Int, maxDecimals: Int = 3): String =
    trimNum(hz / 1e6, minDecimals, maxDecimals)

private fun formatSpan(hz: Double): String {
    val v = abs(hz)
    return if (v >= 1e6) "${trimNum(v / 1e6, 0, 2)} МГц" else "${trimNum(v / 1e3, 0, 2)} кГц"
}

private fun rangeDecimals(spanHz: Double): Int = when {
    spanHz >= 2e6 -> 1
    spanHz >= 0.2e6 -> 2
    else -> 3
}

private fun formatMhzRange(loHz: Double, hiHz: Double): String {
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

private fun formatChannelSnr(snr: Double?): String =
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
    val context = LocalContext.current
    val spec by SdrState.spectrum.collectAsState()
    var squelch by remember { mutableStateOf(status.squelchDb ?: profile.squelchDb) }
    LaunchedEffect(status.squelchDb, profile.squelchDb) {
        squelch = status.squelchDb ?: profile.squelchDb
    }

    // ---- interaction state ------------------------------------------------
    var dragSquelch by remember { mutableStateOf<Double?>(null) }
    var previewBandwidth by remember { mutableStateOf<Int?>(null) }
    var panPreview by remember { mutableStateOf<PanPreview?>(null) }
    var pendingOffset by remember { mutableStateOf<Double?>(null) }
    var hoverText by remember { mutableStateOf("") }
    val waterfall = remember { WaterfallBuffer() }
    var wfBitmap by remember { mutableStateOf<ImageBitmap?>(null) }
    val textPaint = remember { Paint(Paint.ANTI_ALIAS_FLAG) }

    // ---- derived values ---------------------------------------------------
    val lo = spec?.lo ?: -10.0
    val hi = spec?.hi ?: 30.0
    val frameCenter = (spec?.freq?.takeIf { it > 0 } ?: status.freq).toDouble()
    val frameSpan = (spec?.sr?.takeIf { it > 0 } ?: span.toDouble()).coerceAtLeast(1.0)
    val zoomValue = zoom.coerceIn(1f, 8f)
    val visibleSpan = frameSpan / zoomValue
    val activeCenter = panPreview?.centerHz ?: frameCenter.roundToLong()
    val activeOffset = panPreview?.offsetHz ?: pendingOffset ?: spec?.offset ?: 0.0
    val activeTuned = activeCenter + activeOffset.roundToLong()
    val activeMode = spec?.mode ?: status.mode
    val shownBandwidth = previewBandwidth ?: bandwidthHz
    val activeShiftPx = panPreview?.shiftPx ?: 0f
    val shownSquelch = dragSquelch ?: squelch
    val scannerActive = status.state == "scanning" || status.state == "recording"

    val scannerItems = status.activeChannels.filter {
        it.freq > 0 && (it.state.equals("candidate", true) || it.state.equals("recording", true))
    }
    val scanTile = status.scanTile
    val scanBarVisible = scanTile != null || scannerItems.isNotEmpty()
    val candidatesInBar = scannerItems.filter { !it.state.equals("recording", true) }.sortedBy { it.freq }
    val recordingsInBar = scannerItems.filter { it.state.equals("recording", true) }.sortedBy { it.freq }

    val panoSlices = status.panoramaSlices.filter { it.hiHz > it.loHz }
    val displayLut = remember(contrast, offset) {
        IntArray(256) { i ->
            (((i / 255f - offset) * contrast).coerceIn(0f, 1f) * 255f).roundToInt().coerceIn(0, 255)
        }
    }
    val zoomSuffix = if (zoomValue > 1.001f) " · зум ×${fmtNum(zoomValue.toDouble())}" else ""
    val specInfoText = if (spec == null) {
        "очікування даних…"
    } else {
        val fftPoints = (spec?.bins ?: 0).takeIf { it > 0 } ?: (spec?.data?.size ?: 0)
        "VFO ${formatMhz4(activeTuned.toDouble())} МГц · LO ${formatMhz4(frameCenter)} МГц · " +
            "+${fmtNum((visibleSpan / 2.0) / 1000.0)} кГц$zoomSuffix · $fftPoints FFT · " +
            "${fmtNum(shownBandwidth / 1000.0)} кГц · ${activeMode.uppercase(Locale.US)}"
    }

    // ---- updated-state holders for gesture handlers -----------------------
    val liveFrameCenter = rememberUpdatedState(frameCenter)
    val liveVisibleSpan = rememberUpdatedState(visibleSpan)
    val liveActiveOffset = rememberUpdatedState(activeOffset)
    val liveSpecOffset = rememberUpdatedState(spec?.offset ?: 0.0)
    val liveSquelch = rememberUpdatedState(squelch)
    val liveLo = rememberUpdatedState(lo)
    val liveHi = rememberUpdatedState(hi)
    val liveContrast = rememberUpdatedState(contrast)
    val liveOffset = rememberUpdatedState(offset)
    val liveBandwidthHz = rememberUpdatedState(bandwidthHz)
    val liveMode = rememberUpdatedState(activeMode)
    val liveScannerActive = rememberUpdatedState(scannerActive)
    val liveProfile = rememberUpdatedState(profile)
    val liveLut = rememberUpdatedState(displayLut)

    LaunchedEffect(spec) {
        val current = spec ?: return@LaunchedEffect
        val preview = panPreview
        if (preview != null && abs(current.freq - preview.centerHz) <= 2500) panPreview = null
        val pending = pendingOffset
        if (pending != null && abs(current.offset - pending) <= 200.0) pendingOffset = null
        if (current.data.isEmpty()) return@LaunchedEffect
        val currentZoom = zoom.coerceIn(1f, 8f)
        val image = withContext(Dispatchers.Default) {
            waterfall.buildLut(contrast, offset)
            waterfall.push(current, currentZoom)
            waterfall.toImage()
        }
        wfBitmap = image
    }

    // ======================================================================
    // Spectrum plot
    // ======================================================================
    val spectrumPlot: @Composable (Modifier) -> Unit = { modifier ->
        Box(modifier.clip(RoundedCornerShape(8.dp)).background(SpecBg)) {
            Canvas(
                Modifier
                    .fillMaxSize()
                    .pointerInput(Unit) {
                        awaitEachGesture {
                            val moveSlop = 12.dp.toPx()
                            val w = size.width.toFloat().coerceAtLeast(1f)
                            val h = size.height.toFloat().coerceAtLeast(1f)
                            val scaleH = 15.dp.toPx()
                            val plotH = (h - scaleH).coerceAtLeast(1f)
                            fun yForDb(db: Double): Float {
                                val l = liveLo.value
                                val hiV = liveHi.value
                                if (hiV <= l) return plotH
                                val frac = ((db - l) / (hiV - l)).coerceIn(0.0, 1.0)
                                val idx = (frac * 255.0).roundToInt().coerceIn(0, 255)
                                val displayed = liveLut.value[idx] / 255f
                                return (1f - displayed) * plotH
                            }
                            fun dbForY(y: Float): Double {
                                val l = liveLo.value
                                val hiV = liveHi.value
                                if (hiV <= l) return 0.0
                                val displayed = (1f - y / plotH).coerceIn(0f, 1f)
                                val raw = (liveOffset.value + displayed / liveContrast.value.coerceAtLeast(0.01f))
                                    .coerceIn(0f, 1f)
                                return ((l + raw * (hiV - l)) * 2.0).roundToInt() / 2.0
                            }
                            val down = awaitFirstDown(requireUnconsumed = false)
                            val startX = down.position.x
                            val startY = down.position.y
                            val vfoX = ((0.5 + liveActiveOffset.value / liveVisibleSpan.value) * w).toFloat()
                            val halfPx = ((liveBandwidthHz.value / 2.0 / liveVisibleSpan.value).coerceIn(0.0, 0.5) * w).toFloat()
                            val grab = max(30f, 0.025f * w)
                            val thY = yForDb(liveSquelch.value)
                            var dragMode = when {
                                startY <= plotH && abs(startY - thY) <= 22f -> 2
                                abs(startX - (vfoX - halfPx)) <= grab ||
                                    abs(startX - (vfoX + halfPx)) <= grab -> 3
                                else -> 0
                            }
                            val startCenter = liveFrameCenter.value.roundToLong()
                            val startOffset = liveSpecOffset.value
                            val startSquelch = liveSquelch.value
                            var lastPanSent = 0L
                            var lastBwSent = 0L
                            var lastPanCenter = startCenter
                            while (true) {
                                val event = awaitPointerEvent()
                                val change = event.changes.firstOrNull { it.id == down.id } ?: break
                                if (!change.pressed) break
                                val x = change.position.x
                                val y = change.position.y
                                val dx = x - startX
                                val dy = y - startY
                                if (dragMode == 0) {
                                    if (abs(dx) > moveSlop && abs(dx) >= abs(dy)) {
                                        if (liveScannerActive.value) dragMode = -1
                                        else {
                                            dragMode = 1
                                            change.consume()
                                        }
                                    } else if (abs(dy) > moveSlop) {
                                        dragMode = -1
                                    }
                                }
                                when (dragMode) {
                                    1 -> {
                                        change.consume()
                                        val deltaHz = dx / w * liveVisibleSpan.value
                                        val target = (((startCenter - deltaHz) / 100.0).roundToLong() * 100)
                                            .coerceAtLeast(100_000)
                                        lastPanCenter = target
                                        panPreview = PanPreview(target, startOffset, dx)
                                        val now = System.currentTimeMillis()
                                        if (now - lastPanSent >= 100) {
                                            lastPanSent = now
                                            SdrService.send(context, SdrService.ACTION_PAN_TUNE) {
                                                putExtra(SdrService.EXTRA_FREQ, target)
                                                putExtra(
                                                    SdrService.EXTRA_HZ,
                                                    (startOffset / 100.0).roundToLong() * 100,
                                                )
                                                putExtra(SdrService.EXTRA_MODE, liveMode.value)
                                            }
                                        }
                                    }
                                    2 -> {
                                        change.consume()
                                        dragSquelch = dbForY(y)
                                    }
                                    3 -> {
                                        change.consume()
                                        val offsetHz = abs(x - vfoX) / w * liveVisibleSpan.value
                                        var bw = (offsetHz * 2.0 / 100.0).roundToInt() * 100
                                        val choices = SPEC_BW_CHOICES[liveMode.value] ?: SPEC_BW_CHOICES["nfm"]!!
                                        val minBw = (choices.min() * 1000.0).roundToInt().coerceAtLeast(1000)
                                        val maxBw = (choices.max() * 1000.0).roundToInt().coerceAtMost(250_000)
                                        val spanLimit = (liveVisibleSpan.value * 0.98).toInt()
                                        val upper = max(minBw, min(maxBw, min(spanLimit, 250_000)))
                                        bw = bw.coerceIn(minBw, upper)
                                        if (bw != previewBandwidth) {
                                            previewBandwidth = bw
                                            val now = System.currentTimeMillis()
                                            if (now - lastBwSent >= 70) {
                                                lastBwSent = now
                                                SdrService.send(context, SdrService.ACTION_BANDWIDTH) {
                                                    putExtra(SdrService.EXTRA_MODE, liveMode.value)
                                                    putExtra(SdrService.EXTRA_HZ, bw)
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                            when (dragMode) {
                                1 -> {
                                    val preview = panPreview
                                    val center = preview?.centerHz ?: lastPanCenter
                                    val off = ((preview?.offsetHz ?: startOffset) / 100.0).roundToLong() * 100
                                    SdrService.send(context, SdrService.ACTION_PAN_TUNE) {
                                        putExtra(SdrService.EXTRA_FREQ, center)
                                        putExtra(SdrService.EXTRA_HZ, off)
                                        putExtra(SdrService.EXTRA_MODE, liveMode.value)
                                    }
                                    SdrState.message.value =
                                        "панорама: центр ${formatMhz4(center.toDouble())} МГц"
                                }
                                2 -> {
                                    val next = (dragSquelch ?: startSquelch).coerceIn(0.0, 60.0)
                                    dragSquelch = null
                                    squelch = next
                                    val updated = liveProfile.value.copy(squelchDb = next)
                                    SdrService.send(context, SdrService.ACTION_PROFILE) {
                                        putExtra(SdrService.EXTRA_PROFILE, updated.toJson().toString())
                                    }
                                    SdrState.message.value = "поріг SNR ${fmtNum(next)} дБ над шумом"
                                }
                                3 -> {
                                    val bw = previewBandwidth
                                    if (bw != null) {
                                        onBandwidthChange(bw)
                                        SdrService.send(context, SdrService.ACTION_BANDWIDTH) {
                                            putExtra(SdrService.EXTRA_MODE, liveMode.value)
                                            putExtra(SdrService.EXTRA_HZ, bw)
                                        }
                                    }
                                    previewBandwidth = null
                                }
                                else -> {
                                    if (dragMode == 0 && !liveScannerActive.value) {
                                        val center = liveFrameCenter.value
                                        if (center > 0.0) {
                                            val off = (startX / w - 0.5f) * liveVisibleSpan.value
                                            val limit = liveVisibleSpan.value * 0.47
                                            val clamped = off.coerceIn(-limit, limit)
                                            val target = ((center + clamped) / 100.0).roundToLong() * 100
                                            val corrected = (target - center.roundToLong()).toDouble()
                                            pendingOffset = corrected
                                            SdrService.send(context, SdrService.ACTION_OFFSET) {
                                                putExtra(SdrService.EXTRA_HZ, corrected.toLong())
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    },
            ) {
                val w = size.width
                val h = size.height
                val scaleH = 15.dp.toPx()
                val plotH = (h - scaleH).coerceAtLeast(1f)
                drawRect(SpecBg, size = Size(w, plotH))

                val layerCenter = if (spec != null && spec!!.freq > 0) spec!!.freq.toDouble() else status.freq.toDouble()
                val layerSpan = if (spec != null && spec!!.sr > 0) spec!!.sr else span.toDouble()
                val viewCenter = activeCenter.toDouble()
                val viewLo = viewCenter - visibleSpan / 2.0
                val viewHi = viewCenter + visibleSpan / 2.0

                clipRect(0f, 0f, w, plotH) {
                    // grid
                    for (i in 1..3) {
                        val gy = plotH * i / 4f
                        drawLine(Color(0xFF1E2C3C), Offset(0f, gy), Offset(w, gy), 1f)
                    }
                    for (i in 1..7) {
                        val gx = w * i / 8f
                        drawLine(Color(0xFF1A2532), Offset(gx, 0f), Offset(gx, plotH), 1f)
                    }

                    // spectrum curve
                    val current = spec
                    if (current != null && current.data.isNotEmpty()) {
                        val path = Path()
                        val n = current.data.size
                        val points = minOf(w.roundToInt(), 384).coerceAtLeast(1)
                        for (i in 0 until points) {
                            val xFrac = if (points <= 1) 0.0 else i.toDouble() / (points - 1)
                            val freq = viewLo + xFrac * visibleSpan
                            val binPos = ((freq - layerCenter) / layerSpan + 0.5) * (n - 1)
                            val raw = if (binPos < 0.0 || binPos > n - 1) {
                                0
                            } else {
                                val i0 = binPos.toInt().coerceIn(0, n - 1)
                                val i1 = (i0 + 1).coerceAtMost(n - 1)
                                val frac = binPos - i0
                                val v0 = (current.data[i0].toInt() and 0xFF).toDouble()
                                val v1 = (current.data[i1].toInt() and 0xFF).toDouble()
                                (v0 * (1.0 - frac) + v1 * frac).roundToInt().coerceIn(0, 255)
                            }
                            val y = (1f - displayLut[raw] / 255f) * plotH
                            val x = (xFrac * w).toFloat()
                            if (i == 0) path.moveTo(x, y) else path.lineTo(x, y)
                        }
                        drawPath(path, Accent, style = Stroke(width = 2f, cap = StrokeCap.Round))
                    }

                    // panorama slices (multi-SDR)
                    if (layerCenter > 0 && layerSpan > 0) {
                        panoSlices.forEachIndexed { index, slice ->
                            val slo = max(slice.loHz, viewLo)
                            val shi = min(slice.hiHz, viewHi)
                            if (shi > slo) {
                                val x1 = ((slo - viewLo) / visibleSpan * w).toFloat().coerceIn(0f, w)
                                val x2 = ((shi - viewLo) / visibleSpan * w).toFloat().coerceIn(0f, w)
                                if (x2 > x1) {
                                    val color = PANORAMA_SLICE_COLORS[index % PANORAMA_SLICE_COLORS.size]
                                    drawRect(
                                        color.copy(alpha = 0.08f),
                                        topLeft = Offset(x1, 0f),
                                        size = Size(x2 - x1, plotH),
                                    )
                                    drawLine(color.copy(alpha = 0.62f), Offset(x1, 0f), Offset(x1, plotH), 1f)
                                    drawLine(color.copy(alpha = 0.62f), Offset(x2, 0f), Offset(x2, plotH), 1f)
                                    drawRect(
                                        color.copy(alpha = 0.9f),
                                        topLeft = Offset(x1, 0f),
                                        size = Size(x2 - x1, 3.dp.toPx()),
                                    )
                                }
                            }
                        }
                    }

                    // scan tile + active channels overlays
                    var labelBaseline = 38.dp.toPx()
                    val rowStep = 13.dp.toPx()
                    val maxLabelBaseline = plotH - 16.dp.toPx()
                    if (scanTile != null) {
                        val b = scanTileBounds(scanTile)
                        if (b != null && b.hi > viewLo && b.lo < viewHi) {
                            val clippedLeft = b.lo < viewLo
                            val clippedRight = b.hi > viewHi
                            var x1 = ((max(b.lo, viewLo) - viewLo) / visibleSpan * w).toFloat().coerceIn(0f, w)
                            var x2 = ((min(b.hi, viewHi) - viewLo) / visibleSpan * w).toFloat().coerceIn(0f, w)
                            if (x2 - x1 < 2f) {
                                x1 = x1.coerceIn(0f, max(0f, w - 2f))
                                x2 = min(w, x1 + 2f)
                            }
                            val full = !clippedLeft && !clippedRight && x1 <= 0.75f && x2 >= w - 0.75f
                            if (full) {
                                drawRect(Color(0x244FC3F7), topLeft = Offset.Zero, size = Size(w, plotH))
                                drawRect(Color(0xA64FC3F7), topLeft = Offset.Zero, size = Size(w, 2.dp.toPx()))
                            } else {
                                drawRect(Color(0x244FC3F7), Offset(x1, 0f), Size(x2 - x1, plotH))
                                drawRect(Color(0xA64FC3F7), Offset(x1, 0f), Size(x2 - x1, 3.dp.toPx()))
                                val dash = PathEffect.dashPathEffect(floatArrayOf(8f, 6f), 0f)
                                if (!clippedLeft) {
                                    drawLine(
                                        Color(0xA64FC3F7), Offset(x1, 0f), Offset(x1, plotH),
                                        1.dp.toPx(), pathEffect = dash,
                                    )
                                }
                                if (!clippedRight) {
                                    drawLine(
                                        Color(0xA64FC3F7), Offset(x2, 0f), Offset(x2, plotH),
                                        1.dp.toPx(), pathEffect = dash,
                                    )
                                }
                            }
                            val tileText = if (scanTile.bandSearch) {
                                val entry = scanTile.entryFreq?.takeIf { it > 0 }?.toDouble() ?: b.center
                                "Скан: ${formatMhzTrim(entry, 1)} МГц ±${formatSpan(b.width / 2.0)}"
                            } else {
                                "Скан: ${formatMhzRange(b.lo, b.hi)}"
                            }
                            if (labelBaseline <= maxLabelBaseline) {
                                drawPillLabel(
                                    textPaint,
                                    (if (clippedLeft) "‹ " else "") + tileText + (if (clippedRight) " ›" else ""),
                                    if (full) 4.dp.toPx() else (x1 + 4.dp.toPx()).coerceIn(4.dp.toPx(), max(4.dp.toPx(), w - 120.dp.toPx())),
                                    labelBaseline,
                                    Color(0xFF4FC3F7),
                                    9.sp.toPx(),
                                    true,
                                    w - 8.dp.toPx(),
                                )
                                labelBaseline += rowStep
                            }
                        }
                    }
                    val inViewChannels = scannerItems.filter { ch ->
                        val f = ch.freq.toDouble()
                        f > viewLo && f < viewHi
                    }.sortedWith(compareBy({ !it.state.equals("recording", true) }, { it.freq }))
                    inViewChannels.forEach { ch ->
                        val x = ((ch.freq.toDouble() - viewLo) / visibleSpan * w).toFloat().coerceIn(0f, w)
                        val recording = ch.state.equals("recording", true)
                        val dash = PathEffect.dashPathEffect(floatArrayOf(7f, 5f), 0f)
                        if (recording) {
                            drawRect(
                                Color(0x33FF5D5D),
                                Offset(x - 2.5f, 0f),
                                Size(5f, plotH),
                            )
                            drawLine(Color(0x66FF5D5D), Offset(x, 0f), Offset(x, plotH), 5.dp.toPx())
                            drawLine(Color(0xFFFF5D5D), Offset(x, 0f), Offset(x, plotH), 2.dp.toPx())
                            drawCircle(Color(0xFFFF5D5D), 4.dp.toPx(), Offset(x, 6.dp.toPx()))
                        } else {
                            drawLine(
                                Color(0xF0FFC857), Offset(x, 0f), Offset(x, plotH),
                                1.3.dp.toPx(), pathEffect = dash,
                            )
                        }
                        if (labelBaseline <= maxLabelBaseline) {
                            drawPillLabel(
                                textPaint,
                                formatChannelLabel(ch, recording),
                                x + 5.dp.toPx(),
                                labelBaseline,
                                if (recording) Color(0xFFFF5D5D) else Color(0xFFFFC857),
                                9.sp.toPx(),
                                recording,
                                w - 8.dp.toPx(),
                            )
                            labelBaseline += rowStep
                        }
                    }

                    // VFO and demodulation pass-band
                    val vfoX = ((0.5 + activeOffset / visibleSpan) * w).toFloat()
                    val halfFrac = (shownBandwidth / 2.0 / visibleSpan).coerceIn(0.0, 0.5)
                    val bwLeft = ((0.5 + activeOffset / visibleSpan - halfFrac) * w).toFloat().coerceIn(0f, w)
                    val bwRight = ((0.5 + activeOffset / visibleSpan + halfFrac) * w).toFloat().coerceIn(0f, w)
                    if (bwRight > bwLeft) {
                        drawRect(
                            Color(0x14FFB020),
                            topLeft = Offset(bwLeft, 0f),
                            size = Size(bwRight - bwLeft, plotH),
                        )
                        val dash = PathEffect.dashPathEffect(floatArrayOf(8f, 6f), 0f)
                        drawLine(Color(0xFFFFB020), Offset(bwLeft, 0f), Offset(bwLeft, plotH), 1.5.dp.toPx(), pathEffect = dash)
                        drawLine(Color(0xFFFFB020), Offset(bwRight, 0f), Offset(bwRight, plotH), 1.5.dp.toPx(), pathEffect = dash)
                    }
                    if (vfoX >= -2f && vfoX <= w + 2f) {
                        drawLine(Color(0xFFF2F6FA), Offset(vfoX, 0f), Offset(vfoX, plotH), 1.3.dp.toPx())
                    }

                    // yellow squelch threshold
                    if (hi > lo) {
                        val rawFrac = ((shownSquelch - lo) / (hi - lo)).coerceIn(0.0, 1.0)
                        val idx = (rawFrac * 255.0).roundToInt().coerceIn(0, 255)
                        val ty = (1f - displayLut[idx] / 255f) * plotH
                        drawLine(
                            Color(0xFFFFD166),
                            Offset(0f, ty),
                            Offset(w, ty),
                            1.3.dp.toPx(),
                            pathEffect = PathEffect.dashPathEffect(floatArrayOf(10f, 8f), 0f),
                        )
                        val thresholdText = "поріг SNR ${fmtNum(shownSquelch)} дБ"
                        if (ty < 52.dp.toPx()) {
                            val belowY = (ty + 3.dp.toPx() + 11.sp.toPx()).coerceAtMost((plotH - 3.dp.toPx()).coerceAtLeast(12.sp.toPx()))
                            nativeLabel(
                                textPaint,
                                thresholdText,
                                8.dp.toPx(),
                                belowY,
                                Color(0xFFFFD166),
                                9.sp.toPx(),
                                true,
                                Paint.Align.LEFT,
                            )
                        } else {
                            val labelY = (ty - 4.dp.toPx()).coerceIn(12.sp.toPx() + 2.dp.toPx(), (plotH - 3.dp.toPx()).coerceAtLeast(12.sp.toPx()))
                            nativeLabel(
                                textPaint,
                                thresholdText,
                                w - 8.dp.toPx(),
                                labelY,
                                Color(0xFFFFD166),
                                9.sp.toPx(),
                                true,
                                Paint.Align.RIGHT,
                            )
                        }
                    }
                }

                // frequency scale area
                drawRect(Color(0xCC0B1016), Offset(0f, plotH), Size(w, scaleH))
                if (visibleSpan > 0) {
                    val loFreq = viewLo
                    val hiFreq = viewHi
                    val desiredTicks = (w / 150f).coerceIn(4f, 10f)
                    val rawStep = visibleSpan / desiredTicks
                    val mag = 10.0.pow(floor(log10(rawStep.coerceAtLeast(1.0))))
                    val norm = rawStep / mag
                    val nice = when {
                        norm <= 1.0 -> 1.0
                        norm <= 2.0 -> 2.0
                        norm <= 5.0 -> 5.0
                        else -> 10.0
                    }
                    val stepHz = nice * mag
                    var f = ceil(loFreq / stepHz) * stepHz
                    val labelSize = 8.sp.toPx()
                    while (f <= hiFreq && stepHz > 0) {
                        val x = ((f - loFreq) / visibleSpan * w).toFloat()
                        drawLine(
                            Color(0xFF4C5E70),
                            Offset(x, plotH),
                            Offset(x, plotH + 4.dp.toPx()),
                            1f,
                        )
                        val decimals = when {
                            stepHz >= 1e6 -> 2
                            stepHz >= 1e5 -> 3
                            else -> 4
                        }
                        val label = String.format(Locale.US, "%.${decimals}f", f / 1e6)
                        textPaint.textSize = labelSize
                        textPaint.typeface = SpecNormalTypeface
                        val tw = textPaint.measureText(label)
                        val align = when {
                            x - tw / 2f < 2f -> Paint.Align.LEFT
                            x + tw / 2f > w - 2f -> Paint.Align.RIGHT
                            else -> Paint.Align.CENTER
                        }
                        val lx = when (align) {
                            Paint.Align.LEFT -> 2f
                            Paint.Align.RIGHT -> w - 2f
                            else -> x
                        }
                        nativeLabel(
                            textPaint, label, lx, h - 3.dp.toPx(),
                            Color(0xFF8B98A5), labelSize, false, align,
                        )
                        f += stepHz
                    }
                }
                drawRect(Color(0xFF2A3A4F), style = Stroke(width = 1f))
            }

            // top-left dB scale
            Column(Modifier.align(Alignment.TopStart).padding(start = 8.dp, top = 3.dp)) {
                Text("+${fmtNum(hi)} дБ", color = SpecLabel, fontSize = 9.sp, maxLines = 1)
                Text("${fmtNum(lo)}:+${fmtNum(hi)} дБ над шумом", color = SpecLabel, fontSize = 9.sp, maxLines = 1)
            }
            // top-right span + signal block
            Column(
                Modifier.align(Alignment.TopEnd).padding(end = 8.dp, top = 3.dp),
                horizontalAlignment = Alignment.End,
            ) {
                Text(
                    "смуга огляду ${fmtNum(span / 1000.0)} кГц$zoomSuffix",
                    color = SpecLabel,
                    fontSize = 9.sp,
                    maxLines = 1,
                )
                Text(
                    "Сигнал: ${String.format(Locale.US, "%.1f", status.rssi)} dBFS · SNR ${String.format(Locale.US, "%.1f", status.snr)} дБ",
                    color = Accent,
                    fontSize = 9.sp,
                    fontWeight = FontWeight.SemiBold,
                    maxLines = 1,
                )
                MeterBar(
                    fraction = ((status.rssi + 120.0) / 120.0).toFloat(),
                    color = Accent,
                    modifier = Modifier.width(110.dp).height(5.dp).padding(top = 1.dp),
                )
            }
            // bottom center LO caption
            Text(
                "центр (LO) ${formatMhz4(frameCenter)} МГц",
                color = SpecLabel,
                fontSize = 9.sp,
                maxLines = 1,
                modifier = Modifier.align(Alignment.BottomCenter).padding(bottom = 17.dp),
            )
        }
    }

    // ======================================================================
    // Waterfall
    // ======================================================================
    val waterfallPlot: @Composable (Modifier) -> Unit = { modifier ->
        Box(modifier.clip(RoundedCornerShape(8.dp)).background(SpecBg)) {
            Canvas(
                Modifier
                    .fillMaxSize()
                    .pointerInput(Unit) {
                        awaitEachGesture {
                            val down = awaitFirstDown(requireUnconsumed = false)
                            val w = size.width.toFloat().coerceAtLeast(1f)
                            val startX = down.position.x
                            val startCenter = liveFrameCenter.value.roundToLong()
                            val startOffset = liveSpecOffset.value
                            var dragging = false
                            var canceled = false
                            var lastPanSent = 0L
                            var lastPanCenter = startCenter
                            while (true) {
                                val event = awaitPointerEvent()
                                val change = event.changes.firstOrNull { it.id == down.id } ?: break
                                if (!change.pressed) break
                                val dx = change.position.x - startX
                                if (!dragging && !canceled && abs(dx) > 14f) {
                                    if (liveScannerActive.value) canceled = true
                                    else {
                                        dragging = true
                                        change.consume()
                                    }
                                }
                                if (dragging) {
                                    change.consume()
                                    val target = (((startCenter - dx / w * liveVisibleSpan.value) / 100.0).roundToLong() * 100)
                                        .coerceAtLeast(100_000)
                                    lastPanCenter = target
                                    panPreview = PanPreview(target, startOffset, dx)
                                    val now = System.currentTimeMillis()
                                    if (now - lastPanSent >= 100) {
                                        lastPanSent = now
                                        SdrService.send(context, SdrService.ACTION_PAN_TUNE) {
                                            putExtra(SdrService.EXTRA_FREQ, target)
                                            putExtra(SdrService.EXTRA_HZ, (startOffset / 100.0).roundToLong() * 100)
                                            putExtra(SdrService.EXTRA_MODE, liveMode.value)
                                        }
                                    }
                                }
                            }
                            if (dragging) {
                                val preview = panPreview
                                val center = preview?.centerHz ?: lastPanCenter
                                val off = ((preview?.offsetHz ?: startOffset) / 100.0).roundToLong() * 100
                                SdrService.send(context, SdrService.ACTION_PAN_TUNE) {
                                    putExtra(SdrService.EXTRA_FREQ, center)
                                    putExtra(SdrService.EXTRA_HZ, off)
                                    putExtra(SdrService.EXTRA_MODE, liveMode.value)
                                }
                                SdrState.message.value =
                                    "панорама: центр ${formatMhz4(center.toDouble())} МГц"
                            } else if (!canceled && !liveScannerActive.value) {
                                val center = liveFrameCenter.value
                                if (center > 0.0) {
                                    val off = (startX / w - 0.5f) * liveVisibleSpan.value
                                    val limit = liveVisibleSpan.value * 0.47
                                    val clamped = off.coerceIn(-limit, limit)
                                    val target = ((center + clamped) / 100.0).roundToLong() * 100
                                    val corrected = (target - center.roundToLong()).toDouble()
                                    pendingOffset = corrected
                                    SdrService.send(context, SdrService.ACTION_OFFSET) {
                                        putExtra(SdrService.EXTRA_HZ, corrected.toLong())
                                    }
                                }
                            }
                        }
                    },
            ) {
                val w = size.width
                val h = size.height
                drawRect(SpecBg)

                val layerCenter = if (spec != null && spec!!.freq > 0) spec!!.freq.toDouble() else status.freq.toDouble()
                val viewCenter = activeCenter.toDouble()
                val viewLo = viewCenter - visibleSpan / 2.0
                val viewHi = viewCenter + visibleSpan / 2.0

                clipRect {
                    val shiftPx = activeShiftPx.roundToInt()
                    wfBitmap?.let { bmp ->
                        drawImage(
                            image = bmp,
                            dstOffset = IntOffset(shiftPx, 0),
                            dstSize = IntSize(w.roundToInt().coerceAtLeast(1), h.roundToInt().coerceAtLeast(1)),
                            filterQuality = FilterQuality.Low,
                        )
                    }
                    // scan tile overlay on waterfall
                    if (scanTile != null) {
                        val b = scanTileBounds(scanTile)
                        if (b != null && b.hi > viewLo && b.lo < viewHi) {
                            val clippedLeft = b.lo < viewLo
                            val clippedRight = b.hi > viewHi
                            val x1 = ((max(b.lo, viewLo) - viewLo) / visibleSpan * w).toFloat().coerceIn(0f, w)
                            val x2 = ((min(b.hi, viewHi) - viewLo) / visibleSpan * w).toFloat().coerceIn(0f, w)
                            if (x2 - x1 >= 1f) {
                                drawRect(Color(0x164FC3F7), Offset(x1, 0f), Size(x2 - x1, h))
                                if (!clippedLeft) drawLine(Color(0x994FC3F7), Offset(x1, 0f), Offset(x1, h), 1.2.dp.toPx())
                                if (!clippedRight) drawLine(Color(0x994FC3F7), Offset(x2, 0f), Offset(x2, h), 1.2.dp.toPx())
                            }
                        }
                    }
                    // active channels on waterfall
                    scannerItems.forEach { ch ->
                        val f = ch.freq.toDouble()
                        if (f <= viewLo || f >= viewHi) return@forEach
                        val x = ((f - viewLo) / visibleSpan * w).toFloat().coerceIn(0f, w)
                        if (ch.state.equals("recording", true)) {
                            drawLine(Color(0x99FF5D5D), Offset(x, 0f), Offset(x, h), 5.dp.toPx())
                            drawLine(Color(0xFFFF5D5D), Offset(x, 0f), Offset(x, h), 2.dp.toPx())
                        } else {
                            drawLine(
                                Color(0xD9FFC857), Offset(x, 0f), Offset(x, h),
                                1.2.dp.toPx(), pathEffect = PathEffect.dashPathEffect(floatArrayOf(6f, 5f), 0f),
                            )
                        }
                    }
                    // VFO + pass-band edges
                    val vfoX = ((0.5 + activeOffset / visibleSpan) * w).toFloat()
                    val halfFrac = (shownBandwidth / 2.0 / visibleSpan).coerceIn(0.0, 0.5)
                    val bwLeft = ((0.5 + activeOffset / visibleSpan - halfFrac) * w).toFloat().coerceIn(0f, w)
                    val bwRight = ((0.5 + activeOffset / visibleSpan + halfFrac) * w).toFloat().coerceIn(0f, w)
                    if (bwRight > bwLeft) {
                        val dash = PathEffect.dashPathEffect(floatArrayOf(8f, 6f), 0f)
                        drawLine(Color(0xFFFFB020), Offset(bwLeft, 0f), Offset(bwLeft, h), 1.5.dp.toPx(), pathEffect = dash)
                        drawLine(Color(0xFFFFB020), Offset(bwRight, 0f), Offset(bwRight, h), 1.5.dp.toPx(), pathEffect = dash)
                    }
                    if (vfoX >= -2f && vfoX <= w + 2f) {
                        drawLine(Color(0xFFF2F6FA), Offset(vfoX, 0f), Offset(vfoX, h), 1.3.dp.toPx())
                    }
                }
                drawRect(Color(0xFF2A3A4F), style = Stroke(width = 1f))
            }
            Text(
                "±${fmtNum((visibleSpan / 2.0) / 1000.0)} кГц$zoomSuffix",
                color = SpecLabel,
                fontSize = 9.sp,
                maxLines = 1,
                modifier = Modifier.align(Alignment.TopStart).padding(start = 6.dp, top = 4.dp),
            )
            if (hoverText.isNotBlank()) {
                Text(
                    hoverText,
                    color = Accent,
                    fontSize = 9.sp,
                    maxLines = 1,
                    modifier = Modifier.align(Alignment.TopEnd).padding(end = 6.dp, top = 4.dp),
                )
            }
        }
    }

    val splitter: @Composable () -> Unit = {
        Box(
            Modifier
                .fillMaxWidth()
                .height(7.dp)
                .pointerInput(Unit) {
                    detectDragGestures(
                        onDrag = { change, dragAmount ->
                            change.consume()
                            onHeightChange((spectrumHeightDp + dragAmount.y.toDp().value).coerceIn(60f, 420f))
                        },
                    )
                },
            contentAlignment = Alignment.Center,
        ) {
            Box(Modifier.fillMaxWidth().height(2.dp).background(SpecLine))
        }
    }

    val scanInfoBar: @Composable () -> Unit = {
        val tileText = scanTile?.let { scanTileInfoText(it) }
        val candidatesText = if (candidatesInBar.isNotEmpty()) "Кандидати: " + joinChannelFreqs(candidatesInBar, 6) else null
        val recordingsText = if (recordingsInBar.isNotEmpty()) "● Запис: " + joinChannelFreqs(recordingsInBar, 4) else null
        Row(
            Modifier
                .fillMaxWidth()
                .padding(horizontal = 6.dp, vertical = 2.dp)
                .clip(RoundedCornerShape(6.dp))
                .background(Color(0xFF16212D))
                .border(1.dp, Color(0xFF2B3E52), RoundedCornerShape(6.dp))
                .padding(horizontal = 8.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            if (tileText != null) {
                Text(tileText, color = Color(0xFFA6DAFF), fontSize = 9.sp, maxLines = 1)
            }
            if (tileText != null && candidatesText != null) {
                Text("•", color = Color(0xFF64768A), fontSize = 9.sp)
            }
            if (candidatesText != null) {
                Text(
                    candidatesText,
                    color = Color(0xFFFFD98A),
                    fontSize = 9.sp,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f, fill = false),
                )
            }
            if (recordingsText != null && (tileText != null || candidatesText != null)) {
                Text("•", color = Color(0xFF64768A), fontSize = 9.sp)
            }
            if (recordingsText != null) {
                Text(recordingsText, color = Color(0xFFFF9E9E), fontSize = 9.sp, fontWeight = FontWeight.SemiBold, maxLines = 1)
            }
        }
    }

    Column(modifier) {
        Box(
            Modifier
                .fillMaxWidth()
                .height(spectrumHeightDp.dp)
                .padding(start = 6.dp, end = 6.dp, top = 2.dp),
        ) { spectrumPlot(Modifier.fillMaxSize()) }
        splitter()
        if (phoneLayout) {
            Box(
                Modifier
                    .fillMaxWidth()
                    .height(210.dp)
                    .padding(horizontal = 6.dp),
            ) { waterfallPlot(Modifier.fillMaxSize()) }
        } else {
            Box(
                Modifier
                    .weight(1f)
                    .fillMaxWidth()
                    .padding(horizontal = 6.dp),
            ) { waterfallPlot(Modifier.fillMaxSize()) }
        }
        if (scanBarVisible) scanInfoBar()
        Text(
            specInfoText,
            color = SpecText,
            fontSize = 9.sp,
            maxLines = if (phoneLayout) 3 else 2,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 2.dp),
        )
    }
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
                modifier = Modifier.fillMaxWidth(),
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
