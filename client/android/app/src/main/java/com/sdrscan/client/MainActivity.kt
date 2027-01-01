// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.media.MediaPlayer
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.Checkbox
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExposedDropdownMenuBox
import androidx.compose.material3.ExposedDropdownMenuDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.Tab
import androidx.compose.material3.TabRow
import androidx.compose.material3.ScrollableTabRow
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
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
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.drawscope.clipRect
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.util.Locale
import kotlin.math.abs
import kotlin.math.roundToInt
import kotlin.math.roundToLong

private val Accent = Color(0xFF39D98A)
private val Danger = Color(0xFFFF5D5D)
private val Muted = Color(0xFF8B98A5)

private var mediaPlayer: MediaPlayer? = null

class MainActivity : ComponentActivity() {
    private val notifications =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        if (Build.VERSION.SDK_INT >= 33) {
            notifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        }

        val prefs = getSharedPreferences("sdrscan", MODE_PRIVATE)
        val host = prefs.getString("host", "192.168.0.108") ?: "192.168.0.108"
        val port = prefs.getInt("port", SdrService.DEFAULT_PORT)

        setContent {
            SdrScanTheme {
                App(host, port)
            }
        }
    }
}

@Composable
fun SdrScanTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = darkColorScheme(
            primary = Accent,
            onPrimary = Color(0xFF04110A),
            background = Color(0xFF0B1016),
            onBackground = Color(0xFFE6EDF3),
            surface = Color(0xFF141C26),
            onSurface = Color(0xFFE6EDF3),
            surfaceVariant = Color(0xFF1B2532),
            onSurfaceVariant = Color(0xFFE6EDF3),
        ),
    ) {
        androidx.compose.material3.Surface(
            modifier = Modifier.fillMaxSize(),
            color = MaterialTheme.colorScheme.background,
            contentColor = MaterialTheme.colorScheme.onBackground,
        ) {
            content()
        }
    }
}

@Composable
private fun TopBarField(
    value: String,
    onValueChange: (String) -> Unit,
    width: androidx.compose.ui.unit.Dp,
    placeholder: String,
) {
    BasicTextField(
        value = value,
        onValueChange = onValueChange,
        singleLine = true,
        textStyle = TextStyle(color = Color(0xFFE6EDF3), fontSize = 11.sp),
        cursorBrush = SolidColor(Accent),
        modifier = Modifier
            .width(width)
            .height(30.dp)
            .clip(RoundedCornerShape(6.dp))
            .background(Color(0xFF0F1720))
            .border(1.dp, Color(0xFF263548), RoundedCornerShape(6.dp))
            .padding(horizontal = 7.dp, vertical = 6.dp),
        decorationBox = { inner ->
            Box(contentAlignment = Alignment.CenterStart) {
                if (value.isEmpty()) {
                    Text(placeholder, color = Muted, fontSize = 10.sp, maxLines = 1)
                }
                inner()
            }
        },
    )
}

@Composable
fun App(initialHost: String, initialPort: Int) {
    val context = LocalContext.current
    val prefs = remember { context.getSharedPreferences("sdrscan", android.content.Context.MODE_PRIVATE) }
    val connected by SdrState.connected.collectAsState()
    val status by SdrState.status.collectAsState()
    val profile by SdrState.profile.collectAsState()
    val signals by SdrState.signals.collectAsState()
    val local by SdrState.local.collectAsState()
    val message by SdrState.message.collectAsState()
    val update by SdrState.update.collectAsState()

    LaunchedEffect(Unit) {
        val info = withContext(Dispatchers.IO) { Updater.check(context) }
        if (info != null) SdrState.update.value = info
    }

    var host by remember { mutableStateOf(initialHost) }
    var port by remember { mutableStateOf(initialPort.toString()) }
    var tab by remember { mutableStateOf(0) }

    // Live spectrum frames only while the Spectrum tab is visible; the server
    // pauses them for this client otherwise (saves Wi-Fi/mobile traffic).
    LaunchedEffect(tab, connected) {
        if (connected) {
            SdrService.send(context, SdrService.ACTION_SPECTRUM_SUBSCRIBE) {
                putExtra(SdrService.EXTRA_ON, tab == 1)
            }
        }
    }

    val isTv = remember {
        context.packageManager.hasSystemFeature(PackageManager.FEATURE_LEANBACK) ||
            context.packageManager.hasSystemFeature(PackageManager.FEATURE_TELEVISION)
    }
    val tabTitles = listOf(
        "Сканер", "Спектр", "Профіль", "Пристрої", "UVD-декодер",
        "Аналіз", "IQ-аналіз", "Записи",
    )
    val connect: () -> Unit = {
        if (connected) {
            SdrService.send(context, SdrService.ACTION_DISCONNECT)
        } else {
            val parsed = port.toIntOrNull() ?: SdrService.DEFAULT_PORT
            val cleanHost = host.trim()
            if (cleanHost.isEmpty()) {
                SdrState.message.value = "вкажіть IP сервера"
            } else {
                prefs.edit()
                    .putString("host", cleanHost)
                    .putInt("port", parsed)
                    .apply()
                SdrService.send(context, SdrService.ACTION_CONNECT) {
                    putExtra(SdrService.EXTRA_URL, "http://$cleanHost:$parsed")
                }
            }
        }
    }
    val tabContent: @Composable () -> Unit = {
        when (tab) {
            0 -> ScannerTab(status, signals)
            1 -> SpectrumTab(status, profile)
            2 -> ProfileTab(profile, status)
            3 -> DevicesTab(status)
            4 -> UvdTab(status)
            5 -> AnalysisTab(signals, local)
            6 -> IqAnalysisTab()
            else -> RecordingsTab(signals, local)
        }
    }

    BoxWithConstraints(
        Modifier
            .fillMaxSize()
            .background(MaterialTheme.colorScheme.background)
            .safeDrawingPadding(),
    ) {
        val wide = maxWidth >= 840.dp || isTv
        if (wide) {
            Column(Modifier.fillMaxSize()) {
                Row(
                    Modifier
                        .fillMaxWidth()
                        .height(46.dp)
                        .background(Color(0xFF0F1720))
                        .padding(horizontal = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("SDR", fontWeight = FontWeight.Bold, fontSize = 15.sp, color = Color(0xFFE6EDF3))
                    Text("Scan", color = Accent, fontWeight = FontWeight.Bold, fontSize = 15.sp)
                    Spacer(Modifier.width(8.dp))
                    Row(
                        Modifier.weight(1f).fillMaxHeight(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(2.dp),
                    ) {
                        tabTitles.forEachIndexed { index, title ->
                            val selected = tab == index
                            Box(
                                Modifier
                                    .weight(1f)
                                    .fillMaxHeight()
                                    .clip(RoundedCornerShape(6.dp))
                                    .background(if (selected) Accent else Color.Transparent)
                                    .clickable { tab = index },
                                contentAlignment = Alignment.Center,
                            ) {
                                Text(
                                    title,
                                    color = if (selected) Color(0xFF04110A) else Color(0xFFB8C7D6),
                                    fontSize = 11.sp,
                                    fontWeight = if (selected) FontWeight.SemiBold else FontWeight.Normal,
                                    maxLines = 1,
                                )
                            }
                        }
                    }
                    Spacer(Modifier.width(8.dp))
                    TopBarField(host, { host = it }, width = if (isTv) 118.dp else 130.dp, placeholder = "IP")
                    Text(":", color = Muted, fontSize = 11.sp, modifier = Modifier.padding(horizontal = 2.dp))
                    TopBarField(port, { port = it }, width = 48.dp, placeholder = "порт")
                    Spacer(Modifier.width(5.dp))
                    Button(
                        onClick = connect,
                        modifier = Modifier.height(30.dp),
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp),
                        shape = RoundedCornerShape(6.dp),
                    ) { Text(if (connected) "Off" else "On", fontSize = 11.sp) }
                    Spacer(Modifier.width(7.dp))
                    Box(
                        Modifier
                            .size(7.dp)
                            .clip(RoundedCornerShape(50))
                            .background(if (connected) Accent else Danger),
                    )
                    Spacer(Modifier.width(4.dp))
                    Text(
                        if (connected) "online" else "offline",
                        color = if (connected) Accent else Danger,
                        fontSize = 10.sp,
                    )
                }
                if (message.isNotBlank()) {
                    Text(
                        message,
                        color = Color(0xFFFFB020),
                        fontSize = 10.sp,
                        maxLines = 1,
                        modifier = Modifier
                            .fillMaxWidth()
                            .background(Color(0xFF0F1720))
                            .padding(horizontal = 10.dp, vertical = 2.dp),
                    )
                }
                update?.let { info ->
                    Text(
                        "⬇ Доступне оновлення ${info.version} — завантажити",
                        color = Color(0xFF04110A),
                        fontSize = 10.sp,
                        fontWeight = FontWeight.SemiBold,
                        modifier = Modifier
                            .fillMaxWidth()
                            .background(Accent)
                            .clickable { Updater.openUrl(context, info.downloadUrl) }
                            .padding(horizontal = 10.dp, vertical = 3.dp),
                    )
                }
                Box(Modifier.weight(1f).fillMaxWidth().padding(horizontal = 6.dp, vertical = 4.dp)) {
                    val baseDensity = LocalDensity.current
                    CompositionLocalProvider(
                        LocalDensity provides if (isTv) {
                            Density(baseDensity.density / 1.18f, baseDensity.fontScale)
                        } else {
                            baseDensity
                        },
                    ) {
                        tabContent()
                    }
                }
            }
        } else {
            Column(Modifier.fillMaxSize().padding(horizontal = 10.dp, vertical = 6.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("SDR", fontWeight = FontWeight.Bold, fontSize = 20.sp, color = Color(0xFFE6EDF3))
                    Text("Scan", color = Accent, fontWeight = FontWeight.Bold, fontSize = 20.sp)
                    Spacer(Modifier.weight(1f))
                    Text(
                        if (connected) "online" else "offline",
                        color = if (connected) Accent else Danger,
                        fontSize = 12.sp,
                    )
                }

                Row(
                    Modifier.padding(top = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    OutlinedTextField(
                        value = host,
                        onValueChange = { host = it },
                        modifier = Modifier.weight(1f),
                        singleLine = true,
                        label = { Text("IP / хост") },
                    )
                    Spacer(Modifier.width(6.dp))
                    OutlinedTextField(
                        value = port,
                        onValueChange = { port = it },
                        modifier = Modifier.width(78.dp),
                        singleLine = true,
                        label = { Text("порт") },
                    )
                    Spacer(Modifier.width(6.dp))
                    Button(onClick = connect) { Text(if (connected) "Off" else "On") }
                }

                if (message.isNotBlank()) {
                    Text(
                        message,
                        color = Color(0xFFFFB020),
                        fontSize = 11.sp,
                        maxLines = 2,
                        modifier = Modifier.padding(top = 4.dp),
                    )
                }

                update?.let { info ->
                    Text(
                        "⬇ Доступне оновлення ${info.version} — завантажити",
                        color = Color(0xFF04110A),
                        fontSize = 12.sp,
                        fontWeight = FontWeight.SemiBold,
                        modifier = Modifier
                            .padding(top = 6.dp)
                            .fillMaxWidth()
                            .background(Accent, RoundedCornerShape(8.dp))
                            .clickable { Updater.openUrl(context, info.downloadUrl) }
                            .padding(horizontal = 10.dp, vertical = 7.dp),
                    )
                }

                Spacer(Modifier.height(8.dp))

                ScrollableTabRow(selectedTabIndex = tab, edgePadding = 0.dp) {
                    tabTitles.forEachIndexed { index, title ->
                        Tab(
                            selected = tab == index,
                            onClick = { tab = index },
                            text = { Text(title, fontSize = 11.sp, maxLines = 1) },
                        )
                    }
                }

                tabContent()
            }
        }
    }
}

/* ---------------------------------------------------------------------- */
/* Scanner                                                                */
/* ---------------------------------------------------------------------- */
@Composable
fun ScannerTab(status: Status, signals: List<Recording>) {
    if (LocalConfiguration.current.screenWidthDp >= 700) {
        TvScannerTab(status, signals)
    } else {
        ScannerPhoneTab(status, signals)
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun TvScannerTab(status: Status, signals: List<Recording>) {
    val context = LocalContext.current
    val live by SdrState.live.collectAsState()
    val manualRecord by SdrState.manualRecord.collectAsState()
    val local by SdrState.local.collectAsState()
    val profile by SdrState.profile.collectAsState()
    var tune by remember { mutableStateOf("103.8856") }
    var mode by remember { mutableStateOf("wfm") }
    var stepKhz by remember { mutableStateOf("5.0") }
    var modeMenu by remember { mutableStateOf(false) }
    var showFreqPanel by remember { mutableStateOf(false) }
    var showIgnoredDialog by remember { mutableStateOf(false) }
    var showRecordFilterDialog by remember { mutableStateOf(false) }
    var deleteAfterSync by remember { mutableStateOf(false) }
    val entries = remember { mutableStateListOf<UiEntry>() }
    var ignored by remember { mutableStateOf(profile.ignoredFreqs) }
    var ignoredInput by remember { mutableStateOf("") }
    var recFilterText by remember { mutableStateOf("33") }
    var recFilterDwell by remember { mutableStateOf("400") }
    var recFilterHang by remember { mutableStateOf("1200") }
    LaunchedEffect(profile) {
        entries.clear()
        entries.addAll(profile.entries.map { UiEntry.from(it) })
        ignored = profile.ignoredFreqs
    }
    val modes = listOf("nfm", "wfm", "am", "usb", "lsb", "p25", "dmr", "nxdn", "nxdn96")

    fun sendTune(mhz: Double) {
        if (mhz < 0.1 || mhz > 9000.0) return
        tune = String.format(Locale.US, "%.4f", mhz)
        SdrService.send(context, SdrService.ACTION_TUNE) {
            putExtra(SdrService.EXTRA_FREQ, (mhz * 1e6).toLong())
            putExtra(SdrService.EXTRA_MODE, mode.ifBlank { "nfm" })
        }
    }
    fun tuneStep(direction: Int) {
        val current = tune.replace(',', '.').toDoubleOrNull() ?: return
        val step = stepKhz.replace(',', '.').toDoubleOrNull() ?: 5.0
        sendTune(current + direction * step / 1000.0)
    }

    Column(Modifier.fillMaxSize().padding(top = 6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        // Windows-style top status card.
        Column(
            Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(10.dp))
                .background(Color(0xFF141C26))
                .padding(horizontal = 10.dp, vertical = 7.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    status.state,
                    fontSize = 10.sp,
                    color = if (status.state == "recording") Color(0xFF04110A) else Muted,
                    modifier = Modifier
                        .background(
                            if (status.state == "recording") Color(0xFFFFB020) else Color(0xFF1B2532),
                            RoundedCornerShape(8.dp),
                        )
                        .padding(horizontal = 8.dp, vertical = 3.dp),
                )
                Spacer(Modifier.width(10.dp))
                Text(
                    if (status.freq > 0) String.format("%.4f MHz", status.freq / 1e6) else "-",
                    fontSize = 24.sp,
                    fontWeight = FontWeight.Bold,
                    color = Color(0xFFE6EDF3),
                )
                Spacer(Modifier.width(8.dp))
                Text(status.mode.uppercase(), fontSize = 11.sp, color = Muted)
            }
            Spacer(Modifier.height(4.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Сила сигналу", color = Muted, fontSize = 10.sp, modifier = Modifier.width(92.dp))
                Text(
                    String.format(Locale.US, "%.1f dBFS", status.rssi),
                    color = Accent,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.width(90.dp),
                )
                MeterBar(
                    fraction = ((status.rssi + 120.0) / 120.0).toFloat(),
                    color = Accent,
                    modifier = Modifier.weight(1f),
                )
            }
            Row(Modifier.fillMaxWidth().padding(top = 3.dp), verticalAlignment = Alignment.CenterVertically) {
                Text("SNR", color = Muted, fontSize = 10.sp, modifier = Modifier.width(92.dp))
                Text(
                    String.format(Locale.US, "%.1f дБ", status.snr),
                    color = Color(0xFFE6EDF3),
                    fontSize = 11.sp,
                    modifier = Modifier.width(90.dp),
                )
                MeterBar(
                    fraction = (status.snr / 30.0).toFloat(),
                    color = Accent,
                    modifier = Modifier.weight(1f),
                )
            }
            Spacer(Modifier.height(6.dp))
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Button(
                    onClick = { SdrService.send(context, SdrService.ACTION_START) },
                    modifier = Modifier.height(32.dp),
                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp),
                ) { Text("▶ Сканувати", maxLines = 1, fontSize = 11.sp) }
                OutlinedButton(
                    onClick = { SdrService.send(context, SdrService.ACTION_STOP) },
                    modifier = Modifier.height(32.dp),
                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp),
                ) { Text("■ Стоп", maxLines = 1, fontSize = 11.sp) }
                OutlinedButton(
                    onClick = {
                        SdrService.send(
                            context,
                            if (live) SdrService.ACTION_LIVE_OFF else SdrService.ACTION_LIVE_ON,
                        )
                    },
                    modifier = Modifier.height(32.dp),
                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp),
                ) { Text(if (live) "● Live ON" else "● Live", maxLines = 1, fontSize = 11.sp) }
                Text("Ручна частота", color = Muted, fontSize = 10.sp)
                OutlinedTextField(
                    value = tune,
                    onValueChange = { tune = it },
                    modifier = Modifier.width(100.dp),
                    singleLine = true,
                    textStyle = TextStyle(fontSize = 11.sp),
                )
                Text("MHz", color = Muted, fontSize = 10.sp)
                OutlinedButton(
                    onClick = { tuneStep(-1) },
                    modifier = Modifier.height(30.dp),
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                ) { Text("▲", fontSize = 10.sp) }
                OutlinedButton(
                    onClick = { tuneStep(+1) },
                    modifier = Modifier.height(30.dp),
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                ) { Text("▼", fontSize = 10.sp) }
                Text("Крок", color = Muted, fontSize = 10.sp)
                OutlinedTextField(
                    value = stepKhz,
                    onValueChange = { stepKhz = it },
                    modifier = Modifier.width(58.dp),
                    singleLine = true,
                    textStyle = TextStyle(fontSize = 11.sp),
                )
                Text("кГц", color = Muted, fontSize = 10.sp)
                Text("Режим", color = Muted, fontSize = 10.sp)
                ExposedDropdownMenuBox(
                    expanded = modeMenu,
                    onExpandedChange = { modeMenu = it },
                    modifier = Modifier.width(92.dp),
                ) {
                    OutlinedButton(
                        onClick = { modeMenu = true },
                        modifier = Modifier.fillMaxWidth().height(30.dp).menuAnchor(),
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                    ) { Text(mode, fontSize = 11.sp, maxLines = 1) }
                    ExposedDropdownMenu(expanded = modeMenu, onDismissRequest = { modeMenu = false }) {
                        modes.forEach { option ->
                            DropdownMenuItem(
                                text = { Text(option, fontSize = 11.sp) },
                                onClick = {
                                    mode = option
                                    modeMenu = false
                                    SdrService.send(context, SdrService.ACTION_MODE) {
                                        putExtra(SdrService.EXTRA_MODE, option)
                                    }
                                },
                            )
                        }
                    }
                }
                OutlinedButton(
                    onClick = { tune.replace(',', '.').toDoubleOrNull()?.let { sendTune(it) } },
                    modifier = Modifier.height(32.dp),
                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp),
                ) { Text("Налаштувати", fontSize = 11.sp) }
                OutlinedButton(
                    onClick = {
                        SdrService.send(context, SdrService.ACTION_RECORD) {
                            putExtra(SdrService.EXTRA_RECORD_ON, !manualRecord)
                        }
                    },
                    modifier = Modifier.height(32.dp),
                    border = BorderStroke(1.dp, if (manualRecord) Danger else Accent),
                    colors = ButtonDefaults.outlinedButtonColors(
                        contentColor = if (manualRecord) Danger else Accent,
                    ),
                    contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp),
                ) { Text(if (manualRecord) "● Стоп запис" else "● Запис", fontSize = 11.sp) }
            }
        }

        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            OutlinedButton(
                onClick = { showFreqPanel = !showFreqPanel },
                modifier = Modifier.height(30.dp),
                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp),
            ) { Text(if (showFreqPanel) "▼ Налаштування частот" else "▶ Налаштування частот", fontSize = 10.sp) }
            OutlinedButton(
                onClick = { showIgnoredDialog = true },
                modifier = Modifier.height(30.dp),
                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp),
            ) { Text("Пропущені частоти…", fontSize = 10.sp) }
            OutlinedButton(
                onClick = { showRecordFilterDialog = true },
                modifier = Modifier.height(30.dp),
                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp),
            ) { Text("Фільтр запису…", fontSize = 10.sp) }
        }

        if (showFreqPanel) {
            Column(
                Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(10.dp))
                    .background(Color(0xFF141C26))
                    .padding(horizontal = 12.dp, vertical = 8.dp)
                    .heightIn(max = 250.dp)
                    .verticalScroll(rememberScrollState()),
            ) {
                Text("ПРОФІЛЬ СКАНУВАННЯ", color = Muted, fontSize = 10.sp, fontWeight = FontWeight.SemiBold)
                Text(
                    "Тип · Частота, MHz / діапазон: від — до, крок кГц · Режим · Назва",
                    color = Muted,
                    fontSize = 9.sp,
                    modifier = Modifier.padding(vertical = 4.dp),
                )
                entries.forEachIndexed { index, entry ->
                    EntryRow(
                        entry = entry,
                        onChange = { if (index in entries.indices) entries[index] = it },
                        onDelete = { if (index in entries.indices) entries.removeAt(index) },
                    )
                }
                Row(
                    Modifier.padding(top = 4.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    OutlinedButton(
                        onClick = { entries.add(UiEntry(kind = "freq")) },
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp),
                    ) { Text("+ Частота", fontSize = 10.sp) }
                    OutlinedButton(
                        onClick = {
                            entries.add(UiEntry(kind = "range", start = "144", end = "146", step = "12.5"))
                        },
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp),
                    ) { Text("+ Діапазон", fontSize = 10.sp) }
                    OutlinedButton(
                        onClick = { entries.clear() },
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp),
                    ) { Text("Очистити список", fontSize = 10.sp) }
                    Button(
                        onClick = {
                            val built = Profile(
                                name = profile.name,
                                entries = entries.mapNotNull { it.toEntry() },
                                ignoredFreqs = ignored,
                                squelchDb = profile.squelchDb,
                                minSignalMs = recFilterDwell.toIntOrNull() ?: profile.minSignalMs,
                                hangMs = recFilterHang.toIntOrNull() ?: profile.hangMs,
                            )
                            SdrService.send(context, SdrService.ACTION_PROFILE) {
                                putExtra(SdrService.EXTRA_PROFILE, built.toJson().toString())
                            }
                        },
                        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 2.dp),
                    ) { Text("Застосувати", fontSize = 10.sp) }
                    OutlinedButton(
                        onClick = { showIgnoredDialog = true },
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp),
                    ) { Text("Пропущені частоти…", fontSize = 10.sp) }
                    Text(
                        "профіль «${profile.name}», точок: ${entries.size}",
                        color = Muted,
                        fontSize = 9.sp,
                        modifier = Modifier.padding(start = 4.dp),
                    )
                }
            }
        }

        Row(
            Modifier.weight(1f).fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            // Server recordings panel.
            Column(
                Modifier
                    .weight(1f)
                    .fillMaxHeight()
                    .clip(RoundedCornerShape(10.dp))
                    .background(Color(0xFF0E151D))
                    .padding(8.dp),
            ) {
                Text("ЗАПИСИ (СЕРВЕР)", color = Muted, fontSize = 10.sp, fontWeight = FontWeight.SemiBold)
                LazyColumn(Modifier.weight(1f).padding(top = 4.dp)) {
                    items(signals) { rec ->
                        RecordingRow(rec) {
                            playSource("${SdrState.baseUrl.value}/api/recordings/${rec.id}/audio")
                        }
                    }
                    if (signals.isEmpty()) item {
                        Text("Записів немає", color = Muted, fontSize = 11.sp)
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    OutlinedButton(
                        onClick = {
                            signals.firstOrNull()?.let { rec ->
                                playSource("${SdrState.baseUrl.value}/api/recordings/${rec.id}/audio")
                            }
                        },
                        modifier = Modifier.height(28.dp),
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                    ) { Text("▶ Відтворити", fontSize = 10.sp) }
                    OutlinedButton(
                        onClick = { mediaPlayer?.pause() },
                        modifier = Modifier.height(28.dp),
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                    ) { Text("Ⅱ Пауза", fontSize = 10.sp) }
                }
            }
            // Local recordings panel.
            Column(
                Modifier
                    .weight(1f)
                    .fillMaxHeight()
                    .clip(RoundedCornerShape(10.dp))
                    .background(Color(0xFF0E151D))
                    .padding(8.dp),
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        "ЛОКАЛЬНІ ЗАПИСИ",
                        color = Muted,
                        fontSize = 10.sp,
                        fontWeight = FontWeight.SemiBold,
                        modifier = Modifier.weight(1f),
                    )
                    OutlinedButton(
                        onClick = { SdrService.send(context, SdrService.ACTION_SYNC) },
                        modifier = Modifier.height(28.dp),
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                    ) { Text("⟳ Синхронізувати", fontSize = 10.sp) }
                }
                Text("додано: ${local.size}", color = Muted, fontSize = 10.sp)
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Checkbox(checked = deleteAfterSync, onCheckedChange = { deleteAfterSync = it })
                    Text("Видаляти з сервера після синхронізації", color = Muted, fontSize = 10.sp)
                }
                LazyColumn(Modifier.weight(1f).padding(top = 2.dp)) {
                    items(local) { rec ->
                        Row(
                            Modifier.fillMaxWidth().padding(vertical = 2.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                rec.display(),
                                color = Color(0xFFE6EDF3),
                                fontSize = 11.sp,
                                modifier = Modifier.weight(1f),
                            )
                            TextButton(onClick = { if (rec.path.isNotBlank()) playSource(rec.path) }) {
                                Text("▶", fontSize = 11.sp)
                            }
                            TextButton(onClick = {
                                SdrService.send(context, SdrService.ACTION_DELETE) {
                                    putExtra(SdrService.EXTRA_ID, rec.id)
                                }
                            }) { Text("✕", fontSize = 11.sp) }
                        }
                    }
                    if (local.isEmpty()) item {
                        Text("Локальних записів немає", color = Muted, fontSize = 11.sp)
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    OutlinedButton(
                        onClick = { local.firstOrNull()?.let { if (it.path.isNotBlank()) playSource(it.path) } },
                        modifier = Modifier.height(28.dp),
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                    ) { Text("▶ Відтворити", fontSize = 10.sp) }
                    OutlinedButton(
                        onClick = { mediaPlayer?.pause() },
                        modifier = Modifier.height(28.dp),
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                    ) { Text("Ⅱ Пауза", fontSize = 10.sp) }
                    OutlinedButton(
                        onClick = { SdrService.send(context, SdrService.ACTION_CLEAR) },
                        modifier = Modifier.height(28.dp),
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                    ) { Text("🧹 Очистити", fontSize = 10.sp) }
                }
            }
        }
    }

    if (showIgnoredDialog) {
        AlertDialog(
            onDismissRequest = { showIgnoredDialog = false },
            title = { Text("Пропущені частоти") },
            text = {
                Column(Modifier.width(520.dp)) {
                    Text(
                        "Ці частоти сканер і далі бачить на спектрі й перевіряє, але не створює для них нових записів.",
                        color = Muted,
                        fontSize = 10.sp,
                    )
                    Spacer(Modifier.height(6.dp))
                    Column(
                        Modifier
                            .fillMaxWidth()
                            .heightIn(max = 220.dp)
                            .verticalScroll(rememberScrollState()),
                    ) {
                        if (ignored.isEmpty()) {
                            Text("Список порожній — жодна частота не пропускається.", color = Muted, fontSize = 11.sp)
                        }
                        ignored.forEach { hz ->
                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                Text(String.format(Locale.US, "%.4f MHz", hz / 1e6), color = Color(0xFFE6EDF3), fontSize = 12.sp, modifier = Modifier.weight(1f))
                                TextButton(onClick = { ignored = ignored - hz }) { Text("✕") }
                            }
                        }
                    }
                    Spacer(Modifier.height(6.dp))
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        OutlinedTextField(
                            value = ignoredInput,
                            onValueChange = { ignoredInput = it },
                            modifier = Modifier.weight(1f),
                            singleLine = true,
                            label = { Text("Частота, МГц", fontSize = 10.sp) },
                        )
                        Button(onClick = {
                            val v = ignoredInput.replace(',', '.').toDoubleOrNull()
                            if (v != null && v > 0.0) {
                                val hz = Math.round(v * 1e6)
                                if (hz !in ignored) ignored = ignored + hz
                                ignoredInput = ""
                            }
                        }) { Text("Додати", fontSize = 11.sp) }
                    }
                }
            },
            confirmButton = {
                Button(onClick = {
                    val updated = profile.copy(ignoredFreqs = ignored)
                    SdrService.send(context, SdrService.ACTION_PROFILE) {
                        putExtra(SdrService.EXTRA_PROFILE, updated.toJson().toString())
                    }
                    showIgnoredDialog = false
                }) { Text("Зберегти") }
            },
            dismissButton = {
                Row {
                    TextButton(onClick = { ignored = emptyList() }) { Text("Очистити все") }
                    TextButton(onClick = { showIgnoredDialog = false }) { Text("Скасувати") }
                }
            },
        )
    }
    if (showRecordFilterDialog) {
        AlertDialog(
            onDismissRequest = { showRecordFilterDialog = false },
            title = { Text("Фільтр запису") },
            text = {
                Column(Modifier.width(560.dp)) {
                    Text(
                        "Що вважати сигналом і записувати. Більші пороги — суворіше: менше хибних записів, але можна пропустити слабкий сигнал. Зміни діють одразу після «Застосувати».",
                        color = Muted,
                        fontSize = 10.sp,
                    )
                    Spacer(Modifier.height(8.dp))
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        OutlinedTextField(
                            value = recFilterText,
                            onValueChange = { recFilterText = it.filter { ch -> ch.isDigit() } },
                            modifier = Modifier.weight(1f),
                            singleLine = true,
                            label = { Text("Частка блоків, %", fontSize = 10.sp) },
                        )
                        OutlinedTextField(
                            value = recFilterDwell,
                            onValueChange = { recFilterDwell = it.filter { ch -> ch.isDigit() } },
                            modifier = Modifier.weight(1f),
                            singleLine = true,
                            label = { Text("Мін. сигнал, мс", fontSize = 10.sp) },
                        )
                        OutlinedTextField(
                            value = recFilterHang,
                            onValueChange = { recFilterHang = it.filter { ch -> ch.isDigit() } },
                            modifier = Modifier.weight(1f),
                            singleLine = true,
                            label = { Text("Утримання, мс", fontSize = 10.sp) },
                        )
                    }
                    Spacer(Modifier.height(8.dp))
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Checkbox(checked = deleteAfterSync, onCheckedChange = { deleteAfterSync = it })
                        Text("Видаляти з сервера після синхронізації", color = Color(0xFFE6EDF3), fontSize = 11.sp)
                    }
                    Text("Пороги застосовуються до профілю сканування (мін. сигнал / утримання).", color = Muted, fontSize = 9.sp)
                }
            },
            confirmButton = {
                Button(onClick = {
                    val updated = profile.copy(
                        minSignalMs = recFilterDwell.toIntOrNull() ?: profile.minSignalMs,
                        hangMs = recFilterHang.toIntOrNull() ?: profile.hangMs,
                    )
                    SdrService.send(context, SdrService.ACTION_PROFILE) {
                        putExtra(SdrService.EXTRA_PROFILE, updated.toJson().toString())
                    }
                    showRecordFilterDialog = false
                }) { Text("Застосувати") }
            },
            dismissButton = {
                Row {
                    TextButton(onClick = {
                        recFilterText = "33"
                        recFilterDwell = profile.minSignalMs.toString()
                        recFilterHang = profile.hangMs.toString()
                    }) { Text("Скинути зміни") }
                    TextButton(onClick = { showRecordFilterDialog = false }) { Text("Закрити") }
                }
            },
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ScannerPhoneTab(status: Status, signals: List<Recording>) {
    val context = LocalContext.current
    val live by SdrState.live.collectAsState()
    val manualRecord by SdrState.manualRecord.collectAsState()
    var tune by remember { mutableStateOf("103.8856") }
    var mode by remember { mutableStateOf("wfm") }
    var stepKhz by remember { mutableStateOf("5.0") }
    var modeMenu by remember { mutableStateOf(false) }
    val modes = listOf("nfm", "wfm", "am", "usb", "lsb", "p25", "dmr", "nxdn", "nxdn96")

    fun sendTune(mhz: Double) {
        if (mhz < 0.1 || mhz > 9000.0) return
        tune = String.format(Locale.US, "%.4f", mhz)
        SdrService.send(context, SdrService.ACTION_TUNE) {
            putExtra(SdrService.EXTRA_FREQ, (mhz * 1e6).toLong())
            putExtra(SdrService.EXTRA_MODE, mode.ifBlank { "nfm" })
        }
    }

    fun tuneStep(direction: Int) {
        val current = tune.replace(',', '.').toDoubleOrNull() ?: return
        val step = stepKhz.replace(',', '.').toDoubleOrNull() ?: 5.0
        sendTune(current + direction * step / 1000.0)
    }

    Column(Modifier.fillMaxSize().padding(top = 8.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                status.state,
                fontSize = 11.sp,
                color = if (status.state == "recording") Color(0xFF04110A) else Muted,
                modifier = Modifier
                    .background(
                        if (status.state == "recording") Color(0xFFFFB020) else Color(0xFF1B2532),
                        RoundedCornerShape(8.dp),
                    )
                    .padding(horizontal = 8.dp, vertical = 3.dp),
            )
            Spacer(Modifier.width(10.dp))
            Text(
                if (status.freq > 0) String.format("%.4f MHz", status.freq / 1e6) else "—",
                fontSize = 22.sp,
                fontWeight = FontWeight.Bold,
                color = Color(0xFFE6EDF3),
            )
            Spacer(Modifier.width(8.dp))
            Text(status.mode.uppercase(), fontSize = 11.sp, color = Muted)
        }

        Text(
            "Сила сигналу: ${"%.1f".format(status.rssi)} dBFS",
            fontSize = 12.sp,
            fontWeight = FontWeight.SemiBold,
            color = Accent,
            modifier = Modifier.padding(top = 6.dp),
        )
        MeterBar(
            fraction = ((status.rssi + 120.0) / 120.0).toFloat(),
            color = Accent,
            modifier = Modifier.fillMaxWidth().padding(top = 2.dp),
        )
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.SpaceBetween,
        ) {
            listOf("-120 dB", "-100", "-80", "-60", "-40", "-20", "0 dB").forEach {
                Text(it, color = Muted, fontSize = 8.sp)
            }
        }
        Row(
            Modifier.fillMaxWidth().padding(top = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                "SNR: ${"%.1f".format(status.snr)} дБ",
                fontSize = 12.sp,
                fontWeight = FontWeight.SemiBold,
                color = Color(0xFFE6EDF3),
                modifier = Modifier.width(104.dp),
            )
            MeterBar(
                fraction = (status.snr / 30.0).toFloat(),
                color = Accent,
                modifier = Modifier.weight(1f),
            )
        }

        if (status.mode in listOf("p25", "dmr", "nxdn", "nxdn96")) {
            val dec = status.decoder
            val modeName = status.mode.uppercase()
            val decoderLine = when {
                dec == null -> "Декодер $modeName: немає даних від сервера"
                !dec.available -> "Декодер $modeName: DSD-FME не знайдено на сервері"
                !dec.running -> "Декодер $modeName: запуск…"
                else -> buildList {
                    add("Декодер $modeName")
                    add(if (dec.sync) "синхронізація ✓" else "очікування сигналу")
                    if (dec.trunking) add("транкинг")
                    dec.nac?.let { add("NAC $it") }
                    dec.ran?.let { add("RAN $it") }
                    dec.cc?.let { add("CC $it") }
                    dec.tg?.let { add("TG $it") }
                    dec.src?.let { add("SRC $it") }
                }.joinToString(" · ")
            }
            Text(
                decoderLine,
                fontSize = 11.sp,
                color = Muted,
                modifier = Modifier.padding(top = 3.dp),
            )
        }

        Row(
            Modifier.fillMaxWidth().padding(top = 10.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Button(
                onClick = { SdrService.send(context, SdrService.ACTION_START) },
                modifier = Modifier.weight(1.2f),
                contentPadding = PaddingValues(horizontal = 4.dp, vertical = 8.dp),
            ) { Text("Сканувати", maxLines = 1, fontSize = 13.sp) }

            OutlinedButton(
                onClick = { SdrService.send(context, SdrService.ACTION_STOP) },
                modifier = Modifier.weight(1f),
                contentPadding = PaddingValues(horizontal = 4.dp, vertical = 8.dp),
            ) { Text("Стоп", maxLines = 1, fontSize = 13.sp) }

            Button(
                onClick = {
                    SdrService.send(
                        context,
                        if (live) SdrService.ACTION_LIVE_OFF else SdrService.ACTION_LIVE_ON
                    )
                },
                modifier = Modifier.weight(1f),
                contentPadding = PaddingValues(horizontal = 4.dp, vertical = 8.dp),
            ) { Text(if (live) "Live ON" else "Live", maxLines = 1, fontSize = 13.sp) }
        }

        Row(
            Modifier.padding(top = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            OutlinedTextField(
                value = tune,
                onValueChange = { tune = it },
                modifier = Modifier.weight(1f),
                singleLine = true,
                label = { Text("MHz") },
            )

            ExposedDropdownMenuBox(
                expanded = modeMenu,
                onExpandedChange = { modeMenu = it },
                modifier = Modifier.width(118.dp),
            ) {
                OutlinedTextField(
                    value = mode,
                    onValueChange = {},
                    readOnly = true,
                    singleLine = true,
                    label = { Text("режим") },
                    trailingIcon = {
                        ExposedDropdownMenuDefaults.TrailingIcon(expanded = modeMenu)
                    },
                    modifier = Modifier.menuAnchor(),
                )
                ExposedDropdownMenu(
                    expanded = modeMenu,
                    onDismissRequest = { modeMenu = false },
                ) {
                    modes.forEach { option ->
                        DropdownMenuItem(
                            text = { Text(option) },
                            onClick = {
                                mode = option
                                modeMenu = false
                                SdrService.send(context, SdrService.ACTION_MODE) {
                                    putExtra(SdrService.EXTRA_MODE, option)
                                }
                            },
                        )
                    }
                }
            }
        }

        Row(
            Modifier.padding(top = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            OutlinedButton(
                onClick = { tuneStep(-1) },
                modifier = Modifier.width(48.dp),
                contentPadding = PaddingValues(0.dp),
            ) { Text("◀") }

            OutlinedTextField(
                value = stepKhz,
                onValueChange = { stepKhz = it },
                modifier = Modifier.width(96.dp),
                singleLine = true,
                label = { Text("крок, кГц", fontSize = 10.sp) },
            )

            OutlinedButton(
                onClick = { tuneStep(+1) },
                modifier = Modifier.width(48.dp),
                contentPadding = PaddingValues(0.dp),
            ) { Text("▶") }

            Text("крок", color = Muted, fontSize = 11.sp)
        }

        Row(
            Modifier.fillMaxWidth().padding(top = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Button(
                onClick = { tune.replace(',', '.').toDoubleOrNull()?.let { sendTune(it) } },
                modifier = Modifier.weight(1f),
                contentPadding = PaddingValues(horizontal = 4.dp, vertical = 8.dp),
            ) { Text("Налаштувати", maxLines = 1, fontSize = 13.sp) }

            OutlinedButton(
                onClick = {
                    SdrService.send(context, SdrService.ACTION_RECORD) {
                        putExtra(SdrService.EXTRA_RECORD_ON, !manualRecord)
                    }
                },
                modifier = Modifier.weight(1f),
                border = BorderStroke(1.dp, if (manualRecord) Danger else Accent),
                colors = ButtonDefaults.outlinedButtonColors(
                    contentColor = if (manualRecord) Danger else Accent,
                ),
                contentPadding = PaddingValues(horizontal = 4.dp, vertical = 8.dp),
            ) {
                Text(
                    if (manualRecord) "■ Стоп запису" else "● Запис",
                    maxLines = 1,
                    fontSize = 13.sp,
                )
            }
        }

        Text("Останні сигнали", color = Muted, fontSize = 12.sp, modifier = Modifier.padding(top = 12.dp))

        LazyColumn(Modifier.weight(1f).padding(top = 4.dp)) {
            items(signals) { rec ->
                RecordingRow(rec) {
                    playSource("${SdrState.baseUrl.value}/api/recordings/${rec.id}/audio")
                }
            }
        }
    }
}

@Composable
fun RecordingRow(rec: Recording, onPlay: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 3.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(rec.display(), fontSize = 12.sp)
        }
        TextButton(onClick = onPlay) { Text("▶") }
    }
}

/* ---------------------------------------------------------------------- */
/* Profile                                                                */
/* ---------------------------------------------------------------------- */
data class UiEntry(
    val kind: String = "freq",
    val freq: String = "145.5",
    val start: String = "",
    val end: String = "",
    val step: String = "12.5",
    val mode: String = "nfm",
    val name: String = "",
    val enabled: Boolean = true,
) {
    fun toEntry(): ScanEntry? {
        return if (kind == "freq") {
            val value = freq.replace(',', '.').toDoubleOrNull() ?: return null
            ScanEntry(kind = "freq", freqMhz = value, mode = mode, name = name.ifBlank { null }, enabled = enabled)
        } else {
            val from = start.replace(',', '.').toDoubleOrNull() ?: return null
            val to = end.replace(',', '.').toDoubleOrNull() ?: return null
            val stepValue = step.replace(',', '.').toDoubleOrNull() ?: 12.5
            ScanEntry(
                kind = "range",
                startMhz = from,
                endMhz = to,
                stepKhz = stepValue,
                mode = mode,
                name = name.ifBlank { null },
                enabled = enabled,
            )
        }
    }

    companion object {
        fun from(entry: ScanEntry) = UiEntry(
            kind = entry.kind,
            freq = entry.freqMhz?.takeIf { it.isFinite() }?.toString() ?: "",
            start = entry.startMhz?.takeIf { it.isFinite() }?.toString() ?: "",
            end = entry.endMhz?.takeIf { it.isFinite() }?.toString() ?: "",
            step = entry.stepKhz.takeIf { it.isFinite() && it > 0.0 }?.toString() ?: "12.5",
            mode = entry.mode,
            name = entry.name ?: "",
            enabled = entry.enabled,
        )
    }
}

@Composable
fun MeterBar(fraction: Float, color: Color, modifier: Modifier = Modifier) {
    Box(
        modifier
            .height(8.dp)
            .background(Color(0xFF1B2532), RoundedCornerShape(4.dp)),
    ) {
        Box(
            Modifier
                .fillMaxHeight()
                .fillMaxWidth(fraction.coerceIn(0f, 1f))
                .background(color, RoundedCornerShape(4.dp)),
        )
    }
}

@Composable
fun CycleButton(
    label: String,
    value: String,
    modifier: Modifier = Modifier,
    onClick: () -> Unit,
) {
    OutlinedButton(
        onClick = onClick,
        modifier = modifier,
        contentPadding = PaddingValues(horizontal = 6.dp, vertical = 4.dp),
    ) {
        Text("$label: $value", fontSize = 10.sp, maxLines = 1)
    }
}

@Composable
fun VerticalSlider(
    label: String,
    value: Float,
    range: ClosedFloatingPointRange<Float>,
    valueText: String,
    onChange: (Float) -> Unit,
) {
    Column(horizontalAlignment = Alignment.CenterHorizontally) {
        Text(valueText, color = Color(0xFFE6EDF3), fontSize = 9.sp)
        Box(Modifier.width(34.dp).height(130.dp), contentAlignment = Alignment.Center) {
            Slider(
                value = value.coerceIn(range.start, range.endInclusive),
                onValueChange = onChange,
                valueRange = range,
                modifier = Modifier.width(130.dp).rotate(-90f),
            )
        }
        Text(label, color = Muted, fontSize = 9.sp)
    }
}

@Composable
fun SliderRow(
    label: String,
    value: Float,
    range: ClosedFloatingPointRange<Float>,
    valueText: String,
    onChange: (Float) -> Unit,
) {
    Row(
        Modifier.fillMaxWidth(),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(label, color = Muted, fontSize = 11.sp, modifier = Modifier.width(64.dp))
        Slider(
            value = value,
            onValueChange = onChange,
            valueRange = range,
            modifier = Modifier.weight(1f),
        )
        Text(valueText, color = Color(0xFFE6EDF3), fontSize = 10.sp, modifier = Modifier.width(48.dp))
    }
}

private const val WF_WIDTH = 256
private const val WF_HEIGHT = 180

private val SPECTRUM_PALETTE: IntArray = IntArray(256) { v ->
    val stops = arrayOf(
        Pair(0, intArrayOf(6, 10, 26)),
        Pair(55, intArrayOf(14, 44, 116)),
        Pair(105, intArrayOf(0, 132, 205)),
        Pair(150, intArrayOf(30, 200, 160)),
        Pair(190, intArrayOf(240, 220, 60)),
        Pair(225, intArrayOf(255, 112, 22)),
        Pair(248, intArrayOf(255, 255, 255)),
        Pair(255, intArrayOf(255, 255, 255)),
    )
    var i = 1
    while (i < stops.size - 1 && stops[i].first < v) i++
    val a = stops[i - 1]
    val b = stops[i]
    val span = (b.first - a.first).coerceAtLeast(1)
    val t = ((v - a.first).toFloat() / span).coerceIn(0f, 1f)
    val r = (a.second[0] + (b.second[0] - a.second[0]) * t).roundToInt().coerceIn(0, 255)
    val g = (a.second[1] + (b.second[1] - a.second[1]) * t).roundToInt().coerceIn(0, 255)
    val bl = (a.second[2] + (b.second[2] - a.second[2]) * t).roundToInt().coerceIn(0, 255)
    (0xFF shl 24) or (r shl 16) or (g shl 8) or bl
}

private class WaterfallBuffer {
    private val pixels = IntArray(WF_WIDTH * WF_HEIGHT) { 0xFF0A0F17.toInt() }
    private val lut = IntArray(256)
    private var bitmap: Bitmap? = null

    fun buildLut(contrast: Float, offset: Float) {
        for (i in 0..255) {
            val x = ((i / 255f - offset) * contrast).coerceIn(0f, 1f)
            lut[i] = (x * 255f).roundToInt().coerceIn(0, 255)
        }
    }

    fun push(spec: SpectrumMsg, zoom: Float = 1f) {
        val bins = spec.data
        if (bins.isEmpty()) return
        System.arraycopy(pixels, 0, pixels, WF_WIDTH, (WF_HEIGHT - 1) * WF_WIDTH)
        val z = zoom.coerceIn(1f, 8f)
        for (x in 0 until WF_WIDTH) {
            val frac = if (WF_WIDTH > 1) x.toDouble() / (WF_WIDTH - 1) else 0.5
            val sourceFrac = 0.5 + (frac - 0.5) / z
            if (sourceFrac < 0.0 || sourceFrac > 1.0) {
                pixels[x] = 0xFF0A0F17.toInt()
                continue
            }
            val pos = sourceFrac * (bins.size - 1)
            val i0 = pos.toInt().coerceIn(0, bins.size - 1)
            val i1 = (i0 + 1).coerceAtMost(bins.size - 1)
            val f = pos - i0
            val raw = (((bins[i0].toInt() and 0xFF) * (1 - f)) + ((bins[i1].toInt() and 0xFF) * f))
                .roundToInt().coerceIn(0, 255)
            pixels[x] = SPECTRUM_PALETTE[lut[raw]]
        }
    }

    fun toImage(): ImageBitmap {
        val bmp = bitmap ?: Bitmap.createBitmap(WF_WIDTH, WF_HEIGHT, Bitmap.Config.ARGB_8888)
            .also { bitmap = it }
        bmp.setPixels(pixels, 0, WF_WIDTH, 0, 0, WF_WIDTH, WF_HEIGHT)
        return bmp.asImageBitmap()
    }
}

private data class PanPreview(
    val centerHz: Long,
    val offsetHz: Double,
    val shiftPx: Float,
)

private data class SpanMenuItem(
    val hz: Int,
    val label: String,
    val kind: String,
    val overlapPercent: Double? = null,
)

private fun formatOverlapPercent(value: Double): String {
    val fixed = String.format(Locale.US, "%.2f", value)
    return fixed.trimEnd('0').trimEnd('.')
}

private fun formatSpanRateLabel(rate: Int): String =
    if (rate < 1_000_000) {
        "${rate / 1000} кГц"
    } else {
        val mhz = rate / 1_000_000.0
        if (abs(mhz - Math.round(mhz)) < 0.001) "${Math.round(mhz)} МГц"
        else String.format(Locale.US, "%.1f МГц", mhz)
    }

private fun buildSpanRateItems(maxRate: Int, driver: String): List<SpanMenuItem> {
    val limit = maxOf(240_000, maxRate)
    var rates = listOf(240_000, 480_000, 960_000, 1_200_000, 2_000_000, 2_400_000, 3_200_000)
        .filter { it <= limit }
    if (driver.lowercase(Locale.US) == "fobos") {
        rates = listOf(
            8_000_000, 10_000_000, 12_500_000, 16_000_000, 20_000_000,
            25_000_000, 32_000_000, 40_000_000, 50_000_000, 64_000_000,
        ).filter { it <= maxOf(8_000_000, minOf(64_000_000, limit)) }
    } else if (driver.lowercase(Locale.US) == "hackrf") {
        rates = listOf(2_000_000, 4_000_000, 8_000_000, 10_000_000, 12_500_000, 16_000_000, 20_000_000)
            .filter { it <= maxOf(2_000_000, minOf(20_000_000, limit)) }
    } else if (driver.lowercase(Locale.US) == "sdrplay") {
        rates = rates.filter { it >= 2_000_000 }
    }
    if (rates.isEmpty()) rates = listOf(limit)
    return rates.map { SpanMenuItem(it, formatSpanRateLabel(it), "rate") }
}

private fun pickSpanRateIndex(items: List<SpanMenuItem>, wanted: Int): Int {
    val exact = items.indexOfFirst { it.hz == wanted }
    if (exact >= 0) return exact
    val lower = items.indexOfLast { it.hz <= wanted }
    return if (lower >= 0) lower else 0
}

private fun buildSpanMenu(
    status: Status,
    currentSpan: Int,
    overlapPercent: Double,
): Pair<List<SpanMenuItem>, Int> {
    val devices = status.devices
    val connected = devices.filter { it.connected }
    val pano = connected.filter { it.workRole.lowercase(Locale.US) in listOf("both", "spectrum") }
        .ifEmpty { connected.filter { it.workRole.lowercase(Locale.US) == "scan" } }
    val sampleRate = status.sampleRate ?: currentSpan

    if (pano.size >= 2) {
        val valid = status.spanChoices
            .filter { it.percent >= 0.0 && it.percent <= 50.0 && it.spanHz > 0L }
            .map { it.percent to it.spanHz }
            .distinct()
            .sortedBy { it.first }
        if (valid.isNotEmpty() && valid.map { it.second }.distinct().size == 1) {
            val spanHz = valid.first().second.toInt()
            val label = String.format(
                Locale.US, "%.2f МГц (мульти, %d SDR)", spanHz / 1e6, pano.size
            )
            return listOf(SpanMenuItem(spanHz, label, "fixed")) to 0
        }
        if (valid.isNotEmpty()) {
            val items = valid.map { (percent, spanHz) ->
                val label = String.format(
                    Locale.US, "%.2f МГц (мульти, %d SDR, %s%%)",
                    spanHz / 1e6, pano.size, formatOverlapPercent(percent)
                )
                SpanMenuItem(spanHz.toInt(), label, "overlap", percent)
            }
            val selected = items.indexOfFirst {
                it.overlapPercent != null && abs(it.overlapPercent - overlapPercent) < 0.01
            }.coerceAtLeast(0)
            return items to selected
        }
        val hz = if (sampleRate > 0) sampleRate else 2_400_000
        val label = String.format(Locale.US, "%.2f МГц (мульти, %d SDR)", hz / 1e6, pano.size)
        return listOf(SpanMenuItem(hz, label, "fixed")) to 0
    }

    if (pano.size == 1) {
        val dev = pano[0]
        val maxRate = maxOf(dev.maxSampleRate, dev.sampleRate, 240_000)
        val items = buildSpanRateItems(maxRate, dev.driver)
        val target = sampleRate.takeIf { it > 0 } ?: currentSpan
        return items to pickSpanRateIndex(items, target)
    }

    if (devices.isNotEmpty()) {
        val hz = if (sampleRate > 0) sampleRate else 2_400_000
        val label = String.format(Locale.US, "%.2f МГц (очікування SDR)", hz / 1e6)
        return listOf(SpanMenuItem(hz, label, "waiting")) to 0
    }

    // Older servers do not report devices: keep the classic rate choices.
    val items = buildSpanRateItems(3_200_000, "")
    return items to pickSpanRateIndex(items, sampleRate)
}

private val PANORAMA_SLICE_COLORS = listOf(
    Color(0xFF39D98A), Color(0xFF7CC4FF), Color(0xFFFFB020), Color(0xFFC792EA),
    Color(0xFFFF6B9D), Color(0xFF4DD0E1), Color(0xFFFFD166), Color(0xFFF26D6D),
)

private val PANORAMA_HEX_SUFFIX = Regex("\\s+[0-9A-Fa-f]{8,}$")

private fun panoramaShortName(slice: PanoramaSlice): String {
    var name = slice.name.trim()
    val at = name.indexOf('@')
    if (at > 0) name = name.substring(0, at).trim()
    name = name.replace(PANORAMA_HEX_SUFFIX, "").trim()
    if (name.length > 24) name = name.take(24).trimEnd() + "…"
    if (name.isBlank()) {
        name = slice.driver.uppercase(Locale.US).ifBlank { "SDR" }
    }
    return name
}

private fun panoramaSliceLabel(slice: PanoramaSlice, includeId: Boolean = false): String {
    var name = panoramaShortName(slice)
    if (includeId) {
        val ident = slice.id.trim()
        val suffix = if (ident.length <= 10) ident else ident.takeLast(8)
        if (suffix.isNotEmpty()) name += " [$suffix]"
    }
    val lo = minOf(slice.loHz, slice.hiHz) / 1e6
    val hi = maxOf(slice.loHz, slice.hiHz) / 1e6
    return String.format(Locale.US, "%s · %.3f–%.3f МГц", name, lo, hi)
}

@Composable
private fun PanoramaSliceLegend(slices: List<PanoramaSlice>) {
    if (slices.isEmpty()) return
    val counts = slices.groupingBy { panoramaShortName(it) }.eachCount()
    Column(
        Modifier.fillMaxWidth().padding(top = 4.dp),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        slices.withIndex().chunked(2).forEach { pair ->
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                pair.forEach { (index, slice) ->
                    val color = PANORAMA_SLICE_COLORS[index % PANORAMA_SLICE_COLORS.size]
                    Row(
                        Modifier.weight(1f),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Box(
                            Modifier.size(7.dp).background(color, RoundedCornerShape(2.dp))
                        )
                        Spacer(Modifier.width(5.dp))
                        Text(
                            panoramaSliceLabel(
                                slice,
                                (counts[panoramaShortName(slice)] ?: 0) > 1,
                            ),
                            color = color,
                            fontSize = 10.sp,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
                if (pair.size == 1) Spacer(Modifier.weight(1f))
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SpectrumTab(status: Status, profile: Profile) {
    val context = LocalContext.current
    val tabletLayout = LocalConfiguration.current.screenWidthDp >= 700
    val spec by SdrState.spectrum.collectAsState()
    val specPrefs = remember { context.getSharedPreferences("sdrscan", Context.MODE_PRIVATE) }
    var liveAudioFilter by remember {
        mutableStateOf(normalizeLiveMode(specPrefs.getString("live_filter", "off")))
    }
    var liveFilterMenu by remember { mutableStateOf(false) }
    var showLiveCustomDialog by remember { mutableStateOf(false) }
    var liveCustomSettings by remember { mutableStateOf(loadLiveCustomSettings(specPrefs)) }
    LaunchedEffect(liveCustomSettings, showLiveCustomDialog) {
        if (showLiveCustomDialog && liveAudioFilter == "custom") {
            kotlinx.coroutines.delay(90)
            SdrService.send(context, SdrService.ACTION_LIVE_FILTER) {
                putExtra(SdrService.EXTRA_MODE, "custom")
            }
        }
    }

    var fft by remember { mutableStateOf(status.fft ?: 1024) }
    var span by remember { mutableStateOf(status.sampleRate ?: 2400000) }
    var overlapPercent by remember { mutableStateOf(status.multiOverlapPercent ?: 25.0) }
    var spanMenuExpanded by remember { mutableStateOf(false) }
    var avg by remember { mutableStateOf(status.spectrumAvg ?: 8) }
    var flatten by remember { mutableStateOf(status.spectrumFlatten ?: false) }
    var contrast by remember { mutableStateOf(2.342857f) }
    var offset by remember { mutableStateOf(0.285714f) }
    var zoom by remember { mutableStateOf(1f) }
    var squelch by remember { mutableStateOf(status.squelchDb ?: profile.squelchDb) }
    var gain by remember { mutableStateOf(status.gainDb) }
    val gainMax = status.gainMaxDb.coerceIn(1.0, 100.0).toFloat()
    val iqActive by SdrState.iqActive.collectAsState()
    val iqBusy by SdrState.iqBusy.collectAsState()
    val iqDevices by SdrState.iqDevices.collectAsState()
    var dragSquelch by remember { mutableStateOf<Double?>(null) }
    var canvasHeight by remember { mutableStateOf(1) }
    val waterfall = remember { WaterfallBuffer() }
    var wfBitmap by remember { mutableStateOf<ImageBitmap?>(null) }
    var panPreview by remember { mutableStateOf<PanPreview?>(null) }
    var pendingOffset by remember { mutableStateOf<Double?>(null) }

    LaunchedEffect(status.sampleRate) {
        status.sampleRate?.let { span = it }
    }
    LaunchedEffect(status.multiOverlapPercent) {
        status.multiOverlapPercent?.let { overlapPercent = it }
    }
    LaunchedEffect(status.fft, status.spectrumAvg, status.spectrumFlatten) {
        status.fft?.let { fft = it }
        status.spectrumAvg?.let { avg = it }
        status.spectrumFlatten?.let { flatten = it }
    }
    LaunchedEffect(profile.squelchDb, status.squelchDb) {
        squelch = status.squelchDb ?: profile.squelchDb
    }
    LaunchedEffect(status.gainDb, status.gainMaxDb) {
        val value = status.gainDb
        gain = if (value != null && value > status.gainMaxDb) status.gainMaxDb else value
    }
    val displayLut = remember(contrast, offset) {
        IntArray(256) { i ->
            (((i / 255f - offset) * contrast).coerceIn(0f, 1f) * 255f).roundToInt().coerceIn(0, 255)
        }
    }
    LaunchedEffect(spec) {
        val current = spec ?: return@LaunchedEffect
        val preview = panPreview
        if (preview != null && abs(current.freq - preview.centerHz) <= 2500) {
            panPreview = null
        }
        val pending = pendingOffset
        if (pending != null && abs(current.offset - pending) <= 200.0) {
            pendingOffset = null
        }
        if (current.data.isEmpty()) return@LaunchedEffect
        // Shift/colour the waterfall bitmap off the UI thread and reuse its
        // Bitmap; allocating/copying 256x180 pixels on the main thread caused
        // visible jank on slow Android TV boxes.
        val currentZoom = zoom.coerceIn(1f, 8f)
        val image = withContext(Dispatchers.Default) {
            waterfall.buildLut(contrast, offset)
            waterfall.push(current, currentZoom)
            waterfall.toImage()
        }
        wfBitmap = image
    }

    fun sendSpectrumConfig() {
        SdrService.send(context, SdrService.ACTION_SPECTRUM_CONFIG) {
            putExtra(SdrService.EXTRA_FFT, fft)
            putExtra(SdrService.EXTRA_AVG, avg)
            putExtra(SdrService.EXTRA_FLATTEN, flatten)
        }
    }

    val lo = spec?.lo ?: -10.0
    val hi = spec?.hi ?: 30.0
    val showSquelch = dragSquelch ?: squelch
    val panoSlices = status.panoramaSlices.filter { it.hiHz > it.loHz }

    val frameCenter = (spec?.freq?.takeIf { it > 0 } ?: status.freq).toDouble()
    val frameSpan = (spec?.sr?.takeIf { it > 0 } ?: span.toDouble()).coerceAtLeast(1.0)
    val zoomValue = zoom.coerceIn(1f, 8f)
    val visibleSpan = frameSpan / zoomValue
    val activeCenter = panPreview?.centerHz ?: frameCenter.roundToLong()
    val activeOffset = panPreview?.offsetHz ?: pendingOffset ?: spec?.offset ?: 0.0
    val activeTuned = activeCenter + activeOffset.roundToLong()
    val activeMode = spec?.mode ?: status.mode
    val bandwidthHz = (status.bandwidthHz ?: 12500).toDouble().coerceAtLeast(100.0)
    val activeShiftPx = panPreview?.shiftPx ?: 0f
    val liveFrameCenter = rememberUpdatedState(frameCenter)
    val liveVisibleSpan = rememberUpdatedState(visibleSpan)
    val liveSpecOffset = rememberUpdatedState(spec?.offset ?: 0.0)
    val liveSquelch = rememberUpdatedState(squelch)
    val liveProfile = rememberUpdatedState(profile)
    val liveMode = rememberUpdatedState(activeMode)

    fun sendOffset(offsetHz: Double) {
        val limit = visibleSpan * 0.49
        val off = offsetHz.coerceIn(-limit, limit)
        val target = ((frameCenter + off) / 100.0).roundToLong() * 100
        val corrected = target - frameCenter.roundToLong()
        pendingOffset = corrected.toDouble()
        SdrService.send(context, SdrService.ACTION_OFFSET) {
            putExtra(SdrService.EXTRA_HZ, corrected)
        }
    }

    fun sendPanTune(centerHz: Long, offsetHz: Double) {
        val center = ((centerHz / 100.0).roundToLong() * 100).coerceAtLeast(100_000)
        val off = (offsetHz / 100.0).roundToLong() * 100
        SdrService.send(context, SdrService.ACTION_PAN_TUNE) {
            putExtra(SdrService.EXTRA_FREQ, center)
            putExtra(SdrService.EXTRA_HZ, off)
            putExtra(SdrService.EXTRA_MODE, activeMode)
        }
    }

    fun tuneAtFraction(fraction: Float) {
        val frac = fraction.coerceIn(0f, 1f)
        sendOffset((frac - 0.5f) * visibleSpan)
    }

    fun tuneStep(deltaHz: Double) {
        val target = activeTuned + deltaHz.roundToLong()
        val rel = target - activeCenter
        if (abs(rel) <= visibleSpan * 0.45) {
            sendOffset(rel.toDouble())
        } else {
            val center = ((target / 100.0).roundToLong() * 100).coerceAtLeast(100_000)
            pendingOffset = 0.0
            panPreview = PanPreview(center, 0.0, 0f)
            sendPanTune(center, 0.0)
        }
    }

    fun panStep(direction: Int) {
        val step = visibleSpan * 0.25 * direction
        val center = (((activeCenter + step) / 100.0).roundToLong() * 100)
            .coerceAtLeast(100_000)
        panPreview = PanPreview(center, activeOffset, 0f)
        sendPanTune(center, activeOffset)
    }

    val toolbarPane: @Composable ColumnScope.() -> Unit = {
        Text(
            "Спектр · ${activeMode.uppercase()} · " +
                String.format(Locale.US, "%.4f MHz", activeTuned / 1e6) +
                " · смуга " + String.format(Locale.US, "%.0f кГц", visibleSpan / 1000.0),
            fontSize = 12.sp,
            fontWeight = FontWeight.SemiBold,
            color = Color(0xFFE6EDF3),
        )
        Text(
            "Сигнал: ${"%.1f".format(status.rssi)} dBFS · SNR ${"%.1f".format(status.snr)} дБ · " +
                "Поріг SNR: ${"%.1f".format(showSquelch)} дБ",
            fontSize = 11.sp,
            color = Accent,
            modifier = Modifier.padding(top = 2.dp),
        )
        Row(
            Modifier.fillMaxWidth().padding(top = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            OutlinedButton(
                onClick = { tuneStep(-25_000.0) },
                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
            ) { Text("− 25 кГц", fontSize = 11.sp) }
            OutlinedButton(
                onClick = { tuneStep(25_000.0) },
                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
            ) { Text("+ 25 кГц", fontSize = 11.sp) }
            OutlinedButton(
                onClick = { sendOffset(0.0) },
                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
            ) { Text("На центр", fontSize = 11.sp) }
        }
        Row(
            Modifier.fillMaxWidth().padding(top = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            OutlinedButton(
                onClick = { panStep(-1) },
                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
            ) { Text("◀ Діапазон", fontSize = 11.sp) }
            OutlinedButton(
                onClick = { panStep(1) },
                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
            ) { Text("Діапазон ▶", fontSize = 11.sp) }
            Text(
                "Тягніть spectrum/waterfall, щоб переміщати діапазон; тап — вибір частоти",
                color = Muted,
                fontSize = 9.sp,
                modifier = Modifier.weight(1f),
            )
        }
        Row(
            Modifier.fillMaxWidth().padding(top = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("Фільтр звуку", color = Muted, fontSize = 11.sp)
            Spacer(Modifier.width(6.dp))
            ExposedDropdownMenuBox(
                expanded = liveFilterMenu,
                onExpandedChange = { liveFilterMenu = !liveFilterMenu },
                modifier = Modifier.weight(1f),
            ) {
                OutlinedTextField(
                    value = LIVE_MODES.firstOrNull { it.key == liveAudioFilter }?.label ?: "Вимкнено",
                    onValueChange = {},
                    readOnly = true,
                    singleLine = true,
                    textStyle = MaterialTheme.typography.bodySmall,
                    trailingIcon = { ExposedDropdownMenuDefaults.TrailingIcon(expanded = liveFilterMenu) },
                    modifier = Modifier.fillMaxWidth().menuAnchor(),
                )
                ExposedDropdownMenu(
                    expanded = liveFilterMenu,
                    onDismissRequest = { liveFilterMenu = false },
                ) {
                    LIVE_MODES.forEach { mode ->
                        DropdownMenuItem(
                            text = { Text(mode.label, fontSize = 12.sp) },
                            onClick = {
                                liveFilterMenu = false
                                if (mode.key == "custom") {
                                    liveAudioFilter = "custom"
                                    specPrefs.edit().putString("live_filter", "custom").apply()
                                    showLiveCustomDialog = true
                                    SdrService.send(context, SdrService.ACTION_LIVE_FILTER) {
                                        putExtra(SdrService.EXTRA_MODE, "custom")
                                    }
                                } else {
                                    liveAudioFilter = mode.key
                                    specPrefs.edit().putString("live_filter", mode.key).apply()
                                    SdrService.send(context, SdrService.ACTION_LIVE_FILTER) {
                                        putExtra(SdrService.EXTRA_MODE, mode.key)
                                    }
                                }
                            },
                        )
                    }
                }
            }
        }
        PanoramaSliceLegend(panoSlices)
    }

    val plotsPane: @Composable ColumnScope.() -> Unit = {
        Canvas(
            modifier = Modifier
                .fillMaxWidth()
                .height(if (tabletLayout) 220.dp else 170.dp)
                .padding(top = 4.dp)
                .onSizeChanged { canvasHeight = it.height.coerceAtLeast(1) }
                .pointerInput(contrast, offset, lo, hi, canvasHeight) {
                    fun fromY(y: Float): Double {
                        val displayFrac = (1f - y / canvasHeight.toFloat()).coerceIn(0f, 1f)
                        val rawFrac = (offset + displayFrac / contrast.coerceAtLeast(0.01f)).coerceIn(0f, 1f)
                        return Math.round((lo + rawFrac * (hi - lo)) * 2.0) / 2.0
                    }
                    awaitEachGesture {
                        val down = awaitFirstDown(requireUnconsumed = false)
                        val width = size.width.coerceAtLeast(1).toFloat()
                        val startX = down.position.x
                        val startY = down.position.y
                        val startCenter = liveFrameCenter.value.roundToLong()
                        val startOffset = liveSpecOffset.value
                        val startSquelch = liveSquelch.value
                        var dragMode = 0 // 0 = tap pending, 1 = pan, 2 = squelch
                        var lastPanSent = 0L
                        var lastPanCenter = startCenter
                        while (true) {
                            val event = awaitPointerEvent()
                            val change = event.changes.firstOrNull { it.id == down.id } ?: break
                            if (!change.pressed) break
                            val dx = change.position.x - startX
                            val dy = change.position.y - startY
                            if (dragMode == 0) {
                                if (abs(dx) > 14f && abs(dx) >= abs(dy)) {
                                    dragMode = 1
                                    panPreview = PanPreview(startCenter, startOffset, 0f)
                                } else if (abs(dy) > 14f && abs(dy) > abs(dx)) {
                                    dragMode = 2
                                    dragSquelch = fromY(change.position.y)
                                }
                            }
                            if (dragMode == 1) {
                                change.consume()
                                val deltaHz = dx / width * liveVisibleSpan.value
                                val target = (((startCenter - deltaHz) / 100.0).roundToLong() * 100)
                                    .coerceAtLeast(100_000)
                                lastPanCenter = target
                                panPreview = PanPreview(target, startOffset, dx)
                                val now = System.currentTimeMillis()
                                if (now - lastPanSent >= 110L) {
                                    lastPanSent = now
                                    val off = (startOffset / 100.0).roundToLong() * 100
                                    SdrService.send(context, SdrService.ACTION_PAN_TUNE) {
                                        putExtra(SdrService.EXTRA_FREQ, target)
                                        putExtra(SdrService.EXTRA_HZ, off)
                                        putExtra(SdrService.EXTRA_MODE, liveMode.value)
                                    }
                                }
                            } else if (dragMode == 2) {
                                change.consume()
                                dragSquelch = fromY(change.position.y)
                            }
                        }
                        when (dragMode) {
                            1 -> {
                                val preview = panPreview
                                val center = preview?.centerHz ?: lastPanCenter
                                val off = (preview?.offsetHz ?: startOffset).let {
                                    (it / 100.0).roundToLong() * 100
                                }
                                SdrService.send(context, SdrService.ACTION_PAN_TUNE) {
                                    putExtra(SdrService.EXTRA_FREQ, center)
                                    putExtra(SdrService.EXTRA_HZ, off)
                                    putExtra(SdrService.EXTRA_MODE, liveMode.value)
                                }
                            }
                            2 -> {
                                val next = (dragSquelch ?: startSquelch).coerceIn(0.0, 60.0)
                                dragSquelch = null
                                squelch = next
                                val updated = liveProfile.value.copy(squelchDb = next)
                                SdrService.send(context, SdrService.ACTION_PROFILE) {
                                    putExtra(SdrService.EXTRA_PROFILE, updated.toJson().toString())
                                }
                            }
                            else -> {
                                val center = liveFrameCenter.value
                                if (center > 0.0) {
                                    val off = (startX / width - 0.5f) * liveVisibleSpan.value
                                    val limit = liveVisibleSpan.value * 0.49
                                    val clamped = off.coerceIn(-limit, limit)
                                    val target = ((center + clamped) / 100.0).roundToLong() * 100
                                    val corrected = target - center.roundToLong()
                                    pendingOffset = corrected.toDouble()
                                    SdrService.send(context, SdrService.ACTION_OFFSET) {
                                        putExtra(SdrService.EXTRA_HZ, corrected)
                                    }
                                }
                            }
                        }
                    }
                },
        ) {
            drawRect(Color(0xFF0E151D))
            for (gx in 1..3) {
                drawLine(
                    Color(0xFF1E2A3A),
                    Offset(size.width * gx / 4f, 0f),
                    Offset(size.width * gx / 4f, size.height),
                    1f,
                )
            }
            val current = spec
            if (current != null && current.data.isNotEmpty()) {
                val layerCenter = if (current.freq > 0) current.freq.toDouble() else status.freq.toDouble()
                val layerSpan = if (current.sr > 0) current.sr else span.toDouble()
                val viewCenter = activeCenter.toDouble()
                val viewLo = viewCenter - visibleSpan / 2.0
                val viewHi = viewCenter + visibleSpan / 2.0
                if (layerCenter > 0 && layerSpan > 0) {
                    panoSlices.forEachIndexed { index, slice ->
                        val slo = maxOf(slice.loHz, viewLo)
                        val shi = minOf(slice.hiHz, viewHi)
                        if (shi > slo) {
                            val x1 = ((slo - viewLo) / visibleSpan * size.width)
                                .toFloat().coerceIn(0f, size.width)
                            val x2 = ((shi - viewLo) / visibleSpan * size.width)
                                .toFloat().coerceIn(0f, size.width)
                            if (x2 > x1) {
                                val color = PANORAMA_SLICE_COLORS[index % PANORAMA_SLICE_COLORS.size]
                                drawRect(
                                    color.copy(alpha = 0.08f),
                                    topLeft = Offset(x1, 0f),
                                    size = Size(x2 - x1, size.height),
                                )
                                drawLine(
                                    color.copy(alpha = 0.62f),
                                    Offset(x1, 0f), Offset(x1, size.height),
                                    strokeWidth = 1f,
                                )
                                drawLine(
                                    color.copy(alpha = 0.62f),
                                    Offset(x2, 0f), Offset(x2, size.height),
                                    strokeWidth = 1f,
                                )
                                drawRect(
                                    color.copy(alpha = 0.90f),
                                    topLeft = Offset(x1, 0f),
                                    size = Size(x2 - x1, 3.dp.toPx()),
                                )
                            }
                        }
                    }
                }
                val path = Path()
                val n = current.data.size
                val widthPx = size.width.roundToInt().coerceAtLeast(1)
                // 384 segments are indistinguishable from one per pixel on a
                // TV/phone screen, but much cheaper for the 32-bit CPU.
                val points = minOf(widthPx, 384).coerceAtLeast(1)
                val w = size.width
                val h = size.height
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
                    val y = (1f - displayLut[raw] / 255f) * h
                    val x = (xFrac * w).toFloat()
                    if (i == 0) path.moveTo(x, y) else path.lineTo(x, y)
                }
                drawPath(path, Accent, style = Stroke(width = 2f, cap = StrokeCap.Round))

                // VFO and demodulation pass-band, same meaning as the Windows client.
                val vfoFrac = 0.5 + activeOffset / visibleSpan
                val vfoX = (vfoFrac * w).toFloat()
                val halfFrac = (bandwidthHz / 2.0 / visibleSpan).coerceIn(0.0, 0.5)
                val bwLeft = ((vfoFrac - halfFrac) * w).toFloat().coerceIn(0f, w)
                val bwRight = ((vfoFrac + halfFrac) * w).toFloat().coerceIn(0f, w)
                if (bwRight > bwLeft) {
                    drawRect(
                        Color(0xFF39D98A).copy(alpha = 0.11f),
                        topLeft = Offset(bwLeft, 0f),
                        size = Size(bwRight - bwLeft, h),
                    )
                    drawLine(
                        Color(0xFF39D98A).copy(alpha = 0.85f),
                        Offset(bwLeft, 0f), Offset(bwLeft, h),
                        strokeWidth = 1.5f,
                    )
                    drawLine(
                        Color(0xFF39D98A).copy(alpha = 0.85f),
                        Offset(bwRight, 0f), Offset(bwRight, h),
                        strokeWidth = 1.5f,
                    )
                }
                if (vfoX >= -2f && vfoX <= w + 2f) {
                    drawLine(
                        Color.White.copy(alpha = 0.92f),
                        Offset(vfoX, 0f), Offset(vfoX, h),
                        strokeWidth = 2f,
                    )
                }
                if (hi > lo) {
                    val rawFrac = ((showSquelch - lo) / (hi - lo)).coerceIn(0.0, 1.0)
                    val idx = (rawFrac * 255.0).roundToInt().coerceIn(0, 255)
                    val displayed = displayLut[idx] / 255f
                    val ty = (1f - displayed) * h
                    drawLine(
                        Color(0xFFFFD166),
                        Offset(0f, ty),
                        Offset(w, ty),
                        strokeWidth = 2f,
                        pathEffect = PathEffect.dashPathEffect(floatArrayOf(10f, 8f)),
                    )
                }
            }
            drawRect(Color(0xFF2A3A4F), style = Stroke(width = 1f))
        }

        Canvas(
            modifier = Modifier
                .fillMaxWidth()
                .height(if (tabletLayout) 260.dp else 210.dp)
                .padding(top = 4.dp)
                .pointerInput(Unit) {
                    awaitEachGesture {
                        val down = awaitFirstDown(requireUnconsumed = false)
                        val width = size.width.coerceAtLeast(1).toFloat()
                        val startX = down.position.x
                        val startCenter = liveFrameCenter.value.roundToLong()
                        val startOffset = liveSpecOffset.value
                        var dragging = false
                        var lastPanSent = 0L
                        var lastPanCenter = startCenter
                        while (true) {
                            val event = awaitPointerEvent()
                            val change = event.changes.firstOrNull { it.id == down.id } ?: break
                            if (!change.pressed) break
                            val dx = change.position.x - startX
                            if (!dragging && abs(dx) > 14f) {
                                dragging = true
                                panPreview = PanPreview(startCenter, startOffset, 0f)
                            }
                            if (dragging) {
                                change.consume()
                                val deltaHz = dx / width * liveVisibleSpan.value
                                val target = (((startCenter - deltaHz) / 100.0).roundToLong() * 100)
                                    .coerceAtLeast(100_000)
                                lastPanCenter = target
                                panPreview = PanPreview(target, startOffset, dx)
                                val now = System.currentTimeMillis()
                                if (now - lastPanSent >= 110L) {
                                    lastPanSent = now
                                    val off = (startOffset / 100.0).roundToLong() * 100
                                    SdrService.send(context, SdrService.ACTION_PAN_TUNE) {
                                        putExtra(SdrService.EXTRA_FREQ, target)
                                        putExtra(SdrService.EXTRA_HZ, off)
                                        putExtra(SdrService.EXTRA_MODE, liveMode.value)
                                    }
                                }
                            }
                        }
                        if (dragging) {
                            val preview = panPreview
                            val center = preview?.centerHz ?: lastPanCenter
                            val off = (preview?.offsetHz ?: startOffset).let {
                                (it / 100.0).roundToLong() * 100
                            }
                            SdrService.send(context, SdrService.ACTION_PAN_TUNE) {
                                putExtra(SdrService.EXTRA_FREQ, center)
                                putExtra(SdrService.EXTRA_HZ, off)
                                putExtra(SdrService.EXTRA_MODE, liveMode.value)
                            }
                        } else {
                            val center = liveFrameCenter.value
                            if (center > 0.0) {
                                val off = (startX / width - 0.5f) * liveVisibleSpan.value
                                val limit = liveVisibleSpan.value * 0.49
                                val clamped = off.coerceIn(-limit, limit)
                                val target = ((center + clamped) / 100.0).roundToLong() * 100
                                val corrected = target - center.roundToLong()
                                pendingOffset = corrected.toDouble()
                                SdrService.send(context, SdrService.ACTION_OFFSET) {
                                    putExtra(SdrService.EXTRA_HZ, corrected)
                                }
                            }
                        }
                    }
                },
        ) {
            drawRect(Color(0xFF0E151D))
            val w = size.width
            val h = size.height
            val shiftPx = activeShiftPx.roundToInt()
            clipRect {
                wfBitmap?.let { bmp ->
                    drawImage(
                        image = bmp,
                        dstOffset = IntOffset(shiftPx, 0),
                        dstSize = IntSize(
                            w.roundToInt().coerceAtLeast(1),
                            h.roundToInt().coerceAtLeast(1),
                        ),
                        filterQuality = FilterQuality.Low,
                    )
                }
                val vfoFrac = 0.5 + activeOffset / visibleSpan
                val vfoX = (vfoFrac * w).toFloat()
                val halfFrac = (bandwidthHz / 2.0 / visibleSpan).coerceIn(0.0, 0.5)
                val bwLeft = ((vfoFrac - halfFrac) * w).toFloat().coerceIn(0f, w)
                val bwRight = ((vfoFrac + halfFrac) * w).toFloat().coerceIn(0f, w)
                if (bwRight > bwLeft) {
                    drawRect(
                        Color(0xFF39D98A).copy(alpha = 0.10f),
                        topLeft = Offset(bwLeft, 0f),
                        size = Size(bwRight - bwLeft, h),
                    )
                    drawLine(
                        Color(0xFF39D98A).copy(alpha = 0.75f),
                        Offset(bwLeft, 0f), Offset(bwLeft, h),
                        strokeWidth = 1.5f,
                    )
                    drawLine(
                        Color(0xFF39D98A).copy(alpha = 0.75f),
                        Offset(bwRight, 0f), Offset(bwRight, h),
                        strokeWidth = 1.5f,
                    )
                }
                if (vfoX >= -2f && vfoX <= w + 2f) {
                    drawLine(
                        Color.White.copy(alpha = 0.92f),
                        Offset(vfoX, 0f), Offset(vfoX, h),
                        strokeWidth = 2f,
                    )
                }
            }
            drawRect(Color(0xFF2A3A4F), style = Stroke(width = 1f))
        }
    }

    val rightPane: @Composable ColumnScope.() -> Unit = {
        Row(
            Modifier.fillMaxWidth().padding(top = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            val fftOptions = listOf(256, 512, 1024, 2048)
            CycleButton("FFT", fft.toString(), Modifier.weight(1f)) {
                fft = fftOptions[(fftOptions.indexOf(fft).coerceAtLeast(0) + 1) % fftOptions.size]
                sendSpectrumConfig()
            }
            val spanMenu = buildSpanMenu(status, span, overlapPercent)
            val spanItems = spanMenu.first
            val spanSelected = spanMenu.second.coerceIn(0, spanItems.lastIndex)
            ExposedDropdownMenuBox(
                expanded = spanMenuExpanded,
                onExpandedChange = { spanMenuExpanded = it },
                modifier = Modifier.weight(1.35f),
            ) {
                OutlinedButton(
                    onClick = { spanMenuExpanded = true },
                    modifier = Modifier.menuAnchor().fillMaxWidth(),
                    contentPadding = PaddingValues(horizontal = 6.dp, vertical = 4.dp),
                ) {
                    Text(
                        "Огляд: ${spanItems[spanSelected].label}",
                        fontSize = 10.sp,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                ExposedDropdownMenu(
                    expanded = spanMenuExpanded,
                    onDismissRequest = { spanMenuExpanded = false },
                ) {
                    spanItems.forEach { option ->
                        DropdownMenuItem(
                            text = { Text(option.label, fontSize = 12.sp) },
                            onClick = {
                                spanMenuExpanded = false
                                when (option.kind) {
                                    "overlap" -> {
                                        val percent = option.overlapPercent ?: return@DropdownMenuItem
                                        overlapPercent = percent
                                        SdrService.send(context, SdrService.ACTION_MULTI_OVERLAP) {
                                            putExtra(SdrService.EXTRA_PERCENT, percent)
                                        }
                                    }
                                    "rate" -> {
                                        span = option.hz
                                        SdrService.send(context, SdrService.ACTION_SAMPLE_RATE) {
                                            putExtra(SdrService.EXTRA_HZ, option.hz)
                                        }
                                    }
                                    "fixed" -> {
                                        span = option.hz
                                    }
                                }
                            },
                        )
                    }
                }
            }
            val avgOptions = listOf(1, 2, 3, 4, 6, 8, 10, 12)
            CycleButton("Усередн.", avg.toString(), Modifier.weight(1f)) {
                avg = avgOptions[(avgOptions.indexOf(avg).coerceAtLeast(0) + 1) % avgOptions.size]
                sendSpectrumConfig()
            }
        }

        Row(
            Modifier.fillMaxWidth().padding(top = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("Рівний шум", color = Muted, fontSize = 11.sp, modifier = Modifier.weight(1f))
            Switch(
                checked = flatten,
                onCheckedChange = {
                    flatten = it
                    sendSpectrumConfig()
                },
            )
        }

        if (tabletLayout) {
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceEvenly,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                VerticalSlider(
                    "Зум", zoom, 1f..8f,
                    String.format(Locale.US, "×%.2f", zoom),
                ) { zoom = it }
                VerticalSlider(
                    "Контраст", contrast, 0.5f..4f,
                    String.format(Locale.US, "%.2f", contrast),
                ) { contrast = it }
                VerticalSlider(
                    "Зсув", offset, -0.5f..0.9f,
                    String.format(Locale.US, "%+.2f", offset),
                ) { offset = it }
            }
        } else {
            SliderRow(
                "Контраст", contrast, 0.5f..4f,
                String.format(Locale.US, "%.2f", contrast),
            ) { contrast = it }
            SliderRow(
                "Зсув", offset, -0.5f..0.9f,
                String.format(Locale.US, "%+.2f", offset),
            ) { offset = it }
            SliderRow(
                "Зум", zoom, 1f..8f,
                String.format(Locale.US, "×%.2f", zoom),
            ) { zoom = it }
        }

        Row(
            Modifier.fillMaxWidth().padding(top = 2.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            OutlinedButton(
                onClick = {
                    val bins = spec?.data
                    if (bins != null && bins.isNotEmpty()) {
                        val sorted = bins.map { it.toInt() and 0xFF }.sorted()
                        val noise = sorted[(sorted.size * 0.35).toInt().coerceIn(0, sorted.size - 1)] / 255.0
                        val peak = sorted[((sorted.size - 1) * 0.995).toInt().coerceIn(0, sorted.size - 1)] / 255.0
                        if (peak - noise > 0.02) {
                            contrast = ((0.92 - 0.04) / (peak - noise)).toFloat().coerceIn(0.5f, 4f)
                            offset = (noise - 0.04 / contrast).toFloat().coerceIn(-0.5f, 0.9f)
                        }
                    }
                },
                modifier = Modifier.weight(1f),
                contentPadding = PaddingValues(horizontal = 4.dp, vertical = 6.dp),
            ) { Text("Авто", fontSize = 11.sp) }
            OutlinedButton(
                onClick = {
                    contrast = 2.342857f
                    offset = 0.285714f
                    zoom = 1f
                },
                modifier = Modifier.weight(1f),
                contentPadding = PaddingValues(horizontal = 4.dp, vertical = 6.dp),
            ) { Text("Скинути", fontSize = 11.sp) }
        }

        val gainValue = gain
        Row(
            Modifier.fillMaxWidth().padding(top = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                "RF gain: " + if (gainValue == null) "авто" else String.format(Locale.US, "%.1f дБ", gainValue) +
                    " · 0…" + String.format(Locale.US, "%.0f", gainMax) + " дБ",
                color = Muted,
                fontSize = 11.sp,
                modifier = Modifier.weight(1f),
            )
            OutlinedButton(
                onClick = {
                    gain = null
                    SdrService.send(context, SdrService.ACTION_GAIN) {
                        putExtra(SdrService.EXTRA_DB, Double.NaN)
                    }
                },
                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp),
            ) { Text("Авто", fontSize = 11.sp) }
        }
        Slider(
            value = (gainValue ?: 0.0).toFloat().coerceIn(0f, gainMax),
            onValueChange = { gain = it.coerceIn(0f, gainMax).toDouble() },
            onValueChangeFinished = {
                SdrService.send(context, SdrService.ACTION_GAIN) {
                    putExtra(SdrService.EXTRA_DB, (gain ?: 0.0).coerceAtMost(status.gainMaxDb))
                }
            },
            valueRange = 0f..gainMax,
            modifier = Modifier.fillMaxWidth(),
        )
        Row(
            Modifier.fillMaxWidth().padding(top = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f)) {
                Text("IQ-запис (cu8)", color = Muted, fontSize = 11.sp)
                Text(
                    if (iqActive) "активний — кожен приймач пише свій файл"
                    else "один або кілька приймачів; діапазон частот у назві",
                    color = Muted,
                    fontSize = 10.sp,
                )
            }
            OutlinedButton(
                onClick = { SdrService.send(context, SdrService.ACTION_IQ_TOGGLE) },
                enabled = !iqBusy,
                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
            ) { Text(if (iqActive) "■ Зупинити IQ" else "⏺ Записати IQ", fontSize = 11.sp) }
        }
        Spacer(Modifier.height(8.dp))
    }

    if (LocalConfiguration.current.screenWidthDp >= 700) {
        Column(Modifier.fillMaxSize()) {
            // Windows-style compact toolbar across the full width above both panes.
            Row(
                Modifier
                    .fillMaxWidth()
                    .height(48.dp)
                    .background(Color(0xFF141C26))
                    .horizontalScroll(rememberScrollState())
                    .padding(horizontal = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Text(
                    String.format(Locale.US, "%.4f MHz", activeTuned / 1e6),
                    color = Accent,
                    fontSize = 13.sp,
                    fontWeight = FontWeight.Bold,
                    fontFamily = androidx.compose.ui.text.font.FontFamily.Monospace,
                )
                Text(
                    "${activeMode.uppercase()} · смуга ${String.format(Locale.US, "%.0f", visibleSpan / 1000.0)} кГц",
                    color = Muted,
                    fontSize = 10.sp,
                )
                OutlinedButton(
                    onClick = { tuneStep(-25_000.0) },
                    modifier = Modifier.height(30.dp),
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                ) { Text("− 25 кГц", fontSize = 10.sp) }
                OutlinedButton(
                    onClick = { tuneStep(25_000.0) },
                    modifier = Modifier.height(30.dp),
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                ) { Text("+ 25 кГц", fontSize = 10.sp) }
                OutlinedButton(
                    onClick = { sendOffset(0.0) },
                    modifier = Modifier.height(30.dp),
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                ) { Text("На центр", fontSize = 10.sp) }
                OutlinedButton(
                    onClick = { panStep(-1) },
                    modifier = Modifier.height(30.dp),
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                ) { Text("◀ Діапазон", fontSize = 10.sp) }
                OutlinedButton(
                    onClick = { panStep(1) },
                    modifier = Modifier.height(30.dp),
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                ) { Text("Діапазон ▶", fontSize = 10.sp) }
                Box(Modifier.width(190.dp)) {
                    ExposedDropdownMenuBox(
                        expanded = liveFilterMenu,
                        onExpandedChange = { liveFilterMenu = !liveFilterMenu },
                    ) {
                        OutlinedButton(
                            onClick = { liveFilterMenu = true },
                            modifier = Modifier.fillMaxWidth().height(30.dp).menuAnchor(),
                            contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                        ) {
                            Text(
                                "Фільтр: " + (LIVE_MODES.firstOrNull { it.key == liveAudioFilter }?.label ?: "Вимкнено"),
                                fontSize = 10.sp,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        ExposedDropdownMenu(
                            expanded = liveFilterMenu,
                            onDismissRequest = { liveFilterMenu = false },
                        ) {
                            LIVE_MODES.forEach { mode ->
                                DropdownMenuItem(
                                    text = { Text(mode.label, fontSize = 11.sp) },
                                    onClick = {
                                        liveFilterMenu = false
                                        if (mode.key == "custom") {
                                            liveAudioFilter = "custom"
                                            specPrefs.edit().putString("live_filter", "custom").apply()
                                            showLiveCustomDialog = true
                                            SdrService.send(context, SdrService.ACTION_LIVE_FILTER) {
                                                putExtra(SdrService.EXTRA_MODE, "custom")
                                            }
                                        } else {
                                            liveAudioFilter = mode.key
                                            specPrefs.edit().putString("live_filter", mode.key).apply()
                                            SdrService.send(context, SdrService.ACTION_LIVE_FILTER) {
                                                putExtra(SdrService.EXTRA_MODE, mode.key)
                                            }
                                        }
                                    },
                                )
                            }
                        }
                    }
                }
                Text(
                    "Сигнал: ${"%.1f".format(status.rssi)} dBFS · SNR ${"%.1f".format(status.snr)} дБ",
                    color = Muted,
                    fontSize = 10.sp,
                )
            }
            Row(
                Modifier.weight(1f).fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Column(
                    Modifier
                        .weight(1f)
                        .fillMaxHeight()
                        .verticalScroll(rememberScrollState())
                        .padding(start = 6.dp, top = 4.dp, bottom = 6.dp),
                ) {
                    plotsPane()
                }
                Column(
                    Modifier
                        .width(240.dp)
                        .fillMaxHeight()
                        .verticalScroll(rememberScrollState())
                        .padding(top = 4.dp, end = 6.dp, bottom = 6.dp),
                    content = rightPane,
                )
            }
        }
    } else {
        Column(
            Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(6.dp),
        ) {
            toolbarPane()
            plotsPane()
            rightPane()
        }
    }
    val dialogDevices = iqDevices
    if (dialogDevices != null && dialogDevices.isNotEmpty()) {
        val checks = remember(dialogDevices) {
            mutableStateListOf<Boolean>().apply {
                addAll(dialogDevices.mapIndexed { index, _ -> index == 0 })
            }
        }
        AlertDialog(
            onDismissRequest = { SdrState.iqDevices.value = null },
            title = { Text("Вибір приймачів для IQ") },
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
                specPrefs.edit()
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

@Composable
fun ProfileTab(profile: Profile, status: Status) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val entries = remember { mutableStateListOf<UiEntry>() }
    var squelch by remember { mutableStateOf("8.5") }
    var minSignal by remember { mutableStateOf("400") }
    var hang by remember { mutableStateOf("1200") }

    LaunchedEffect(profile) {
        entries.clear()
        entries.addAll(profile.entries.map { UiEntry.from(it) })
        squelch = profile.squelchDb.toString()
        minSignal = profile.minSignalMs.toString()
        hang = profile.hangMs.toString()
    }

    val gainFromServer = status.gainDb?.takeIf { it.isFinite() }
    val rawGainMax = status.gainMaxDb
    val gainMax = if (rawGainMax.isFinite() && rawGainMax > 0.0) {
        rawGainMax.coerceIn(1.0, 100.0).toFloat()
    } else {
        50f
    }
    var gainAuto by remember { mutableStateOf(gainFromServer == null) }
    var gainValue by remember { mutableStateOf(0f) }
    LaunchedEffect(gainFromServer, gainMax) {
        if (gainFromServer == null) {
            gainAuto = true
        } else {
            gainAuto = false
            gainValue = gainFromServer.toFloat().coerceIn(0f, gainMax)
        }
    }
    val safeGainValue = if (gainValue.isFinite()) gainValue.coerceIn(0f, gainMax) else 0f

    Column(
        Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(top = 8.dp),
    ) {
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            OutlinedButton(onClick = { entries.add(UiEntry(kind = "freq")) }) { Text("+ Частота") }
            OutlinedButton(onClick = {
                entries.add(UiEntry(kind = "range", start = "144", end = "146", step = "12.5"))
            }) { Text("+ Діапазон") }
        }

        Column(Modifier.fillMaxWidth().padding(top = 6.dp)) {
            entries.forEachIndexed { index, entry ->
                EntryRow(
                    entry = entry,
                    onChange = { if (index in entries.indices) entries[index] = it },
                    onDelete = { if (index in entries.indices) entries.removeAt(index) },
                )
            }
        }

        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            ParamField("поріг SNR, дБ", squelch, Modifier.weight(1f)) { squelch = it }
            ParamField("мін. сигнал", minSignal, Modifier.weight(1f)) { minSignal = it }
            ParamField("утримання", hang, Modifier.weight(1f)) { hang = it }
        }

        Row(
            Modifier.fillMaxWidth().padding(top = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("RF gain", color = Muted, fontSize = 12.sp)
            Spacer(Modifier.width(8.dp))
            Text(
                (if (gainAuto) "авто" else String.format(Locale.US, "%.1f дБ", safeGainValue)) +
                    " · 0…" + String.format(Locale.US, "%.0f", gainMax) + " дБ",
                fontSize = 12.sp,
                color = Accent,
                modifier = Modifier.weight(1f),
            )
            OutlinedButton(
                onClick = {
                    gainAuto = true
                    SdrService.send(context, SdrService.ACTION_GAIN) {
                        putExtra(SdrService.EXTRA_DB, Double.NaN)
                    }
                },
                contentPadding = PaddingValues(horizontal = 8.dp, vertical = 2.dp),
            ) { Text("Авто", fontSize = 11.sp) }
        }
        Slider(
            value = safeGainValue,
            onValueChange = {
                gainValue = it.coerceIn(0f, gainMax)
                gainAuto = false
            },
            onValueChangeFinished = {
                SdrService.send(context, SdrService.ACTION_GAIN) {
                    putExtra(SdrService.EXTRA_DB, safeGainValue.toDouble().coerceIn(0.0, gainMax.toDouble()))
                }
            },
            valueRange = 0f..gainMax,
            modifier = Modifier.fillMaxWidth(),
        )

        Button(
            onClick = {
                val built = Profile(
                    name = "default",
                    entries = entries.mapNotNull { it.toEntry() },
                    ignoredFreqs = profile.ignoredFreqs,
                    squelchDb = squelch.replace(',', '.').toDoubleOrNull() ?: 8.5,
                    minSignalMs = minSignal.toIntOrNull() ?: 400,
                    hangMs = hang.toIntOrNull() ?: 1200,
                )
                SdrService.send(context, SdrService.ACTION_PROFILE) {
                    putExtra(SdrService.EXTRA_PROFILE, built.toJson().toString())
                }
            },
            modifier = Modifier.fillMaxWidth().padding(top = 6.dp),
        ) { Text("Застосувати профіль") }

        Row(
            modifier = Modifier.fillMaxWidth().padding(top = 6.dp, bottom = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                "Версія ${Updater.currentVersion(context)}",
                color = Muted,
                fontSize = 11.sp,
                modifier = Modifier.weight(1f),
            )
            OutlinedButton(
                onClick = {
                    scope.launch {
                        val info = withContext(Dispatchers.IO) { Updater.check(context) }
                        SdrState.update.value = info
                        SdrState.message.value = if (info != null) {
                            "Доступна версія ${info.version} — натисніть банер «Завантажити»"
                        } else {
                            "У вас остання версія (${Updater.currentVersion(context)}) або немає зв'язку з GitHub"
                        }
                    }
                },
                contentPadding = PaddingValues(horizontal = 10.dp, vertical = 4.dp),
            ) { Text("⟳ Оновлення", fontSize = 12.sp) }
        }
    }
}

@Composable
fun EntryRow(entry: UiEntry, onChange: (UiEntry) -> Unit, onDelete: () -> Unit) {
    Card(Modifier.fillMaxWidth().padding(vertical = 3.dp)) {
        Column(Modifier.padding(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Switch(checked = entry.enabled, onCheckedChange = { onChange(entry.copy(enabled = it)) })
                Text(
                    if (entry.kind == "freq") "Частота" else "Діапазон",
                    modifier = Modifier.weight(1f),
                    fontSize = 13.sp,
                )
                TextButton(onClick = {
                    onChange(entry.copy(kind = if (entry.kind == "freq") "range" else "freq"))
                }) { Text(if (entry.kind == "freq") "→ діапазон" else "→ частота") }
                TextButton(onClick = onDelete) { Text("✕") }
            }

            if (entry.kind == "freq") {
                SmallField("MHz", entry.freq, Modifier.fillMaxWidth()) { onChange(entry.copy(freq = it)) }
            } else {
                Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                    SmallField("від", entry.start, Modifier.weight(1f)) { onChange(entry.copy(start = it)) }
                    SmallField("до", entry.end, Modifier.weight(1f)) { onChange(entry.copy(end = it)) }
                    SmallField("крок кГц", entry.step, Modifier.weight(1f)) { onChange(entry.copy(step = it)) }
                }
            }

            Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                SmallField("режим", entry.mode, Modifier.weight(1f)) { onChange(entry.copy(mode = it)) }
                SmallField("назва", entry.name, Modifier.weight(2f)) { onChange(entry.copy(name = it)) }
            }
        }
    }
}

@Composable
fun SmallField(label: String, value: String, modifier: Modifier = Modifier, onChange: (String) -> Unit) {
    OutlinedTextField(
        value = value,
        onValueChange = onChange,
        modifier = modifier,
        singleLine = true,
        label = { Text(label, fontSize = 10.sp) },
    )
}

@Composable
fun ParamField(label: String, value: String, modifier: Modifier = Modifier, onChange: (String) -> Unit) {
    OutlinedTextField(
        value = value,
        onValueChange = onChange,
        modifier = modifier,
        singleLine = true,
        label = { Text(label, fontSize = 10.sp) },
    )
}

/* ---------------------------------------------------------------------- */
/* Devices / work distribution                                            */
/* ---------------------------------------------------------------------- */
private fun deviceActivityLabel(dev: SdrDeviceInfo): String {
    if (!dev.connected) return "очікування підключення"
    return when (dev.activity) {
        "scanning" -> "сканерить частоти профілю"
        "recording" -> "знайшов сигнал — записує"
        "listening" -> "ручне прослуховування (VFO)"
        "spectrum" -> "показує спектр / панораму"
        "uvd" -> "UVD-декодер: приймає 740 МГц"
        "scan_ready" -> "готовий сканувати частоти"
        "standby" -> "у резерві"
        else -> "підключено"
    }
}

private fun deviceRoleLabel(role: String): String = when (role) {
    "spectrum" -> "Тільки спектр / панорама"
    "scan" -> "Тільки сканер частот"
    "uvd" -> "UVD-декодер (740 МГц)"
    else -> "Універсальний (спектр + скан)"
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DevicesTab(status: Status) {
    if (LocalConfiguration.current.screenWidthDp >= 700) {
        TvDevicesTab(status)
    } else {
        val context = LocalContext.current
        val devices = status.devices
        val multi = devices.size > 1 || status.multi == true
        Column(Modifier.fillMaxSize().padding(top = 8.dp)) {
            Text(
                "Пристрої та розподіл роботи",
                fontSize = 15.sp,
                fontWeight = FontWeight.SemiBold,
                color = Color(0xFFE6EDF3),
            )
            Text(
                "Роль визначає, чим займається приймач: «Спектр» тримає панораму й ручне " +
                    "прослуховування, «Сканер» ходить по частотах профілю та записує сигнали, " +
                    "«UVD-декодер» приймає 740 МГц для однойменної вкладки (без вибраного сканера декодер не працює). " +
                    "Смуга (Fs) задається окремо для кожного приймача.",
                fontSize = 11.sp,
                color = Muted,
                modifier = Modifier.padding(top = 4.dp, bottom = 6.dp),
            )
            if (devices.isEmpty()) {
                Text("Немає підключених пристроїв.", color = Muted, fontSize = 12.sp)
            } else {
                LazyColumn(
                    modifier = Modifier.fillMaxSize(),
                    verticalArrangement = Arrangement.spacedBy(8.dp),
                    contentPadding = PaddingValues(bottom = 16.dp),
                ) {
                    items(devices) { dev ->
                        DeviceCard(dev, multi, context)
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun TvDevicesTab(status: Status) {
    val context = LocalContext.current
    val devices = status.devices
    val connectedCount = devices.count { it.connected }
    Column(Modifier.fillMaxSize().padding(top = 6.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Column(
            Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(10.dp))
                .background(Color(0xFF141C26))
                .padding(horizontal = 14.dp, vertical = 10.dp),
        ) {
            Text(
                "Пристрої та розподіл роботи",
                fontSize = 16.sp,
                fontWeight = FontWeight.SemiBold,
                color = Color(0xFFE6EDF3),
            )
            Text(
                "$connectedCount з ${devices.size} підключено · один приймач можна призначити роль «UVD-декодер (740 МГц)» " +
                    "або користуватись як універсальним.",
                color = Muted,
                fontSize = 10.sp,
                modifier = Modifier.padding(top = 3.dp),
            )
            Text(
                "Роль визначає, чим займається приймач: «Спектр» — панорама й ручне прослуховування, " +
                    "«Сканер» — частоти профілю та запис сигналів, «Універсальний» — усе разом. " +
                    "«UVD-декодер» приймає 740 МГц для окремої вкладки UVD. Смуга (Fs) задається окремо для кожного приймача.",
                color = Muted,
                fontSize = 10.sp,
            )
        }
        LazyColumn(
            Modifier.fillMaxSize(),
            verticalArrangement = Arrangement.spacedBy(8.dp),
            contentPadding = PaddingValues(bottom = 12.dp),
        ) {
            items(devices) { dev ->
                TvDeviceRow(dev, context)
            }
            if (devices.isEmpty()) item {
                Column(
                    Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(10.dp))
                        .background(Color(0xFF141C26))
                        .padding(14.dp),
                ) {
                    Text("Немає підключених пристроїв.", color = Muted, fontSize = 12.sp)
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun TvDeviceRow(dev: SdrDeviceInfo, context: Context) {
    var role by remember(dev.id, dev.workRole) { mutableStateOf(dev.workRole.ifBlank { "both" }) }
    var roleMenu by remember { mutableStateOf(false) }
    var rate by remember(dev.id, dev.desiredRate) {
        mutableStateOf(if (dev.desiredRate > 0) dev.desiredRate else dev.sampleRate)
    }
    var rateMenu by remember { mutableStateOf(false) }
    val roleOptions = listOf("both", "spectrum", "scan", "uvd")
    val rates = (dev.rateChoices.ifEmpty { listOf(dev.desiredRate) })
        .filter { it > 0 }.distinct().sorted()
    Row(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(Color(0xFF141C26))
            .padding(horizontal = 14.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Column(Modifier.weight(1f)) {
            Text(dev.name.ifBlank { dev.id }, fontWeight = FontWeight.SemiBold, fontSize = 13.sp, color = Color(0xFFE6EDF3))
            Text(
                listOf(dev.driver, dev.id, dev.tuner).filter { it.isNotBlank() && it != dev.driver }.joinToString(" · "),
                color = Muted,
                fontSize = 9.sp,
            )
            Text(
                deviceActivityLabel(dev),
                color = if (dev.connected) Accent else Muted,
                fontSize = 11.sp,
                modifier = Modifier.padding(top = 2.dp),
            )
            val parts = mutableListOf<String>()
            if (dev.centerHz > 0) parts.add(String.format(Locale.US, "центр %.4f МГц", dev.centerHz / 1e6))
            val span = if (dev.spanHz > 0) dev.spanHz else dev.desiredRate.toDouble()
            if (span > 0) parts.add(String.format(Locale.US, "смуга %.3f МГц", span / 1e6))
            if (dev.desiredRate > 0) parts.add(String.format(Locale.US, "Fs %.3f MS/s", dev.desiredRate / 1e6))
            if (parts.isNotEmpty()) {
                Text(parts.joinToString(" · "), color = Muted, fontSize = 9.sp)
            }
        }
        Column(Modifier.width(240.dp)) {
            Text("Роль у мульти-SDR", color = Muted, fontSize = 9.sp)
            ExposedDropdownMenuBox(expanded = roleMenu, onExpandedChange = { if (dev.connected) roleMenu = it }) {
                OutlinedTextField(
                    value = deviceRoleLabel(role),
                    onValueChange = {},
                    readOnly = true,
                    enabled = dev.connected,
                    singleLine = true,
                    textStyle = TextStyle(fontSize = 11.sp),
                    trailingIcon = { ExposedDropdownMenuDefaults.TrailingIcon(expanded = roleMenu) },
                    modifier = Modifier.fillMaxWidth().menuAnchor(),
                )
                ExposedDropdownMenu(expanded = roleMenu, onDismissRequest = { roleMenu = false }) {
                    roleOptions.forEach { option ->
                        DropdownMenuItem(
                            text = { Text(deviceRoleLabel(option), fontSize = 11.sp) },
                            onClick = {
                                role = option
                                roleMenu = false
                                SdrService.send(context, SdrService.ACTION_DEVICE_CONFIG) {
                                    putExtra(SdrService.EXTRA_ID, dev.id)
                                    putExtra(SdrService.EXTRA_MODE, option)
                                }
                            },
                        )
                    }
                }
            }
        }
        Column(Modifier.width(150.dp)) {
            Text("Смуга (Fs), МГц", color = Muted, fontSize = 9.sp)
            if (rates.size > 1 && role != "uvd") {
                ExposedDropdownMenuBox(expanded = rateMenu, onExpandedChange = { if (dev.connected) rateMenu = it }) {
                    OutlinedTextField(
                        value = String.format(Locale.US, "%.3f MS/s", rate / 1e6),
                        onValueChange = {},
                        readOnly = true,
                        enabled = dev.connected,
                        singleLine = true,
                        textStyle = TextStyle(fontSize = 11.sp),
                        trailingIcon = { ExposedDropdownMenuDefaults.TrailingIcon(expanded = rateMenu) },
                        modifier = Modifier.fillMaxWidth().menuAnchor(),
                    )
                    ExposedDropdownMenu(expanded = rateMenu, onDismissRequest = { rateMenu = false }) {
                        rates.forEach { option ->
                            DropdownMenuItem(
                                text = { Text(String.format(Locale.US, "%.3f MS/s", option / 1e6), fontSize = 11.sp) },
                                onClick = {
                                    rate = option
                                    rateMenu = false
                                    SdrService.send(context, SdrService.ACTION_DEVICE_CONFIG) {
                                        putExtra(SdrService.EXTRA_ID, dev.id)
                                        putExtra(SdrService.EXTRA_HZ, option)
                                    }
                                },
                            )
                        }
                    }
                }
            } else {
                Text(
                    String.format(Locale.US, "%.3f MS/s", rate / 1e6),
                    color = if (dev.connected) Color(0xFFE6EDF3) else Muted,
                    fontSize = 11.sp,
                    modifier = Modifier.padding(top = 8.dp),
                )
            }
        }
    }
}

private fun sendDeviceFields(context: Context, devId: String, fields: JSONObject) {
    SdrService.send(context, SdrService.ACTION_DEVICE_CONFIG) {
        putExtra(SdrService.EXTRA_ID, devId)
        putExtra(SdrService.EXTRA_PAYLOAD, fields.toString())
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun LabeledDropdown(
    label: String,
    valueText: String,
    options: List<Pair<String, String>>,
    enabled: Boolean,
    onSelect: (String) -> Unit,
) {
    var expanded by remember { mutableStateOf(false) }
    ExposedDropdownMenuBox(
        expanded = expanded,
        onExpandedChange = { if (enabled) expanded = it },
    ) {
        OutlinedTextField(
            value = valueText,
            onValueChange = {},
            readOnly = true,
            enabled = enabled,
            singleLine = true,
            label = { Text(label, fontSize = 10.sp) },
            trailingIcon = { ExposedDropdownMenuDefaults.TrailingIcon(expanded = expanded) },
            modifier = Modifier.fillMaxWidth().menuAnchor(),
        )
        ExposedDropdownMenu(
            expanded = expanded,
            onDismissRequest = { expanded = false },
        ) {
            options.forEach { (value, text) ->
                DropdownMenuItem(
                    text = { Text(text, fontSize = 12.sp) },
                    onClick = {
                        expanded = false
                        onSelect(value)
                    },
                )
            }
        }
    }
}

@Composable
private fun SwitchRow(label: String, checked: Boolean, enabled: Boolean, onChange: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(label, fontSize = 12.sp, color = Muted, modifier = Modifier.weight(1f))
        Switch(checked = checked, onCheckedChange = onChange, enabled = enabled)
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun DeviceCard(
    dev: SdrDeviceInfo,
    multi: Boolean,
    context: Context,
    modifier: Modifier = Modifier,
) {
    var role by remember(dev.id, dev.workRole) { mutableStateOf(dev.workRole.ifBlank { "both" }) }
    var roleMenu by remember { mutableStateOf(false) }
    var rate by remember(dev.id, dev.desiredRate) {
        mutableStateOf(if (dev.desiredRate > 0) dev.desiredRate else dev.sampleRate)
    }
    var rateMenu by remember { mutableStateOf(false) }
    val roleOptions = listOf("both", "spectrum", "scan", "uvd")
    val rates = (dev.rateChoices.ifEmpty { listOf(dev.desiredRate) })
        .filter { it > 0 }.distinct().sorted()

    Card(
        modifier = modifier.fillMaxWidth(),
        colors = androidx.compose.material3.CardDefaults.cardColors(
            containerColor = Color(0xFF141C26),
        ),
    ) {
        Column(Modifier.padding(12.dp)) {
            Text(dev.name.ifBlank { dev.id }, fontWeight = FontWeight.SemiBold, fontSize = 14.sp)
            Text(
                listOf(dev.driver, dev.id, dev.tuner).filter { it.isNotBlank() && it != dev.driver }
                    .joinToString(" · "),
                color = Muted,
                fontSize = 10.sp,
            )
            Text(
                deviceActivityLabel(dev),
                color = if (dev.connected) Accent else Muted,
                fontSize = 12.sp,
                modifier = Modifier.padding(top = 5.dp),
            )
            val parts = mutableListOf<String>()
            if (dev.centerHz > 0) parts.add(String.format(Locale.US, "центр %.4f МГц", dev.centerHz / 1e6))
            val span = if (dev.spanHz > 0) dev.spanHz else dev.desiredRate.toDouble()
            if (span > 0) parts.add(String.format(Locale.US, "смуга %.3f МГц", span / 1e6))
            if (dev.centerHz > 0 && span > 0) parts.add(formatIqRange(dev.centerHz, span))
            if (dev.desiredRate > 0) parts.add(String.format(Locale.US, "Fs %.3f MS/s", dev.desiredRate / 1e6))
            parts.add(String.format(Locale.US, "RF gain 0…%.0f дБ", dev.gainMaxDb))
            if (parts.isNotEmpty()) {
                Text(parts.joinToString(" · "), color = Muted, fontSize = 10.sp)
            }
            if (dev.connected) {
                Spacer(Modifier.height(8.dp))
                ExposedDropdownMenuBox(
                    expanded = roleMenu,
                    onExpandedChange = { if (dev.connected) roleMenu = it },
                ) {
                    OutlinedTextField(
                        value = deviceRoleLabel(role),
                        onValueChange = {},
                        readOnly = true,
                        enabled = dev.connected,
                        singleLine = true,
                        label = { Text("Роль у мульти-SDR", fontSize = 10.sp) },
                        trailingIcon = { ExposedDropdownMenuDefaults.TrailingIcon(expanded = roleMenu) },
                        modifier = Modifier.fillMaxWidth().menuAnchor(),
                    )
                    ExposedDropdownMenu(
                        expanded = roleMenu,
                        onDismissRequest = { roleMenu = false },
                    ) {
                        roleOptions.forEach { option ->
                            DropdownMenuItem(
                                text = { Text(deviceRoleLabel(option), fontSize = 12.sp) },
                                onClick = {
                                    role = option
                                    roleMenu = false
                                    SdrService.send(context, SdrService.ACTION_DEVICE_CONFIG) {
                                        putExtra(SdrService.EXTRA_ID, dev.id)
                                        putExtra(SdrService.EXTRA_MODE, option)
                                    }
                                },
                            )
                        }
                    }
                }
            }
            if (rates.size > 1 && role != "uvd") {
                Spacer(Modifier.height(6.dp))
                ExposedDropdownMenuBox(
                    expanded = rateMenu,
                    onExpandedChange = { if (dev.connected) rateMenu = it },
                ) {
                    OutlinedTextField(
                        value = String.format(Locale.US, "%.3f MS/s", rate / 1e6),
                        onValueChange = {},
                        readOnly = true,
                        enabled = dev.connected,
                        singleLine = true,
                        label = { Text("Смуга (Fs)", fontSize = 10.sp) },
                        trailingIcon = { ExposedDropdownMenuDefaults.TrailingIcon(expanded = rateMenu) },
                        modifier = Modifier.fillMaxWidth().menuAnchor(),
                    )
                    ExposedDropdownMenu(
                        expanded = rateMenu,
                        onDismissRequest = { rateMenu = false },
                    ) {
                        rates.forEach { option ->
                            DropdownMenuItem(
                                text = { Text(String.format(Locale.US, "%.3f MS/s", option / 1e6), fontSize = 12.sp) },
                                onClick = {
                                    rate = option
                                    rateMenu = false
                                    SdrService.send(context, SdrService.ACTION_DEVICE_CONFIG) {
                                        putExtra(SdrService.EXTRA_ID, dev.id)
                                        putExtra(SdrService.EXTRA_HZ, option)
                                    }
                                },
                            )
                        }
                    }
                }
            }
            Column(
                Modifier.fillMaxWidth().padding(top = 8.dp),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                if (dev.lnaChoices.isNotEmpty()) {
                    val lnaValues = dev.lnaChoices
                    val initialLna = dev.lnaDb ?: 0.0
                    var lna by remember(dev.id, dev.lnaDb) {
                        mutableStateOf(lnaValues.minByOrNull { abs(it - initialLna) } ?: lnaValues.first())
                    }
                    val isUhd = dev.driver.lowercase() in listOf("b200", "uhd")
                    LabeledDropdown(
                        label = if (isUhd) "Підсилення RX" else "LNA",
                        valueText = String.format(Locale.US, "%.1f дБ", lna),
                        options = lnaValues.map { value ->
                            value.toString() to String.format(Locale.US, "%.1f дБ", value)
                        },
                        enabled = dev.connected,
                    ) { raw ->
                        raw.toDoubleOrNull()?.let { value ->
                            lna = value
                            sendDeviceFields(context, dev.id, JSONObject().put("lna_gain", value))
                        }
                    }
                    if (dev.vgaSupported) {
                        val step = if (dev.vgaStep > 0.0) dev.vgaStep else 2.0
                        val vgaValues = buildList {
                            var v = dev.vgaMin
                            var guard = 0
                            while (v <= dev.vgaMax + 1e-6 && guard < 200) {
                                add(kotlin.math.round(v * 10.0) / 10.0)
                                v += step
                                guard++
                            }
                        }
                        if (vgaValues.isNotEmpty()) {
                            val initialVga = dev.vgaDb ?: 0.0
                            var vga by remember(dev.id, dev.vgaDb) {
                                mutableStateOf(vgaValues.minByOrNull { abs(it - initialVga) } ?: vgaValues.first())
                            }
                            LabeledDropdown(
                                label = "VGA",
                                valueText = String.format(Locale.US, "%.0f дБ", vga),
                                options = vgaValues.map { value ->
                                    value.toString() to String.format(Locale.US, "VGA %.0f дБ", value)
                                },
                                enabled = dev.connected,
                            ) { raw ->
                                raw.toDoubleOrNull()?.let { value ->
                                    vga = value
                                    sendDeviceFields(context, dev.id, JSONObject().put("vga_gain", value))
                                }
                            }
                        }
                    }
                    if (dev.ampSupported) {
                        var amp by remember(dev.id, dev.amp) { mutableStateOf(dev.amp) }
                        SwitchRow("Підсилювач AMP (+14 дБ)", amp, dev.connected) { checked ->
                            amp = checked
                            sendDeviceFields(context, dev.id, JSONObject().put("amp", checked))
                        }
                    }
                }
                if (dev.antennaSupported) {
                    val names = dev.antennaOptions.ifEmpty { listOf("TX/RX", "RX2") }
                    var antenna by remember(dev.id, dev.antenna) {
                        mutableStateOf(dev.antenna.ifBlank { names.first() })
                    }
                    LabeledDropdown(
                        label = "Антена",
                        valueText = antenna,
                        options = names.map { it to it },
                        enabled = dev.connected,
                    ) { value ->
                        antenna = value
                        sendDeviceFields(context, dev.id, JSONObject().put("antenna", value))
                    }
                }
                if (dev.basebandFilterSupported) {
                    var filterHz by remember(dev.id, dev.basebandFilterHz) { mutableStateOf(dev.basebandFilterHz) }
                    val options = mutableListOf("" to "Авто")
                    dev.basebandFilterChoices.forEach { hz ->
                        options.add(
                            String.format(Locale.US, "%.6f", hz) to
                                String.format(Locale.US, "%.2f МГц", hz / 1e6)
                        )
                    }
                    LabeledDropdown(
                        label = "Апаратний фільтр",
                        valueText = filterHz?.let { String.format(Locale.US, "%.2f МГц", it / 1e6) } ?: "Авто",
                        options = options,
                        enabled = dev.connected,
                    ) { raw ->
                        val hz = raw.toDoubleOrNull()
                        filterHz = hz
                        val payload = JSONObject()
                        payload.put("baseband_filter_hz", if (hz == null) JSONObject.NULL else hz.toLong())
                        sendDeviceFields(context, dev.id, payload)
                    }
                }
                if (dev.biasTeeSupported) {
                    var bias by remember(dev.id, dev.biasTee) { mutableStateOf(dev.biasTee) }
                    SwitchRow("Живлення антени (bias tee 3.3 В)", bias, dev.connected) { checked ->
                        bias = checked
                        sendDeviceFields(context, dev.id, JSONObject().put("bias_tee", checked))
                    }
                }
                if (dev.wireFormatSupported) {
                    val wires = dev.wireFormatOptions.ifEmpty { listOf("sc16", "sc12", "sc8") }
                        .map { it.lowercase() }
                    var wire by remember(dev.id, dev.wireFormat) {
                        mutableStateOf(dev.wireFormat.lowercase())
                    }
                    val labels = mapOf(
                        "sc16" to "sc16 (16 біт)",
                        "sc12" to "sc12 (12 біт)",
                        "sc8" to "sc8 (8 біт)",
                    )
                    LabeledDropdown(
                        label = "Формат IQ (USB)",
                        valueText = labels[wire] ?: wire,
                        options = wires.map { it to (labels[it] ?: it) },
                        enabled = dev.connected,
                    ) { value ->
                        wire = value
                        sendDeviceFields(context, dev.id, JSONObject().put("wire_format", value))
                    }
                }
                if (dev.numRecvFramesSupported) {
                    val frames = dev.numRecvFramesOptions.ifEmpty {
                        listOf(16, 32, 64, 128, 256, 512, 1024)
                    }
                    var framesValue by remember(dev.id, dev.numRecvFrames) {
                        mutableStateOf(dev.numRecvFrames)
                    }
                    val options = mutableListOf("" to "Авто")
                    frames.forEach { options.add(it.toString() to it.toString()) }
                    LabeledDropdown(
                        label = "USB-буфери, кадрів",
                        valueText = framesValue?.toString() ?: "Авто",
                        options = options,
                        enabled = dev.connected,
                    ) { raw ->
                        val value = raw.toIntOrNull()
                        framesValue = value
                        val payload = JSONObject()
                        payload.put("num_recv_frames", if (value == null) JSONObject.NULL else value)
                        sendDeviceFields(context, dev.id, payload)
                    }
                }
                if (dev.recvFrameSizeSupported) {
                    val sizes = dev.recvFrameSizeOptions.ifEmpty { listOf(8176, 16360) }
                    var sizeValue by remember(dev.id, dev.recvFrameSize) {
                        mutableStateOf(dev.recvFrameSize)
                    }
                    val options = mutableListOf("" to "Авто")
                    sizes.forEach { options.add(it.toString() to "$it Б") }
                    LabeledDropdown(
                        label = "USB-буфер, байт",
                        valueText = sizeValue?.let { "$it Б" } ?: "Авто",
                        options = options,
                        enabled = dev.connected,
                    ) { raw ->
                        val value = raw.toIntOrNull()
                        sizeValue = value
                        val payload = JSONObject()
                        payload.put("recv_frame_size", if (value == null) JSONObject.NULL else value)
                        sendDeviceFields(context, dev.id, payload)
                    }
                }
                if (dev.masterClockRateSupported) {
                    val clocks = dev.masterClockRateChoices.toMutableList()
                    dev.masterClockRate?.let { if (it > 0L && it !in clocks) clocks.add(it) }
                    clocks.sort()
                    var mclk by remember(dev.id, dev.masterClockRate) {
                        mutableStateOf(dev.masterClockRate)
                    }
                    val options = mutableListOf("" to "Авто")
                    clocks.forEach { hz ->
                        options.add(hz.toString() to String.format(Locale.US, "%.3g МГц", hz / 1e6))
                    }
                    LabeledDropdown(
                        label = "Master clock",
                        valueText = mclk?.let { String.format(Locale.US, "%.3g МГц", it / 1e6) } ?: "Авто",
                        options = options,
                        enabled = dev.connected,
                    ) { raw ->
                        val value = raw.toLongOrNull()
                        mclk = value
                        val payload = JSONObject()
                        payload.put("master_clock_rate", if (value == null) JSONObject.NULL else value)
                        sendDeviceFields(context, dev.id, payload)
                    }
                }
                if (dev.clockSourceSupported) {
                    val optionsList = dev.clockSourceOptions.ifEmpty { listOf("internal", "external") }
                    var clockSource by remember(dev.id, dev.clockSource) {
                        mutableStateOf(dev.clockSource.ifBlank { "internal" })
                    }
                    LabeledDropdown(
                        label = "Джерело такту (REF)",
                        valueText = clockSource,
                        options = optionsList.map { it to it },
                        enabled = dev.connected,
                    ) { value ->
                        clockSource = value
                        sendDeviceFields(context, dev.id, JSONObject().put("clock_source", value))
                    }
                }
                if (dev.timeSourceSupported) {
                    val optionsList = dev.timeSourceOptions.ifEmpty { listOf("internal", "external") }
                    var timeSource by remember(dev.id, dev.timeSource) {
                        mutableStateOf(dev.timeSource.ifBlank { "internal" })
                    }
                    LabeledDropdown(
                        label = "Джерело часу (PPS)",
                        valueText = timeSource,
                        options = optionsList.map { it to it },
                        enabled = dev.connected,
                    ) { value ->
                        timeSource = value
                        sendDeviceFields(context, dev.id, JSONObject().put("time_source", value))
                    }
                }
                if (dev.ppmSupported) {
                    var ppmText by remember(dev.id, dev.ppm) {
                        mutableStateOf(String.format(Locale.US, "%.0f", dev.ppm))
                    }
                    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                        OutlinedTextField(
                            value = ppmText,
                            onValueChange = { ppmText = it },
                            singleLine = true,
                            enabled = dev.connected,
                            label = { Text("PPM-корекція", fontSize = 10.sp) },
                            modifier = Modifier.weight(1f),
                        )
                        Spacer(Modifier.width(6.dp))
                        TextButton(onClick = {
                            val value = ppmText.trim().replace(',', '.').toDoubleOrNull()?.roundToInt()
                            if (value != null && value in -1000..1000) {
                                sendDeviceFields(context, dev.id, JSONObject().put("ppm", value))
                            }
                        }) { Text("OK") }
                    }
                }
                if (dev.offsetTuningSupported) {
                    var offsetTuning by remember(dev.id, dev.offsetTuning) {
                        mutableStateOf(dev.offsetTuning)
                    }
                    SwitchRow("Налаштування R820T (offset tuning)", offsetTuning, dev.connected) { checked ->
                        offsetTuning = checked
                        sendDeviceFields(context, dev.id, JSONObject().put("offset_tuning", checked))
                    }
                }
                if (dev.directSamplingSupported) {
                    var direct by remember(dev.id, dev.directSampling) { mutableStateOf(dev.directSampling) }
                    val directLabels = mapOf(0 to "Вимк", 1 to "I", 2 to "Q (HF)")
                    LabeledDropdown(
                        label = "Direct sampling",
                        valueText = directLabels[direct] ?: "Вимк",
                        options = listOf("0" to "Вимк", "1" to "I", "2" to "Q (HF)"),
                        enabled = dev.connected,
                    ) { raw ->
                        raw.toIntOrNull()?.let { value ->
                            direct = value
                            sendDeviceFields(context, dev.id, JSONObject().put("direct_sampling", value))
                        }
                    }
                }
                if (dev.digitalAgcSupported) {
                    var agc by remember(dev.id, dev.digitalAgc) { mutableStateOf(dev.digitalAgc) }
                    SwitchRow("AGC RTL2832U", agc, dev.connected) { checked ->
                        agc = checked
                        sendDeviceFields(context, dev.id, JSONObject().put("digital_agc", checked))
                    }
                }
            }
        }
    }
}

/* ---------------------------------------------------------------------- */
/* UVD 740 MHz decoder                                                    */
/* ---------------------------------------------------------------------- */
@Composable
fun UvdTab(status: Status) {
    val liveUvd by SdrState.uvd.collectAsState()
    val uvd = liveUvd ?: status.uvd
    Column(Modifier.fillMaxSize().padding(top = 8.dp)) {
        Text(
            "UVD-декодер · 740 МГц",
            fontSize = 15.sp,
            fontWeight = FontWeight.SemiBold,
            color = Color(0xFFE6EDF3),
        )
        val statusText = when {
            uvd == null -> "UVD-декодер: немає даних від сервера."
            !uvd.selected -> "Сканер не вибраний. Декодер не працює — у вкладці «Пристрої» виберіть роль «UVD-декодер (740 МГц)» для потрібного SDR."
            else -> {
                val name = uvd.scannerName.ifBlank { uvd.scannerId.ifBlank { "—" } }
                val rate = if (uvd.sampleRate > 0) String.format(Locale.US, " · Fs %.3f MS/s", uvd.sampleRate / 1e6) else ""
                String.format(
                    Locale.US,
                    "Приймач: %s · %.4f МГц%s · %s · повідомлень: %d",
                    name, uvd.freqHz / 1e6, rate, uvd.status.ifBlank { "—" }, uvd.messagesTotal,
                )
            }
        }
        Text(
            statusText,
            fontSize = 12.sp,
            color = if (uvd?.running == true) Accent else Muted,
            modifier = Modifier.padding(top = 5.dp),
        )
        Text(
            "Приймач автоматично настроюється на 740 МГц (2 MS/s; для Fobos — 8 MS/s із децимацією до 2 MS/s).",
            fontSize = 10.sp,
            color = Muted,
            modifier = Modifier.padding(top = 4.dp, bottom = 8.dp),
        )
        val data = uvd
        if (data != null && data.selected && data.messages.isNotEmpty()) {
            LazyColumn(
                modifier = Modifier.fillMaxSize(),
                verticalArrangement = Arrangement.spacedBy(5.dp),
                contentPadding = PaddingValues(bottom = 16.dp),
            ) {
                items(data.messages, key = { it.id }) { msg ->
                    Column(
                        Modifier.fillMaxWidth()
                            .background(Color(0xFF141C26), RoundedCornerShape(8.dp))
                            .padding(horizontal = 10.dp, vertical = 7.dp),
                    ) {
                        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                            Text(msg.time, color = Muted, fontSize = 10.sp, modifier = Modifier.width(86.dp))
                            Text(msg.type, color = Accent, fontSize = 11.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.width(42.dp))
                            Text(msg.raw, color = Muted, fontSize = 10.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        }
                        if (msg.details.isNotBlank()) {
                            Text(msg.details, color = Color(0xFFE6EDF3), fontSize = 12.sp, modifier = Modifier.padding(top = 2.dp))
                        }
                    }
                }
            }
        } else {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.TopCenter) {
                Text(
                    if (data?.selected == true) "Повідомлень поки немає — очікування посилок на 740 МГц." else "Декодер не активний.",
                    color = Muted,
                    fontSize = 12.sp,
                    modifier = Modifier.padding(top = 20.dp),
                )
            }
        }
    }
}

/* ---------------------------------------------------------------------- */
/* Recordings                                                             */
/* ---------------------------------------------------------------------- */
@Composable
fun RecordingsTab(signals: List<Recording>, local: List<LocalRecording>) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var showIqManager by remember { mutableStateOf(false) }
    val baseUrl by SdrState.baseUrl.collectAsState()
    val prefs = remember {
        context.getSharedPreferences("sdrscan", android.content.Context.MODE_PRIVATE)
    }
    var deleteAfter by remember {
        mutableStateOf(prefs.getBoolean("delete_after_sync", false))
    }
    val iqRecordings by SdrState.iqRecordings.collectAsState()

    LaunchedEffect(Unit) {
        SdrService.send(context, SdrService.ACTION_REFRESH)
        SdrService.send(context, SdrService.ACTION_IQ_REFRESH)
    }

    Column(Modifier.fillMaxSize().padding(top = 8.dp)) {
        Row(
            Modifier.fillMaxWidth().padding(bottom = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f)) {
                Text("Видаляти з сервера після синхронізації", fontSize = 13.sp)
                Text(
                    "вимкнено за замовчуванням — увімкніть вручну",
                    color = Muted,
                    fontSize = 10.sp,
                )
            }
            Switch(
                checked = deleteAfter,
                onCheckedChange = {
                    deleteAfter = it
                    prefs.edit().putBoolean("delete_after_sync", it).apply()
                },
            )
        }

        var external by remember {
            mutableStateOf(prefs.getBoolean("storage_external", false))
        }

        Row(
            Modifier.fillMaxWidth().padding(bottom = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f)) {
                Text("Зберігати на зовнішній пам'яті", fontSize = 13.sp)
                Text(
                    "Android/data/com.sdrscan.client/files/recordings",
                    color = Muted,
                    fontSize = 10.sp,
                )
            }
            Switch(
                checked = external,
                onCheckedChange = {
                    external = it
                    prefs.edit().putBoolean("storage_external", it).apply()
                    SdrService.send(context, SdrService.ACTION_SET_STORAGE)
                },
            )
        }

        var confirmClear by remember { mutableStateOf(false) }

        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = { SdrService.send(context, SdrService.ACTION_SYNC) }) {
                Text("⟳ Синхронізувати")
            }
            OutlinedButton(onClick = { confirmClear = true }) {
                Text("🗑 Очистити")
            }
        }

        if (confirmClear) {
            AlertDialog(
                onDismissRequest = { confirmClear = false },
                title = { Text("Очистити локальні записи?") },
                text = {
                    Text("Будуть видалені всі локальні WAV-файли. Записи на сервері не зміняться.")
                },
                confirmButton = {
                    TextButton(onClick = {
                        confirmClear = false
                        SdrService.send(context, SdrService.ACTION_CLEAR)
                    }) { Text("Видалити") }
                },
                dismissButton = {
                    TextButton(onClick = { confirmClear = false }) { Text("Скасувати") }
                },
            )
        }

        Button(
            onClick = { showIqManager = true },
            modifier = Modifier.fillMaxWidth().padding(bottom = 6.dp),
        ) {
            Text("🗂 Керувати IQ-записами (сервер + клієнт)")
        }

        LazyColumn(Modifier.weight(1f)) {
            item {
                Text(
                    "IQ-записи (cu8)",
                    color = Muted,
                    fontSize = 12.sp,
                    modifier = Modifier.padding(top = 10.dp),
                )
            }
            if (iqRecordings.isEmpty()) {
                item {
                    Text(
                        "IQ-записів немає (кнопка «⏺ Записати IQ» на вкладці «Спектр»)",
                        color = Muted,
                        fontSize = 10.sp,
                        modifier = Modifier.padding(vertical = 4.dp),
                    )
                }
            }
            items(iqRecordings, key = { "iq-${it.id}" }) { rec ->
                Row(
                    Modifier.fillMaxWidth().padding(vertical = 3.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Text("[сервер] ${rec.display()}", fontSize = 11.sp)
                        if (rec.sampleRate > 0) {
                            Text(
                                String.format(Locale.US, "Fs %.2f МГц/с", rec.sampleRate / 1e6),
                                color = Muted,
                                fontSize = 10.sp,
                            )
                        }
                    }
                }
            }
            item {
                Text("З сервера (WAV)", color = Muted, fontSize = 12.sp, modifier = Modifier.padding(top = 10.dp))
            }
            items(signals) { rec ->
                RecordingRow(rec) {
                    playSource("${SdrState.baseUrl.value}/api/recordings/${rec.id}/audio")
                }
            }

            item {
                Text("Локально", color = Muted, fontSize = 12.sp, modifier = Modifier.padding(top = 12.dp))
            }
            items(local) { rec ->
                Row(
                    Modifier.fillMaxWidth().padding(vertical = 3.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Text(rec.display(), fontSize = 11.sp)
                    }
                    TextButton(onClick = {
                        playSource(rec.path)
                    }) { Text("▶") }
                    TextButton(onClick = {
                        SdrService.send(context, SdrService.ACTION_DELETE) {
                            putExtra(SdrService.EXTRA_ID, rec.id)
                        }
                    }) { Text("✕") }
                }
            }
        }

        if (showIqManager) {
            IqManagerDialog(
                baseUrl = baseUrl,
                onDismiss = {
                    showIqManager = false
                    SdrService.send(context, SdrService.ACTION_IQ_REFRESH)
                },
                onChanged = { SdrService.send(context, SdrService.ACTION_IQ_REFRESH) },
                onDeleteRequested = { kind, target ->
                    scope.launch {
                        val message = deleteIqRows(baseUrl, kind, target, iqClientDir(context))
                        SdrState.message.value = message
                        SdrService.send(context, SdrService.ACTION_IQ_REFRESH)
                    }
                },
            )
        }
    }
}

/* ---------------------------------------------------------------------- */
/* playback                                                               */
/* ---------------------------------------------------------------------- */
fun playSource(source: String) {
    try {
        mediaPlayer?.release()
        mediaPlayer = MediaPlayer().apply {
            setDataSource(source)
            setOnPreparedListener { start() }
            setOnErrorListener { _, _, _ -> true }
            prepareAsync()
        }
    } catch (_: Exception) {
    }
}
