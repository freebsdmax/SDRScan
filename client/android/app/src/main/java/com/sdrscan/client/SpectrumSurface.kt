// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.DashPathEffect
import android.graphics.Paint
import android.graphics.Rect
import android.graphics.Path
import android.graphics.RectF
import android.graphics.Typeface
import android.os.Handler
import android.os.HandlerThread
import android.view.MotionEvent
import android.view.TextureView
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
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

/**
 * Spectrum + waterfall rendered on a dedicated TextureView and render thread,
 * so 10-15 fps plot updates do not invalidate/redraw the whole Compose window
 * (critical on weak Android TV GPUs such as Mali-450).
 */
@SuppressLint("ClickableViewAccessibility")
class SpectrumSurfaceView(context: Context) : TextureView(context), TextureView.SurfaceTextureListener {

    var status: Status = Status()
        set(value) { field = value; requestDraw() }
    var profile: Profile = Profile()
    var spanHz: Int = 2_400_000
    var bandwidthHz: Int = 12_500
    var zoom: Float = 1f
    var contrast: Float = 2.342857f
    var offset: Float = 0.285714f
    var heightDp: Float = 122f
    var uiDensity: Float = 1.5f
    var fontScale: Float = 1f
    var phoneLayout: Boolean = false
    var onBandwidthChange: ((Int) -> Unit)? = null
    var onHeightChange: ((Float) -> Unit)? = null

    private val lock = Any()
    private var latestSpec: SpectrumMsg? = null
    private var frameCenter: Double = 0.0
    private var visibleSpan: Double = 2_400_000.0
    private var activeOffset: Double = 0.0
    private var activeMode: String = "nfm"
    private var shownBandwidth: Int = 12_500
    private var panPreviewCenter: Long? = null
    private var panPreviewOffset: Double? = null
    private var panShiftPx: Float = 0f
    private var pendingOffset: Double? = null
    private var previewBandwidth: Int? = null
    private var dragSquelch: Double? = null
    private var squelch: Double = 8.5
    // Ring buffer for the waterfall: one pre-scaled screen row per pixel,
    // stored in a circular bitmap so each frame only writes a few new rows
    // and blits the existing image 1:1 (no per-frame software bitmap scaling).
    private var wfRing: Bitmap? = null
    private var wfRingW = 0
    private var wfRingH = 0
    private var wfViewH = 0
    private var wfStep = 4
    private var wfTop = 0
    private var wfLut = IntArray(256)
    private var wfRow = IntArray(0)
    private var wfWrite = IntArray(0)
    private var wfPending: SpectrumMsg? = null
    private var surfaceReady = false
    private var scope: CoroutineScope? = null
    private var renderThread: HandlerThread? = null
    private var renderHandler: Handler? = null
    private var drawScheduled = false
    private val touch = TouchState()

    // paints
    private val fill = Paint(Paint.ANTI_ALIAS_FLAG)
    private val stroke = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE }
    private val text = Paint(Paint.ANTI_ALIAS_FLAG).apply { typeface = Typeface.DEFAULT }
    private val boldTypeface: Typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
    private val textBold = Paint(Paint.ANTI_ALIAS_FLAG).apply { typeface = boldTypeface }
    private val path = Path()
    private val rect = RectF()
    private val srcRect = Rect()
    private val dstRect = Rect()
    private val specLut = IntArray(256)
    private val dashSmall = DashPathEffect(floatArrayOf(8f, 6f), 0f)
    private val dashBig = DashPathEffect(floatArrayOf(10f, 8f), 0f)
    private val dashWf = DashPathEffect(floatArrayOf(6f, 5f), 0f)

    private class TouchState {
        var mode = 0 // 0 click, 1 pan, 2 threshold, 3 bandwidth, 4 splitter, -1 cancel
        var downX = 0f; var downY = 0f
        var startCenter = 0L; var startOffset = 0.0; var startActiveOffset = 0.0
        var startSquelch = 0.0
        var lastPanSon = 0L; var lastBwSent = 0L; var lastPanCenter = 0L
        var startHeightDp = 122f
        var inWaterfall = false
        var grabX = 0f; var grabY = 0f
        var grabBw = 0; var grabL = 0
    }

    init {
        surfaceTextureListener = this
        isFocusable = false
    }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        renderThread = HandlerThread("SdrSpecRender").also { it.start() }
        renderHandler = Handler(renderThread!!.looper)
        scope = CoroutineScope(SupervisorJob() + Dispatchers.Default).also { sc ->
            sc.launch {
                SdrState.spectrum.collect { msg -> if (msg != null) onSpec(msg) }
            }
        }
    }

    override fun onDetachedFromWindow() {
        scope?.cancel(); scope = null
        renderThread?.quitSafely(); renderThread = null; renderHandler = null
        super.onDetachedFromWindow()
    }

    override fun onSurfaceTextureAvailable(surface: android.graphics.SurfaceTexture, width: Int, height: Int) {
        surfaceReady = true
        requestDraw()
    }

    override fun onSurfaceTextureSizeChanged(surface: android.graphics.SurfaceTexture, width: Int, height: Int) {
        requestDraw()
    }

    override fun onSurfaceTextureDestroyed(surface: android.graphics.SurfaceTexture): Boolean {
        surfaceReady = false
        return true
    }

    override fun onSurfaceTextureUpdated(surface: android.graphics.SurfaceTexture) {
    }

    private fun onSpec(msg: SpectrumMsg) {
        val now = System.nanoTime() / 1_000_000L
        if (now - lastSpecMs < 45L) return
        lastSpecMs = now
        synchronized(lock) {
            latestSpec = msg
            val pv = panPreviewCenter
            if (pv != null && abs(msg.freq - pv) <= 2500) {
                panPreviewCenter = null; panPreviewOffset = null; panShiftPx = 0f
            }
            val pend = pendingOffset
            if (pend != null && abs(msg.offset - pend) <= 200.0) pendingOffset = null
            frameCenter = (if (msg.freq > 0) msg.freq.toDouble() else status.freq.toDouble())
            val sr = if (msg.sr > 0) msg.sr else spanHz.toDouble()
            visibleSpan = sr.coerceAtLeast(1.0) / zoom.coerceIn(1f, 8f)
            activeOffset = panPreviewOffset ?: pendingOffset ?: msg.offset
            activeMode = msg.mode
            if (msg.data.isNotEmpty()) wfPending = msg
        }
        requestDraw()
    }
    private var lastSpecMs = 0L

    fun requestDraw() {
        if (!surfaceReady) return
        val handler = renderHandler ?: return
        synchronized(lock) {
            if (drawScheduled) return
            drawScheduled = true
        }
        handler.postDelayed({
            synchronized(lock) { drawScheduled = false }
            drawNow()
        }, 16L)
    }

    fun syncSquelch(db: Double) {
        synchronized(lock) {
            if (touch.mode == 0 && dragSquelch == null) squelch = db
        }
    }

    private fun drawNow() {
        if (!surfaceReady) return
        val canvas: Canvas = try {
            lockCanvas() ?: return
        } catch (_: Exception) { return }
        try {
            synchronized(lock) {
                drawFrame(canvas)
            }
        } catch (e: Exception) {
            android.util.Log.e("SpecRender", "draw failed", e)
        } finally {
            try { unlockCanvasAndPost(canvas) } catch (_: Exception) { }
        }
    }

    private fun dp(v: Float): Float = v * uiDensity
    private fun sp(v: Float): Float = v * uiDensity * fontScale

    private fun c(argb: Long): Int = argb.toInt()

    private fun paintText(p: Paint, color: Int, size: Float, bold: Boolean = false, align: Paint.Align = Paint.Align.LEFT) {
        p.color = color; p.textSize = size; p.textAlign = align
        p.typeface = if (bold) boldTypeface else Typeface.DEFAULT
    }

    private class Layout(
        val specLeft: Float, val specTop: Float, val specRight: Float, val specBottom: Float,
        val splitTop: Float, val splitBottom: Float,
        val wfLeft: Float, val wfTop: Float, val wfRight: Float, val wfBottom: Float,
        val scanTop: Float, val scanBottom: Float, val infoTop: Float,
    )

    private fun hasScanBar(): Boolean =
        status.scanTile != null || status.activeChannels.any {
            it.freq > 0 && (it.state.equals("candidate", true) || it.state.equals("recording", true))
        }

    private fun layout(w: Float, h: Float): Layout {
        val margin = dp(6f)
        val specH = dp(heightDp)
        val splitH = dp(7f)
        val hasScan = hasScanBar()
        val infoLines = if (phoneLayout) 3 else 2
        val infoH = sp(9f) * infoLines * 1.35f + dp(6f)
        val scanH = if (hasScan) dp(21f) else 0f
        val wfBottom = h - infoH - scanH
        val specTop = if (phoneLayout) dp(2f) else dp(3f)
        val specBottom = specTop + specH - dp(2f)
        return Layout(
            margin, specTop, w - margin, specBottom,
            specBottom, specBottom + splitH,
            margin, specBottom + splitH, w - margin, wfBottom,
            wfBottom, wfBottom + scanH, h - infoH,
        )
    }

    private fun drawFrame(canvas: Canvas) {
        val w = width.toFloat()
        val h = height.toFloat()
        if (w <= 1f || h <= 1f) return
        val lay = layout(w, h)
        fill.style = Paint.Style.FILL
        fill.color = c(0xFF0B1016)
        canvas.drawRect(0f, 0f, w, h, fill)
        drawSpectrum(canvas, lay)
        drawWaterfall(canvas, lay)
        // splitter
        fill.color = c(0xFF2A3948); fill.style = Paint.Style.FILL
        val cy = (lay.splitTop + lay.splitBottom) / 2f
        canvas.drawRect(dp(6f), cy - dp(1f), w - dp(6f), cy + dp(1f), fill)
        if (hasScanBar()) drawScanInfo(canvas, w, h, lay)
        drawSpecInfo(canvas, w, h, lay)
    }

    private fun roundedClip(canvas: Canvas, l: Float, t: Float, r: Float, b: Float, radius: Float) {
        canvas.save()
        canvas.clipRect(l, t, r, b)
    }

    private fun drawSpectrum(canvas: Canvas, lay: Layout) {
        val msg = latestSpec
        val lo = msg?.lo ?: -10.0
        val hi = msg?.hi ?: 30.0
        roundedClip(canvas, lay.specLeft, lay.specTop, lay.specRight, lay.specBottom, dp(6f))
        val left = lay.specLeft; val right = lay.specRight
        val top = lay.specTop; val bottom = lay.specBottom
        val w = right - left
        val totalH = bottom - top
        val scaleH = dp(15f)
        val plotH = (totalH - scaleH).coerceAtLeast(1f)
        fill.style = Paint.Style.FILL; fill.color = c(0xFF0E151D)
        canvas.drawRect(left, top, right, top + plotH, fill)

        val lut = specLut
        for (i in 0..255) {
            lut[i] = (((i / 255f - offset) * contrast).coerceIn(0f, 1f) * 255f).roundToInt().coerceIn(0, 255)
        }
        val fc = panPreviewCenter ?: frameCenter.roundToLong()
        val viewCenter = fc.toDouble()
        val vspan = visibleSpan.coerceAtLeast(1.0)
        val viewLo = viewCenter - vspan / 2.0
        val viewHi = viewCenter + vspan / 2.0
        val layerCenter = if (msg != null && msg.freq > 0) msg.freq.toDouble() else status.freq.toDouble()
        val layerSpan = if (msg != null && msg.sr > 0) msg.sr else spanHz.toDouble()

        canvas.save()
        canvas.clipRect(left, top, right, top + plotH)
        // grid
        stroke.color = c(0xFF1E2C3C); stroke.strokeWidth = 1f; stroke.pathEffect = null
        for (i in 1..3) {
            val gy = top + plotH * i / 4f
            canvas.drawLine(left, gy, right, gy, stroke)
        }
        stroke.color = c(0xFF1A2532)
        for (i in 1..7) {
            val gx = left + w * i / 8f
            canvas.drawLine(gx, top, gx, top + plotH, stroke)
        }
        // curve
        if (msg != null && msg.data.isNotEmpty()) {
            val n = msg.data.size
            val points = min(w.roundToInt(), 384).coerceAtLeast(1)
            path.reset()
            for (i in 0 until points) {
                val xf = if (points <= 1) 0.0 else i.toDouble() / (points - 1)
                val freq = viewLo + xf * vspan
                val bin = ((freq - layerCenter) / layerSpan + 0.5) * (n - 1)
                val raw = if (bin < 0.0 || bin > n - 1) 0 else {
                    val i0 = bin.toInt().coerceIn(0, n - 1)
                    val i1 = (i0 + 1).coerceAtMost(n - 1)
                    val f = bin - i0
                    ((msg.data[i0].toInt() and 0xFF) * (1 - f) + (msg.data[i1].toInt() and 0xFF) * f).roundToInt().coerceIn(0, 255)
                }
                val x = left + (xf * w).toFloat()
                val y = top + (1f - lut[raw] / 255f) * plotH
                if (i == 0) path.moveTo(x, y) else path.lineTo(x, y)
            }
            stroke.color = c(0xFF39D98A); stroke.strokeWidth = 2f; stroke.pathEffect = null
            stroke.strokeCap = Paint.Cap.ROUND
            canvas.drawPath(path, stroke)
            stroke.strokeCap = Paint.Cap.BUTT
        }
        // panorama slices
        val slices = status.panoramaSlices.filter { it.hiHz > it.loHz }
        slices.forEachIndexed { idx, sl ->
            val slo = max(sl.loHz, viewLo); val shi = min(sl.hiHz, viewHi)
            if (shi > slo) {
                val x1 = (left + ((slo - viewLo) / vspan * w)).toFloat().coerceIn(left, right)
                val x2 = (left + ((shi - viewLo) / vspan * w)).toFloat().coerceIn(left, right)
                if (x2 > x1) {
                    val col = PANORAMA_SLICE_COLORS[idx % PANORAMA_SLICE_COLORS.size]
                    fill.color = col.copy(alpha = 0.08f).toArgbCompat(); fill.style = Paint.Style.FILL
                    canvas.drawRect(x1, top, x2, top + plotH, fill)
                    stroke.color = col.copy(alpha = 0.62f).toArgbCompat(); stroke.strokeWidth = 1f; stroke.pathEffect = null
                    canvas.drawLine(x1, top, x1, top + plotH, stroke)
                    canvas.drawLine(x2, top, x2, top + plotH, stroke)
                    fill.color = col.copy(alpha = 0.9f).toArgbCompat()
                    canvas.drawRect(x1, top, x2, top + 3 * uiDensity, fill)
                }
            }
        }
        // scan overlays
        var labelBaseline = top + dp(38f)
        val rowStep = dp(13f)
        val maxLabelBaseline = top + plotH - dp(16f)
        val scanTile = status.scanTile
        if (scanTile != null) {
            val b = scanTileBoundsCompat(scanTile)
            if (b != null && b.hi > viewLo && b.lo < viewHi) {
                val clippedL = b.lo < viewLo; val clippedR = b.hi > viewHi
                var x1 = (left + ((max(b.lo, viewLo) - viewLo) / vspan * w)).toFloat().coerceIn(left, right)
                var x2 = (left + ((min(b.hi, viewHi) - viewLo) / vspan * w)).toFloat().coerceIn(left, right)
                if (x2 - x1 < 2f) { x1 = x1.coerceIn(left, max(left, right - 2f)); x2 = min(right, x1 + 2f) }
                val full = !clippedL && !clippedR && x1 <= left + 0.75f && x2 >= right - 0.75f
                fill.style = Paint.Style.FILL
                if (full) {
                    fill.color = c(0x244FC3F7); canvas.drawRect(left, top, right, top + plotH, fill)
                    fill.color = c(0xA64FC3F7); canvas.drawRect(left, top, right, top + 2 * uiDensity, fill)
                } else {
                    fill.color = c(0x244FC3F7); canvas.drawRect(x1, top, x2, top + plotH, fill)
                    fill.color = c(0xA64FC3F7); canvas.drawRect(x1, top, x2, top + 3 * uiDensity, fill)
                    stroke.color = c(0xA64FC3F7); stroke.strokeWidth = uiDensity; stroke.pathEffect = dashSmall
                    if (!clippedL) canvas.drawLine(x1, top, x1, top + plotH, stroke)
                    if (!clippedR) canvas.drawLine(x2, top, x2, top + plotH, stroke)
                    stroke.pathEffect = null
                }
                val tileText = if (scanTile.bandSearch) {
                    val entry = scanTile.entryFreq?.takeIf { it > 0 }?.toDouble() ?: b.center
                    "Скан: ${formatMhzTrim(entry, 1)} МГц ±${formatSpan(b.width / 2.0)}"
                } else "Скан: ${formatMhzRange(b.lo, b.hi)}"
                if (labelBaseline <= maxLabelBaseline) {
                    drawPill(canvas, (if (clippedL) "‹ " else "") + tileText + (if (clippedR) " ›" else ""),
                        if (full) left + dp(4f) else (x1 + dp(4f)).coerceIn(left + dp(4f), max(left + dp(4f), right - dp(120f))),
                        labelBaseline, c(0xFF4FC3F7), sp(9f), true, right - dp(8f))
                    labelBaseline += rowStep
                }
            }
        }
        val items = status.activeChannels.filter {
            it.freq > 0 && (it.state.equals("candidate", true) || it.state.equals("recording", true))
        }.filter { it.freq.toDouble() in viewLo..viewHi }
            .sortedWith(compareBy({ !it.state.equals("recording", true) }, { it.freq }))
        items.forEach { ch ->
            val x = (left + ((ch.freq.toDouble() - viewLo) / vspan * w)).toFloat().coerceIn(left, right)
            val rec = ch.state.equals("recording", true)
            if (rec) {
                fill.color = c(0x33FF5D5D); canvas.drawRect(x - 2.5f, top, x + 2.5f, top + plotH, fill)
                stroke.color = c(0x66FF5D5D); stroke.strokeWidth = 5 * uiDensity; stroke.pathEffect = null
                canvas.drawLine(x, top, x, top + plotH, stroke)
                stroke.color = c(0xFFFF5D5D); stroke.strokeWidth = 2 * uiDensity
                canvas.drawLine(x, top, x, top + plotH, stroke)
                fill.color = c(0xFFFF5D5D); canvas.drawCircle(x, top + 6 * uiDensity, 4 * uiDensity, fill)
            } else {
                stroke.color = c(0xF0FFC857); stroke.strokeWidth = 1.3f * uiDensity; stroke.pathEffect = dashSmall
                canvas.drawLine(x, top, x, top + plotH, stroke)
                stroke.pathEffect = null
            }
            if (labelBaseline <= maxLabelBaseline) {
                val label = if (rec) "● ЗАПИС ${formatMhzTrim(ch.freq.toDouble(), 1)}${formatChannelSnr(ch.snr)}"
                else "Кандидат ${formatMhzTrim(ch.freq.toDouble(), 1)}${formatChannelSnr(ch.candidateDisplayCompat())}"
                drawPill(canvas, label, x + dp(5f), labelBaseline,
                    if (rec) c(0xFFFF5D5D) else c(0xFFFFC857), sp(9f), rec, right - dp(8f))
                labelBaseline += rowStep
            }
        }
        // VFO + bandwidth + threshold
        val off = panPreviewOffset ?: pendingOffset ?: msg?.offset ?: 0.0
        val vfoFrac = 0.5 + off / vspan
        val vfoX = (left + vfoFrac * w).toFloat()
        val bw = previewBandwidth ?: bandwidthHz
        val halfFrac = (bw / 2.0 / vspan).coerceIn(0.0, 0.5)
        val bwL = (left + (vfoFrac - halfFrac) * w).toFloat().coerceIn(left, right)
        val bwR = (left + (vfoFrac + halfFrac) * w).toFloat().coerceIn(left, right)
        if (bwR > bwL) {
            fill.color = c(0x14FFB020); canvas.drawRect(bwL, top, bwR, top + plotH, fill)
            stroke.color = c(0xFFFFB020); stroke.strokeWidth = 1.5f * uiDensity; stroke.pathEffect = dashSmall
            canvas.drawLine(bwL, top, bwL, top + plotH, stroke)
            canvas.drawLine(bwR, top, bwR, top + plotH, stroke)
            stroke.pathEffect = null
        }
        if (vfoX >= left - 2f && vfoX <= right + 2f) {
            stroke.color = c(0xFFF2F6FA); stroke.strokeWidth = 1.3f * uiDensity; stroke.pathEffect = null
            canvas.drawLine(vfoX, top, vfoX, top + plotH, stroke)
        }
        val sq = dragSquelch ?: squelch
        if (hi > lo) {
            val frac = ((sq - lo) / (hi - lo)).coerceIn(0.0, 1.0)
            val idx = (frac * 255.0).roundToInt().coerceIn(0, 255)
            val ty = top + (1f - lut[idx] / 255f) * plotH
            stroke.color = c(0xFFFFD166); stroke.strokeWidth = 1.3f * uiDensity; stroke.pathEffect = dashBig
            canvas.drawLine(left, ty, right, ty, stroke)
            stroke.pathEffect = null
            val label = "поріг SNR ${fmtNum(sq)} дБ"
            if (ty - top < dp(52f)) {
                val by = (ty + dp(3f) + sp(11f)).coerceAtMost(top + plotH - dp(3f))
                paintText(textBold, c(0xFFFFD166), sp(9f), true, Paint.Align.LEFT)
                canvas.drawText(label, left + dp(8f), by, textBold)
            } else {
                val by = (ty - dp(4f)).coerceIn(top + sp(12f) + dp(2f), top + plotH - dp(3f))
                paintText(textBold, c(0xFFFFD166), sp(9f), true, Paint.Align.RIGHT)
                canvas.drawText(label, right - dp(8f), by, textBold)
            }
        }
        canvas.restore()

        // scale
        fill.color = c(0xCC0B1016); canvas.drawRect(left, top + plotH, right, top + totalH, fill)
        if (vspan > 0) {
            val desired = (w / 150f).coerceIn(4f, 10f)
            val rawStep = vspan / desired
            val mag = 10.0.pow(floor(log10(rawStep.coerceAtLeast(1.0))))
            val norm = rawStep / mag
            val nice = when { norm <= 1.0 -> 1.0; norm <= 2.0 -> 2.0; norm <= 5.0 -> 5.0; else -> 10.0 }
            val step = nice * mag
            var f = ceil(viewLo / step) * step
            stroke.color = c(0xFF4C5E70); stroke.strokeWidth = 1f
            while (f <= viewHi && step > 0) {
                val x = (left + ((f - viewLo) / vspan * w)).toFloat()
                canvas.drawLine(x, top + plotH, x, top + plotH + dp(4f), stroke)
                val dec = when { step >= 1e6 -> 2; step >= 1e5 -> 3; else -> 4 }
                val label = String.format(Locale.US, "%.${dec}f", f / 1e6)
                paintText(text, c(0xFF8B98A5), sp(8f))
                val tw = text.measureText(label)
                val align = when {
                    x - tw / 2f < left + 2f -> Paint.Align.LEFT
                    x + tw / 2f > right - 2f -> Paint.Align.RIGHT
                    else -> Paint.Align.CENTER
                }
                text.textAlign = align
                val tx = when (align) {
                    Paint.Align.LEFT -> left + 2f
                    Paint.Align.RIGHT -> right - 2f
                    else -> x
                }
                canvas.drawText(label, tx, top + totalH - dp(3f), text)
                f += step
            }
        }
        // labels
        paintText(text, c(0xFFB8C7D6), sp(9f))
        canvas.drawText("+${fmtNum(hi)} дБ", left + dp(8f), top + dp(3f) + sp(9f), text)
        canvas.drawText("${fmtNum(lo)}:+${fmtNum(hi)} дБ над шумом", left + dp(8f), top + dp(3f) + sp(9f) * 2.2f, text)
        val zoomSuffix = if (zoom > 1.001f) " · зум ×${fmtNum(zoom.toDouble())}" else ""
        paintText(text, c(0xFFB8C7D6), sp(9f), align = Paint.Align.RIGHT)
        canvas.drawText("смуга огляду ${fmtNum(spanHz / 1000.0)} кГц$zoomSuffix", right - dp(8f), top + dp(3f) + sp(9f), text)
        paintText(textBold, c(0xFF39D98A), sp(9f), true, Paint.Align.RIGHT)
        canvas.drawText("Сигнал: ${String.format(Locale.US, "%.1f", status.rssi)} dBFS · SNR ${String.format(Locale.US, "%.1f", status.snr)} дБ",
            right - dp(8f), top + dp(3f) + sp(9f) * 2.2f, textBold)
        val barW = dp(110f); val barH = dp(3.5f)
        val barX = right - dp(8f) - barW; val barY = top + dp(3f) + sp(9f) * 2.2f + dp(3f)
        fill.color = c(0xFF1B2532); canvas.drawRoundRect(barX, barY, barX + barW, barY + barH, barH / 2, barH / 2, fill)
        val fracRssi = ((status.rssi + 120.0) / 120.0).toFloat().coerceIn(0f, 1f)
        fill.color = c(0xFF39D98A)
        if (fracRssi > 0f) canvas.drawRoundRect(barX, barY, barX + barW * fracRssi, barY + barH, barH / 2, barH / 2, fill)
        paintText(text, c(0xFFB8C7D6), sp(9f), align = Paint.Align.CENTER)
        canvas.drawText("центр (LO) ${formatMhz4(viewCenter)} МГц", (left + right) / 2f, top + plotH - dp(4f), text)

        // border
        stroke.color = c(0xFF2A3A4F); stroke.strokeWidth = 1f; stroke.pathEffect = null
        canvas.drawRect(left, top, right, bottom, stroke)
        canvas.restore()
    }

    private fun drawPill(canvas: Canvas, label: String, preferredX: Float, baseline: Float, color: Int, size: Float, bold: Boolean, maxX: Float) {
        val p = if (bold) textBold else text
        paintText(p, color, size, bold)
        val tw = p.measureText(label)
        val px = preferredX.coerceIn(dp(2f), maxOf(dp(2f), maxX - tw))
        fill.color = c(0xEB0B1016); fill.style = Paint.Style.FILL
        val pad = dp(2f)
        canvas.drawRect(px - pad, baseline - size - dp(3f), px + tw + pad, baseline + dp(2f), fill)
        canvas.drawText(label, px, baseline, p)
    }

    private fun ensureWfRing(vw: Int, vh: Int) {
        if (vw <= 0 || vh <= 0) return
        val step = 2
        if (wfRing != null && wfRingW == vw && wfRingH >= vh + step) {
            wfViewH = vh
            return
        }
        wfStep = step
        wfRingW = vw
        wfViewH = vh
        wfRingH = vh + step
        val bmp = Bitmap.createBitmap(vw, wfRingH, Bitmap.Config.ARGB_8888)
        bmp.eraseColor(0xFF0A0F17.toInt())
        wfRing = bmp
        wfTop = 0
        wfRow = IntArray(vw)
        wfWrite = IntArray(vw * step)
        wfPending = null
    }

    private fun pushWfFrame(msg: SpectrumMsg) {
        val ring = wfRing ?: return
        val vw = wfRingW
        val bins = msg.data
        if (bins.isEmpty() || vw <= 0) return
        // colour LUT for the current contrast/offset
        for (i in 0..255) {
            val x = ((i / 255f - offset) * contrast).coerceIn(0f, 1f)
            wfLut[i] = (x * 255f).roundToInt().coerceIn(0, 255)
        }
        val z = zoom.coerceIn(1f, 8f)
        for (x in 0 until vw) {
            val frac = if (vw > 1) x.toDouble() / (vw - 1) else 0.5
            val sourceFrac = 0.5 + (frac - 0.5) / z
            wfRow[x] = if (sourceFrac < 0.0 || sourceFrac > 1.0) {
                0xFF0A0F17.toInt()
            } else {
                val pos = sourceFrac * (bins.size - 1)
                val i0 = pos.toInt().coerceIn(0, bins.size - 1)
                val i1 = (i0 + 1).coerceAtMost(bins.size - 1)
                val f = pos - i0
                val raw = (((bins[i0].toInt() and 0xFF) * (1 - f)) + ((bins[i1].toInt() and 0xFF) * f))
                    .roundToInt().coerceIn(0, 255)
                SPECTRUM_PALETTE[wfLut[raw]]
            }
        }
        val step = wfStep
        wfTop = (wfTop - step + wfRingH) % wfRingH
        var remaining = step
        var row = wfTop
        while (remaining > 0) {
            val chunk = min(remaining, wfRingH - row)
            for (k in 0 until chunk) System.arraycopy(wfRow, 0, wfWrite, k * vw, vw)
            ring.setPixels(wfWrite, 0, vw, 0, row, vw, chunk)
            row += chunk
            remaining -= chunk
        }
    }

    private fun drawWaterfall(canvas: Canvas, lay: Layout) {
        roundedClip(canvas, lay.wfLeft, lay.wfTop, lay.wfRight, lay.wfBottom, dp(6f))
        val l = lay.wfLeft; val t = lay.wfTop; val r = lay.wfRight; val b = lay.wfBottom
        val w = r - l; val h = b - t
        fill.color = c(0xFF0E151D); fill.style = Paint.Style.FILL
        canvas.drawRect(l, t, r, b, fill)
        val msg = latestSpec
        val fc = panPreviewCenter ?: frameCenter.roundToLong()
        val viewCenter = fc.toDouble(); val vspan = visibleSpan.coerceAtLeast(1.0)
        val viewLo = viewCenter - vspan / 2.0; val viewHi = viewCenter + vspan / 2.0
        canvas.save(); canvas.clipRect(l, t, r, b)
        val shift = panShiftPx.roundToInt()
        val wl = l.roundToInt(); val wt = t.roundToInt()
        val wr = r.roundToInt(); val wb = b.roundToInt()
        val vw = (wr - wl).coerceAtLeast(1)
        val vh = (wb - wt).coerceAtLeast(1)
        ensureWfRing(vw, vh)
        wfPending?.let { msg ->
            wfPending = null
            pushWfFrame(msg)
        }
        wfRing?.let { bmp ->
            val top = wfTop
            val part1 = min(vh, wfRingH - top)
            srcRect.set(0, top, vw, top + part1)
            dstRect.set(wl + shift, wt, wr + shift, wt + part1)
            canvas.drawBitmap(bmp, srcRect, dstRect, null)
            if (vh > part1) {
                val rest = vh - part1
                srcRect.set(0, 0, vw, rest)
                dstRect.set(wl + shift, wt + part1, wr + shift, wt + part1 + rest)
                canvas.drawBitmap(bmp, srcRect, dstRect, null)
            }
        }
        val scanTile = status.scanTile
        if (scanTile != null) {
            val sb = scanTileBoundsCompat(scanTile)
            if (sb != null && sb.hi > viewLo && sb.lo < viewHi) {
                val clippedL = sb.lo < viewLo; val clippedR = sb.hi > viewHi
                val x1 = (l + ((max(sb.lo, viewLo) - viewLo) / vspan * w)).toFloat().coerceIn(l, r)
                val x2 = (l + ((min(sb.hi, viewHi) - viewLo) / vspan * w)).toFloat().coerceIn(l, r)
                if (x2 - x1 >= 1f) {
                    fill.color = c(0x164FC3F7); canvas.drawRect(x1, t, x2, b, fill)
                    stroke.color = c(0x994FC3F7); stroke.strokeWidth = 1.2f * uiDensity; stroke.pathEffect = null
                    if (!clippedL) canvas.drawLine(x1, t, x1, b, stroke)
                    if (!clippedR) canvas.drawLine(x2, t, x2, b, stroke)
                }
            }
        }
        status.activeChannels.filter {
            it.freq > 0 && (it.state.equals("candidate", true) || it.state.equals("recording", true)) &&
                it.freq.toDouble() in viewLo..viewHi
        }.forEach { ch ->
            val x = (l + ((ch.freq.toDouble() - viewLo) / vspan * w)).toFloat().coerceIn(l, r)
            if (ch.state.equals("recording", true)) {
                stroke.color = c(0x99FF5D5D); stroke.strokeWidth = 5 * uiDensity; stroke.pathEffect = null
                canvas.drawLine(x, t, x, b, stroke)
                stroke.color = c(0xFFFF5D5D); stroke.strokeWidth = 2 * uiDensity
                canvas.drawLine(x, t, x, b, stroke)
            } else {
                stroke.color = c(0xD9FFC857); stroke.strokeWidth = 1.2f * uiDensity; stroke.pathEffect = dashWf
                canvas.drawLine(x, t, x, b, stroke); stroke.pathEffect = null
            }
        }
        val off = panPreviewOffset ?: pendingOffset ?: msg?.offset ?: 0.0
        val vfoFrac = 0.5 + off / vspan
        val vfoX = (l + vfoFrac * w).toFloat()
        val bw = previewBandwidth ?: bandwidthHz
        val halfFrac = (bw / 2.0 / vspan).coerceIn(0.0, 0.5)
        val bwL = (l + (vfoFrac - halfFrac) * w).toFloat().coerceIn(l, r)
        val bwR = (l + (vfoFrac + halfFrac) * w).toFloat().coerceIn(l, r)
        if (bwR > bwL) {
            stroke.color = c(0xFFFFB020); stroke.strokeWidth = 1.5f * uiDensity; stroke.pathEffect = dashSmall
            canvas.drawLine(bwL, t, bwL, b, stroke); canvas.drawLine(bwR, t, bwR, b, stroke)
            stroke.pathEffect = null
        }
        if (vfoX >= l - 2f && vfoX <= r + 2f) {
            stroke.color = c(0xFFF2F6FA); stroke.strokeWidth = 1.3f * uiDensity; stroke.pathEffect = null
            canvas.drawLine(vfoX, t, vfoX, b, stroke)
        }
        canvas.restore()
        stroke.color = c(0xFF2A3A4F); stroke.strokeWidth = 1f
        canvas.drawRect(l, t, r, b, stroke)
        val zoomSuffix = if (zoom > 1.001f) " · зум ×${fmtNum(zoom.toDouble())}" else ""
        paintText(text, c(0xFFB8C7D6), sp(9f))
        canvas.drawText("±${fmtNum((vspan / 2.0) / 1000.0)} кГц$zoomSuffix", l + dp(6f), t + dp(4f) + sp(9f), text)
        canvas.restore()
    }

    private fun drawScanInfo(canvas: Canvas, w: Float, h: Float, lay: Layout) {
        val base = lay.scanTop
        val bh = dp(17f)
        fill.color = c(0xFF16212D); fill.style = Paint.Style.FILL
        rect.set(dp(6f), base + dp(2f), w - dp(6f), base + dp(2f) + bh)
        canvas.drawRoundRect(rect, dp(5f), dp(5f), fill)
        stroke.color = c(0xFF2B3E52); stroke.strokeWidth = 1f; stroke.pathEffect = null
        canvas.drawRoundRect(rect, dp(5f), dp(5f), stroke)
        val tileText = status.scanTile?.let { scanTileInfoTextCompat(it) }
        val active = status.activeChannels.filter {
            it.freq > 0 && (it.state.equals("candidate", true) || it.state.equals("recording", true))
        }
        val cand = active.filter { !it.state.equals("recording", true) }.sortedBy { it.freq }
        val recs = active.filter { it.state.equals("recording", true) }.sortedBy { it.freq }
        val candText = if (cand.isNotEmpty()) "Кандидати: " + joinChannelsCompat(cand, 6) else null
        val recText = if (recs.isNotEmpty()) "● Запис: " + joinChannelsCompat(recs, 4) else null
        var x = dp(12f)
        val baseline = base + dp(2f) + bh * 0.72f
        paintText(text, c(0xFFA6DAFF), sp(9f))
        val maxX = w - dp(12f)
        if (tileText != null) {
            val t = ellipsize(tileText, maxX - x); canvas.drawText(t, x, baseline, text); x += text.measureText(t) + dp(6f)
        }
        if (candText != null && x < maxX) {
            if (tileText != null) { paintText(text, c(0xFF64768A), sp(9f)); canvas.drawText("•", x, baseline, text); x += text.measureText("•") + dp(6f) }
            paintText(text, c(0xFFFFD98A), sp(9f))
            val avail = if (recText != null) (maxX - x) * 0.55f else (maxX - x)
            val t = ellipsize(candText, maxOf(avail, dp(40f))); canvas.drawText(t, x, baseline, text); x += text.measureText(t) + dp(6f)
        }
        if (recText != null && x < maxX) {
            paintText(textBold, c(0xFFFF9E9E), sp(9f), true)
            val t = ellipsize(recText, maxX - x); canvas.drawText(t, x, baseline, textBold)
        }
    }

    private fun drawSpecInfo(canvas: Canvas, w: Float, h: Float, lay: Layout) {
        val msg = latestSpec
        val fc = frameCenter
        val tuned = (panPreviewCenter ?: frameCenter.roundToLong()) + (panPreviewOffset ?: pendingOffset ?: msg?.offset ?: 0.0).roundToLong()
        val vspan = visibleSpan
        val bw = previewBandwidth ?: bandwidthHz
        val zoomSuffix = if (zoom > 1.001f) " · зум ×${fmtNum(zoom.toDouble())}" else ""
        val info = if (msg == null) "очікування даних…" else {
            val fftPts = msg.bins.takeIf { it > 0 } ?: msg.data.size
            "VFO ${formatMhz4(tuned.toDouble())} МГц · LO ${formatMhz4(fc)} МГц · +${fmtNum((vspan / 2.0) / 1000.0)} кГц$zoomSuffix · $fftPts FFT · ${fmtNum(bw / 1000.0)} кГц · ${activeMode.uppercase(Locale.US)}"
        }
        paintText(text, c(0xFFE6EDF3), sp(9f))
        val maxW = w - dp(16f)
        val lines = wrapText(info, maxW, if (phoneLayout) 3 else 2)
        var y = lay.infoTop + sp(9f) + dp(2f)
        lines.forEach { line ->
            canvas.drawText(line, dp(8f), y, text)
            y += sp(9f) * 1.35f
        }
    }

    private fun wrapText(s: String, maxW: Float, maxLines: Int): List<String> {
        if (text.measureText(s) <= maxW) return listOf(s)
        val out = ArrayList<String>()
        var rest = s
        while (rest.isNotEmpty() && out.size < maxLines) {
            var count = text.breakText(rest, true, maxW, null)
            if (count <= 0) count = 1
            if (out.size == maxLines - 1 && count < rest.length) {
                var t = rest.substring(0, count)
                while (t.isNotEmpty() && text.measureText("$t…") > maxW) t = t.dropLast(1)
                out.add("$t…"); rest = ""
            } else {
                out.add(rest.substring(0, count)); rest = rest.substring(count)
            }
        }
        return out
    }

    private fun ellipsize(s: String, maxW: Float): String {
        if (maxW <= 0f) return ""
        if (text.measureText(s) <= maxW) return s
        var count = text.breakText(s, true, maxW, null)
        var t = s.substring(0, count.coerceAtLeast(0))
        while (t.isNotEmpty() && text.measureText("$t…") > maxW) t = t.dropLast(1)
        return "$t…"
    }

    /* ------------------------------- touch ------------------------------- */
    override fun onTouchEvent(event: MotionEvent): Boolean {
        val w = width.toFloat(); val h = height.toFloat()
        if (w <= 1f || h <= 1f) return false
        val lay = layout(w, h)
        val x = event.x; val y = event.y
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                synchronized(lock) {
                    touch.downX = x; touch.downY = y
                    touch.inWaterfall = y >= lay.wfTop && y <= lay.wfBottom
                    touch.lastPanSon = 0L; touch.lastBwSent = 0L
                    touch.lastPanCenter = (panPreviewCenter ?: frameCenter.roundToLong())
                    val msg = latestSpec
                    touch.startCenter = (panPreviewCenter ?: frameCenter.roundToLong())
                    touch.startOffset = msg?.offset ?: 0.0
                    val off = panPreviewOffset ?: pendingOffset ?: msg?.offset ?: 0.0
                    touch.startActiveOffset = off
                    touch.startSquelch = squelch
                    val vspan = visibleSpan.coerceAtLeast(1.0)
                    val lo = msg?.lo ?: -10.0; val hi = msg?.hi ?: 30.0
                    val vfoX = lay.specLeft + ((0.5 + off / vspan) * (lay.specRight - lay.specLeft)).toFloat()
                    val half = ((bandwidthHz / 2.0 / vspan).coerceIn(0.0, 0.5) * (lay.specRight - lay.specLeft)).toFloat()
                    val grab = max(30f, 0.025f * (lay.specRight - lay.specLeft))
                    if (y in lay.splitTop..lay.splitBottom) {
                        touch.mode = 4; touch.startHeightDp = heightDp
                    } else if (!touch.inWaterfall && y in lay.specTop..lay.specBottom) {
                        val plotBottom = lay.specBottom - dp(15f)
                        val plotH = (plotBottom - lay.specTop).coerceAtLeast(1f)
                        val frac = ((squelch - lo) / (hi - lo).coerceAtLeast(1.0)).coerceIn(0.0, 1.0)
                        val idx = (frac * 255).roundToInt().coerceIn(0, 255)
                        val disp = (((idx / 255f - offset) * contrast).coerceIn(0f, 1f))
                        val thY = lay.specTop + (1f - disp) * plotH
                        val nearTh = abs(y - thY) <= 22f
                        val nearL = abs(x - (vfoX - half)) <= grab
                        val nearR = abs(x - (vfoX + half)) <= grab
                        touch.mode = when {
                            nearTh -> 2
                            nearL || nearR -> 3
                            else -> 0
                        }
                        touch.grabX = vfoX; touch.lastPanCenter = touch.startCenter
                        touch.grabBw = bandwidthHz
                        touch.grabL = lay.specLeft.toInt()
                    } else {
                        touch.mode = 0
                        touch.lastPanCenter = touch.startCenter
                    }
                }
                return true
            }
            MotionEvent.ACTION_MOVE -> {
                synchronized(lock) {
                    val dx = x - touch.downX; val dy = y - touch.downY
                    val slop = dp(12f)
                    when (touch.mode) {
                        4 -> {
                            val next = (touch.startHeightDp + dy / uiDensity).coerceIn(60f, 420f)
                            heightDp = next
                            onHeightChange?.invoke(next)
                            requestDraw()
                        }
                        0 -> {
                            if (abs(dx) > slop && abs(dx) >= abs(dy)) {
                                val scanning = status.state == "scanning" || status.state == "recording"
                                touch.mode = if (scanning) -1 else 1
                                if (touch.mode == 1) {
                                    // begin pan preview
                                    panPreviewCenter = touch.startCenter
                                    panPreviewOffset = touch.startOffset
                                    touch.lastPanSon = 0L
                                }
                            } else if (abs(dy) > slop) {
                                touch.mode = -1
                            }
                        }
                        1 -> {
                            val span = visibleSpan.coerceAtLeast(1.0)
                            val wPlot = width.toFloat() - dp(12f)
                            val target = (((touch.startCenter - dx / wPlot * span) / 100.0).roundToLong() * 100).coerceAtLeast(100_000)
                            panPreviewCenter = target
                            panPreviewOffset = touch.startOffset
                            panShiftPx = if (touch.inWaterfall) dx else 0f
                            touch.lastPanCenter = target
                            val now = System.currentTimeMillis()
                            if (now - touch.lastPanSon >= 100) {
                                touch.lastPanSon = now
                                sendPan(target, touch.startOffset)
                            }
                            requestDraw()
                        }
                        2 -> {
                            val msg = latestSpec
                            val lo = msg?.lo ?: -10.0; val hi = msg?.hi ?: 30.0
                            val plotTop = lay.specTop; val plotBottom = lay.specBottom - dp(15f)
                            val plotH = (plotBottom - plotTop).coerceAtLeast(1f)
                            val disp = (1f - (y - plotTop) / plotH).coerceIn(0f, 1f)
                            val raw = (offset + disp / contrast.coerceAtLeast(0.01f)).coerceIn(0f, 1f)
                            dragSquelch = (((lo + raw * (hi - lo)) * 2.0).roundToInt() / 2.0).coerceIn(0.0, 60.0)
                            requestDraw()
                        }
                        3 -> {
                            val msg = latestSpec
                            val vspan = visibleSpan.coerceAtLeast(1.0)
                            val plotLeft = lay.specLeft
                            val wPlot = lay.specRight - lay.specLeft
                            val off = panPreviewOffset ?: pendingOffset ?: msg?.offset ?: 0.0
                            val vfoX = plotLeft + ((0.5 + off / vspan) * wPlot).toFloat()
                            var bw = (abs(x - vfoX) / wPlot * vspan * 2.0 / 100.0).roundToInt() * 100
                            val modeNow = activeMode
                            val choices = SPEC_BW_CHOICES[modeNow] ?: SPEC_BW_CHOICES["nfm"]!!
                            val minBw = (choices.min() * 1000.0).roundToInt().coerceAtLeast(1000)
                            val maxBw = (choices.max() * 1000.0).roundToInt().coerceAtMost(250_000)
                            val spanLimit = (vspan * 0.98).toInt()
                            val upper = max(minBw, min(maxBw, min(spanLimit, 250_000)))
                            bw = bw.coerceIn(minBw, upper)
                            if (bw != previewBandwidth) {
                                previewBandwidth = bw
                                val now = System.currentTimeMillis()
                                if (now - touch.lastBwSent >= 70) {
                                    touch.lastBwSent = now
                                    SdrService.send(context, SdrService.ACTION_BANDWIDTH) {
                                        putExtra(SdrService.EXTRA_MODE, modeNow)
                                        putExtra(SdrService.EXTRA_HZ, bw)
                                    }
                                }
                                requestDraw()
                            }
                        }
                    }
                }
                return true
            }
            MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                synchronized(lock) {
                    val mode = touch.mode
                    val dx = x - touch.downX
                    when (mode) {
                        1 -> {
                            val target = panPreviewCenter ?: touch.lastPanCenter
                            val off = ((panPreviewOffset ?: touch.startOffset) / 100.0).roundToLong() * 100.0
                            sendPan(target, off)
                            SdrState.message.value = "панорама: центр ${formatMhz4(target.toDouble())} МГц"
                        }
                        2 -> {
                            val next = (dragSquelch ?: squelch).coerceIn(0.0, 60.0)
                            dragSquelch = null
                            squelch = next
                            val updated = profile.copy(squelchDb = next)
                            SdrService.send(context, SdrService.ACTION_PROFILE) {
                                putExtra(SdrService.EXTRA_PROFILE, updated.toJson().toString())
                            }
                            SdrState.message.value = "поріг SNR ${fmtNum(next)} дБ над шумом"
                        }
                        3 -> {
                            val bw = previewBandwidth
                            if (bw != null) {
                                bandwidthHz = bw
                                onBandwidthChange?.invoke(bw)
                                SdrService.send(context, SdrService.ACTION_BANDWIDTH) {
                                    putExtra(SdrService.EXTRA_MODE, activeMode)
                                    putExtra(SdrService.EXTRA_HZ, bw)
                                }
                            }
                            previewBandwidth = null
                        }
                        4 -> onHeightChange?.invoke(heightDp)
                        0 -> {
                            val scanning = status.state == "scanning" || status.state == "recording"
                            if (!scanning && abs(dx) < dp(12f)) {
                                val plotLeft = lay.specLeft; val wPlot = lay.specRight - lay.specLeft
                                val center = frameCenter
                                if (center > 0.0) {
                                    val off = ((x - plotLeft) / wPlot - 0.5f) * visibleSpan
                                    val limit = visibleSpan * 0.47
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
                    touch.mode = 0
                    panShiftPx = 0f
                    requestDraw()
                }
                return true
            }
        }
        return super.onTouchEvent(event)
    }

    private fun sendPan(center: Long, offset: Double) {
        SdrService.send(context, SdrService.ACTION_PAN_TUNE) {
            putExtra(SdrService.EXTRA_FREQ, center)
            putExtra(SdrService.EXTRA_HZ, (offset / 100.0).roundToLong() * 100)
            putExtra(SdrService.EXTRA_MODE, activeMode)
        }
    }
}

private fun androidx.compose.ui.graphics.Color.toArgbCompat(): Int =
    android.graphics.Color.argb((alpha * 255).roundToInt(), (red * 255).roundToInt(), (green * 255).roundToInt(), (blue * 255).roundToInt())

private fun ActiveChannelInfo.candidateDisplayCompat(): Double? =
    spectralSnr?.takeIf { it.isFinite() } ?: snr?.takeIf { it.isFinite() }

private data class SpecScanBounds(val lo: Double, val hi: Double, val center: Double, val width: Double)

private fun scanTileBoundsCompat(tile: ScanTileInfo): SpecScanBounds? {
    var lo = min(tile.lowHz, tile.highHz)
    var hi = max(tile.lowHz, tile.highHz)
    val center = if (tile.centerHz > 0) tile.centerHz.toDouble() else (tile.entryFreq ?: 0L).toDouble()
    val span = if (tile.spanHz > 0) tile.spanHz else 0.0
    if (!(hi > lo) || !lo.isFinite() || !hi.isFinite()) {
        if (!(span > 0) || !(center > 0)) return null
        lo = center - span / 2.0; hi = center + span / 2.0
    }
    return SpecScanBounds(lo, hi, center, hi - lo)
}

private fun scanTileInfoTextCompat(tile: ScanTileInfo): String? {
    val b = scanTileBoundsCompat(tile) ?: return null
    if (tile.bandSearch) {
        val entry = tile.entryFreq?.takeIf { it > 0 }?.toDouble() ?: b.center
        return "Пошук по смузі: ${formatMhzTrim(entry, 1)} МГц ±${formatSpan(b.width / 2.0)} (${formatMhzRange(b.lo, b.hi)})"
    }
    val decimals = rangeDecimals(b.width)
    return "Смуга сканування: ${formatMhzRange(b.lo, b.hi)} (центр ${formatMhzTrim(b.center, decimals)} МГц, ${formatSpan(b.width)})"
}

private fun joinChannelsCompat(channels: List<ActiveChannelInfo>, maxCount: Int): String {
    val shown = channels.take(maxCount).joinToString(", ") { formatMhzTrim(it.freq.toDouble(), 1) }
    val suffix = if (channels.size > maxCount) " … (+${channels.size - maxCount})" else ""
    return "$shown МГц$suffix"
}
