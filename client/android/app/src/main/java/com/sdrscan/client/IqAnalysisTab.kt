// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import android.graphics.Bitmap
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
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
import androidx.compose.material3.CircularProgressIndicator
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
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.Locale
import kotlin.math.abs
import kotlin.math.max

private val IQ_ANALYSIS_MODES = listOf("am", "nfm", "wfm", "usb", "lsb", "p25", "dmr", "nxdn", "nxdn96")
private val IQ_FFTS = listOf(256, 512, 1024, 2048)
private val IQ_AVGS = listOf(1, 4, 8, 16)
private val IQ_BW_KHZ = mapOf(
    "am" to 9.0, "nfm" to 12.5, "wfm" to 200.0, "usb" to 3.0, "lsb" to 3.0,
    "p25" to 12.5, "dmr" to 12.5, "nxdn" to 8.0, "nxdn96" to 12.5,
)

private fun iqRowKey(row: IqRow): String =
    "${row.rec.id}|${if (row.onServer) "s" else "c"}"

private fun iqDefaultBwKhz(mode: String): Double = IQ_BW_KHZ[mode] ?: 12.5

private fun iqFormatNumber(value: Double, decimals: Int = 1): String =
    String.format(Locale.US, "%.${decimals}f", value)

private fun iqParseNumber(text: String, fallback: Double = 0.0): Double =
    text.trim().replace(',', '.').toDoubleOrNull() ?: fallback

private fun formatIqScanSignal(sig: IqScanSignal, centerFreq: Double): String {
    val freq = if (centerFreq > 0.0 && sig.freqHz != null) {
        String.format(Locale.US, "%.4f МГц", sig.freqHz / 1e6)
    } else {
        String.format(Locale.US, "%+.1f кГц", sig.offsetHz / 1000.0)
    }
    return String.format(
        Locale.US, "%s  +%.1f дБ  ~%.1f кГц", freq, sig.db, sig.bandwidthHz / 1000.0
    )
}

private fun iqWaterfallColor(value: Int): Int {
    val stops = intArrayOf(
        0xFF000008.toInt(), 0xFF3A0A6E.toInt(), 0xFFB4145A.toInt(),
        0xFFFF8C14.toInt(), 0xFFFFF0C0.toInt(),
    )
    val pos = (value.coerceIn(0, 255) / 255.0) * (stops.size - 1)
    val idx = pos.toInt().coerceAtMost(stops.size - 2)
    val frac = pos - idx
    val a = stops[idx]
    val b = stops[idx + 1]
    val r = (((a shr 16) and 0xFF) * (1.0 - frac) + ((b shr 16) and 0xFF) * frac).toInt()
    val g = (((a shr 8) and 0xFF) * (1.0 - frac) + ((b shr 8) and 0xFF) * frac).toInt()
    val bl = ((a and 0xFF) * (1.0 - frac) + (b and 0xFF) * frac).toInt()
    return (0xFF shl 24) or (r shl 16) or (g shl 8) or bl
}

private fun buildIqWaterfallBitmap(wf: IqWaterfall): ImageBitmap? {
    val cols = wf.fft
    val rows = wf.rows
    if (cols <= 0 || rows <= 0) return null
    if (wf.data.size < rows * cols) return null
    val lut = IntArray(256) { iqWaterfallColor(it) }
    val pixels = IntArray(rows * cols) { index -> lut[wf.data[index].toInt() and 0xFF] }
    val bitmap = Bitmap.createBitmap(pixels, cols, rows, Bitmap.Config.ARGB_8888)
    return bitmap.asImageBitmap()
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun IqAnalysisTab() {
    val context = LocalContext.current
    val baseUrl by SdrState.baseUrl.collectAsState()
    val connected by SdrState.connected.collectAsState()
    val clientDir = remember { iqClientDir(context) }
    val scope = rememberCoroutineScope()
    val audioPlayer = remember { IqAudioPlayer() }

    var showManager by remember { mutableStateOf(false) }
    var refreshTick by remember { mutableStateOf(0) }
    var rows by remember { mutableStateOf<List<IqRow>>(emptyList()) }
    var rowsLoading by remember { mutableStateOf(false) }
    var selectedKey by remember { mutableStateOf<String?>(null) }
    var didInitialSelect by remember { mutableStateOf(false) }
    var sourceMenu by remember { mutableStateOf(false) }
    var modeMenu by remember { mutableStateOf(false) }

    var session by remember { mutableStateOf<IqSession?>(null) }
    var sessionSource by remember { mutableStateOf<IqRow?>(null) }
    var opening by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf("") }
    var status by remember { mutableStateOf("Виберіть IQ-запис або синхронізуйте файл із сервера") }

    var fft by remember { mutableStateOf(1024) }
    var avg by remember { mutableStateOf(8) }
    var flatten by remember { mutableStateOf(false) }
    var mode by remember { mutableStateOf("nfm") }
    var bwKhz by remember { mutableStateOf("12.5") }
    var offsetKhz by remember { mutableStateOf("0.0") }
    var positionSec by remember { mutableStateOf(0f) }
    var displayTime by remember { mutableStateOf(0f) }
    var spectrumRequestTime by remember { mutableStateOf(0f) }
    var spectrum by remember { mutableStateOf<IqSpectrum?>(null) }
    var waterfall by remember { mutableStateOf<IqWaterfall?>(null) }
    var scanSignals by remember { mutableStateOf<List<IqScanSignal>>(emptyList()) }
    var scanning by remember { mutableStateOf(false) }
    var playing by remember { mutableStateOf(false) }

    val selectedRow = rows.firstOrNull { iqRowKey(it) == selectedKey }

    fun stopPlaybackAtCurrent(): Double {
        val pos = if (playing) audioPlayer.positionSec else positionSec.toDouble()
        if (playing) {
            audioPlayer.stop()
            playing = false
        }
        positionSec = pos.toFloat()
        displayTime = pos.toFloat()
        spectrumRequestTime = pos.toFloat()
        return pos
    }

    // Load unified server + local client IQ rows.
    LaunchedEffect(baseUrl, refreshTick) {
        rowsLoading = true
        val serverItems = if (baseUrl.isNotBlank()) {
            try {
                IqRest.fetchRecordings(baseUrl)
            } catch (_: Exception) {
                emptyList()
            }
        } else {
            emptyList()
        }
        val built = withContext(Dispatchers.IO) { buildIqRows(serverItems, clientDir) }
        rows = built
        rowsLoading = false
        if (!didInitialSelect && built.isNotEmpty() && selectedKey == null) {
            selectedKey = iqRowKey(built.first())
            didInitialSelect = true
        } else if (selectedKey != null && built.none { iqRowKey(it) == selectedKey }) {
            selectedKey = null
        }
    }

    val activeIqId by rememberUpdatedState(session?.iqId)
    val currentBaseUrl by rememberUpdatedState(baseUrl)
    DisposableEffect(Unit) {
        onDispose {
            audioPlayer.release()
            val iqId = activeIqId
            if (!iqId.isNullOrBlank() && currentBaseUrl.isNotBlank()) {
                val url = currentBaseUrl
                CoroutineScope(Dispatchers.IO).launch { IqRest.closeSession(url, iqId) }
            }
        }
    }

    // Open the selected server recording; local-only rows are uploaded explicitly first.
    LaunchedEffect(selectedKey) {
        val row = selectedRow
        val previousIqId = session?.iqId
        audioPlayer.stop()
        playing = false
        session = null
        sessionSource = null
        waterfall = null
        spectrum = null
        scanSignals = emptyList()
        scanning = false
        error = ""
        if (!previousIqId.isNullOrBlank() && baseUrl.isNotBlank()) {
            IqRest.closeSession(baseUrl, previousIqId)
        }
        if (row == null) {
            opening = false
            return@LaunchedEffect
        }
        if (!row.onServer) {
            sessionSource = row
            opening = false
            status = "Локальний IQ-запис: ${row.rec.name}"
            return@LaunchedEffect
        }
        opening = true
        status = "Відкриття IQ-запису на сервері…"
        try {
            val opened = IqRest.openRecording(baseUrl, row.rec.id)
            session = opened
            sessionSource = row
            fft = if (opened.fft in IQ_FFTS) opened.fft else 1024
            avg = opened.avg.coerceIn(1, 16).let { if (it in IQ_AVGS) it else 8 }
            flatten = opened.flatten
            mode = opened.mode.lowercase().let { if (it in IQ_ANALYSIS_MODES) it else "nfm" }
            val defaultBw = iqDefaultBwKhz(mode) * 1000.0
            bwKhz = iqFormatNumber(
                if (opened.bandwidthHz > 0.0) opened.bandwidthHz / 1000.0 else defaultBw / 1000.0, 1
            )
            offsetKhz = iqFormatNumber(opened.offsetHz / 1000.0, 1)
            positionSec = 0f
            displayTime = 0f
            spectrumRequestTime = 0f
            status = "IQ-сесія відкрита: ${opened.name}"
        } catch (exc: Exception) {
            session = null
            sessionSource = null
            error = exc.message ?: exc.toString()
            status = "Помилка відкриття IQ: $error"
        } finally {
            opening = false
        }
    }

    LaunchedEffect(session?.iqId, spectrumRequestTime, fft, avg, flatten) {
        val current = session ?: return@LaunchedEffect
        try {
            spectrum = IqRest.spectrum(
                baseUrl, current.iqId, spectrumRequestTime.toDouble(), fft, avg, flatten
            )
        } catch (exc: CancellationException) {
            throw exc
        } catch (exc: Exception) {
            if (error.isBlank()) error = "Спектр: ${exc.message ?: exc}"
        }
    }

    LaunchedEffect(session?.iqId, fft, avg, flatten) {
        val current = session ?: return@LaunchedEffect
        try {
            waterfall = IqRest.waterfall(
                baseUrl, current.iqId, rows = 192, fft = fft, avg = avg, flatten = flatten
            )
        } catch (exc: Exception) {
            error = "Водоспад: ${exc.message ?: exc}"
        }
    }

    val waterfallBitmap by produceState<ImageBitmap?>(null, waterfall) {
        val wf = waterfall
        value = if (wf == null) {
            null
        } else {
            withContext(Dispatchers.Default) { buildIqWaterfallBitmap(wf) }
        }
    }

    LaunchedEffect(playing, session?.iqId) {
        var lastSpectrumUpdate = 0L
        while (playing && session != null) {
            val p = audioPlayer.positionSec.toFloat()
            positionSec = p
            displayTime = p
            val now = System.currentTimeMillis()
            if (now - lastSpectrumUpdate >= 400L) {
                spectrumRequestTime = p
                lastSpectrumUpdate = now
            }
            val message = audioPlayer.lastError
            if (!message.isNullOrBlank()) {
                error = "Аудіо: $message"
                audioPlayer.stop()
                playing = false
                break
            }
            if (!audioPlayer.isRunning && audioPlayer.positionSec > 0.0) {
                spectrumRequestTime = p
                playing = false
                break
            }
            delay(100)
        }
    }

    LaunchedEffect(mode, bwKhz, offsetKhz) {
        if (playing) stopPlaybackAtCurrent()
    }

    fun uploadSelected(row: IqRow) {
        if (opening || baseUrl.isBlank()) return
        scope.launch {
            opening = true
            error = ""
            status = "Завантаження IQ на сервер: ${row.rec.name}…"
            try {
                val saved = uploadIqRowToServer(baseUrl, row, clientDir)
                val serverItems = IqRest.fetchRecordings(baseUrl)
                val built = withContext(Dispatchers.IO) { buildIqRows(serverItems, clientDir) }
                rows = built
                val target = built.firstOrNull { it.onServer && it.rec.id == saved.id }
                opening = false
                status = "IQ-запис завантажено на сервер: ${saved.name}"
                selectedKey = target?.let { iqRowKey(it) }
                SdrService.send(context, SdrService.ACTION_IQ_REFRESH)
            } catch (exc: Exception) {
                error = exc.message ?: exc.toString()
                status = "Завантаження: $error"
            } finally {
                opening = false
            }
        }
    }

    fun deleteRows(kind: String, target: List<IqRow>) {
        scope.launch {
            if (kind == "server") {
                val activeId = sessionSource?.rec?.id
                if (activeId != null && target.any { it.onServer && it.rec.id == activeId }) {
                    audioPlayer.stop()
                    playing = false
                    val iqId = session?.iqId
                    session = null
                    sessionSource = null
                    selectedKey = null
                    waterfall = null
                    spectrum = null
                    scanSignals = emptyList()
                    if (!iqId.isNullOrBlank()) IqRest.closeSession(baseUrl, iqId)
                }
            }
            status = "Видалення…"
            val message = deleteIqRows(baseUrl, kind, target, clientDir)
            status = message
            refreshTick++
            SdrService.send(context, SdrService.ACTION_IQ_REFRESH)
        }
    }

    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(bottom = 16.dp),
    ) {
        Row(
            Modifier.fillMaxWidth().padding(top = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                "IQ-аналіз",
                color = IqAccent,
                fontWeight = FontWeight.Bold,
                fontSize = 14.sp,
                modifier = Modifier.weight(1f),
            )
            OutlinedButton(onClick = { showManager = true }) {
                Text("🗂 Керувати IQ…", fontSize = 11.sp)
            }
            Spacer(Modifier.width(6.dp))
            OutlinedButton(onClick = { refreshTick++ }, enabled = !rowsLoading) {
                Text("⟳", fontSize = 12.sp)
            }
        }
        Text(
            if (connected) "Сервер: онлайн" else "Сервер: офлайн (доступні лише локальні файли)",
            color = if (connected) IqAccent else IqMuted,
            fontSize = 10.sp,
            modifier = Modifier.padding(top = 2.dp),
        )

        ExposedDropdownMenuBox(
            expanded = sourceMenu,
            onExpandedChange = { if (!opening) sourceMenu = !sourceMenu },
            modifier = Modifier.fillMaxWidth().padding(top = 6.dp),
        ) {
            OutlinedTextField(
                value = selectedRow?.let { formatIqRow(it) }
                    ?: if (rowsLoading) "Оновлення списку…" else "Немає IQ-записів",
                onValueChange = {},
                readOnly = true,
                singleLine = true,
                label = { Text("IQ-запис для аналізу", fontSize = 11.sp) },
                textStyle = MaterialTheme.typography.bodySmall,
                trailingIcon = { ExposedDropdownMenuDefaults.TrailingIcon(expanded = sourceMenu) },
                modifier = Modifier.fillMaxWidth().menuAnchor(),
            )
            ExposedDropdownMenu(expanded = sourceMenu, onDismissRequest = { sourceMenu = false }) {
                if (rows.isEmpty()) {
                    DropdownMenuItem(
                        text = { Text("Немає записів (потрібен сервер або локальний IQ-файл)", fontSize = 12.sp) },
                        onClick = { sourceMenu = false },
                    )
                }
                rows.forEach { row ->
                    DropdownMenuItem(
                        text = { Text(formatIqRow(row), fontSize = 11.sp) },
                        onClick = {
                            sourceMenu = false
                            if (!opening) selectedKey = iqRowKey(row)
                        },
                    )
                }
            }
        }

        Text(
            if (opening) "Відкриття…" else status,
            color = if (error.isNotBlank()) IqDanger else IqMuted,
            fontSize = 10.sp,
            modifier = Modifier.padding(top = 3.dp),
        )
        if (error.isNotBlank() && !opening) {
            Text(error, color = IqDanger, fontSize = 10.sp, modifier = Modifier.padding(top = 2.dp))
        }

        if (opening) {
            Box(
                Modifier.fillMaxWidth().height(180.dp).padding(top = 10.dp)
                    .background(IqPanel, RoundedCornerShape(10.dp))
                    .border(1.dp, IqBorder, RoundedCornerShape(10.dp)),
                contentAlignment = Alignment.Center,
            ) {
                CircularProgressIndicator(color = IqAccent, modifier = Modifier.size(28.dp))
            }
        } else if (selectedRow == null) {
            Box(
                Modifier.fillMaxWidth().height(160.dp).padding(top = 10.dp)
                    .background(IqPanel, RoundedCornerShape(10.dp))
                    .border(1.dp, IqBorder, RoundedCornerShape(10.dp)),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    if (rowsLoading) "Завантаження списку IQ-записів…"
                    else "Виберіть IQ-запис або синхронізуйте файл із сервера",
                    color = IqMuted,
                    fontSize = 12.sp,
                    modifier = Modifier.padding(16.dp),
                )
            }
        } else if (!selectedRow.onServer) {
            Column(
                Modifier.fillMaxWidth().padding(top = 10.dp)
                    .background(IqPanel, RoundedCornerShape(10.dp))
                    .border(1.dp, IqBorder, RoundedCornerShape(10.dp))
                    .padding(12.dp),
            ) {
                Text(
                    "Локальний IQ-запис на клієнті (${selectedRow.rec.name})",
                    color = IqText,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.SemiBold,
                )
                Text(
                    "Аналіз IQ виконується на сервері без передачі всього файлу. " +
                        "Щоб відкрити цей локальний запис, один раз завантажте його на сервер.",
                    color = IqMuted,
                    fontSize = 10.sp,
                    modifier = Modifier.padding(top = 4.dp),
                )
                Spacer(Modifier.height(8.dp))
                Button(
                    onClick = { uploadSelected(selectedRow) },
                    enabled = baseUrl.isNotBlank() && connected,
                ) {
                    Text("⬆ Завантажити на сервер і відкрити", fontSize = 12.sp)
                }
            }
        } else {
            val current = session
            if (current != null) {
                val maxTime = max(0.01f, current.durationS.toFloat())
                val sp = spectrum
                Box(
                    Modifier.fillMaxWidth().height(132.dp).padding(top = 8.dp)
                        .background(IqPanel, RoundedCornerShape(10.dp))
                        .border(1.dp, IqBorder, RoundedCornerShape(10.dp)),
                ) {
                    if (sp != null && sp.data.isNotEmpty()) {
                        Canvas(
                            Modifier.fillMaxSize().padding(start = 4.dp, end = 4.dp, top = 20.dp, bottom = 16.dp),
                        ) {
                            val data = sp.data
                            val n = data.size
                            val w = size.width
                            val h = size.height
                            for (i in 1..3) {
                                val x = w * i / 4f
                                drawLine(Color(0xFF16202A), Offset(x, 0f), Offset(x, h), strokeWidth = 1f)
                            }
                            drawLine(Color(0xFF1A2430), Offset(0f, h), Offset(w, h), strokeWidth = 1f)
                            val path = Path()
                            for (i in 0 until n) {
                                val x = if (n > 1) i.toFloat() / (n - 1) * w else 0f
                                val v = (data[i].toInt() and 0xFF) / 255f
                                val y = h - v * h
                                if (i == 0) path.moveTo(x, y) else path.lineTo(x, y)
                            }
                            drawPath(path, IqAccent, style = Stroke(1.5f))
                        }
                    } else {
                        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                            Text("Спектр: немає даних", color = IqMuted, fontSize = 10.sp)
                        }
                    }
                    Text(
                        "Панорама · ${iqFormatFreqRange(sp?.centerFreq ?: current.centerFreq, sp?.sampleRate ?: current.sampleRate)}",
                        color = IqMuted,
                        fontSize = 9.sp,
                        modifier = Modifier.padding(5.dp),
                    )
                    if (sp != null) {
                        Text(
                            "пік ${iqFormatNumber(sp.peakDb, 1)} дБ @ ${iqFormatNumber(sp.peakOffsetHz / 1000.0, 1)} кГц",
                            color = IqMuted,
                            fontSize = 9.sp,
                            modifier = Modifier.align(Alignment.TopEnd).padding(5.dp),
                        )
                    }
                }

                Box(
                    Modifier.fillMaxWidth().height(185.dp).padding(top = 5.dp)
                        .background(Color(0xFF0A0F17), RoundedCornerShape(10.dp))
                        .border(1.dp, IqBorder, RoundedCornerShape(10.dp)),
                    contentAlignment = Alignment.Center,
                ) {
                    val bmp = waterfallBitmap
                    if (bmp != null) {
                        Image(
                            bitmap = bmp,
                            contentDescription = null,
                            contentScale = ContentScale.FillBounds,
                            modifier = Modifier.fillMaxSize().clip(RoundedCornerShape(10.dp)),
                        )
                    } else {
                        CircularProgressIndicator(
                            color = IqAccent,
                            strokeWidth = 2.dp,
                            modifier = Modifier.size(24.dp),
                        )
                    }
                    Text(
                        "Водоспад · ${current.name}",
                        color = IqMuted,
                        fontSize = 9.sp,
                        modifier = Modifier.align(Alignment.TopStart).padding(5.dp),
                    )
                }

                Slider(
                    value = positionSec.coerceIn(0f, maxTime),
                    onValueChange = {
                        if (playing) {
                            audioPlayer.stop()
                            playing = false
                        }
                        positionSec = it
                        displayTime = it
                    },
                    onValueChangeFinished = {
                        spectrumRequestTime = positionSec
                    },
                    valueRange = 0f..maxTime,
                    modifier = Modifier.fillMaxWidth().padding(top = 2.dp),
                )
                Text(
                    "${iqFormatTime(positionSec.toDouble())} / ${iqFormatTime(current.durationS)}" +
                        " · Fs ${iqFormatNumber(current.sampleRate / 1e6, 3)} МГц" +
                        " · ${iqFormatFreqRange(current.centerFreq, current.sampleRate)}",
                    color = IqMuted,
                    fontSize = 10.sp,
                )

                Row(
                    Modifier.fillMaxWidth().padding(top = 2.dp).horizontalScroll(rememberScrollState()),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("FFT", color = IqMuted, fontSize = 10.sp)
                    IQ_FFTS.forEach { size ->
                        TextButton(onClick = {
                            if (fft != size) {
                                stopPlaybackAtCurrent()
                                fft = size
                            }
                        }) {
                            Text(
                                size.toString(),
                                fontSize = 10.sp,
                                color = if (fft == size) IqAccent else IqMuted,
                                fontWeight = if (fft == size) FontWeight.Bold else FontWeight.Normal,
                            )
                        }
                    }
                    Spacer(Modifier.width(6.dp))
                    Text("Усередн.", color = IqMuted, fontSize = 10.sp)
                    IQ_AVGS.forEach { value ->
                        TextButton(onClick = {
                            if (avg != value) {
                                stopPlaybackAtCurrent()
                                avg = value
                            }
                        }) {
                            Text(
                                value.toString(),
                                fontSize = 10.sp,
                                color = if (avg == value) IqAccent else IqMuted,
                                fontWeight = if (avg == value) FontWeight.Bold else FontWeight.Normal,
                            )
                        }
                    }
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(
                            checked = flatten,
                            onCheckedChange = {
                                if (flatten != it) {
                                    stopPlaybackAtCurrent()
                                    flatten = it
                                }
                            },
                        )
                        Text("Рівний шум", color = IqMuted, fontSize = 10.sp)
                    }
                }

                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Text("Демодуляція", color = IqMuted, fontSize = 10.sp)
                    ExposedDropdownMenuBox(
                        expanded = modeMenu,
                        onExpandedChange = { modeMenu = !modeMenu },
                        modifier = Modifier.width(112.dp),
                    ) {
                        OutlinedTextField(
                            value = mode,
                            onValueChange = {},
                            readOnly = true,
                            singleLine = true,
                            label = { Text("Режим", fontSize = 9.sp) },
                            textStyle = MaterialTheme.typography.bodySmall,
                            trailingIcon = { ExposedDropdownMenuDefaults.TrailingIcon(expanded = modeMenu) },
                            modifier = Modifier.menuAnchor(),
                        )
                        ExposedDropdownMenu(expanded = modeMenu, onDismissRequest = { modeMenu = false }) {
                            IQ_ANALYSIS_MODES.forEach { item ->
                                DropdownMenuItem(
                                    text = { Text(item, fontSize = 12.sp) },
                                    onClick = {
                                        modeMenu = false
                                        stopPlaybackAtCurrent()
                                        mode = item
                                        bwKhz = iqFormatNumber(iqDefaultBwKhz(item), 1)
                                    },
                                )
                            }
                        }
                    }
                    OutlinedTextField(
                        value = bwKhz,
                        onValueChange = { bwKhz = it },
                        singleLine = true,
                        label = { Text("Смуга, кГц", fontSize = 9.sp) },
                        textStyle = MaterialTheme.typography.bodySmall,
                        modifier = Modifier.width(108.dp),
                    )
                    OutlinedTextField(
                        value = offsetKhz,
                        onValueChange = { offsetKhz = it },
                        singleLine = true,
                        label = { Text("VFO, кГц", fontSize = 9.sp) },
                        textStyle = MaterialTheme.typography.bodySmall,
                        modifier = Modifier.width(108.dp),
                    )
                }

                Row(
                    Modifier.fillMaxWidth().padding(top = 6.dp).horizontalScroll(rememberScrollState()),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Button(onClick = {
                        val currentSession = session ?: return@Button
                        if (playing) {
                            val pos = audioPlayer.positionSec.toFloat()
                            audioPlayer.stop()
                            playing = false
                            positionSec = pos
                            displayTime = pos
                            spectrumRequestTime = pos
                        } else {
                            val offsetHz = iqParseNumber(offsetKhz) * 1000.0
                            val bwHz = iqParseNumber(bwKhz, 12.5).coerceAtLeast(0.1) * 1000.0
                            if (abs(offsetHz) > currentSession.sampleRate * 0.5) {
                                error = "VFO поза смугою IQ-файлу"
                                return@Button
                            }
                            var start = positionSec.toDouble()
                            if (start >= currentSession.durationS - 0.05 || start < 0.0) {
                                start = 0.0
                                positionSec = 0f
                                displayTime = 0f
                                spectrumRequestTime = 0f
                            }
                            error = ""
                            audioPlayer.play(baseUrl, currentSession, start, offsetHz, mode, bwHz)
                            playing = true
                        }
                    }) {
                        Text(if (playing) "⏸ Пауза" else "▶ Відтворити", fontSize = 12.sp)
                    }
                    OutlinedButton(onClick = {
                        audioPlayer.stop()
                        playing = false
                        positionSec = 0f
                        displayTime = 0f
                        spectrumRequestTime = 0f
                    }) {
                        Text("⏹ Стоп", fontSize = 12.sp)
                    }
                    OutlinedButton(
                        onClick = {
                            val currentSession = session ?: return@OutlinedButton
                            scope.launch {
                                scanning = true
                                error = ""
                                try {
                                    scanSignals = IqRest.scan(baseUrl, currentSession.iqId, 4096, 10.0)
                                    status = if (scanSignals.isEmpty()) {
                                        "Сигналів не знайдено"
                                    } else {
                                        "Знайдено сигналів: ${scanSignals.size}"
                                    }
                                } catch (exc: Exception) {
                                    error = "Скан: ${exc.message ?: exc}"
                                } finally {
                                    scanning = false
                                }
                            }
                        },
                        enabled = !scanning,
                    ) {
                        Text(if (scanning) "Сканування…" else "🔍 Сканувати", fontSize = 12.sp)
                    }
                }

                if (scanSignals.isNotEmpty()) {
                    Column(
                        Modifier.fillMaxWidth().padding(top = 6.dp)
                            .background(IqPanel, RoundedCornerShape(10.dp))
                            .border(1.dp, IqBorder, RoundedCornerShape(10.dp))
                            .padding(8.dp),
                    ) {
                        Text(
                            "Знайдені сигнали (натисніть, щоб налаштувати VFO)",
                            color = IqMuted,
                            fontSize = 10.sp,
                        )
                        scanSignals.forEach { sig ->
                            Text(
                                formatIqScanSignal(sig, current.centerFreq),
                                color = IqText,
                                fontSize = 11.sp,
                                modifier = Modifier.fillMaxWidth()
                                    .clickable {
                                        stopPlaybackAtCurrent()
                                        offsetKhz = iqFormatNumber(sig.offsetHz / 1000.0, 1)
                                    }
                                    .padding(vertical = 4.dp),
                            )
                        }
                    }
                }
            } else {
                Box(
                    Modifier.fillMaxWidth().height(140.dp).padding(top = 10.dp)
                        .background(IqPanel, RoundedCornerShape(10.dp))
                        .border(1.dp, IqBorder, RoundedCornerShape(10.dp)),
                    contentAlignment = Alignment.Center,
                ) {
                    Text("Виберіть IQ-запис для аналізу", color = IqMuted, fontSize = 12.sp)
                }
            }
        }
    }

    if (showManager) {
        IqManagerDialog(
            baseUrl = baseUrl,
            onDismiss = {
                showManager = false
                refreshTick++
            },
            onChanged = {
                refreshTick++
                SdrService.send(context, SdrService.ACTION_IQ_REFRESH)
            },
            onDeleteRequested = { kind, target -> deleteRows(kind, target) },
        )
    }
}
