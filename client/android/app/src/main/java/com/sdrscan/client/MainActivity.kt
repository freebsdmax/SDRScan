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
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.Checkbox
import androidx.compose.material3.DropdownMenu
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
import androidx.compose.runtime.mutableStateMapOf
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
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.text.input.ImeAction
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
    val clipboard = LocalClipboardManager.current
    val prefs = remember { context.getSharedPreferences("sdrscan", Context.MODE_PRIVATE) }
    val live by SdrState.live.collectAsState()
    val manualRecord by SdrState.manualRecord.collectAsState()
    val local by SdrState.local.collectAsState()
    val profile by SdrState.profile.collectAsState()
    var tune by remember { mutableStateOf("103.8856") }
    var mode by remember { mutableStateOf("wfm") }
    var stepKhz by remember { mutableStateOf("5.0") }
    var showFreqPanel by remember { mutableStateOf(false) }
    var showIgnoredDialog by remember { mutableStateOf(false) }
    var showRecordFilterDialog by remember { mutableStateOf(false) }
    var showProScanDialog by remember { mutableStateOf(false) }
    var showFolderDialog by remember { mutableStateOf(false) }
    var confirmClear by remember { mutableStateOf(false) }
    var deleteAfterSync by remember { mutableStateOf(prefs.getBoolean("delete_after_sync", false)) }
    var externalStorage by remember { mutableStateOf(prefs.getBoolean("storage_external", false)) }
    val entries = remember { mutableStateListOf<UiEntry>() }
    var ignored by remember { mutableStateOf(profile.ignoredFreqs) }
    var ignoredInput by remember { mutableStateOf("") }
    var ignoredMessage by remember { mutableStateOf("") }
    var squelch by remember { mutableStateOf("8.5") }
    var minSignal by remember { mutableStateOf("400") }
    var hang by remember { mutableStateOf("1200") }
    var maxRecord by remember { mutableStateOf("0") }
    var profileStatus by remember { mutableStateOf("") }
    var proScanStatus by remember { mutableStateOf("") }
    var proScanText by remember { mutableStateOf("") }
    val bwFields = remember { mutableStateMapOf<String, String>() }
    var wbChannels by remember { mutableStateOf("3") }
    var wbTile by remember { mutableStateOf("0") }
    var wbNearest by remember { mutableStateOf(false) }
    var wbEdited by remember { mutableStateOf(false) }
    var selectedSignalId by remember { mutableStateOf<String?>(null) }
    var selectedLocalId by remember { mutableStateOf<String?>(null) }
    var paused by remember { mutableStateOf(false) }

    val modes = listOf("nfm", "wfm", "am", "usb", "lsb", "p25", "dmr", "nxdn", "nxdn96")
    val bwModes = listOf(
        "nfm" to "NFM", "wfm" to "WFM", "am" to "AM", "usb" to "USB", "lsb" to "LSB",
        "p25" to "P25", "dmr" to "DMR", "nxdn" to "NXDN", "nxdn96" to "NXDN96",
    )
    val defaultBw = mapOf(
        "nfm" to 12.5, "wfm" to 200.0, "am" to 9.0, "usb" to 3.0, "lsb" to 3.0,
        "p25" to 12.5, "dmr" to 12.5, "nxdn" to 8.0, "nxdn96" to 12.5,
    )

    LaunchedEffect(profile) {
        entries.clear()
        entries.addAll(profile.entries.map { UiEntry.from(it) })
        ignored = profile.ignoredFreqs
        squelch = fmtNum(profile.squelchDb)
        minSignal = profile.minSignalMs.toString()
        hang = profile.hangMs.toString()
        maxRecord = profile.maxRecordSeconds.toString()
        profileStatus = "профіль «${profile.name}», точок: ${profile.entries.size}"
    }
    LaunchedEffect(status.bandwidthByMode) {
        bwModes.forEach { (m, _) ->
            if (bwFields[m] == null) {
                val khz = status.bandwidthByMode[m]?.takeIf { it > 0 }?.div(1000.0)
                    ?: defaultBw[m] ?: 12.5
                bwFields[m] = fmtNum(khz)
            }
        }
    }
    LaunchedEffect(status.widebandScanChannels, status.widebandTilePercent, status.widebandNearestPeak) {
        if (!wbEdited) {
            status.widebandScanChannels?.let { wbChannels = it.toString() }
            status.widebandTilePercent?.let { wbTile = if (it <= 0.0) "0" else fmtNum(it) }
            status.widebandNearestPeak?.let { wbNearest = it }
        }
    }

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

    fun currentProfile(): Profile = Profile(
        name = profile.name,
        entries = entries.mapNotNull { it.toEntry() },
        ignoredFreqs = ignored.sorted(),
        squelchDb = squelch.replace(',', '.').toDoubleOrNull() ?: profile.squelchDb,
        minSignalMs = minSignal.toIntOrNull() ?: profile.minSignalMs,
        hangMs = hang.toIntOrNull() ?: profile.hangMs,
        settleMs = profile.settleMs,
        measureMs = profile.measureMs,
        maxRecordSeconds = maxRecord.toIntOrNull() ?: profile.maxRecordSeconds,
    )

    fun sendProfile(built: Profile, statusText: String? = null) {
        if (statusText != null) profileStatus = statusText
        SdrService.send(context, SdrService.ACTION_PROFILE) {
            putExtra(SdrService.EXTRA_PROFILE, built.toJson().toString())
        }
    }

    fun applyAll() {
        val parsedBw = mutableMapOf<String, Double>()
        for ((m, label) in bwModes) {
            val v = bwFields[m]?.replace(',', '.')?.toDoubleOrNull()
            if (v == null || !v.isFinite() || v < 0.5 || v > 250.0) {
                profileStatus = "Некоректна смуга $label: 0.5…250 кГц"
                SdrState.message.value = profileStatus
                return
            }
            parsedBw[m] = v
        }
        val sq = squelch.replace(',', '.').toDoubleOrNull()
        if (sq == null || !sq.isFinite() || sq < 0.0 || sq > 60.0) {
            profileStatus = "Некоректний поріг SNR (0…60 дБ)"
            SdrState.message.value = profileStatus
            return
        }
        val mn = minSignal.toIntOrNull()
        val hg = hang.toIntOrNull()
        val mr = maxRecord.toIntOrNull()
        if (mn == null || mn < 0 || mn > 60000) {
            profileStatus = "Некоректний мін. сигнал (0…60000 мс)"
            SdrState.message.value = profileStatus
            return
        }
        if (hg == null || hg < 0 || hg > 60000) {
            profileStatus = "Некоректне утримання (0…60000 мс)"
            SdrState.message.value = profileStatus
            return
        }
        if (mr == null || mr < 0 || mr > 3600) {
            profileStatus = "Некоректний макс. запис (0…3600 с)"
            SdrState.message.value = profileStatus
            return
        }
        val chRaw = wbChannels.toIntOrNull()
            ?: wbChannels.replace(',', '.').toDoubleOrNull()?.roundToInt()
        if (chRaw == null) {
            profileStatus = "Некоректні канали ШС: 1…32"
            SdrState.message.value = profileStatus
            return
        }
        val chClamped = chRaw.coerceIn(1, 32)
        wbChannels = chClamped.toString()
        val tileRaw = wbTile.replace(',', '.').toDoubleOrNull()
        if (tileRaw == null || !tileRaw.isFinite()) {
            profileStatus = "Некоректна ширина плитки: 0 (авто) або 5…100 %"
            SdrState.message.value = profileStatus
            return
        }
        val tile = if (tileRaw < 5.0) 0.0 else ((minOf(tileRaw, 100.0) * 10.0).roundToInt() / 10.0)
        wbTile = if (tile == 0.0) "0" else fmtNum(tile)
        wbEdited = false
        val built = currentProfile().copy(
            squelchDb = sq,
            minSignalMs = mn,
            hangMs = hg,
            maxRecordSeconds = mr,
        )
        sendProfile(built, "Застосовано")
        bwModes.forEach { (m, _) ->
            SdrService.send(context, SdrService.ACTION_BANDWIDTH) {
                putExtra(SdrService.EXTRA_MODE, m)
                putExtra(SdrService.EXTRA_HZ, Math.round(parsedBw[m]!! * 1000.0).toInt())
            }
        }
        SdrService.send(context, SdrService.ACTION_WIDEBAND_CONFIG) {
            putExtra(SdrService.EXTRA_CHANNELS, chClamped)
            putExtra(SdrService.EXTRA_TILE_PERCENT, tile)
            putExtra(SdrService.EXTRA_ON, wbNearest)
        }
    }

    fun toggleIgnore(rec: Recording) {
        val hz = rec.freq
        val next = if (hz in ignored) ignored - hz else (ignored + hz).sorted()
        ignored = next
        sendProfile(currentProfile().copy(ignoredFreqs = next))
    }

    fun addIgnoredInput() {
        val v = ignoredInput.trim().replace(',', '.').toDoubleOrNull()
        if (v == null || !v.isFinite() || v <= 0.0) {
            ignoredMessage = "Введіть частоту в МГц, наприклад 91.4 або 105.300"
        } else {
            val hz = Math.round(v * 1e6)
            if (hz in ignored) {
                ignoredMessage = "Така частота вже у списку"
            } else {
                ignored = (ignored + hz).sorted()
                ignoredMessage = "Додано ${String.format(Locale.US, "%.4f MHz", hz / 1e6)}"
                ignoredInput = ""
            }
        }
    }

    fun playPause(play: () -> Unit) {
        if (paused) {
            try { mediaPlayer?.start() } catch (_: Exception) { }
            paused = false
        } else {
            play()
            paused = false
        }
    }
    fun pauseToggle() {
        val player = mediaPlayer ?: return
        try {
            if (player.isPlaying) {
                player.pause()
                paused = true
            } else {
                player.start()
                paused = false
            }
        } catch (_: Exception) { }
    }

    val selectedSignal = signals.firstOrNull { it.id == selectedSignalId } ?: signals.firstOrNull()
    val selectedLocal = local.firstOrNull { it.id == selectedLocalId } ?: local.firstOrNull()
    val folderBase = (if (externalStorage) context.getExternalFilesDir(null) else context.filesDir) ?: context.filesDir
    val folderPath = folderBase.absolutePath + "/recordings"

    Column(Modifier.fillMaxSize().padding(top = 6.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
        // Windows-style top status card.
        Column(
            Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(10.dp))
                .background(Color(0xFF141C26))
                .padding(horizontal = 10.dp, vertical = 6.dp),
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
                    if (status.freq > 0) String.format("%.4f MHz", status.freq / 1e6) else "—",
                    fontSize = 22.sp,
                    fontWeight = FontWeight.Bold,
                    color = Color(0xFFE6EDF3),
                )
                Spacer(Modifier.width(8.dp))
                Text(status.mode.uppercase(), fontSize = 11.sp, color = Muted)
            }
            Spacer(Modifier.height(3.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("Сила сигналу", color = Muted, fontSize = 10.sp, modifier = Modifier.width(88.dp))
                Text(
                    String.format(Locale.US, "%.1f dBFS", status.rssi),
                    color = Accent,
                    fontSize = 11.sp,
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.width(76.dp),
                )
                MeterBar(
                    fraction = ((status.rssi + 120.0) / 120.0).toFloat(),
                    color = Accent,
                    modifier = Modifier.weight(1f),
                )
            }
            Row(Modifier.fillMaxWidth().padding(top = 1.dp)) {
                Spacer(Modifier.width(164.dp))
                Row(
                    Modifier.weight(1f),
                    horizontalArrangement = Arrangement.SpaceBetween,
                ) {
                    listOf("-120 dB", "-100", "-80", "-60", "-40", "-20", "0 dB").forEach {
                        Text(it, color = Muted, fontSize = 8.sp)
                    }
                }
            }
            Row(Modifier.fillMaxWidth().padding(top = 2.dp), verticalAlignment = Alignment.CenterVertically) {
                Text("SNR", color = Muted, fontSize = 10.sp, modifier = Modifier.width(88.dp))
                Text(
                    String.format(Locale.US, "%.1f дБ", status.snr),
                    color = Color(0xFFE6EDF3),
                    fontSize = 11.sp,
                    modifier = Modifier.width(76.dp),
                )
                MeterBar(
                    fraction = (status.snr / 30.0).toFloat(),
                    color = Accent,
                    modifier = Modifier.weight(1f),
                )
            }
            val decoderLine = when {
                status.mode !in listOf("p25", "dmr", "nxdn", "nxdn96") -> ""
                status.decoder == null -> "Декодер ${status.mode.uppercase()}: немає даних від сервера"
                !status.decoder!!.available -> "Декодер ${status.mode.uppercase()}: DSD-FME не знайдено на сервері"
                !status.decoder!!.running -> "Декодер ${status.mode.uppercase()}: зупинено"
                else -> buildString {
                    val dec = status.decoder!!
                    append("Декодер ${status.mode.uppercase()}")
                    append(if (dec.sync) " · синхронізація ✓" else " · очікування сигналу")
                    if (dec.trunking) append(" · транкінг")
                    dec.nac?.let { append(" · NAC $it") }
                    dec.ran?.let { append(" · RAN $it") }
                    dec.cc?.let { append(" · CC $it") }
                    dec.tg?.let { append(" · TG $it") }
                    dec.src?.let { append(" · SRC $it") }
                }
            }
            if (decoderLine.isNotBlank()) {
                Text(decoderLine, color = Muted, fontSize = 9.sp, modifier = Modifier.padding(top = 2.dp))
            }
            Spacer(Modifier.height(5.dp))
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(5.dp),
            ) {
                TvButton("▶ Сканувати", {
                    SdrService.send(context, SdrService.ACTION_START)
                }, primary = true, fontSize = 11)
                TvButton("■ Стоп", {
                    SdrService.send(context, SdrService.ACTION_STOP)
                }, fontSize = 11)
                TvButton(if (live) "🔊 Live" else "🔇 Live", {
                    SdrService.send(
                        context,
                        if (live) SdrService.ACTION_LIVE_OFF else SdrService.ACTION_LIVE_ON,
                    )
                }, fontSize = 11)
                Text("Ручна частота", color = Muted, fontSize = 10.sp)
                CompactField(tune, { tune = it }, Modifier.width(94.dp), onEnter = {
                    tune.replace(',', '.').toDoubleOrNull()?.let { sendTune(it) }
                }, fontSize = 11)
                Text("MHz", color = Muted, fontSize = 10.sp)
                TvButton("▲", { tuneStep(+1) }, Modifier.width(28.dp), fontSize = 10)
                TvButton("▼", { tuneStep(-1) }, Modifier.width(28.dp), fontSize = 10)
                Text("Крок", color = Muted, fontSize = 10.sp)
                CompactField(stepKhz, { stepKhz = it }, Modifier.width(52.dp), fontSize = 11)
                Text("кГц", color = Muted, fontSize = 10.sp)
                Text("Режим", color = Muted, fontSize = 10.sp)
                TvMenuButton(
                    mode,
                    modes.map { it to it },
                    onSelect = {
                        mode = it
                        SdrService.send(context, SdrService.ACTION_MODE) {
                            putExtra(SdrService.EXTRA_MODE, it)
                        }
                    },
                    modifier = Modifier.width(72.dp),
                )
                TvButton("Налаштувати", {
                    tune.replace(',', '.').toDoubleOrNull()?.let { sendTune(it) }
                }, fontSize = 11)
                TvButton(
                    if (manualRecord) "● Стоп запису" else "● Запис",
                    {
                        SdrService.send(context, SdrService.ACTION_RECORD) {
                            putExtra(SdrService.EXTRA_RECORD_ON, !manualRecord)
                        }
                    },
                    fontSize = 11,
                    danger = manualRecord,
                )
            }
        }

        Row(
            Modifier.fillMaxWidth(),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            TvButton(if (showFreqPanel) "▾ Налаштування частот" else "▸ Налаштування частот", {
                showFreqPanel = !showFreqPanel
            })
            TvButton(
                if (ignored.isNotEmpty()) "Пропущені частоти (${ignored.size})…" else "Пропущені частоти…",
                { showIgnoredDialog = true },
            )
            TvButton("Фільтр запису…", { showRecordFilterDialog = true })
        }

        if (showFreqPanel) {
            Column(
                Modifier
                    .weight(1f)
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(10.dp))
                    .background(Color(0xFF141C26))
                    .padding(horizontal = 10.dp, vertical = 8.dp)
                    .verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(3.dp),
            ) {
                Text("ПРОФІЛЬ СКАНУВАННЯ", color = Color(0xFFE6EDF3), fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
                Row(
                    Modifier.fillMaxWidth().padding(top = 2.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(5.dp),
                ) {
                    Spacer(Modifier.width(26.dp))
                    Text("Тип", color = Muted, fontSize = 9.sp, modifier = Modifier.width(82.dp))
                    Text("Частота, MHz / діапазон: від — до, крок кГц", color = Muted, fontSize = 9.sp, modifier = Modifier.weight(1.6f))
                    Text("Режим", color = Muted, fontSize = 9.sp, modifier = Modifier.width(70.dp))
                    Text("Назва", color = Muted, fontSize = 9.sp, modifier = Modifier.weight(1f))
                    Spacer(Modifier.width(30.dp))
                }
                entries.forEachIndexed { index, entry ->
                    TvEntryRow(
                        entry = entry,
                        modes = modes,
                        onChange = { if (index in entries.indices) entries[index] = it },
                        onDelete = { if (index in entries.indices) entries.removeAt(index) },
                    )
                }
                if (entries.isEmpty()) {
                    Text("Список порожній — додайте частоту або діапазон.", color = Muted, fontSize = 10.sp)
                }
                Row(
                    Modifier.fillMaxWidth().padding(top = 2.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(5.dp),
                ) {
                    TvButton("＋ Частота", { entries.add(UiEntry(kind = "freq")) })
                    TvButton("＋ Діапазон", {
                        entries.add(UiEntry(kind = "range", start = "144", end = "146", step = "12.5"))
                    })
                    TvButton("Імпорт ProScan…", { showProScanDialog = true })
                    TvButton("Експорт ProScan…", { showProScanDialog = true })
                    TvButton("Очистити список", {
                        entries.clear()
                        proScanStatus = "список очищено — натисніть «Застосувати»"
                    })
                    if (proScanStatus.isNotBlank()) {
                        Text(proScanStatus, color = Muted, fontSize = 9.sp, maxLines = 1)
                    }
                }
                Text(
                    "Назва з колонки «Назва» потрапляє в ім'я файлу запису та в список записів.",
                    color = Muted,
                    fontSize = 9.sp,
                )

                Row(Modifier.fillMaxWidth().padding(top = 4.dp), verticalAlignment = Alignment.Bottom) {
                    Text("Смуги, кГц", color = Color(0xFFE6EDF3), fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
                }
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(5.dp),
                ) {
                    bwModes.forEach { (m, label) ->
                        Column(Modifier.width(62.dp)) {
                            Text(label, color = Muted, fontSize = 9.sp)
                            CompactField(bwFields[m] ?: "", { bwFields[m] = it }, Modifier.fillMaxWidth(), fontSize = 10)
                        }
                    }
                }

                Row(
                    Modifier.fillMaxWidth().padding(top = 4.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Column(Modifier.width(92.dp)) {
                        Text("Каналів ШС", color = Muted, fontSize = 9.sp)
                        CompactField(wbChannels, {
                            wbChannels = it
                            wbEdited = true
                        }, Modifier.fillMaxWidth(), fontSize = 10)
                    }
                    Column(Modifier.width(112.dp)) {
                        Text("Ширина плитки, %", color = Muted, fontSize = 9.sp)
                        CompactField(wbTile, {
                            wbTile = it
                            wbEdited = true
                        }, Modifier.fillMaxWidth(), fontSize = 10)
                    }
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        modifier = Modifier.clickable {
                            wbNearest = !wbNearest
                            wbEdited = true
                        },
                    ) {
                        Checkbox(checked = wbNearest, onCheckedChange = {
                            wbNearest = it
                            wbEdited = true
                        })
                        Text("Частота найближче до піка", color = Color(0xFFE6EDF3), fontSize = 10.sp)
                    }
                    Text("0 — авто (84 % смуги, ≤ 16.8 МГц)", color = Muted, fontSize = 9.sp)
                }

                Row(
                    Modifier.fillMaxWidth().padding(top = 4.dp),
                    verticalAlignment = Alignment.Bottom,
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Column(Modifier.width(96.dp)) {
                        Text("Поріг SNR, дБ", color = Muted, fontSize = 9.sp)
                        CompactField(squelch, { squelch = it }, Modifier.fillMaxWidth(), fontSize = 10)
                    }
                    Column(Modifier.width(104.dp)) {
                        Text("Мін. сигнал, мс", color = Muted, fontSize = 9.sp)
                        CompactField(minSignal, { minSignal = it }, Modifier.fillMaxWidth(), fontSize = 10)
                    }
                    Column(Modifier.width(104.dp)) {
                        Text("Утримання, мс", color = Muted, fontSize = 9.sp)
                        CompactField(hang, { hang = it }, Modifier.fillMaxWidth(), fontSize = 10)
                    }
                    Column(Modifier.width(96.dp)) {
                        Text("Макс. запис, с", color = Muted, fontSize = 9.sp)
                        CompactField(maxRecord, { maxRecord = it }, Modifier.fillMaxWidth(), fontSize = 10)
                    }
                    Text("(0 — як на сервері)", color = Muted, fontSize = 9.sp, modifier = Modifier.padding(bottom = 8.dp))
                    Spacer(Modifier.weight(1f))
                    TvButton("Застосувати", { applyAll() }, primary = true)
                    TvButton("Пропущені частоти…", { showIgnoredDialog = true })
                    if (profileStatus.isNotBlank()) {
                        Text(
                            profileStatus,
                            color = when {
                                profileStatus == "Застосовано" -> Accent
                                profileStatus.startsWith("Некоректн") -> Color(0xFFFFB020)
                                else -> Muted
                            },
                            fontSize = 9.sp,
                            maxLines = 1,
                            modifier = Modifier.padding(bottom = 8.dp),
                        )
                    }
                }
            }
        } else {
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
                        items(signals, key = { it.id }) { rec ->
                            val selected = rec.id == selectedSignal?.id
                            Row(
                                Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(4.dp))
                                    .background(if (selected) Color(0xFF1B2E3F) else Color.Transparent)
                                    .clickable { selectedSignalId = rec.id }
                                    .padding(horizontal = 5.dp, vertical = 3.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Text(
                                    rec.display(),
                                    color = Color(0xFFE6EDF3),
                                    fontSize = 11.sp,
                                    modifier = Modifier.weight(1f),
                                )
                            }
                        }
                        if (signals.isEmpty()) item {
                            Text("Записів немає", color = Muted, fontSize = 11.sp)
                        }
                    }
                    Row(
                        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(5.dp),
                    ) {
                        TvButton("▶ Відтворити", {
                            selectedSignal?.let { rec ->
                                playPause {
                                    playSource("${SdrState.baseUrl.value}/api/recordings/${rec.id}/audio")
                                }
                            }
                        }, enabled = selectedSignal != null)
                        TvButton(if (paused) "▶ Продовжити" else "⏸ Пауза", { pauseToggle() })
                        TvButton("⬇ Зберегти як…", {
                            selectedSignal?.let { rec ->
                                SdrService.send(context, SdrService.ACTION_SAVE_RECORDING) {
                                    putExtra(SdrService.EXTRA_ID, rec.id)
                                }
                            }
                        }, enabled = selectedSignal != null)
                        val ignoredSelected = selectedSignal?.let { it.freq in ignored } == true
                        TvButton(
                            if (ignoredSelected) "Знову записувати" else "Не записувати частоту",
                            { selectedSignal?.let { toggleIgnore(it) } },
                            enabled = selectedSignal != null,
                            danger = ignoredSelected,
                        )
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
                        TvButton("⟳ Синхронізувати", {
                            SdrService.send(context, SdrService.ACTION_SYNC)
                        })
                    }
                    Text("додано: ${local.size}", color = Muted, fontSize = 10.sp)
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        modifier = Modifier.clickable {
                            deleteAfterSync = !deleteAfterSync
                            prefs.edit().putBoolean("delete_after_sync", deleteAfterSync).apply()
                        },
                    ) {
                        Checkbox(checked = deleteAfterSync, onCheckedChange = {
                            deleteAfterSync = it
                            prefs.edit().putBoolean("delete_after_sync", it).apply()
                        })
                        Text("Видаляти з сервера після синхронізації", color = Color(0xFFE6EDF3), fontSize = 10.sp)
                    }
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(
                            "Тека: $folderPath",
                            color = Muted,
                            fontSize = 9.sp,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                            modifier = Modifier.weight(1f),
                        )
                        TvButton("📂 Змінити", { showFolderDialog = true })
                    }
                    LazyColumn(Modifier.weight(1f).padding(top = 2.dp)) {
                        items(local, key = { it.id }) { rec ->
                            val selected = rec.id == selectedLocal?.id
                            Row(
                                Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(4.dp))
                                    .background(if (selected) Color(0xFF1B2E3F) else Color.Transparent)
                                    .clickable { selectedLocalId = rec.id }
                                    .padding(horizontal = 5.dp, vertical = 3.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Text(
                                    rec.display(),
                                    color = Color(0xFFE6EDF3),
                                    fontSize = 11.sp,
                                    modifier = Modifier.weight(1f),
                                )
                            }
                        }
                        if (local.isEmpty()) item {
                            Text("Локальних записів немає", color = Muted, fontSize = 11.sp)
                        }
                    }
                    Row(
                        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(5.dp),
                    ) {
                        TvButton("▶ Відтворити", {
                            selectedLocal?.let { rec ->
                                if (rec.path.isNotBlank()) {
                                    playPause { playSource(rec.path) }
                                }
                            }
                        }, enabled = selectedLocal != null)
                        TvButton(if (paused) "▶ Продовжити" else "⏸ Пауза", { pauseToggle() })
                        TvButton("📂 Тека", { showFolderDialog = true })
                        TvButton("✕ Видалити", {
                            selectedLocal?.let { rec ->
                                SdrService.send(context, SdrService.ACTION_DELETE) {
                                    putExtra(SdrService.EXTRA_ID, rec.id)
                                }
                            }
                        }, enabled = selectedLocal != null)
                        TvButton("🗑 Очистити", { confirmClear = true }, danger = true)
                    }
                }
            }
        }
    }

    if (showFolderDialog) {
        AlertDialog(
            onDismissRequest = { showFolderDialog = false },
            title = { Text("Тека локальних записів") },
            text = {
                Column(Modifier.width(560.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("Тека: $folderPath", color = Color(0xFFE6EDF3), fontSize = 11.sp)
                    Text(
                        "Виберіть розташування локальних записів. Файли з іншої теки залишаються на диску.",
                        color = Muted,
                        fontSize = 10.sp,
                    )
                    TvButton("Внутрішня пам'ять застосунку", {
                        externalStorage = false
                        prefs.edit().putBoolean("storage_external", false).apply()
                        SdrService.send(context, SdrService.ACTION_SET_STORAGE)
                        showFolderDialog = false
                    }, modifier = Modifier.fillMaxWidth(), enabled = externalStorage)
                    TvButton("Зовнішня пам'ять (Android/data/com.sdrscan.client/files)", {
                        externalStorage = true
                        prefs.edit().putBoolean("storage_external", true).apply()
                        SdrService.send(context, SdrService.ACTION_SET_STORAGE)
                        showFolderDialog = false
                    }, modifier = Modifier.fillMaxWidth(), enabled = !externalStorage)
                    Text("Поточна: $folderPath", color = Muted, fontSize = 9.sp)
                }
            },
            confirmButton = { Button(onClick = { showFolderDialog = false }) { Text("Готово") } },
        )
    }

    if (confirmClear) {
        AlertDialog(
            onDismissRequest = { confirmClear = false },
            title = { Text("Очистити локальні записи?") },
            text = { Text("Будуть видалені всі локальні WAV-файли. Записи на сервері не зміняться.") },
            confirmButton = {
                TextButton(onClick = {
                    confirmClear = false
                    SdrService.send(context, SdrService.ACTION_CLEAR)
                }) { Text("Видалити", color = Danger) }
            },
            dismissButton = {
                TextButton(onClick = { confirmClear = false }) { Text("Скасувати") }
            },
        )
    }

    if (showIgnoredDialog) {
        AlertDialog(
            onDismissRequest = { showIgnoredDialog = false },
            title = { Text("Пропущені частоти") },
            text = {
                Column(Modifier.width(560.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                    Text(
                        "Ці частоти сканер і далі бачить на спектрі й перевіряє, але не створює для них нових записів.",
                        color = Muted,
                        fontSize = 10.sp,
                    )
                    Column(
                        Modifier
                            .fillMaxWidth()
                            .heightIn(max = 230.dp)
                            .verticalScroll(rememberScrollState()),
                    ) {
                        if (ignored.isEmpty()) {
                            Text("Список порожній — жодна частота не пропускається.", color = Muted, fontSize = 11.sp)
                        }
                        ignored.sorted().forEach { hz ->
                            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                                Text(
                                    String.format(Locale.US, "%.4f MHz", hz / 1e6),
                                    color = Color(0xFFE6EDF3),
                                    fontSize = 12.sp,
                                    modifier = Modifier.weight(1f),
                                )
                                TextButton(onClick = {
                                    ignored = ignored - hz
                                    ignoredMessage = "Видалено ${String.format(Locale.US, "%.4f MHz", hz / 1e6)}"
                                }) { Text("✕") }
                            }
                        }
                    }
                    Text("Пропущено частот: ${ignored.size}", color = Muted, fontSize = 10.sp)
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        CompactField(
                            ignoredInput,
                            { ignoredInput = it; ignoredMessage = "" },
                            Modifier.weight(1f),
                            placeholder = "Наприклад: 91.4 або 105.300",
                            fontSize = 11,
                            onEnter = { addIgnoredInput() },
                        )
                        TvButton("Додати", { addIgnoredInput() }, primary = true)
                    }
                    if (ignoredMessage.isNotBlank()) {
                        Text(ignoredMessage, color = Color(0xFF8BC7FF), fontSize = 10.sp)
                    }
                }
            },
            confirmButton = {
                Button(onClick = {
                    sendProfile(currentProfile().copy(ignoredFreqs = ignored.sorted()))
                    showIgnoredDialog = false
                }) { Text("Зберегти") }
            },
            dismissButton = {
                Row {
                    TextButton(onClick = {
                        ignored = emptyList()
                        ignoredMessage = "Список очищено."
                    }) { Text("Очистити все") }
                    TextButton(onClick = { showIgnoredDialog = false }) { Text("Скасувати") }
                }
            },
        )
    }

    if (showProScanDialog) {
        AlertDialog(
            onDismissRequest = { showProScanDialog = false },
            title = { Text("ProScan") },
            text = {
                Column(Modifier.width(720.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(
                        "Імпорт: вставте текст CSV або HTML-експорту ProScan (колонки Channel Name, Avoid, Frequency). " +
                            "Нові частоти додаються до профілю; дублікати пропускаються; Avoid = On вимикає частоту.",
                        color = Muted,
                        fontSize = 10.sp,
                    )
                    Box(
                        Modifier
                            .fillMaxWidth()
                            .height(150.dp)
                            .clip(RoundedCornerShape(6.dp))
                            .background(Color(0xFF0B1219))
                            .border(1.dp, Color(0xFF2A3948), RoundedCornerShape(6.dp))
                            .padding(6.dp),
                    ) {
                        BasicTextField(
                            value = proScanText,
                            onValueChange = { proScanText = it },
                            textStyle = TextStyle(color = Color(0xFFE6EDF3), fontSize = 10.sp),
                            cursorBrush = SolidColor(Accent),
                            modifier = Modifier.fillMaxSize(),
                        )
                    }
                    Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                        TvButton("Імпортувати", {
                            try {
                                val channels = ProScanList.importChannels(proScanText)
                                val existing = entries.mapNotNull { it.toEntry() }
                                val (added, duplicates) = ProScanList.mergeImport(existing, channels)
                                added.forEach { entries.add(UiEntry.from(it)) }
                                proScanStatus = if (duplicates > 0) {
                                    "додано ${added.size}, дублікатів $duplicates — натисніть «Застосувати»"
                                } else {
                                    "додано ${added.size} — натисніть «Застосувати»"
                                }
                            } catch (e: Exception) {
                                proScanStatus = e.message ?: "Помилка імпорту"
                            }
                        }, primary = true)
                        TvButton("Експорт CSV", {
                            val (channels, skipped) = ProScanList.expand(entries.mapNotNull { it.toEntry() })
                            if (channels.isEmpty()) {
                                proScanStatus = "немає частот для експорту"
                            } else {
                                val text = ProScanList.exportCsv(profile.name, channels)
                                proScanText = text
                                clipboard.setText(AnnotatedString(text))
                                proScanStatus = "Експортовано ${channels.size} каналів (CSV) у буфер обміну" +
                                    if (skipped > 0) ", пропущено: $skipped" else ""
                            }
                        })
                        TvButton("Експорт HTML", {
                            val (channels, skipped) = ProScanList.expand(entries.mapNotNull { it.toEntry() })
                            if (channels.isEmpty()) {
                                proScanStatus = "немає частот для експорту"
                            } else {
                                val text = ProScanList.exportHtml(profile.name, channels)
                                proScanText = text
                                clipboard.setText(AnnotatedString(text))
                                proScanStatus = "Експортовано ${channels.size} каналів (HTML) у буфер обміну" +
                                    if (skipped > 0) ", пропущено: $skipped" else ""
                            }
                        })
                        TvButton("Очистити текст", { proScanText = ""; proScanStatus = "" })
                    }
                    Text(
                        proScanStatus.ifBlank { "Експорт формує список із поточного профілю (діапазони розгортаються) і копіює його в буфер обміну." },
                        color = if (proScanStatus.isBlank()) Muted else Color(0xFF8BC7FF),
                        fontSize = 10.sp,
                    )
                }
            },
            confirmButton = { Button(onClick = { showProScanDialog = false }) { Text("Закрити") } },
            dismissButton = { TextButton(onClick = { showProScanDialog = false }) { Text("Скасувати") } },
        )
    }

    if (showRecordFilterDialog) {
        TvRecordFilterDialog(
            initial = status.recordFilter,
            builtins = status.recordFilterBuiltins,
            presets = status.recordFilterPresets,
            onApply = { filter ->
                SdrService.send(context, SdrService.ACTION_RECORD_FILTER) {
                    putExtra(SdrService.EXTRA_PAYLOAD, filter.toString())
                }
            },
            onSavePreset = { name, filter ->
                SdrService.send(context, SdrService.ACTION_RECORD_FILTER_PRESET) {
                    putExtra(SdrService.EXTRA_NAME, name)
                    putExtra(SdrService.EXTRA_PAYLOAD, filter.toString())
                }
            },
            onDeletePreset = { name ->
                SdrService.send(context, SdrService.ACTION_RECORD_FILTER_PRESET_DELETE) {
                    putExtra(SdrService.EXTRA_NAME, name)
                }
            },
            onDismiss = { showRecordFilterDialog = false },
        )
    }
}

private fun fmtNum(value: Double): String {
    if (!value.isFinite()) return "0"
    return if (value == value.roundToLong().toDouble()) {
        value.roundToLong().toString()
    } else {
        String.format(Locale.US, "%.4f", value).trimEnd('0').trimEnd('.')
    }
}

@Composable
private fun CompactField(
    value: String,
    onChange: (String) -> Unit,
    modifier: Modifier = Modifier,
    placeholder: String = "",
    fontSize: Int = 10,
    onEnter: (() -> Unit)? = null,
) {
    Box(
        modifier
            .height(28.dp)
            .clip(RoundedCornerShape(5.dp))
            .background(Color(0xFF0B1219))
            .border(1.dp, Color(0xFF2A3948), RoundedCornerShape(5.dp))
            .padding(horizontal = 6.dp),
        contentAlignment = Alignment.CenterStart,
    ) {
        if (value.isEmpty() && placeholder.isNotEmpty()) {
            Text(placeholder, color = Color(0xFF5C6B7A), fontSize = fontSize.sp, maxLines = 1)
        }
        BasicTextField(
            value = value,
            onValueChange = onChange,
            singleLine = true,
            textStyle = TextStyle(color = Color(0xFFE6EDF3), fontSize = fontSize.sp),
            cursorBrush = SolidColor(Accent),
            modifier = Modifier.fillMaxWidth(),
            keyboardOptions = KeyboardOptions(imeAction = if (onEnter != null) ImeAction.Done else ImeAction.Default),
            keyboardActions = KeyboardActions(onDone = { onEnter?.invoke() }),
        )
    }
}

@Composable
private fun TvButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    primary: Boolean = false,
    danger: Boolean = false,
    enabled: Boolean = true,
    fontSize: Int = 10,
) {
    if (primary) {
        Button(
            onClick = onClick,
            modifier = modifier.height(28.dp),
            enabled = enabled,
            contentPadding = PaddingValues(horizontal = 10.dp, vertical = 0.dp),
            shape = RoundedCornerShape(6.dp),
        ) { Text(text, fontSize = fontSize.sp, maxLines = 1) }
    } else {
        OutlinedButton(
            onClick = onClick,
            modifier = modifier.height(28.dp),
            enabled = enabled,
            contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
            shape = RoundedCornerShape(6.dp),
            border = BorderStroke(1.dp, if (danger) Danger else Color(0xFF334455)),
            colors = ButtonDefaults.outlinedButtonColors(
                contentColor = if (danger) Danger else Color(0xFFE6EDF3),
            ),
        ) { Text(text, fontSize = fontSize.sp, maxLines = 1) }
    }
}

@Composable
private fun TvMenuButton(
    text: String,
    options: List<Pair<String, String>>,
    onSelect: (String) -> Unit,
    modifier: Modifier = Modifier,
    fontSize: Int = 10,
) {
    var expanded by remember { mutableStateOf(false) }
    Box(modifier) {
        OutlinedButton(
            onClick = { expanded = true },
            modifier = Modifier.fillMaxWidth().height(28.dp),
            contentPadding = PaddingValues(horizontal = 6.dp, vertical = 0.dp),
            shape = RoundedCornerShape(6.dp),
            border = BorderStroke(1.dp, Color(0xFF334455)),
            colors = ButtonDefaults.outlinedButtonColors(contentColor = Color(0xFFE6EDF3)),
        ) {
            Text(text, fontSize = fontSize.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        DropdownMenu(expanded = expanded, onDismissRequest = { expanded = false }) {
            options.forEach { (value, label) ->
                DropdownMenuItem(
                    text = { Text(label, fontSize = 11.sp) },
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
private fun TvEntryRow(
    entry: UiEntry,
    modes: List<String>,
    onChange: (UiEntry) -> Unit,
    onDelete: () -> Unit,
) {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 1.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(5.dp),
    ) {
        Checkbox(
            checked = entry.enabled,
            onCheckedChange = { onChange(entry.copy(enabled = it)) },
            modifier = Modifier.size(26.dp),
        )
        TvMenuButton(
            if (entry.kind == "freq") "Частота" else "Діапазон",
            listOf("freq" to "Частота", "range" to "Діапазон"),
            onSelect = { kind -> onChange(entry.copy(kind = kind)) },
            modifier = Modifier.width(82.dp),
        )
        if (entry.kind == "freq") {
            Row(
                Modifier.weight(1.6f),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                CompactField(entry.freq, { onChange(entry.copy(freq = it)) }, Modifier.width(92.dp), fontSize = 10)
                Text("MHz", color = Muted, fontSize = 9.sp)
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    modifier = Modifier.clickable { onChange(entry.copy(bandSearch = !entry.bandSearch)) },
                ) {
                    Checkbox(
                        checked = entry.bandSearch,
                        onCheckedChange = { onChange(entry.copy(bandSearch = it)) },
                        modifier = Modifier.size(26.dp),
                    )
                    Text("Пошук по смузі (ширина приймача)", color = Color(0xFFE6EDF3), fontSize = 9.sp, maxLines = 1)
                }
            }
        } else {
            Row(
                Modifier.weight(1.6f),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                CompactField(entry.start, { onChange(entry.copy(start = it)) }, Modifier.width(84.dp), placeholder = "від", fontSize = 10)
                Text("—", color = Muted, fontSize = 9.sp)
                CompactField(entry.end, { onChange(entry.copy(end = it)) }, Modifier.width(84.dp), placeholder = "до", fontSize = 10)
                CompactField(entry.step, { onChange(entry.copy(step = it)) }, Modifier.width(58.dp), placeholder = "крок", fontSize = 10)
                Text("кГц крок", color = Muted, fontSize = 9.sp)
            }
        }
        TvMenuButton(
            entry.mode,
            modes.map { it to it },
            onSelect = { onChange(entry.copy(mode = it)) },
            modifier = Modifier.width(70.dp),
        )
        CompactField(
            entry.name,
            { onChange(entry.copy(name = it)) },
            Modifier.weight(1f),
            placeholder = "назва",
            fontSize = 10,
        )
        TvButton("×", onDelete, Modifier.width(30.dp), fontSize = 12)
    }
}

private data class RfField(
    val key: String,
    val label: String,
    val min: Double,
    val max: Double,
    val isInt: Boolean = false,
)

private val rfVoiceFields = listOf(
    RfField("voice_std_db", "Глибина модуляції, дБ", 0.5, 12.0),
    RfField("voice_jitter_db", "Дрижання гучності, дБ", 0.2, 10.0),
    RfField("voice_window_ms", "Вікно аналізу, мс", 100.0, 1500.0),
)
private val rfToneFields = listOf(
    RfField("tone_purity", "Частка енергії в піку", 0.5, 0.999),
    RfField("tone_flatness", "Спектральна плоскість", 0.001, 0.3),
)
private val rfWeakFields = listOf(
    RfField("weak_min_corr", "Поріг кореляції", 0.0, 0.95),
    RfField("weak_min_share", "Частка пар", 0.0, 1.0),
    RfField("weak_window_ms", "Вікно аналізу, мс", 300.0, 2000.0),
    RfField("weak_max_peak", "Макс. домінування лінії", 0.02, 1.0),
    RfField("weak_min_std_db", "Залишкова модуляція, дБ", 0.0, 8.0),
    RfField("weak_wait_ms", "Макс. очікування, мс", 300.0, 5000.0),
    RfField("weak_min_level_dbfs", "Мін. рівень звуку, dBFS", -80.0, 0.0),
)
private val rfGeneralFields = listOf(
    RfField("confirm_percent", "Частка блоків, %", 10.0, 90.0, true),
)
private val rfDefaults = mapOf(
    "voice_std_db" to 3.2,
    "voice_jitter_db" to 1.8,
    "voice_window_ms" to 320.0,
    "weak_min_corr" to 0.10,
    "weak_min_share" to 0.50,
    "weak_window_ms" to 760.0,
    "weak_max_peak" to 0.30,
    "weak_min_std_db" to 1.2,
    "weak_wait_ms" to 1300.0,
    "weak_min_level_dbfs" to 0.0,
    "tone_purity" to 0.94,
    "tone_flatness" to 0.025,
    "confirm_percent" to 33.0,
)
private val rfAllFields = rfVoiceFields + rfToneFields + rfWeakFields + rfGeneralFields

@Composable
private fun RfSection(
    title: String,
    hint: String,
    checked: Boolean?,
    onCheckedChange: (Boolean) -> Unit,
    fields: List<RfField>,
    values: Map<String, String>,
    onValueChange: (String, String) -> Unit,
    extra: (@Composable () -> Unit)? = null,
) {
    Column(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(Color(0xFF141C26))
            .padding(horizontal = 10.dp, vertical = 6.dp),
        verticalArrangement = Arrangement.spacedBy(2.dp),
    ) {
        if (checked != null) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                modifier = Modifier.fillMaxWidth().clickable { onCheckedChange(!checked) },
            ) {
                Checkbox(checked = checked, onCheckedChange = onCheckedChange)
                Text(title, color = Color(0xFFE6EDF3), fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
            }
        } else {
            Text(title, color = Color(0xFFE6EDF3), fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
        }
        Text(hint, color = Muted, fontSize = 9.sp)
        fields.chunked(2).forEach { row ->
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                row.forEach { field ->
                    Row(
                        Modifier.weight(1f),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(5.dp),
                    ) {
                        Text(
                            field.label,
                            color = Color(0xFFE6EDF3),
                            fontSize = 10.sp,
                            modifier = Modifier.weight(1f),
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        CompactField(
                            values[field.key] ?: "",
                            { onValueChange(field.key, it) },
                            Modifier.width(66.dp),
                            fontSize = 10,
                        )
                    }
                }
                if (row.size == 1) Spacer(Modifier.weight(1f))
            }
        }
        extra?.invoke()
    }
}

@Composable
private fun TvRecordFilterDialog(
    initial: JSONObject?,
    builtins: JSONObject?,
    presets: JSONObject?,
    onApply: (JSONObject) -> Unit,
    onSavePreset: (String, JSONObject) -> Unit,
    onDeletePreset: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    val values = remember { mutableStateMapOf<String, String>() }
    val flags = remember { mutableStateMapOf<String, Boolean>() }
    var status by remember { mutableStateOf("") }
    var nameInput by remember { mutableStateOf("") }
    var selectedPreset by remember { mutableStateOf("") }

    fun loadJson(json: JSONObject?, resetToDefaults: Boolean) {
        if (resetToDefaults) {
            rfAllFields.forEach { values[it.key] = fmtNum(rfDefaults[it.key] ?: 0.0) }
            flags["voice_enabled"] = true
            flags["weak_enabled"] = true
            flags["tone_enabled"] = true
            flags["trim_lead"] = true
            flags["auto_weak"] = true
        }
        if (json != null) {
            val keys = json.keys()
            while (keys.hasNext()) {
                val k = keys.next()
                when {
                    k == "voice_enabled" || k == "weak_enabled" || k == "tone_enabled" ||
                        k == "trim_lead" || k == "auto_weak" -> flags[k] = json.optBoolean(k, true)
                    values.containsKey(k) -> {
                        val d = json.optDouble(k, Double.NaN)
                        if (d.isFinite()) values[k] = fmtNum(d)
                    }
                }
            }
        }
    }

    LaunchedEffect(Unit) { loadJson(initial, resetToDefaults = true) }

    fun readFilter(): JSONObject? {
        val out = JSONObject()
        flags.forEach { (k, v) -> out.put(k, v) }
        for (field in rfAllFields) {
            val raw = values[field.key].orEmpty().trim().replace(',', '.').toDoubleOrNull()
            if (raw == null || !raw.isFinite()) {
                status = "«${field.label}»: введи число"
                return null
            }
            if (raw < field.min || raw > field.max) {
                status = "«${field.label}»: допустимо від ${fmtNum(field.min)} до ${fmtNum(field.max)}"
                return null
            }
            if (field.isInt) out.put(field.key, raw.roundToInt()) else out.put(field.key, raw)
        }
        return out
    }

    val builtinOrder = listOf(
        "weak_am" to "Слабкий AM (8 дБ)",
        "sensitive" to "Чутливий",
        "balanced" to "Збалансований",
        "strict" to "Суворий",
    )
    val presetItems = mutableListOf<Pair<String, String>>()
    builtinOrder.forEach { (key, label) ->
        if (builtins?.has(key) == true) presetItems.add("b:$key" to label)
    }
    presets?.let { obj ->
        obj.keys().asSequence().toList().sortedBy { it.lowercase() }.forEach { key ->
            presetItems.add("c:$key" to key)
        }
    }

    fun selectPreset(id: String) {
        selectedPreset = id
        val json = if (id.startsWith("b:")) {
            builtins?.optJSONObject(id.removePrefix("b:"))
        } else {
            presets?.optJSONObject(id.removePrefix("c:"))
        }
        loadJson(json, resetToDefaults = true)
        status = ""
    }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Фільтр запису") },
        text = {
            Column(
                Modifier
                    .width(760.dp)
                    .heightIn(max = 540.dp)
                    .verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Text(
                    "Що вважати сигналом і записувати. Більші пороги — суворіше: менше хибних записів, " +
                        "але можна пропустити слабкий сигнал. Зміни діють одразу після «Застосувати» " +
                        "(для нових перевірок каналів).",
                    color = Muted,
                    fontSize = 10.sp,
                )
                Column(
                    Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(10.dp))
                        .background(Color(0xFF141C26))
                        .padding(horizontal = 10.dp, vertical = 6.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Text("Набори (пресети)", color = Color(0xFFE6EDF3), fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
                    Row(
                        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(5.dp),
                    ) {
                        presetItems.forEach { (id, label) ->
                            if (id == selectedPreset) {
                                TvButton("● $label", { selectPreset(id) }, primary = true)
                            } else {
                                TvButton(label, { selectPreset(id) })
                            }
                        }
                        if (presetItems.isEmpty()) {
                            Text("Немає наборів", color = Muted, fontSize = 10.sp)
                        }
                    }
                    Row(
                        Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(5.dp),
                    ) {
                        Text("Своя назва:", color = Muted, fontSize = 10.sp)
                        CompactField(
                            nameInput,
                            { nameInput = it.take(40) },
                            Modifier.weight(1f),
                            placeholder = "Назва власного набору (до 40 символів)",
                            fontSize = 10,
                        )
                        TvButton("Зберегти як свій", {
                            val name = nameInput.trim().take(40)
                            if (name.isEmpty()) {
                                status = "Вкажи назву свого набору"
                            } else if (name in listOf("Чутливий", "Збалансований", "Суворий")) {
                                status = "Ця назва зарезервована для вбудованого набору — вибери іншу"
                            } else {
                                val filter = readFilter()
                                if (filter != null) {
                                    onSavePreset(name, filter)
                                    nameInput = ""
                                    selectedPreset = "c:$name"
                                    status = "Набір «$name» збережено. Щоб він діяв, натисни «Застосувати»."
                                }
                            }
                        })
                        TvButton("Видалити", {
                            if (selectedPreset.startsWith("c:")) {
                                val name = selectedPreset.removePrefix("c:")
                                onDeletePreset(name)
                                selectedPreset = ""
                                status = "Набір «$name» видалено"
                            }
                        }, danger = true, enabled = selectedPreset.startsWith("c:"))
                    }
                    if (status.isNotBlank()) {
                        Text(status, color = Color(0xFF8BC7FF), fontSize = 10.sp)
                    }
                }

                RfSection(
                    title = "Записувати голос / музику (чіткий сигнал)",
                    hint = "Модуляція гучності в такт складам — сильні та середні станції.",
                    checked = flags["voice_enabled"] == true,
                    onCheckedChange = { flags["voice_enabled"] = it },
                    fields = rfVoiceFields,
                    values = values,
                    onValueChange = { k, v -> values[k] = v },
                )
                RfSection(
                    title = "Записувати тон / несучу (CW, бекон, тест-тон)",
                    hint = "Майже чиста синусоїда: несуча, морзянка, тестовий тон.",
                    checked = flags["tone_enabled"] == true,
                    onCheckedChange = { flags["tone_enabled"] = it },
                    fields = rfToneFields,
                    values = values,
                    onValueChange = { k, v -> values[k] = v },
                )
                RfSection(
                    title = "Записувати слабкий голос у шумі",
                    hint = "Голос тоне в статиці, але підсмуги 300–3600 Гц модулюються разом. Найчутливіший детектор — і головне джерело хибних записів.",
                    checked = flags["weak_enabled"] == true,
                    onCheckedChange = { flags["weak_enabled"] = it },
                    fields = rfWeakFields,
                    values = values,
                    onValueChange = { k, v -> values[k] = v },
                )
                RfSection(
                    title = "Загальне",
                    hint = "Спільне для всіх типів: коли починати запис, обрізати тишу та чи адаптувати пороги.",
                    checked = null,
                    onCheckedChange = { },
                    fields = rfGeneralFields,
                    values = values,
                    onValueChange = { k, v -> values[k] = v },
                    extra = {
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            modifier = Modifier.fillMaxWidth().clickable { flags["trim_lead"] = flags["trim_lead"] != true },
                        ) {
                            Checkbox(checked = flags["trim_lead"] == true, onCheckedChange = { flags["trim_lead"] = it })
                            Text("Обрізати провідну тишу (pre-roll)", color = Color(0xFFE6EDF3), fontSize = 10.sp)
                        }
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            modifier = Modifier.fillMaxWidth().clickable { flags["auto_weak"] = flags["auto_weak"] != true },
                        ) {
                            Checkbox(checked = flags["auto_weak"] == true, onCheckedChange = { flags["auto_weak"] = it })
                            Text("Автоматично пом’якшувати пороги для слабких AM/NFM/SSB (<14 дБ)", color = Color(0xFFE6EDF3), fontSize = 10.sp)
                        }
                    },
                )
            }
        },
        confirmButton = {
            Button(onClick = {
                val filter = readFilter()
                if (filter != null) {
                    onApply(filter)
                    onDismiss()
                }
            }) { Text("Застосувати") }
        },
        dismissButton = {
            Row {
                TextButton(onClick = {
                    loadJson(initial, resetToDefaults = true)
                    selectedPreset = ""
                    status = ""
                }) { Text("Скинути зміни") }
                TextButton(onClick = onDismiss) { Text("Закрити") }
            }
        },
    )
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
    val bandSearch: Boolean = false,
) {
    fun toEntry(): ScanEntry? {
        return if (kind == "freq") {
            val value = freq.replace(',', '.').toDoubleOrNull() ?: return null
            ScanEntry(
                kind = "freq",
                freqMhz = value,
                mode = mode,
                name = name.ifBlank { null },
                enabled = enabled,
                bandSearch = bandSearch,
            )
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
            bandSearch = entry.bandSearch,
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
                    maxRecordSeconds = profile.maxRecordSeconds,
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
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Checkbox(
                        checked = entry.bandSearch,
                        onCheckedChange = { onChange(entry.copy(bandSearch = it)) },
                    )
                    Text("Пошук по смузі (ширина приймача)", fontSize = 11.sp, color = Muted)
                }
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
