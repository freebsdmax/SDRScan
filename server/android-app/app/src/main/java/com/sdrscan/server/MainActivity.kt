// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.server

import android.Manifest
import android.app.AppOpsManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Process
import android.provider.Settings
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import androidx.core.view.WindowCompat
import androidx.core.view.WindowInsetsCompat
import androidx.core.view.WindowInsetsControllerCompat
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.Inet4Address
import java.net.NetworkInterface
import java.net.URL
import java.util.Locale

private val Bg = Color(0xFF0A0F15)
private val Panel = Color(0xFF121B26)
private val PanelHi = Color(0xFF182433)
private val ConsoleBg = Color(0xFF080D13)
private val Line = Color(0xFF263548)
private val TextMain = Color(0xFFE8EEF5)
private val Muted = Color(0xFF8FA0B3)
private val Accent = Color(0xFF39D98A)
private val AccentDark = Color(0xFF04110A)
private val Warn = Color(0xFFFFB020)
private val Danger = Color(0xFFFF5D5D)

private const val TAB_SERVER = 0
private const val TAB_SCAN = 1
private const val TAB_DEVICES = 2
private const val TAB_UVD = 3
private const val TAB_SETTINGS = 4

class MainActivity : ComponentActivity() {
    private val notifications =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { }

    // Tablets get the whole screen for the server console: hide the system
    // status bar (clock/notifications) and the navigation bar; they can still
    // be revealed temporarily with a swipe from the screen edge.
    private val isTablet: Boolean
        get() = resources.configuration.smallestScreenWidthDp >= 600 &&
            !packageManager.hasSystemFeature(PackageManager.FEATURE_LEANBACK) &&
            !packageManager.hasSystemFeature(PackageManager.FEATURE_TELEVISION)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (isTablet) {
            WindowCompat.setDecorFitsSystemWindows(window, false)
            hideSystemBars()
        }
        UsbSdr.init(this)
        if (Build.VERSION.SDK_INT >= 33) {
            notifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
        setContent {
            ServerTheme { AppScreen(isTablet) }
        }
    }

    override fun onResume() {
        super.onResume()
        if (isTablet) hideSystemBars()
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus && isTablet) hideSystemBars()
    }

    private fun hideSystemBars() {
        val controller = WindowCompat.getInsetsController(window, window.decorView)
        controller.systemBarsBehavior =
            WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        controller.hide(WindowInsetsCompat.Type.systemBars())
    }
}

@Composable
fun ServerTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = darkColorScheme(
            primary = Accent,
            onPrimary = AccentDark,
            background = Bg,
            onBackground = TextMain,
            surface = Panel,
            onSurface = TextMain,
            surfaceVariant = PanelHi,
            onSurfaceVariant = TextMain,
            outline = Line,
        ),
    ) {
        Surface(
            modifier = Modifier.fillMaxSize(),
            color = Bg,
            contentColor = TextMain,
        ) { content() }
    }
}

// ---------------------------------------------------------------------------
// Local server state (JSON polling) for the dashboard / scan tabs
// ---------------------------------------------------------------------------
private data class LocalUvdMessage(
    val id: Long = 0,
    val time: String = "",
    val type: String = "",
    val raw: String = "",
    val details: String = "",
)

private data class LocalUvd(
    val selected: Boolean = false,
    val running: Boolean = false,
    val status: String = "",
    val scannerName: String = "",
    val freqHz: Long = 740_000_000L,
    val sampleRate: Int = 0,
    val messagesTotal: Long = 0,
    val messages: List<LocalUvdMessage> = emptyList(),
)

private data class LocalStatus(
    val state: String = "idle",
    val freq: Long = 0,
    val mode: String = "nfm",
    val rssi: Double = -100.0,
    val snr: Double = 0.0,
    val sampleRate: Int = 0,
    val uvd: LocalUvd? = null,
)

private data class LocalProfileEntry(
    val freqText: String,
    val mode: String,
    val name: String,
    val enabled: Boolean,
)

private data class LocalProfile(
    val name: String = "default",
    val entries: List<LocalProfileEntry> = emptyList(),
    val squelchDb: Double = 8.5,
    val minSignalMs: Int = 400,
    val hangMs: Int = 1200,
)

private data class LocalSnapshot(
    val status: LocalStatus?,
    val profile: LocalProfile?,
    val clients: Int?,
    val profileJson: JSONObject? = null,
)

private fun fetchJson(port: Int, path: String): JSONObject? {
    var conn: HttpURLConnection? = null
    return try {
        conn = (URL("http://127.0.0.1:$port$path").openConnection() as HttpURLConnection).apply {
            connectTimeout = 500
            readTimeout = 700
        }
        if (conn.responseCode != 200) return null
        JSONObject(conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() })
    } catch (_: Exception) {
        null
    } finally {
        try {
            conn?.disconnect()
        } catch (_: Exception) {
        }
    }
}

private fun postJson(port: Int, path: String, body: JSONObject): JSONObject? {
    var conn: HttpURLConnection? = null
    return try {
        conn = (URL("http://127.0.0.1:$port$path").openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            doOutput = true
            connectTimeout = 800
            readTimeout = 1800
            setRequestProperty("Content-Type", "application/json; charset=utf-8")
        }
        conn.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
        val stream = if (conn.responseCode in 200..299) conn.inputStream else conn.errorStream
        val text = stream?.bufferedReader(Charsets.UTF_8)?.use { it.readText() }.orEmpty()
        if (text.isBlank()) null else JSONObject(text)
    } catch (_: Exception) {
        null
    } finally {
        try {
            conn?.disconnect()
        } catch (_: Exception) {
        }
    }
}

private fun parseLocalUvd(o: JSONObject?): LocalUvd? {
    if (o == null) return null
    val messages = mutableListOf<LocalUvdMessage>()
    o.optJSONArray("messages")?.let { array ->
        for (i in 0 until array.length()) {
            val item = array.optJSONObject(i) ?: continue
            messages.add(
                LocalUvdMessage(
                    id = item.optLong("id", 0),
                    time = item.optString("time", ""),
                    type = item.optString("type", ""),
                    raw = item.optString("raw", ""),
                    details = item.optString("details", ""),
                )
            )
        }
    }
    return LocalUvd(
        selected = o.optBoolean("selected", false),
        running = o.optBoolean("running", false),
        status = o.optString("status", ""),
        scannerName = o.optString("scanner_name", ""),
        freqHz = o.optLong("freq_hz", 740_000_000L),
        sampleRate = o.optInt("sample_rate", 0),
        messagesTotal = o.optLong("messages_total", messages.size.toLong()),
        messages = messages,
    )
}

private fun parseLocalStatus(o: JSONObject?) = o?.let {
    LocalStatus(
        state = it.optString("state", "idle"),
        freq = it.optLong("freq", 0),
        mode = it.optString("mode", "nfm"),
        rssi = it.optDouble("rssi", -100.0),
        snr = it.optDouble("snr", 0.0),
        sampleRate = it.optInt("sample_rate", 0),
        uvd = parseLocalUvd(it.optJSONObject("uvd")),
    )
}

private fun parseLocalProfile(o: JSONObject?): LocalProfile? {
    if (o == null) return null
    val entries = mutableListOf<LocalProfileEntry>()
    val array: JSONArray = o.optJSONArray("entries") ?: JSONArray()
    for (index in 0 until array.length()) {
        val item = array.optJSONObject(index) ?: continue
        val kind = item.optString("kind", "freq")
        val mode = item.optString("mode", "nfm")
        val name = if (item.isNull("name")) "" else item.optString("name", "")
        val freqText = if (kind == "range") {
            val start = item.optLong("start", 0) / 1e6
            val end = item.optLong("end", 0) / 1e6
            String.format(Locale.US, "%.4f–%.4f МГц", start, end)
        } else {
            val freq = item.optLong("freq", 0) / 1e6
            String.format(Locale.US, "%.4f МГц", freq)
        }
        val detail = if (kind == "range") {
            val step = item.optLong("step", 12500) / 1000.0
            listOf("крок ${stepText(step)} кГц", name.takeIf { it.isNotBlank() })
                .filterNotNull()
                .joinToString(" · ")
        } else {
            name
        }
        entries.add(
            LocalProfileEntry(
                freqText = freqText,
                mode = mode.uppercase(Locale.US),
                name = detail,
                enabled = item.optBoolean("enabled", true),
            )
        )
    }
    return LocalProfile(
        name = o.optString("name", "default"),
        entries = entries,
        squelchDb = o.optDouble("squelch_db", 8.5),
        minSignalMs = o.optInt("min_signal_ms", 400),
        hangMs = o.optInt("hang_ms", 1200),
    )
}

private fun stepText(value: Double): String =
    if (value == value.toLong().toDouble()) value.toLong().toString()
    else String.format(Locale.US, "%.1f", value)

private fun readLocalSnapshot(port: Int): LocalSnapshot? {
    val health = fetchJson(port, "/api/health")
    val status = fetchJson(port, "/api/status")
    val profile = fetchJson(port, "/api/profile")
    if (health == null && status == null && profile == null) return null
    return LocalSnapshot(
        status = parseLocalStatus(status),
        profile = parseLocalProfile(profile),
        clients = health?.optInt("clients", -1)?.takeIf { it >= 0 },
        profileJson = profile,
    )
}

// ---------------------------------------------------------------------------
// Application root
// ---------------------------------------------------------------------------
@Composable
fun AppScreen(immersive: Boolean = false) {
    val context = LocalContext.current
    val prefs = remember { context.getSharedPreferences("sdrscan", Context.MODE_PRIVATE) }
    val scope = rememberCoroutineScope()
    val versionName = remember {
        runCatching {
            context.packageManager.getPackageInfo(context.packageName, 0).versionName
        }.getOrNull().orEmpty()
    }
    val lanIp = remember { localIpv4() }

    val running by ServerState.running.collectAsState()
    val starting by ServerState.starting.collectAsState()
    val lastError by ServerState.lastError.collectAsState()
    val usbActive by UsbSdr.active.collectAsState()
    val usbStatus by UsbSdr.status.collectAsState()
    val usbProgress by UsbSdr.progress.collectAsState()
    val streams by UsbSdr.streams.collectAsState()
    val devices by UsbSdr.devices.collectAsState()
    val usbLog by UsbSdr.log.collectAsState()

    var tab by remember { mutableStateOf(TAB_SERVER) }
    var backend by remember {
        mutableStateOf(prefs.getString("backend", UsbSdr.MODE_B) ?: UsbSdr.MODE_B)
    }
    var engine by remember {
        mutableStateOf(prefs.getString("engine", "auto") ?: "auto")
    }
    var portText by remember { mutableStateOf(prefs.getInt("port", 47391).toString()) }
    var rtlPortText by remember {
        mutableStateOf(prefs.getInt("rtlport", UsbSdr.DEFAULT_PORT).toString())
    }
    var autostart by remember { mutableStateOf(prefs.getBoolean("autostart", false)) }
    var usbAuto by remember { mutableStateOf(prefs.getBoolean("usb_auto", false)) }
    var a11yEnabled by remember { mutableStateOf(UsbPermissionService.isEnabled(context)) }
    var restrictedOk by remember { mutableStateOf(restrictedSettingsAllowed(context)) }
    var actionBusy by remember { mutableStateOf(false) }
    var uiMessage by remember { mutableStateOf("") }
    var details by remember { mutableStateOf("") }
    var serverLog by remember { mutableStateOf("") }
    var bootLog by remember { mutableStateOf("") }
    var local by remember { mutableStateOf<LocalSnapshot?>(null) }

    LaunchedEffect(Unit) {
        while (true) {
            UsbSdr.refreshDevices()
            withContext(Dispatchers.IO) { UsbSdr.tick() }
            autostart = prefs.getBoolean("autostart", false)
            usbAuto = prefs.getBoolean("usb_auto", false)
            a11yEnabled = UsbPermissionService.isEnabled(context)
            restrictedOk = restrictedSettingsAllowed(context)
            bootLog = readBootLog(context)
            delay(1000)
        }
    }

    LaunchedEffect(running, starting) {
        while (true) {
            if (running || starting) {
                serverLog = withContext(Dispatchers.IO) { ServerBridge.logText() }
            }
            delay(700)
        }
    }

    LaunchedEffect(running, portText) {
        if (!running) {
            local = null
            return@LaunchedEffect
        }
        val port = portText.toIntOrNull() ?: 47391
        while (true) {
            val snap = withContext(Dispatchers.IO) { readLocalSnapshot(port) }
            if (snap != null) local = snap
            delay(1000)
        }
    }

    fun setBackend(mode: String) {
        backend = mode
        prefs.edit().putString("backend", mode).apply()
        uiMessage = ""
    }

    fun setEngine(selected: String) {
        engine = selected
        prefs.edit().putString("engine", selected).apply()
        uiMessage = ""
    }

    fun changePort(value: String) {
        val filtered = value.filter { it.isDigit() }.take(5)
        portText = filtered
        filtered.toIntOrNull()?.takeIf { it in 1024..65535 }?.let {
            prefs.edit().putInt("port", it).apply()
        }
    }

    fun changeRtlPort(value: String) {
        val filtered = value.filter { it.isDigit() }.take(5)
        rtlPortText = filtered
        filtered.toIntOrNull()?.takeIf { it in 1024..65535 }?.let {
            prefs.edit().putInt("rtlport", it).apply()
        }
    }

    fun startServer() {
        if (actionBusy || running || starting) return
        val port = portText.toIntOrNull()
        if (port == null || port !in 1024..65535) {
            uiMessage = "Некоректний порт сервера (1024–65535)"
            return
        }
        val targetRtl = rtlPortText.toIntOrNull()?.takeIf { it in 1024..65535 }
            ?: UsbSdr.DEFAULT_PORT
        val mode = backend
        prefs.edit().putInt("port", port).putInt("rtlport", targetRtl).apply()
        uiMessage = ""
        actionBusy = true
        scope.launch {
            try {
                var effective = "mock"
                if (mode != UsbSdr.MODE_MOCK) {
                    val usbOk = withContext(Dispatchers.IO) {
                        UsbSdr.startStream(mode, targetRtl, askPermission = true)
                    }
                    if (!usbOk) {
                        uiMessage = "USB не запущено: ${UsbSdr.status.value.ifBlank { "невідома помилка" }}. " +
                            "Сервер не переведено в демо-режим — виправте USB і спробуйте ще раз."
                        return@launch
                    }
                    effective = "rtltcp"
                }
                ServerState.lastError.value = ""
                ServerState.starting.value = true
                val intent = Intent(context, ServerService::class.java)
                    .setAction(ServerService.ACTION_START)
                    .putExtra(ServerService.EXTRA_PORT, port)
                    .putExtra(ServerService.EXTRA_BACKEND, effective)
                    .putExtra(ServerService.EXTRA_RTL_PORT, targetRtl)
                    .putExtra(ServerService.EXTRA_ENGINE, engine)
                ContextCompat.startForegroundService(context, intent)
            } catch (error: Exception) {
                ServerState.starting.value = false
                uiMessage = "Не вдалося запустити: ${error.message}"
            } finally {
                actionBusy = false
            }
        }
    }

    fun restartServer() {
        if (actionBusy || !(running || starting)) return
        val port = portText.toIntOrNull() ?: return
        val targetRtl = rtlPortText.toIntOrNull()?.takeIf { it in 1024..65535 }
            ?: UsbSdr.DEFAULT_PORT
        val effective = if (backend == UsbSdr.MODE_MOCK) "mock" else "rtltcp"
        actionBusy = true
        uiMessage = ""
        scope.launch {
            try {
                ContextCompat.startForegroundService(
                    context,
                    Intent(context, ServerService::class.java)
                        .setAction(ServerService.ACTION_RESTART)
                        .putExtra(ServerService.EXTRA_PORT, port)
                        .putExtra(ServerService.EXTRA_BACKEND, effective)
                        .putExtra(ServerService.EXTRA_RTL_PORT, targetRtl)
                        .putExtra(ServerService.EXTRA_ENGINE, engine),
                )
                uiMessage = "Перезапуск ядра…"
            } catch (error: Exception) {
                uiMessage = "Не вдалося перезапустити: ${error.message}"
            } finally {
                actionBusy = false
            }
        }
    }

    LaunchedEffect(running, backend) {
        if (running && backend == UsbSdr.MODE_MOCK) {
            delay(1200)
            val port = portText.toIntOrNull() ?: 47391
            val body = JSONObject()
                .put("folder", prefs.getString("mock_folder", "") ?: "")
                .put("stations", prefs.getInt("mock_stations", 4).coerceIn(1, 12))
                .put("modulation", prefs.getString("mock_modulation", "random") ?: "random")
                .put("snr_db", prefs.getString("mock_snr", "22")?.replace(',', '.')?.toDoubleOrNull() ?: 22.0)
                .put("seed", prefs.getInt("mock_seed", 0).coerceIn(0, 999999))
                .put("subdirs", prefs.getBoolean("mock_subdirs", true))
            withContext(Dispatchers.IO) { postJson(port, "/api/mock/config", body) }
        }
    }

    LaunchedEffect(Unit) {
        if (prefs.getBoolean("autostart_window", false) && !running && !starting) {
            startServer()
        }
    }

    fun stopServer() {
        if (actionBusy) return
        actionBusy = true
        scope.launch {
            try {
                context.startService(
                    Intent(context, ServerService::class.java)
                        .setAction(ServerService.ACTION_STOP)
                )
            } finally {
                actionBusy = false
            }
        }
    }

    fun startUsb() {
        if (actionBusy || usbActive) return
        if (backend == UsbSdr.MODE_MOCK) {
            uiMessage = "Виберіть режим A або B у блоці «Режим USB-стріму»"
            return
        }
        val target = rtlPortText.toIntOrNull()?.takeIf { it in 1024..65535 }
            ?: UsbSdr.DEFAULT_PORT
        prefs.edit().putInt("rtlport", target).apply()
        uiMessage = ""
        actionBusy = true
        scope.launch {
            try {
                val ok = withContext(Dispatchers.IO) {
                    UsbSdr.startStream(backend, target, askPermission = true)
                }
                if (!ok) uiMessage = "USB: ${UsbSdr.status.value}"
            } finally {
                actionBusy = false
            }
        }
    }

    fun stopUsb() {
        if (actionBusy) return
        actionBusy = true
        scope.launch {
            try {
                withContext(Dispatchers.IO) { UsbSdr.stopStream() }
            } finally {
                actionBusy = false
            }
        }
    }

    val shownError = uiMessage.ifBlank { lastError }
    val isTv = remember {
        context.packageManager.hasSystemFeature(PackageManager.FEATURE_LEANBACK) ||
            context.packageManager.hasSystemFeature(PackageManager.FEATURE_TELEVISION)
    }
    val tabTitles = listOf("Сервер", "Сканування", "Пристрої", "UVD-декодер", "Налаштування")
    val tabContent: @Composable () -> Unit = {
        when (tab) {
            TAB_SERVER -> ServerTab(
                running = running,
                starting = starting,
                actionBusy = actionBusy,
                port = portText.toIntOrNull() ?: 47391,
                backend = backend,
                usbStatus = usbStatus,
                usbActive = usbActive,
                usbProgress = usbProgress,
                streams = streams,
                local = local,
                error = shownError,
                serverLog = serverLog,
                lanIp = lanIp,
                onStart = ::startServer,
                onStop = ::stopServer,
                onRestart = ::restartServer,
                onClearLog = {
                    ServerBridge.clearLog()
                    serverLog = ""
                },
            )

            TAB_SCAN -> ScanTab(
                running = running,
                starting = starting,
                local = local,
                port = portText.toIntOrNull() ?: 47391,
            )

            TAB_UVD -> UvdTab(
                running = running,
                starting = starting,
                local = local,
            )

            TAB_DEVICES -> DevicesTab(
                local = local,
                backend = backend,
                rtlPortText = rtlPortText,
                devices = devices,
                streams = streams,
                usbStatus = usbStatus,
                usbProgress = usbProgress,
                usbActive = usbActive,
                usbLog = usbLog,
                actionBusy = actionBusy,
                error = shownError,
                details = details,
                canTestFake = !usbActive && !running && !starting && !actionBusy,
                onRtlPortChange = ::changeRtlPort,
                onSelectMode = ::setBackend,
                onRefresh = { UsbSdr.refreshDevices() },
                onStartUsb = ::startUsb,
                onStopUsb = ::stopUsb,
                onRequestPermission = { deviceId ->
                    scope.launch {
                        withContext(Dispatchers.IO) {
                            UsbSdr.requestDevicePermission(deviceId)
                        }
                    }
                },
                onCheck = {
                    scope.launch {
                        details = withContext(Dispatchers.IO) {
                            val lib = runCatching { NativeUsb.selfTest() }
                                .getOrElse { "native: ${it.message}" }
                            val exe = java.io.File(
                                context.applicationInfo.nativeLibraryDir,
                                "libsdr_rtl_tcp.so",
                            )
                            val probeLog = java.io.File(context.filesDir, "rtl_tcp_probe.log")
                            val code = runCatching {
                                NativeUsb.execProbe(exe.absolutePath, probeLog.absolutePath)
                            }.getOrElse { -99 }
                            "$lib · exec rc=$code · ${exe.length()} Б"
                        }
                    }
                },
                onTestFake = {
                    val target = rtlPortText.toIntOrNull()?.takeIf { it in 1024..65535 }
                        ?: UsbSdr.DEFAULT_PORT
                    actionBusy = true
                    scope.launch {
                        try {
                            val ok = withContext(Dispatchers.IO) { UsbSdr.startFake(target) }
                            details = if (ok) {
                                "Тестовий rtl_tcp: 127.0.0.1:$target"
                            } else {
                                UsbSdr.status.value.ifBlank { NativeUsb.lastError() }
                            }
                        } finally {
                            actionBusy = false
                        }
                    }
                },
                onClearLog = { UsbSdr.clearLog() },
            )

            else -> SettingsTab(
                portText = portText,
                onPortChange = ::changePort,
                rtlPortText = rtlPortText,
                onRtlPortChange = ::changeRtlPort,
                backend = backend,
                engine = engine,
                running = running,
                starting = starting,
                versionName = versionName,
                autostart = autostart,
                usbAuto = usbAuto,
                a11yEnabled = a11yEnabled,
                restrictedOk = restrictedOk,
                bootLog = bootLog,
                onEngineChange = ::setEngine,
                onDemoChange = { checked ->
                    setBackend(if (checked) UsbSdr.MODE_MOCK else UsbSdr.MODE_B)
                },
                onAutostartChange = { checked ->
                    autostart = checked
                    prefs.edit().putBoolean("autostart", checked).apply()
                },
                onUsbAutoChange = { checked ->
                    usbAuto = checked
                    prefs.edit().putBoolean("usb_auto", checked).apply()
                },
            )
        }
    }

    BoxWithConstraints(
        Modifier
            .fillMaxSize()
            .background(Bg)
            .then(if (immersive) Modifier else Modifier.statusBarsPadding().navigationBarsPadding()),
    ) {
        val wide = maxWidth >= 840.dp || isTv
        if (wide) {
            Column(Modifier.fillMaxSize()) {
                Row(
                    Modifier
                        .fillMaxWidth()
                        .height(46.dp)
                        .background(Panel)
                        .padding(horizontal = 8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("SDR", fontWeight = FontWeight.Bold, fontSize = 15.sp, color = TextMain)
                    Text("Scan", color = Accent, fontWeight = FontWeight.Bold, fontSize = 15.sp)
                    Spacer(Modifier.width(5.dp))
                    Text(
                        "SERVER" + if (versionName.isNotBlank()) " · v$versionName" else "",
                        color = Muted,
                        fontSize = 9.sp,
                        fontWeight = FontWeight.Bold,
                        letterSpacing = 1.0.sp,
                    )
                    Spacer(Modifier.width(10.dp))
                    Row(
                        Modifier.weight(1f).fillMaxHeight(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(2.dp),
                    ) {
                        tabTitles.forEachIndexed { index, title ->
                            val active = index == tab
                            Box(
                                Modifier
                                    .weight(1f)
                                    .fillMaxHeight()
                                    .clip(RoundedCornerShape(6.dp))
                                    .background(if (active) Accent else Color.Transparent)
                                    .clickable { tab = index },
                                contentAlignment = Alignment.Center,
                            ) {
                                Text(
                                    title,
                                    color = if (active) AccentDark else TextMain,
                                    fontSize = 11.sp,
                                    fontWeight = if (active) FontWeight.SemiBold else FontWeight.Normal,
                                    maxLines = 1,
                                )
                            }
                        }
                    }
                    Spacer(Modifier.width(8.dp))
                    HeaderStatus(running, starting)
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
            Column(
                Modifier
                    .fillMaxSize()
                    .padding(horizontal = 14.dp),
            ) {
                Spacer(Modifier.height(8.dp))
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Text("SDR", fontWeight = FontWeight.Bold, fontSize = 22.sp, color = TextMain)
                            Text("Scan", color = Accent, fontWeight = FontWeight.Bold, fontSize = 22.sp)
                            Spacer(Modifier.width(8.dp))
                            Text(
                                "SERVER",
                                color = Muted,
                                fontSize = 10.sp,
                                fontWeight = FontWeight.Bold,
                                letterSpacing = 1.4.sp,
                            )
                        }
                        Text(
                            "Android-сервер" + if (versionName.isNotBlank()) " · v$versionName" else "",
                            color = Muted,
                            fontSize = 10.sp,
                        )
                    }
                    HeaderStatus(running, starting)
                }
                Spacer(Modifier.height(10.dp))
                TabBar(
                    tabs = tabTitles,
                    selected = tab,
                    onSelect = { tab = it },
                )
                Spacer(Modifier.height(10.dp))

                Box(Modifier.weight(1f).fillMaxWidth()) {
                    tabContent()
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Reusable UI pieces
// ---------------------------------------------------------------------------
@Composable
private fun TabBar(tabs: List<String>, selected: Int, onSelect: (Int) -> Unit) {
    Row(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(12.dp))
            .background(Panel)
            .border(1.dp, Line, RoundedCornerShape(12.dp))
            .padding(4.dp),
        horizontalArrangement = Arrangement.spacedBy(3.dp),
    ) {
        val tabWeights = listOf(0.85f, 1.05f, 0.82f, 1.12f, 1.2f)
        tabs.forEachIndexed { index, title ->
            val active = index == selected
            Box(
                Modifier
                    .weight(tabWeights.getOrElse(index) { 1f })
                    .clip(RoundedCornerShape(9.dp))
                    .background(if (active) Accent else Color.Transparent)
                    .clickable { onSelect(index) }
                    .padding(vertical = 9.dp),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    title,
                    color = if (active) AccentDark else Muted,
                    fontSize = 10.sp,
                    fontWeight = if (active) FontWeight.Bold else FontWeight.Medium,
                    maxLines = 1,
                    softWrap = false,
                    overflow = TextOverflow.Clip,
                )
            }
        }
    }
}

@Composable
private fun HeaderStatus(running: Boolean, starting: Boolean) {
    val color = when {
        running -> Accent
        starting -> Warn
        else -> Muted
    }
    Row(verticalAlignment = Alignment.CenterVertically) {
        Box(
            Modifier
                .size(8.dp)
                .clip(RoundedCornerShape(50))
                .background(color),
        )
        Spacer(Modifier.width(5.dp))
        Text(
            when {
                running -> "працює"
                starting -> "запуск…"
                else -> "зупинено"
            },
            color = color,
            fontSize = 11.sp,
            fontWeight = FontWeight.Medium,
        )
    }
}

@Composable
private fun StatusBadge(text: String, color: Color) {
    Box(
        Modifier
            .clip(RoundedCornerShape(8.dp))
            .background(color.copy(alpha = 0.14f))
            .border(1.dp, color.copy(alpha = 0.45f), RoundedCornerShape(8.dp))
            .padding(horizontal = 10.dp, vertical = 5.dp),
    ) {
        Text(text, color = color, fontSize = 10.sp, fontWeight = FontWeight.Bold)
    }
}

@Composable
private fun SectionCard(
    modifier: Modifier = Modifier,
    title: String? = null,
    trailing: @Composable RowScope.() -> Unit = {},
    content: @Composable ColumnScope.() -> Unit,
) {
    Column(
        modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(14.dp))
            .background(Panel)
            .border(1.dp, Line, RoundedCornerShape(14.dp))
            .padding(12.dp)
    ) {
        if (title != null) {
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    title.uppercase(Locale.UK),
                    color = Muted,
                    fontSize = 10.sp,
                    fontWeight = FontWeight.Bold,
                    letterSpacing = 1.1.sp,
                    modifier = Modifier.weight(1f),
                )
                trailing()
            }
            Spacer(Modifier.height(8.dp))
        }
        content()
    }
}

@Composable
private fun PrimaryActionButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    color: Color = Accent,
) {
    Button(
        onClick = onClick,
        enabled = enabled,
        modifier = modifier.heightIn(min = 44.dp),
        shape = RoundedCornerShape(10.dp),
        colors = ButtonDefaults.buttonColors(
            containerColor = color,
            contentColor = AccentDark,
            disabledContainerColor = PanelHi,
            disabledContentColor = Muted,
        ),
        contentPadding = PaddingValues(horizontal = 10.dp, vertical = 10.dp),
    ) {
        Text(
            text,
            fontSize = 12.sp,
            fontWeight = FontWeight.Bold,
            maxLines = 1,
            softWrap = false,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
private fun SecondaryButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    tint: Color = TextMain,
) {
    OutlinedButton(
        onClick = onClick,
        enabled = enabled,
        modifier = modifier.heightIn(min = 44.dp),
        shape = RoundedCornerShape(10.dp),
        border = BorderStroke(1.dp, if (enabled) Line else Line.copy(alpha = 0.4f)),
        colors = ButtonDefaults.outlinedButtonColors(
            containerColor = PanelHi,
            contentColor = tint,
            disabledContentColor = Muted,
        ),
        contentPadding = PaddingValues(horizontal = 9.dp, vertical = 10.dp),
    ) {
        Text(
            text,
            fontSize = 12.sp,
            fontWeight = FontWeight.SemiBold,
            maxLines = 1,
            softWrap = false,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

@Composable
private fun CompactField(
    value: String,
    onValueChange: (String) -> Unit,
    label: String,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    readOnly: Boolean = false,
) {
    OutlinedTextField(
        value = value,
        onValueChange = onValueChange,
        modifier = modifier,
        enabled = enabled,
        readOnly = readOnly,
        singleLine = true,
        label = { Text(label, fontSize = 11.sp) },
        textStyle = MaterialTheme.typography.bodyMedium.copy(
            color = TextMain,
            fontFamily = FontFamily.Monospace,
            fontSize = 13.sp,
        ),
        shape = RoundedCornerShape(10.dp),
        colors = OutlinedTextFieldDefaults.colors(
            focusedBorderColor = Accent,
            unfocusedBorderColor = Line,
            disabledBorderColor = Line.copy(alpha = 0.4f),
            focusedContainerColor = PanelHi,
            unfocusedContainerColor = PanelHi,
            disabledContainerColor = PanelHi,
            cursorColor = Accent,
            focusedLabelColor = Accent,
            unfocusedLabelColor = Muted,
            disabledLabelColor = Muted,
            focusedTextColor = TextMain,
            unfocusedTextColor = TextMain,
            disabledTextColor = Muted,
        ),
    )
}

/** Path field that opens the system folder picker instead of the keyboard. */
@Composable
private fun PathPickerField(
    value: String,
    label: String,
    enabled: Boolean,
    onPick: () -> Unit,
) {
    Box(Modifier.fillMaxWidth()) {
        CompactField(
            value = value,
            onValueChange = {},
            label = label,
            modifier = Modifier.fillMaxWidth(),
            enabled = enabled,
            readOnly = true,
        )
        if (enabled) {
            Box(
                Modifier
                    .matchParentSize()
                    .clickable { onPick() },
            )
        }
    }
}

private fun listSubdirectories(path: String): List<File> {
    return try {
        val dir = File(path)
        dir.listFiles()
            ?.filter { it.isDirectory && !it.name.startsWith(".") }
            ?.sortedBy { it.name.lowercase(Locale.US) }
            ?: emptyList()
    } catch (_: Exception) {
        emptyList()
    }
}

@Composable
private fun MetricRow(
    label: String,
    value: String,
    valueColor: Color = TextMain,
    mono: Boolean = false,
) {
    Row(
        Modifier.fillMaxWidth().padding(vertical = 3.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(label, color = Muted, fontSize = 12.sp, modifier = Modifier.weight(1f))
        Text(
            value,
            color = valueColor,
            fontSize = 12.sp,
            fontWeight = FontWeight.SemiBold,
            fontFamily = if (mono) FontFamily.Monospace else FontFamily.Default,
        )
    }
}

@Composable
private fun ThinDivider() {
    Box(
        Modifier
            .fillMaxWidth()
            .padding(vertical = 8.dp)
            .height(1.dp)
            .background(Line)
    )
}

@Composable
private fun LogCard(
    title: String,
    text: String,
    height: Dp,
    onClear: (() -> Unit)? = null,
) {
    val scroll = rememberScrollState()
    SectionCard(
        title = title,
        trailing = {
            if (onClear != null) {
                OutlinedButton(
                    onClick = onClear,
                    modifier = Modifier.height(30.dp),
                    shape = RoundedCornerShape(8.dp),
                    border = BorderStroke(1.dp, Line),
                    colors = ButtonDefaults.outlinedButtonColors(contentColor = Muted),
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                ) { Text("Очистити", fontSize = 10.sp) }
            }
        },
    ) {
        Box(
            Modifier
                .fillMaxWidth()
                .height(height)
                .clip(RoundedCornerShape(10.dp))
                .background(ConsoleBg)
                .border(1.dp, Line.copy(alpha = 0.7f), RoundedCornerShape(10.dp))
                .verticalScroll(scroll)
                .padding(10.dp)
        ) {
            Text(
                text,
                color = Color(0xFFB8C7D6),
                fontSize = 10.sp,
                lineHeight = 15.sp,
                fontFamily = FontFamily.Monospace,
            )
        }
    }
}

// ---------------------------------------------------------------------------
// Tab: Сервер
// ---------------------------------------------------------------------------
@Composable
private fun ServerTab(
    running: Boolean,
    starting: Boolean,
    actionBusy: Boolean,
    port: Int,
    backend: String,
    usbStatus: String,
    usbActive: Boolean,
    usbProgress: String?,
    streams: List<UsbStreamInfo>,
    local: LocalSnapshot?,
    error: String,
    serverLog: String,
    lanIp: String?,
    onStart: () -> Unit,
    onStop: () -> Unit,
    onRestart: () -> Unit,
    onClearLog: () -> Unit,
) {
    val wide = LocalConfiguration.current.screenWidthDp >= 700
    val status = local?.status
    val stateLine = when {
        !running && !starting -> "сервер зупинено"
        starting -> "очікування запуску…"
        status == null -> "очікування…"
        else -> "стан: ${status.state}"
    }
    val signalLine = when {
        !running && !starting -> "Сигнал: —"
        status != null && status.freq > 0 -> String.format(
            Locale.US, "Сигнал: %.4f MHz  %s", status.freq / 1e6, status.mode.uppercase(Locale.US),
        )
        else -> "Сигнал: —"
    }
    val signalDetail = if (running && status != null) {
        String.format(
            Locale.US, "RSSI %.1f dBFS · SNR %.1f дБ%s", status.rssi, status.snr,
            if (status.sampleRate > 0) String.format(Locale.US, " · смуга %.3f МГц", status.sampleRate / 1e6) else "",
        )
    } else ""
    val clientsLine = when {
        !running && !starting -> "сервер зупинено"
        local?.clients == null -> "очікування…"
        local.clients == 0 -> "немає підключених клієнтів"
        local.clients == 1 -> "1 клієнт"
        else -> "${local.clients} клієнтів"
    }
    val addressLines = "порт: $port\n${lanIp ?: "0.0.0.0"}:$port\n127.0.0.1:$port  (на самому пристрої)"

    val controls: @Composable ColumnScope.() -> Unit = {
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            PrimaryActionButton(
                text = "▶  Старт",
                onClick = onStart,
                enabled = !running && !starting && !actionBusy,
                modifier = Modifier.weight(1f),
            )
            SecondaryButton(
                text = "■  Стоп",
                onClick = onStop,
                enabled = (running || starting) && !actionBusy,
                modifier = Modifier.weight(1f),
            )
            SecondaryButton(
                text = "⟳  Рестарт",
                onClick = onRestart,
                enabled = (running || starting) && !actionBusy,
                modifier = Modifier.weight(1f),
            )
        }
        if (error.isNotBlank()) {
            Spacer(Modifier.height(6.dp))
            Text(error, color = Danger, fontSize = 11.sp, lineHeight = 15.sp)
        } else if (starting) {
            Spacer(Modifier.height(6.dp))
            Text("Запуск ядра…", color = Warn, fontSize = 11.sp)
        }
        Spacer(Modifier.height(10.dp))
        Column(
            Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(8.dp))
                .background(PanelHi)
                .padding(horizontal = 10.dp, vertical = 8.dp),
        ) {
            Text(
                "СИГНАЛ ЗАРАЗ",
                color = Muted,
                fontSize = 9.sp,
                fontWeight = FontWeight.Bold,
                letterSpacing = 1.0.sp,
            )
            Spacer(Modifier.height(3.dp))
            Text(stateLine, color = TextMain, fontSize = 11.sp)
            Text(signalLine, color = Accent, fontSize = 15.sp, fontWeight = FontWeight.SemiBold)
            if (signalDetail.isNotBlank()) {
                Text(signalDetail, color = Muted, fontSize = 9.sp)
            }
        }
        Spacer(Modifier.height(12.dp))
        Text(
            "ПІДКЛЮЧЕНІ КЛІЄНТИ",
            color = Muted,
            fontSize = 9.sp,
            fontWeight = FontWeight.Bold,
            letterSpacing = 1.0.sp,
        )
        Spacer(Modifier.height(4.dp))
        Text(clientsLine, color = if ((local?.clients ?: 0) > 0) Accent else Muted, fontSize = 11.sp)
        Spacer(Modifier.height(12.dp))
        Text(
            "АДРЕСИ ДЛЯ КЛІЄНТІВ",
            color = Muted,
            fontSize = 9.sp,
            fontWeight = FontWeight.Bold,
            letterSpacing = 1.0.sp,
        )
        Spacer(Modifier.height(4.dp))
        Text(
            addressLines,
            color = Muted,
            fontSize = 10.sp,
            lineHeight = 15.sp,
            fontFamily = FontFamily.Monospace,
        )
        Spacer(Modifier.height(6.dp))
        Text(
            "У клієнті введіть хост і порт окремими полями.",
            color = Muted,
            fontSize = 10.sp,
        )
        if (usbProgress != null || streams.isNotEmpty()) {
            Spacer(Modifier.height(6.dp))
            Text(
                buildString {
                    if (usbProgress != null) append(usbProgress)
                    if (streams.isNotEmpty()) {
                        if (isNotEmpty()) append(" · ")
                        append("стрімів: ${streams.size}")
                    }
                },
                color = Warn,
                fontSize = 10.sp,
            )
        }
        Spacer(Modifier.height(12.dp))
        Text(
            "Параметри сервера, драйвер і автозапуск — на вкладці «Налаштування».",
            color = Muted,
            fontSize = 10.sp,
            lineHeight = 14.sp,
        )
    }

    val logBlock: @Composable (Modifier) -> Unit = { modifier ->
        SectionCard(modifier = modifier) {
            Row(
                Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    "ЖУРНАЛ",
                    color = Muted,
                    fontSize = 10.sp,
                    fontWeight = FontWeight.Bold,
                    letterSpacing = 1.1.sp,
                    modifier = Modifier.weight(1f),
                )
                OutlinedButton(
                    onClick = onClearLog,
                    modifier = Modifier.height(30.dp),
                    shape = RoundedCornerShape(8.dp),
                    border = BorderStroke(1.dp, Line),
                    colors = ButtonDefaults.outlinedButtonColors(contentColor = Muted),
                    contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                ) { Text("Очистити", fontSize = 10.sp) }
            }
            Spacer(Modifier.height(8.dp))
            Box(
                Modifier
                    .fillMaxWidth()
                    .weight(1f)
                    .clip(RoundedCornerShape(6.dp))
                    .background(ConsoleBg)
                    .border(1.dp, Line, RoundedCornerShape(6.dp))
                    .verticalScroll(rememberScrollState())
                    .padding(8.dp),
            ) {
                Text(
                    serverLog.ifBlank { "Сервер ще не запускався або журнал порожній." },
                    color = Color(0xFFB8C7D6),
                    fontSize = 10.sp,
                    lineHeight = 15.sp,
                    fontFamily = FontFamily.Monospace,
                )
            }
        }
    }

    if (wide) {
        Row(
            Modifier.fillMaxSize().padding(4.dp),
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            SectionCard(modifier = Modifier.width(370.dp).fillMaxHeight()) {
                Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState()), content = controls)
            }
            logBlock(Modifier.weight(1f).fillMaxHeight())
        }
    } else {
        Column(
            Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(4.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            SectionCard { controls() }
            logBlock(Modifier.fillMaxWidth().height(320.dp))
        }
    }
}

// ---------------------------------------------------------------------------
// Tab: Сканування
// ---------------------------------------------------------------------------
@Composable
private fun ScanTab(
    running: Boolean,
    starting: Boolean,
    local: LocalSnapshot?,
    port: Int,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val clipboard = LocalClipboardManager.current
    var message by remember { mutableStateOf("") }
    val status = local?.status
    val profile = local?.profile
    val wide = LocalConfiguration.current.screenWidthDp >= 700

    val scanState = when {
        !running && !starting -> "сервер зупинено"
        starting -> "очікування запуску…"
        status == null -> "очікування даних від сервера…"
        else -> String.format(
            Locale.US,
            "стан: %s · %.4f MHz %s · RSSI %.1f dBFS · SNR %.1f дБ%s",
            status.state, status.freq / 1e6, status.mode.uppercase(Locale.US), status.rssi, status.snr,
            if (status.sampleRate > 0) String.format(Locale.US, " · смуга %.3f МГц", status.sampleRate / 1e6) else "",
        )
    }

    val profileText = buildString {
        if (profile == null) {
            append(if (running || starting) "Очікування профілю…" else "Сервер зупинено")
        } else {
            append("Профіль: ${profile.name} · точок: ${profile.entries.size}\n")
            append(
                String.format(
                    Locale.US,
                    "Поріг SNR: %.1f дБ · мін. сигнал: %d мс · утримання: %d мс\n\n",
                    profile.squelchDb, profile.minSignalMs, profile.hangMs,
                )
            )
            if (profile.entries.isEmpty()) {
                append("Профіль порожній. Додайте частоти або діапазони в клієнті.")
            } else {
                profile.entries.forEach { entry ->
                    append(if (entry.enabled) "[+] " else "[ ] ")
                    append(entry.freqText)
                    append("  ")
                    append(entry.mode)
                    if (entry.name.isNotBlank()) append("  ${entry.name}")
                    append('\n')
                }
            }
        }
    }

    fun postProfile(body: JSONObject, okText: String) {
        scope.launch {
            val resp = withContext(Dispatchers.IO) { postJson(port, "/api/profile", body) }
            message = if (resp != null) okText else "Не вдалося застосувати профіль (сервер недоступний)"
        }
    }

    fun importClipboard() {
        val text = clipboard.getText()?.text?.trim().orEmpty()
        if (text.isEmpty()) {
            message = "Буфер обміну порожній"
            return
        }
        val json = try {
            JSONObject(text)
        } catch (_: Exception) {
            message = "У буфері не JSON профілю"
            return
        }
        postProfile(json, "Профіль імпортовано з буфера обміну")
    }

    fun exportClipboard() {
        val json = local?.profileJson
        if (json == null) {
            message = "Немає профілю для експорту"
            return
        }
        clipboard.setText(AnnotatedString(json.toString(2)))
        message = "Профіль скопійовано в буфер обміну (JSON)"
    }

    fun clearProfile() {
        val empty = JSONObject()
            .put("name", "default")
            .put("entries", JSONArray())
            .put("ignored_freqs", JSONArray())
            .put("squelch_db", 8.5)
            .put("min_signal_ms", 400)
            .put("hang_ms", 1200)
            .put("settle_ms", 60)
            .put("measure_ms", 80)
        postProfile(empty, "Список профілю очищено")
    }

    val body: @Composable ColumnScope.() -> Unit = {
        Text(scanState, color = if (!running && !starting) Muted else TextMain, fontSize = 12.sp)
        Spacer(Modifier.height(8.dp))
        Row(
            Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            SecondaryButton("Імпорт ProScan…", { importClipboard() })
            SecondaryButton("Експорт ProScan…", { exportClipboard() })
            SecondaryButton("Очистити список", { clearProfile() }, tint = Danger)
            if (message.isNotBlank()) {
                Text(message, color = if (message.startsWith("Не ")) Danger else Muted, fontSize = 11.sp)
            }
        }
        Spacer(Modifier.height(8.dp))
        Box(
            Modifier
                .fillMaxWidth()
                .weight(1f)
                .clip(RoundedCornerShape(8.dp))
                .background(ConsoleBg)
                .border(1.dp, Line, RoundedCornerShape(8.dp))
                .verticalScroll(rememberScrollState())
                .padding(10.dp),
        ) {
            Text(
                profileText,
                color = TextMain,
                fontSize = 11.sp,
                lineHeight = 16.sp,
                fontFamily = FontFamily.Monospace,
            )
        }
    }

    if (wide) {
        SectionCard(modifier = Modifier.fillMaxSize().padding(4.dp)) { body() }
    } else {
        SectionCard(modifier = Modifier.fillMaxSize().padding(4.dp)) { body() }
    }
}

// ---------------------------------------------------------------------------
// Tab: Пристрої (USB / RTL-SDR / SDRplay / Fobos / HackRF)
// ---------------------------------------------------------------------------
@Composable
private fun DevicesTab(
    local: LocalSnapshot?,
    backend: String,
    rtlPortText: String,
    devices: List<UsbDeviceInfo>,
    streams: List<UsbStreamInfo>,
    usbStatus: String,
    usbProgress: String?,
    usbActive: Boolean,
    usbLog: String,
    actionBusy: Boolean,
    error: String,
    details: String,
    canTestFake: Boolean,
    onRtlPortChange: (String) -> Unit,
    onSelectMode: (String) -> Unit,
    onRefresh: () -> Unit,
    onStartUsb: () -> Unit,
    onStopUsb: () -> Unit,
    onRequestPermission: (Int) -> Unit,
    onCheck: () -> Unit,
    onTestFake: () -> Unit,
    onClearLog: () -> Unit,
) {
    val wide = LocalConfiguration.current.screenWidthDp >= 700
    val status = local?.status
    val summary = when {
        !runningSummary(usbActive, streams, devices) -> "Сервер зупинено — запустіть сервер, щоб побачити виявлені SDR."
        devices.isEmpty() && streams.isEmpty() -> usbStatus.ifBlank { "Пристроїв не знайдено." }
        else -> "Виявлено пристроїв: ${devices.size} · активних стрімів: ${streams.size} · $usbStatus"
    }
    val tableMod = if (wide) Modifier.fillMaxWidth() else Modifier.width(760.dp)
    val mono = FontFamily.Monospace
    val headerStyle = 8.sp
    val cellStyle = 10.sp

    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(bottom = 20.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        item {
            SectionCard(title = "Виявлення пристроїв") {
                Text(summary, color = TextMain, fontSize = 13.sp, lineHeight = 18.sp)
                if (!usbProgress.isNullOrBlank()) {
                    Spacer(Modifier.height(4.dp))
                    Text(usbProgress, color = Warn, fontSize = 10.sp)
                }
                Spacer(Modifier.height(5.dp))
                Text(
                    "Автоматичне виявлення працює завжди: RTL-SDR обслуговуються через власний rtl_tcp/JNI, " +
                        "SDRplay RSP — через native API, Fobos SDR — напряму через libusb, HackRF One — через " +
                        "libhackrf/libusb. Таблиця оновлюється щосекунди: роль, поточна дія, центр і смуга кожного приймача.",
                    color = Muted,
                    fontSize = 10.sp,
                    lineHeight = 15.sp,
                )
                if (error.isNotBlank()) {
                    Spacer(Modifier.height(4.dp))
                    Text(error, color = Danger, fontSize = 10.sp, lineHeight = 15.sp)
                }
            }
        }
        item {
            SectionCard(title = "Пристрої") {
                Box(
                    if (wide) Modifier.fillMaxWidth()
                    else Modifier.fillMaxWidth().horizontalScroll(rememberScrollState())
                ) {
                    Column(tableMod) {
                        Row(Modifier.fillMaxWidth().padding(horizontal = 2.dp, vertical = 4.dp)) {
                            Text("ПРИСТРІЙ", color = Muted, fontSize = headerStyle, fontWeight = FontWeight.Bold, modifier = Modifier.weight(2.2f))
                            Text("ДРАЙВЕР", color = Muted, fontSize = headerStyle, fontWeight = FontWeight.Bold, modifier = Modifier.width(78.dp))
                            Text("РОЛЬ", color = Muted, fontSize = headerStyle, fontWeight = FontWeight.Bold, modifier = Modifier.width(112.dp))
                            Text("ЩО РОБИТЬ ЗАРАЗ", color = Muted, fontSize = headerStyle, fontWeight = FontWeight.Bold, modifier = Modifier.weight(2.4f))
                            Text("ЦЕНТР", color = Muted, fontSize = headerStyle, fontWeight = FontWeight.Bold, modifier = Modifier.width(88.dp))
                            Text("СМУГА", color = Muted, fontSize = headerStyle, fontWeight = FontWeight.Bold, modifier = Modifier.width(76.dp))
                        }
                        if (devices.isEmpty() && streams.isEmpty()) {
                            Box(Modifier.fillMaxWidth().height(1.dp).background(Line))
                            Text(
                                "Пристроїв не знайдено. Підключіть SDR через OTG/USB-хаб.",
                                color = Muted,
                                fontSize = 10.sp,
                                modifier = Modifier.padding(vertical = 10.dp),
                            )
                        }
                        devices.forEach { dev ->
                            val activeStream = streams.firstOrNull { it.deviceId == dev.deviceId }
                            val driver = when (dev.kind) {
                                "rtl" -> "RTL-SDR"
                                "sdrplay" -> "SDRplay RSP"
                                "fobos" -> "Fobos SDR"
                                "hackrf" -> "HackRF One"
                                "b200" -> "USRP B200"
                                else -> "USB"
                            }
                            val role = if (activeStream != null) "Універсальний" else "—"
                            val usage = when {
                                activeStream != null -> "активний · 127.0.0.1:${activeStream.port} (" + when (activeStream.transport) {
                                    "jni" -> "JNI"
                                    "sdrplay" -> "SDRplay bridge"
                                    "fobos" -> "Fobos libusb"
                                    "hackrf" -> "HackRF libusb"
                                    "fake" -> "тест"
                                    else -> "rtl_tcp"
                                } + ")"
                                dev.granted -> "готовий до запуску"
                                else -> "немає дозволу USB"
                            }
                            val active = activeStream != null && status != null
                            Box(Modifier.fillMaxWidth().height(1.dp).background(Line))
                            Row(
                                Modifier.fillMaxWidth().padding(horizontal = 2.dp, vertical = 6.dp),
                                verticalAlignment = Alignment.Top,
                            ) {
                                Column(
                                    Modifier.weight(2.2f).padding(end = 6.dp)
                                        .then(if (!dev.granted) Modifier.clickable { onRequestPermission(dev.deviceId) } else Modifier)
                                ) {
                                    Text(dev.name, color = TextMain, fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
                                    Text(
                                        "id ${dev.deviceId} · %04x:%04x".format(Locale.US, dev.vendorId, dev.productId),
                                        color = Muted, fontSize = 9.sp, fontFamily = mono,
                                    )
                                    if (!dev.granted) {
                                        Text("Немає дозволу — торкніться", color = Danger, fontSize = 9.sp)
                                    }
                                }
                                Text(driver, color = Muted, fontSize = cellStyle, modifier = Modifier.width(78.dp))
                                Text(role, color = TextMain, fontSize = cellStyle, modifier = Modifier.width(112.dp))
                                Text(usage, color = Accent, fontSize = cellStyle, modifier = Modifier.weight(2.4f).padding(end = 6.dp))
                                Text(
                                    if (active && status != null && status.freq > 0) String.format(Locale.US, "%.3f", status.freq / 1e6) else "—",
                                    color = Muted, fontSize = cellStyle, fontFamily = mono, modifier = Modifier.width(88.dp),
                                )
                                Text(
                                    if (active && status != null && status.sampleRate > 0) String.format(Locale.US, "%.3f", status.sampleRate / 1e6) else "—",
                                    color = Muted, fontSize = cellStyle, fontFamily = mono, modifier = Modifier.width(76.dp),
                                )
                            }
                        }
                        val knownIds = devices.map { it.deviceId }.toSet()
                        streams.filter { it.deviceId !in knownIds }.forEach { stream ->
                            val driver = when (stream.transport) {
                                "jni" -> "RTL-SDR"
                                "sdrplay" -> "SDRplay RSP"
                                "fobos" -> "Fobos SDR"
                                "hackrf" -> "HackRF One"
                                "fake" -> "Тест"
                                else -> "RTL-SDR"
                            }
                            Box(Modifier.fillMaxWidth().height(1.dp).background(Line))
                            Row(
                                Modifier.fillMaxWidth().padding(horizontal = 2.dp, vertical = 6.dp),
                                verticalAlignment = Alignment.Top,
                            ) {
                                Column(Modifier.weight(2.2f).padding(end = 6.dp)) {
                                    Text(stream.name, color = TextMain, fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
                                    Text("id ${stream.deviceId}", color = Muted, fontSize = 9.sp, fontFamily = mono)
                                }
                                Text(driver, color = Muted, fontSize = cellStyle, modifier = Modifier.width(78.dp))
                                Text("Універсальний", color = TextMain, fontSize = cellStyle, modifier = Modifier.width(112.dp))
                                Text("активний · 127.0.0.1:${stream.port}", color = Accent, fontSize = cellStyle, modifier = Modifier.weight(2.4f).padding(end = 6.dp))
                                Text(
                                    if (status != null && status.freq > 0) String.format(Locale.US, "%.3f", status.freq / 1e6) else "—",
                                    color = Muted, fontSize = cellStyle, fontFamily = mono, modifier = Modifier.width(88.dp),
                                )
                                Text(
                                    if (status != null && status.sampleRate > 0) String.format(Locale.US, "%.3f", status.sampleRate / 1e6) else "—",
                                    color = Muted, fontSize = cellStyle, fontFamily = mono, modifier = Modifier.width(76.dp),
                                )
                            }
                        }
                    }
                }
            }
        }
        item {
            SectionCard(
                title = "USB-стріми",
                trailing = {
                    OutlinedButton(
                        onClick = onRefresh,
                        modifier = Modifier.height(30.dp),
                        shape = RoundedCornerShape(8.dp),
                        border = BorderStroke(1.dp, Line),
                        colors = ButtonDefaults.outlinedButtonColors(contentColor = Muted),
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
                    ) { Text("⟳ Оновити", fontSize = 10.sp) }
                },
            ) {
                Text(
                    usbStatus,
                    color = if (usbActive) Accent else Danger,
                    fontSize = 13.sp,
                    fontWeight = FontWeight.SemiBold,
                )
                if (!usbProgress.isNullOrBlank()) {
                    Spacer(Modifier.height(4.dp))
                    Text(usbProgress, color = Warn, fontSize = 11.sp)
                }
                if (streams.isNotEmpty()) {
                    Spacer(Modifier.height(8.dp))
                    streams.forEach { stream ->
                        Row(
                            Modifier
                                .fillMaxWidth()
                                .padding(vertical = 3.dp)
                                .clip(RoundedCornerShape(8.dp))
                                .background(PanelHi)
                                .padding(horizontal = 9.dp, vertical = 7.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Box(
                                Modifier.size(7.dp).clip(RoundedCornerShape(4.dp)).background(Accent)
                            )
                            Spacer(Modifier.width(8.dp))
                            Column(Modifier.weight(1f)) {
                                Text(
                                    stream.name,
                                    color = TextMain,
                                    fontSize = 11.sp,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                Text(
                                    "127.0.0.1:${stream.port} · " + when (stream.transport) {
                                        "jni" -> "JNI (librtlsdr)"
                                        "sdrplay" -> "SDRplay API (glibc bridge)"
                                        "fobos" -> "Fobos libusb"
                                        "hackrf" -> "HackRF libusb"
                                        else -> "rtl_tcp (процес)"
                                    },
                                    color = Muted,
                                    fontSize = 10.sp,
                                    fontFamily = FontFamily.Monospace,
                                )
                            }
                        }
                    }
                }
                Spacer(Modifier.height(10.dp))
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    PrimaryActionButton(
                        text = "▶  Запустити USB",
                        onClick = onStartUsb,
                        enabled = !usbActive && !actionBusy && backend != UsbSdr.MODE_MOCK,
                        modifier = Modifier.weight(1f),
                    )
                    SecondaryButton(
                        text = "■  Зупинити USB",
                        onClick = onStopUsb,
                        enabled = usbActive && !actionBusy,
                        tint = Danger,
                        modifier = Modifier.weight(1f),
                    )
                }
                if (usbActive) {
                    Spacer(Modifier.height(6.dp))
                    Text(
                        "Зупинка USB не зупиняє Python-сервер: він залишиться запущеним і чекатиме приймач.",
                        color = Muted,
                        fontSize = 10.sp,
                        lineHeight = 14.sp,
                    )
                }
            }
        }
        item {
            SectionCard(title = "Режим USB-стріму") {
                ModeOption(
                    title = "B — JNI (librtlsdr у процесі)",
                    subtitle = "Рекомендовано. Один донгл — швидкий JNI-стрім; 2+ донгли — автоматично окремі rtl_tcp процеси.",
                    selected = backend == UsbSdr.MODE_B,
                    enabled = !usbActive,
                    onClick = { onSelectMode(UsbSdr.MODE_B) },
                )
                Spacer(Modifier.height(6.dp))
                ModeOption(
                    title = "A — rtl_tcp (окремий процес на донгл)",
                    subtitle = "Кожен RTL-SDR обслуговує власний дочірній процес rtl_tcp.",
                    selected = backend == UsbSdr.MODE_A,
                    enabled = !usbActive,
                    onClick = { onSelectMode(UsbSdr.MODE_A) },
                )
                Spacer(Modifier.height(6.dp))
                ModeOption(
                    title = "Емулятор (без донгла)",
                    subtitle = "Демо-режим: синтетичний сигнал, реальні SDR не використовуються.",
                    selected = backend == UsbSdr.MODE_MOCK,
                    enabled = !usbActive,
                    onClick = { onSelectMode(UsbSdr.MODE_MOCK) },
                )
                Spacer(Modifier.height(6.dp))
                Text(
                    if (UsbSdr.sdrplaySupported) {
                        "SDRplay RSP завжди працює через власний місток SDRplay API (glibc helper) і не залежить від режиму A/B."
                    } else {
                        "Ця збірка (armeabi-v7a) — без підтримки SDRplay RSP. Доступні RTL-SDR, Fobos SDR і HackRF One."
                    },
                    color = Muted,
                    fontSize = 10.sp,
                    lineHeight = 14.sp,
                )
            }
        }
        item {
            SectionCard(title = "Параметри RTL-SDR") {
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    CompactField(
                        value = rtlPortText,
                        onValueChange = onRtlPortChange,
                        label = "Базовий порт",
                        modifier = Modifier.width(128.dp),
                        enabled = !usbActive,
                    )
                    Text(
                        "Перший приймач отримує цей порт, наступні — +1, +2… Наприклад: 1234, 1235, 1236.",
                        color = Muted,
                        fontSize = 10.sp,
                        lineHeight = 14.sp,
                        modifier = Modifier.weight(1f),
                    )
                }
            }
        }
        item {
            SectionCard(title = "Діагностика") {
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    SecondaryButton(
                        text = "Перевірка",
                        onClick = onCheck,
                        modifier = Modifier.weight(1f),
                    )
                    SecondaryButton(
                        text = "Тест стріму",
                        onClick = onTestFake,
                        enabled = canTestFake,
                        modifier = Modifier.weight(1f),
                    )
                }
                if (details.isNotBlank()) {
                    Spacer(Modifier.height(8.dp))
                    Text(
                        details,
                        color = TextMain,
                        fontSize = 10.sp,
                        lineHeight = 15.sp,
                        fontFamily = FontFamily.Monospace,
                    )
                }
                Spacer(Modifier.height(6.dp))
                Text(
                    "«Перевірка» тестує librtlsdr і запуск rtl_tcp без донгла. " +
                        "«Тест стріму» піднімає синтетичний IQ (1 кГц FM) на базовому порту; " +
                        "доступно лише коли USB і сервер зупинені.",
                    color = Muted,
                    fontSize = 10.sp,
                    lineHeight = 14.sp,
                )
            }
        }
        item {
            LogCard(
                title = "USB журнал",
                text = usbLog.ifBlank {
                    "Тут з'являться події USB, rtl_tcp і помилки запуску."
                },
                height = 220.dp,
                onClear = onClearLog,
            )
        }
    }
}

private fun runningSummary(usbActive: Boolean, streams: List<UsbStreamInfo>, devices: List<UsbDeviceInfo>): Boolean =
    usbActive || streams.isNotEmpty() || devices.isNotEmpty()

@Composable
private fun ModeOption(
    title: String,
    subtitle: String,
    selected: Boolean,
    enabled: Boolean,
    onClick: () -> Unit,
) {
    Row(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(if (selected) Accent.copy(alpha = 0.12f) else PanelHi)
            .border(
                1.dp,
                if (selected) Accent.copy(alpha = 0.65f) else Line,
                RoundedCornerShape(10.dp),
            )
            .clickable(enabled = enabled) { onClick() }
            .padding(horizontal = 10.dp, vertical = 9.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            if (selected) "●" else "○",
            color = if (selected) Accent else Muted,
            fontSize = 14.sp,
            modifier = Modifier.width(22.dp),
        )
        Column(Modifier.weight(1f)) {
            Text(
                title,
                color = if (enabled) TextMain else Muted,
                fontSize = 12.sp,
                fontWeight = FontWeight.SemiBold,
            )
            Text(
                subtitle,
                color = Muted,
                fontSize = 10.sp,
                lineHeight = 14.sp,
            )
        }
    }
}

// ---------------------------------------------------------------------------
// Tab: UVD-декодер
// ---------------------------------------------------------------------------
@Composable
private fun UvdTab(
    running: Boolean,
    starting: Boolean,
    local: LocalSnapshot?,
) {
    val uvd = local?.status?.uvd
    val stateText = when {
        !running && !starting -> "Сервер зупинено. Декодер не працює."
        starting -> "Очікування запуску…"
        uvd == null -> "Очікування даних від сервера…"
        !uvd.selected -> "Сканер не вибраний. Декодер не працює."
        uvd.running -> "Декодер працює" +
            (if (uvd.scannerName.isNotBlank()) " · ${uvd.scannerName}" else "") +
            (if (uvd.messagesTotal > 0) " · повідомлень: ${uvd.messagesTotal}" else "")
        else -> uvd.status.ifBlank { "Декодер не працює." }
    }
    val messages = uvd?.messages.orEmpty()
    val mono = FontFamily.Monospace

    LazyColumn(
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(bottom = 20.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        item {
            SectionCard(title = "UVD-декодер · 740 МГц") {
                Text(
                    stateText,
                    color = if (uvd?.running == true) Accent else TextMain,
                    fontSize = 13.sp,
                    lineHeight = 18.sp,
                )
                Spacer(Modifier.height(5.dp))
                Text(
                    "Щоб увімкнути декодер, у клієнті відкрийте вкладку «Пристрої» і виберіть для потрібного SDR " +
                        "роль «UVD-декодер (740 МГц)».\nБез вибраного сканера декодер не працює. Приймач автоматично " +
                        "настроюється на 740 МГц (2 MS/s; для Fobos — 8 MS/s із децимацією).",
                    color = Muted,
                    fontSize = 11.sp,
                    lineHeight = 16.sp,
                )
            }
        }
        item {
            SectionCard {
                Column(Modifier.fillMaxWidth()) {
                    Row(
                        Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)).background(PanelHi)
                            .padding(horizontal = 10.dp, vertical = 7.dp),
                    ) {
                        Text("ЧАС", color = Muted, fontSize = 9.sp, fontWeight = FontWeight.Bold, modifier = Modifier.width(86.dp))
                        Text("ТИП", color = Muted, fontSize = 9.sp, fontWeight = FontWeight.Bold, modifier = Modifier.width(60.dp))
                        Text("ДАНІ", color = Muted, fontSize = 9.sp, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f))
                        Text("СИРИЙ КОД", color = Muted, fontSize = 9.sp, fontWeight = FontWeight.Bold, modifier = Modifier.width(120.dp))
                    }
                    if (messages.isEmpty()) {
                        Text(
                            "Повідомлень немає",
                            color = Muted,
                            fontSize = 11.sp,
                            modifier = Modifier.padding(vertical = 10.dp, horizontal = 4.dp),
                        )
                    } else {
                        messages.takeLast(200).reversed().forEach { msg ->
                            Row(
                                Modifier.fillMaxWidth().padding(horizontal = 4.dp, vertical = 4.dp),
                                verticalAlignment = Alignment.Top,
                            ) {
                                Text(msg.time, color = Muted, fontSize = 10.sp, fontFamily = mono, modifier = Modifier.width(86.dp))
                                Text(
                                    msg.type, color = Accent, fontSize = 10.sp, fontFamily = mono,
                                    fontWeight = FontWeight.SemiBold, modifier = Modifier.width(60.dp),
                                )
                                Text(
                                    msg.details, color = TextMain, fontSize = 11.sp, lineHeight = 15.sp,
                                    modifier = Modifier.weight(1f).padding(end = 8.dp),
                                )
                                Text(msg.raw, color = Muted, fontSize = 10.sp, fontFamily = mono, modifier = Modifier.width(120.dp))
                            }
                        }
                    }
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Tab: Налаштування
// ---------------------------------------------------------------------------
@Composable
private fun SettingCheckRow(
    text: String,
    checked: Boolean,
    enabled: Boolean = true,
    onChange: (Boolean) -> Unit,
) {
    Row(
        Modifier.fillMaxWidth().clickable(enabled = enabled) { onChange(!checked) }.padding(vertical = 3.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Checkbox(
            checked = checked,
            onCheckedChange = onChange,
            enabled = enabled,
            modifier = Modifier.size(24.dp),
        )
        Spacer(Modifier.width(6.dp))
        Text(text, color = if (enabled) TextMain else Muted, fontSize = 12.sp, lineHeight = 16.sp)
    }
}

@Composable
private fun ServerDropdown(
    value: String,
    options: List<String>,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    onChange: (String) -> Unit,
) {
    var expanded by remember { mutableStateOf(false) }
    Box(modifier) {
        OutlinedButton(
            onClick = { if (enabled) expanded = true },
            enabled = enabled,
            modifier = Modifier.fillMaxWidth().height(40.dp),
            shape = RoundedCornerShape(10.dp),
            border = BorderStroke(1.dp, Line),
            colors = ButtonDefaults.outlinedButtonColors(containerColor = PanelHi, contentColor = TextMain),
            contentPadding = PaddingValues(horizontal = 8.dp, vertical = 0.dp),
        ) {
            Text(
                value,
                fontSize = 12.sp,
                fontFamily = FontFamily.Monospace,
                maxLines = 1,
                modifier = Modifier.weight(1f),
            )
            Text("▾", color = Muted, fontSize = 12.sp)
        }
        DropdownMenu(expanded = expanded, onDismissRequest = { expanded = false }) {
            options.forEach { opt ->
                DropdownMenuItem(
                    text = { Text(opt, fontSize = 12.sp, fontFamily = FontFamily.Monospace) },
                    onClick = {
                        expanded = false
                        onChange(opt)
                    },
                )
            }
        }
    }
}

@Composable
private fun FolderPickerDialog(
    initialPath: String,
    onPick: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    val context = LocalContext.current
    var path by remember {
        mutableStateOf(initialPath.ifBlank { Environment.getExternalStorageDirectory()?.absolutePath ?: "/" })
    }
    val launcher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }
    LaunchedEffect(Unit) {
        if (Build.VERSION.SDK_INT < 33) {
            runCatching { launcher.launch(Manifest.permission.READ_EXTERNAL_STORAGE) }
        }
    }
    val folders = remember(path) { listSubdirectories(path) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Вибір теки") },
        text = {
            Column(Modifier.fillMaxWidth()) {
                Text(path, color = Accent, fontSize = 11.sp, fontFamily = FontFamily.Monospace)
                Spacer(Modifier.height(4.dp))
                Row(
                    Modifier.fillMaxWidth().padding(vertical = 4.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    OutlinedButton(
                        onClick = {
                            val parent = File(path).parent
                            if (!parent.isNullOrBlank()) path = parent
                        },
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
                    ) { Text("↑ Вгору", fontSize = 11.sp) }
                    OutlinedButton(
                        onClick = { path = Environment.getExternalStorageDirectory()?.absolutePath ?: "/" },
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
                    ) { Text("/sdcard", fontSize = 11.sp) }
                    OutlinedButton(
                        onClick = { path = context.filesDir.absolutePath },
                        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
                    ) { Text("Дані", fontSize = 11.sp) }
                }
                Column(
                    Modifier.fillMaxWidth().heightIn(max = 280.dp).verticalScroll(rememberScrollState()),
                ) {
                    folders.forEach { dir ->
                        Text(
                            "📁 ${dir.name}",
                            color = TextMain,
                            fontSize = 12.sp,
                            modifier = Modifier
                                .fillMaxWidth()
                                .clip(RoundedCornerShape(8.dp))
                                .clickable { path = dir.absolutePath }
                                .padding(horizontal = 8.dp, vertical = 9.dp),
                        )
                    }
                    if (folders.isEmpty()) {
                        Text(
                            "Підтек не знайдено (або немає дозволу на сховище)",
                            color = Muted,
                            fontSize = 10.sp,
                            modifier = Modifier.padding(8.dp),
                        )
                    }
                }
            }
        },
        confirmButton = {
            Button(onClick = { onPick(path.ifBlank { "/" }) }) { Text("Вибрати цю теку") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Скасувати") } },
    )
}

@Composable
private fun MockSettingsDialog(
    port: Int,
    active: Boolean,
    onDismiss: () -> Unit,
) {
    val context = LocalContext.current
    val prefs = remember { context.getSharedPreferences("sdrscan", Context.MODE_PRIVATE) }
    val scope = rememberCoroutineScope()
    var folder by remember { mutableStateOf(prefs.getString("mock_folder", "") ?: "") }
    var stations by remember { mutableStateOf(prefs.getString("mock_stations", "4") ?: "4") }
    var modulation by remember { mutableStateOf(prefs.getString("mock_modulation", "random") ?: "random") }
    var snr by remember { mutableStateOf(prefs.getString("mock_snr", "22") ?: "22") }
    var seed by remember { mutableStateOf(prefs.getString("mock_seed", "0") ?: "0") }
    var subdirs by remember { mutableStateOf(prefs.getBoolean("mock_subdirs", true)) }
    var status by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var showPicker by remember { mutableStateOf(false) }
    val mods = listOf("random", "am", "nfm", "wfm", "usb", "lsb")

    fun applyResp(resp: JSONObject?): Boolean {
        if (resp == null) return false
        val settings = resp.optJSONObject("settings")
        if (settings != null) {
            folder = settings.optString("folder", folder)
            stations = settings.optInt("stations", 4).toString()
            val m = settings.optString("modulation", "random").lowercase(Locale.US)
            modulation = if (m in mods) m else "random"
            snr = settings.optDouble("snr_db", 22.0).let {
                if (it == it.toLong().toDouble()) it.toLong().toString() else String.format(Locale.US, "%.1f", it)
            }
            seed = settings.optInt("seed", 0).toString()
            subdirs = settings.optBoolean("subdirs", true)
            prefs.edit()
                .putString("mock_folder", folder)
                .putString("mock_stations", stations)
                .putString("mock_modulation", modulation)
                .putString("mock_snr", snr)
                .putString("mock_seed", seed)
                .putBoolean("mock_subdirs", subdirs)
                .apply()
        }
        val st = resp.optJSONObject("status")
        if (st != null) {
            val files = st.optInt("files", 0)
            val n = st.optJSONArray("stations")?.length() ?: 0
            status = if (st.optBoolean("active", false)) {
                "Активно: файлів WAV — $files, станцій — $n (усі одночасно)."
            } else {
                "Backend зараз не є mock — налаштування збережено для наступного запуску."
            }
        } else if (resp.optBoolean("ok", false)) {
            status = "Застосовано."
        } else {
            status = resp.optString("detail", "Помилка демо-сервера")
        }
        return resp.optBoolean("ok", false) || settings != null
    }

    LaunchedEffect(Unit) {
        if (!active) {
            status = "Ядро сервера зупинено — налаштування буде збережено та застосовано після запуску."
            return@LaunchedEffect
        }
        val resp = withContext(Dispatchers.IO) { fetchJson(port, "/api/mock/config") }
        if (!applyResp(resp)) status = "Ядро недоступне — використано збережені налаштування."
    }

    fun persist() {
        prefs.edit()
            .putString("mock_folder", folder.trim())
            .putString("mock_stations", stations.trim())
            .putString("mock_modulation", modulation)
            .putString("mock_snr", snr.trim())
            .putString("mock_seed", seed.trim())
            .putBoolean("mock_subdirs", subdirs)
            .apply()
    }

    fun apply(save: Boolean, shuffle: Boolean = false) {
        if (busy) return
        val st = stations.trim().toIntOrNull()
        val sn = snr.trim().replace(',', '.').toDoubleOrNull()
        val sd = seed.trim().toIntOrNull()
        if (st == null || st !in 1..12) {
            status = "Кількість станцій: ціле 1…12."
            return
        }
        if (sn == null || !sn.isFinite() || sn < 5.0 || sn > 50.0) {
            status = "SNR: число 5…50 дБ."
            return
        }
        if (sd == null || sd < 0 || sd > 999999) {
            status = "Seed: ціле 0…999999."
            return
        }
        persist()
        if (!active) {
            status = "Ядро сервера зупинено — налаштування збережено та застосується після запуску."
            return
        }
        busy = true
        scope.launch {
            val body = JSONObject()
                .put("folder", folder.trim())
                .put("stations", st)
                .put("modulation", modulation)
                .put("snr_db", Math.round(sn * 10.0) / 10.0)
                .put("seed", sd)
                .put("subdirs", subdirs)
            val resp = withContext(Dispatchers.IO) {
                if (shuffle) postJson(port, "/api/mock/reshuffle", JSONObject())
                else postJson(port, "/api/mock/config", body)
            }
            if (!applyResp(resp)) status = "Ядро недоступне — налаштування збережено локально."
            busy = false
        }
    }

    if (showPicker) {
        FolderPickerDialog(
            initialPath = folder.trim(),
            onPick = {
                folder = it
                showPicker = false
            },
            onDismiss = { showPicker = false },
        )
        return
    }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Емулятор SDR (mock)") },
        text = {
            Column(
                Modifier.width(520.dp).heightIn(max = 520.dp).verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                Text(
                    "WAV-файли перетворюються на модульований IQ у поточній смузі. " +
                        "Зміни застосовуються одразу, без перезапуску ядра.",
                    color = Muted,
                    fontSize = 11.sp,
                    lineHeight = 15.sp,
                )
                Spacer(Modifier.height(4.dp))
                Text("Тека з WAV-файлами", color = Muted, fontSize = 10.sp)
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    CompactField(
                        value = folder,
                        onValueChange = { folder = it },
                        label = "Порожньо — тестові тони",
                        modifier = Modifier.weight(1f),
                        enabled = !busy,
                    )
                    SecondaryButton("Огляд…", { showPicker = true }, enabled = !busy)
                }
                Text(
                    "Порожньо — використовуються тестові тони",
                    color = Muted,
                    fontSize = 9.sp,
                )
                Text("Кількість станцій (1…12)", color = Muted, fontSize = 10.sp)
                CompactField(
                    value = stations,
                    onValueChange = { stations = it.filter { ch -> ch.isDigit() } },
                    label = "Станції",
                    modifier = Modifier.fillMaxWidth(),
                    enabled = !busy,
                )
                Text("Станції випадково розміщуються в межах поточної смуги прийому", color = Muted, fontSize = 9.sp)
                Text("Модуляція", color = Muted, fontSize = 10.sp)
                ServerDropdown(
                    value = modulation,
                    options = mods,
                    modifier = Modifier.fillMaxWidth(),
                    enabled = !busy,
                    onChange = { modulation = it },
                )
                Text("random — різна для кожної станції; або фіксована am/nfm/wfm/usb/lsb", color = Muted, fontSize = 9.sp)
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Column(Modifier.weight(1f)) {
                        Text("SNR, дБ (5…50)", color = Muted, fontSize = 10.sp)
                        CompactField(
                            value = snr,
                            onValueChange = { snr = it },
                            label = "SNR, дБ",
                            modifier = Modifier.fillMaxWidth(),
                            enabled = !busy,
                        )
                    }
                    Column(Modifier.weight(1f)) {
                        Text("Seed (0 = випадково)", color = Muted, fontSize = 10.sp)
                        CompactField(
                            value = seed,
                            onValueChange = { seed = it.filter { ch -> ch.isDigit() } },
                            label = "Seed",
                            modifier = Modifier.fillMaxWidth(),
                            enabled = !busy,
                        )
                    }
                }
                Text("Фіксований seed повторює розташування станцій та вибір файлів", color = Muted, fontSize = 9.sp)
                Row(
                    Modifier.fillMaxWidth().clickable { subdirs = !subdirs },
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Checkbox(checked = subdirs, onCheckedChange = { subdirs = it }, modifier = Modifier.size(24.dp))
                    Text("Включати підтеки", color = TextMain, fontSize = 11.sp)
                }
                if (status.isNotBlank()) {
                    Text(status, color = if (status.contains("Помилка") || status.contains(":")) Warn else Muted, fontSize = 10.sp, lineHeight = 14.sp)
                }
            }
        },
        confirmButton = {
            Button(enabled = !busy, onClick = { apply(true) }) { Text("Застосувати") }
        },
        dismissButton = {
            Row(verticalAlignment = Alignment.CenterVertically) {
                TextButton(enabled = !busy, onClick = { apply(true, shuffle = true) }) { Text("Перемішати") }
                TextButton(onClick = onDismiss) { Text("Закрити") }
            }
        },
    )
}

@Composable
private fun SettingsTab(
    portText: String,
    onPortChange: (String) -> Unit,
    rtlPortText: String,
    onRtlPortChange: (String) -> Unit,
    backend: String,
    engine: String,
    running: Boolean,
    starting: Boolean,
    versionName: String,
    autostart: Boolean,
    usbAuto: Boolean,
    a11yEnabled: Boolean,
    restrictedOk: Boolean,
    bootLog: String,
    onEngineChange: (String) -> Unit,
    onDemoChange: (Boolean) -> Unit,
    onAutostartChange: (Boolean) -> Unit,
    onUsbAutoChange: (Boolean) -> Unit,
) {
    val context = LocalContext.current
    val prefs = remember { context.getSharedPreferences("sdrscan", Context.MODE_PRIVATE) }
    val wide = LocalConfiguration.current.screenWidthDp >= 700
    var rtlGain by remember { mutableStateOf(prefs.getString("rtl_gain", "auto") ?: "auto") }
    var overlap by remember { mutableStateOf(prefs.getString("multi_overlap", "25") ?: "25") }
    var retention by remember { mutableStateOf(prefs.getString("retention_hours", "72") ?: "72") }
    var maxRecord by remember { mutableStateOf(prefs.getString("max_record_seconds", "300") ?: "300") }
    var dataDir by remember { mutableStateOf(prefs.getString("data_dir", "") ?: "") }
    var iqDir by remember { mutableStateOf(prefs.getString("iq_recordings_dir", "") ?: "") }
    var autostartWindow by remember { mutableStateOf(prefs.getBoolean("autostart_window", false)) }
    var savedMsg by remember { mutableStateOf("") }
    var savedIsError by remember { mutableStateOf(false) }
    var showMockDialog by remember { mutableStateOf(false) }
    var pickerTarget by remember { mutableStateOf("") }

    fun openPicker(target: String) {
        pickerTarget = target
    }

    fun saveAll() {
        val ov = overlap.trim().replace(',', '.').toDoubleOrNull()
        val rt = retention.trim().toIntOrNull()
        val mr = maxRecord.trim().toIntOrNull()
        val gt = rtlGain.trim()
        var gainOk = true
        if (gt.isNotEmpty() && !gt.equals("auto", true)) {
            val g = gt.replace(',', '.').toDoubleOrNull()
            if (g == null || !g.isFinite() || g < 0.0 || g > 50.0) gainOk = false
        }
        val err = when {
            ov == null || !ov.isFinite() || ov < 0.0 || ov > 50.0 -> "Перекриття панорами має бути 0…50 %."
            rt == null || rt < 1 -> "Зберігати записи, год: ціле ≥ 1."
            mr == null || mr < 0 -> "Макс. запис, с: ціле ≥ 0."
            !gainOk -> "Підсилення RTL-SDR: auto або число 0…50."
            else -> ""
        }
        if (err.isNotBlank()) {
            savedMsg = err
            savedIsError = true
            return
        }
        prefs.edit()
            .putString("rtl_gain", if (gt.isEmpty()) "auto" else gt)
            .putString("multi_overlap", overlap.trim())
            .putString("retention_hours", retention.trim())
            .putString("max_record_seconds", maxRecord.trim())
            .putString("data_dir", dataDir.trim())
            .putString("iq_recordings_dir", iqDir.trim())
            .putBoolean("autostart_window", autostartWindow)
            .apply()
        savedMsg = "Налаштування збережено"
        savedIsError = false
    }

    val serverCard: @Composable () -> Unit = {
        SectionCard(title = "Сервер", modifier = Modifier.fillMaxWidth()) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Column(Modifier.weight(1f)) {
                    Text("Адреса", color = Muted, fontSize = 10.sp)
                    Spacer(Modifier.height(3.dp))
                    CompactField(
                        value = "0.0.0.0",
                        onValueChange = {},
                        label = "Адреса",
                        modifier = Modifier.fillMaxWidth(),
                        enabled = false,
                    )
                    Text("0.0.0.0 — слухати всі інтерфейси", color = Muted, fontSize = 9.sp)
                }
                Column(Modifier.width(130.dp)) {
                    Text("Порт", color = Muted, fontSize = 10.sp)
                    Spacer(Modifier.height(3.dp))
                    CompactField(
                        value = portText,
                        onValueChange = onPortChange,
                        label = "Порт",
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Text("типово 47391", color = Muted, fontSize = 9.sp)
                }
            }
            Spacer(Modifier.height(8.dp))
            SettingCheckRow(
                text = "Ядро сервера: Rust (типово, нативне ARM-ядро)",
                checked = engine != "python",
                enabled = !running,
                onChange = { onEngineChange(if (it) "rust" else "python") },
            )
            Text(
                "Типово запускається Rust-ядро; зніміть галочку, щоб працювати на Python-ядрі " +
                    "(Chaquopy + FastAPI, потрібне для SDRplay RSP).",
                color = Muted,
                fontSize = 9.sp,
                lineHeight = 13.sp,
            )
            ThinDivider()
            SettingCheckRow(
                text = "Демо-режим (емулятор) — без реальних SDR",
                checked = backend == UsbSdr.MODE_MOCK,
                enabled = !running && !starting,
                onChange = onDemoChange,
            )
            Text(
                "Автоматичне виявлення SDR працює завжди. Реальні RTL-SDR, SDRplay RSP, Fobos SDR і HackRF One " +
                    "використовуються, якщо знайдені; увімкніть цю галочку лише щоб примусово працювати без SDR.",
                color = Muted,
                fontSize = 9.sp,
                lineHeight = 13.sp,
            )
            Spacer(Modifier.height(6.dp))
            SecondaryButton("⚙  Емулятор SDR…", { showMockDialog = true })
            Spacer(Modifier.height(6.dp))
            Text(
                "RTL-SDR: для кожного донгла обслуговується власний потік/JNI або rtl_tcp. " +
                    "SDRplay RSP відкриваються через SDRplay API. Fobos SDR працює через libusb, " +
                    "HackRF One — через libhackrf/libusb.",
                color = Muted,
                fontSize = 9.sp,
                lineHeight = 13.sp,
            )
        }
    }

    val rtlCard: @Composable () -> Unit = {
        SectionCard(title = "RTL-SDR / RTL_TCP", modifier = Modifier.fillMaxWidth()) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Column(Modifier.width(130.dp)) {
                    Text("Базовий порт", color = Muted, fontSize = 10.sp)
                    Spacer(Modifier.height(3.dp))
                    CompactField(
                        value = rtlPortText,
                        onValueChange = onRtlPortChange,
                        label = "Базовий порт",
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
                Column(Modifier.weight(1f)) {
                    Text("Підсилення, дБ", color = Muted, fontSize = 10.sp)
                    Spacer(Modifier.height(3.dp))
                    CompactField(
                        value = rtlGain,
                        onValueChange = { rtlGain = it },
                        label = "auto або число",
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
            }
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Column(Modifier.width(130.dp)) {
                    Text("Перекриття панорами, %", color = Muted, fontSize = 10.sp)
                    Spacer(Modifier.height(3.dp))
                    CompactField(
                        value = overlap,
                        onValueChange = { overlap = it },
                        label = "%",
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
                Text(
                    "Для двох приймачів: 0–50 % (типово 25 %). Менше значення — ширша панорама, " +
                        "але VFO в центрі ближче до краю смуги тюнерів; 0 % дає максимум (2×RTL 2.4 ≈ 4.32 МГц).",
                    color = Muted,
                    fontSize = 9.sp,
                    lineHeight = 13.sp,
                    modifier = Modifier.weight(1f),
                )
            }
            Spacer(Modifier.height(4.dp))
            Text(
                "auto — автоматичне підсилення; число, наприклад 28.0. Кожен знайдений RTL-SDR отримує " +
                    "власний rtl_tcp на вільному локальному порту (базовий + індекс).",
                color = Muted,
                fontSize = 9.sp,
                lineHeight = 13.sp,
            )
        }
    }

    val storageCard: @Composable () -> Unit = {
        SectionCard(title = "Зберігання", modifier = Modifier.fillMaxWidth()) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Column(Modifier.weight(1f)) {
                    Text("Зберігати записи, год", color = Muted, fontSize = 10.sp)
                    Spacer(Modifier.height(3.dp))
                    CompactField(
                        value = retention,
                        onValueChange = { retention = it.filter { ch -> ch.isDigit() } },
                        label = "год",
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
                Column(Modifier.weight(1f)) {
                    Text("Макс. запис, с", color = Muted, fontSize = 10.sp)
                    Spacer(Modifier.height(3.dp))
                    CompactField(
                        value = maxRecord,
                        onValueChange = { maxRecord = it.filter { ch -> ch.isDigit() } },
                        label = "с",
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
            }
            Spacer(Modifier.height(8.dp))
            Text("Тека даних (порожньо = за замовчуванням)", color = Muted, fontSize = 10.sp)
            Spacer(Modifier.height(3.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                CompactField(
                    value = dataDir,
                    onValueChange = { dataDir = it },
                    label = "data_dir",
                    modifier = Modifier.weight(1f),
                )
                SecondaryButton("Огляд…", { openPicker("data") })
            }
            Text(
                "База, записи та профіль зберігаються в цій теці.",
                color = Muted,
                fontSize = 9.sp,
            )
            Spacer(Modifier.height(8.dp))
            Text("Тека IQ-записів спектру (порожньо = data/iq_recordings)", color = Muted, fontSize = 10.sp)
            Spacer(Modifier.height(3.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                CompactField(
                    value = iqDir,
                    onValueChange = { iqDir = it },
                    label = "iq_recordings_dir",
                    modifier = Modifier.weight(1f),
                )
                SecondaryButton("Огляд…", { openPicker("iq") })
            }
            Text(
                "Сюди зберігаються IQ-записи з кнопки «Записати IQ».",
                color = Muted,
                fontSize = 9.sp,
            )
        }
    }

    val autostartCard: @Composable () -> Unit = {
        SectionCard(title = "Автозапуск", modifier = Modifier.fillMaxWidth()) {
            SettingCheckRow(
                text = "Запускати сервер при відкритті вікна",
                checked = autostartWindow,
                onChange = {
                    autostartWindow = it
                    prefs.edit().putBoolean("autostart_window", it).apply()
                },
            )
            Text(
                "Корисно, якщо вікно відкривається вручну.",
                color = Muted,
                fontSize = 9.sp,
            )
            Spacer(Modifier.height(4.dp))
            SettingCheckRow(
                text = "Запускати сервер при старті Android",
                checked = autostart,
                onChange = onAutostartChange,
            )
            Text(
                "Піднімати USB і сервер після перезавантаження Android. Після перезавантаження " +
                    "система скидає дозвіл USB; сервер чекає розблокування і підключає донгл сам.",
                color = Muted,
                fontSize = 9.sp,
                lineHeight = 13.sp,
            )
            Spacer(Modifier.height(8.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                SecondaryButton(
                    text = "Дозволити фон",
                    onClick = {
                        try {
                            context.startActivity(
                                Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS)
                                    .setData(Uri.parse("package:${context.packageName}"))
                            )
                        } catch (_: Exception) {
                            runCatching {
                                context.startActivity(
                                    Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS)
                                        .setData(Uri.parse("package:${context.packageName}"))
                                )
                            }
                        }
                    },
                    modifier = Modifier.weight(1f),
                )
                SecondaryButton(
                    text = "Налаштування",
                    onClick = {
                        runCatching {
                            context.startActivity(
                                Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS)
                                    .setData(Uri.parse("package:${context.packageName}"))
                            )
                        }
                    },
                    modifier = Modifier.weight(1f),
                )
            }
            Spacer(Modifier.height(6.dp))
            SecondaryButton(
                text = "Тест автозапуску",
                onClick = {
                    context.sendBroadcast(
                        Intent(context, BootReceiver::class.java)
                            .setAction(BootReceiver.ACTION_SIMULATE_BOOT)
                    )
                },
                modifier = Modifier.fillMaxWidth(),
            )
            Spacer(Modifier.height(8.dp))
            Text("Останні події автозапуску", color = Muted, fontSize = 10.sp, fontWeight = FontWeight.Bold)
            Spacer(Modifier.height(3.dp))
            Text(
                bootLog.ifBlank { "подій немає" },
                color = Color(0xFFB8C7D6),
                fontSize = 9.sp,
                lineHeight = 13.sp,
                fontFamily = FontFamily.Monospace,
            )
        }
    }

    val usbAutoCard: @Composable () -> Unit = {
        SectionCard(title = "Автопідтвердження USB", modifier = Modifier.fillMaxWidth()) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(
                        when {
                            !restrictedOk -> "Спочатку дозвольте «Обмежені налаштування»"
                            a11yEnabled -> "Увімкнено — системний діалог підтверджується сам"
                            else -> "Потрібен доступ «Спеціальні можливості»"
                        },
                        color = when {
                            a11yEnabled && restrictedOk -> Accent
                            !restrictedOk -> Danger
                            else -> Muted
                        },
                        fontSize = 10.sp,
                        lineHeight = 14.sp,
                    )
                }
                Switch(
                    checked = usbAuto,
                    onCheckedChange = { enabled ->
                        onUsbAutoChange(enabled)
                        if (enabled && !restrictedOk) {
                            Toast.makeText(
                                context,
                                "Спочатку: Налаштування → Застосунки → SDR Scan Server → ⋮ → Дозволити обмежені налаштування",
                                Toast.LENGTH_LONG,
                            ).show()
                            runCatching {
                                context.startActivity(
                                    Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS)
                                        .setData(Uri.parse("package:${context.packageName}"))
                                )
                            }
                        } else if (enabled && !a11yEnabled) {
                            runCatching { context.startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) }
                        }
                    },
                )
            }
            if (!a11yEnabled) {
                Spacer(Modifier.height(6.dp))
                SecondaryButton(
                    text = "Відкрити спеціальні можливості",
                    onClick = {
                        runCatching { context.startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) }
                    },
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            Spacer(Modifier.height(4.dp))
            Text(
                "Для Android 13+ спершу дозвольте обмежені налаштування для застосунку. " +
                    "Служба сама натискає системний діалог USB — зручно для автозапуску.",
                color = Muted,
                fontSize = 9.sp,
                lineHeight = 13.sp,
            )
        }
    }

    val actions: @Composable () -> Unit = {
        Column {
            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                PrimaryActionButton(text = "Зберегти налаштування", onClick = { saveAll() })
                SecondaryButton(
                    text = "📂 Конфіг",
                    onClick = {
                        val path = if (dataDir.isBlank()) File(context.filesDir, "server-data").absolutePath else dataDir
                        savedMsg = "Тека даних: $path"
                        savedIsError = false
                    },
                )
            }
            if (savedMsg.isNotBlank()) {
                Spacer(Modifier.height(6.dp))
                Text(savedMsg, color = if (savedIsError) Danger else Accent, fontSize = 11.sp)
            }
        }
    }

    Column(
        Modifier.fillMaxSize().verticalScroll(rememberScrollState()).padding(horizontal = 4.dp, vertical = 2.dp),
    ) {
        Text("Налаштування сервера", color = TextMain, fontSize = 20.sp, fontWeight = FontWeight.SemiBold)
        Text(
            "SDR Scan Server Android" + if (versionName.isNotBlank()) " · v$versionName" else "",
            color = Muted,
            fontSize = 11.sp,
        )
        Text(
            "Зміни застосовуються після збереження та перезапуску сервера.",
            color = Muted,
            fontSize = 11.sp,
        )
        Spacer(Modifier.height(12.dp))
        if (wide) {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    serverCard()
                    rtlCard()
                    Spacer(Modifier.height(2.dp))
                    actions()
                }
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    storageCard()
                    autostartCard()
                    usbAutoCard()
                }
            }
        } else {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                serverCard()
                rtlCard()
                storageCard()
                autostartCard()
                usbAutoCard()
                Spacer(Modifier.height(2.dp))
                actions()
            }
        }
        Spacer(Modifier.height(16.dp))
    }

    if (showMockDialog) {
        MockSettingsDialog(
            port = portText.toIntOrNull() ?: 47391,
            active = running && backend == UsbSdr.MODE_MOCK,
            onDismiss = { showMockDialog = false },
        )
    }

    if (pickerTarget.isNotBlank()) {
        val initial = when (pickerTarget) {
            "mock" -> prefs.getString("mock_folder", "") ?: ""
            "data" -> dataDir
            else -> iqDir
        }
        FolderPickerDialog(
            initialPath = initial,
            onPick = { path ->
                when (pickerTarget) {
                    "data" -> dataDir = path
                    "iq" -> iqDir = path
                    "mock" -> prefs.edit().putString("mock_folder", path).apply()
                }
                pickerTarget = ""
            },
            onDismiss = { pickerTarget = "" },
        )
    }
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------
private fun modeLabel(mode: String): String = when (mode) {
    UsbSdr.MODE_A -> "A · rtl_tcp (процес на донгл)"
    UsbSdr.MODE_B -> "B · JNI (1 донгл), 2+ — rtl_tcp"
    else -> "Емулятор (демо)"
}

private fun restrictedSettingsAllowed(context: Context): Boolean {
    if (Build.VERSION.SDK_INT < Build.VERSION_CODES.Q) return true
    return try {
        val ops = context.getSystemService(AppOpsManager::class.java)
        val mode = ops.unsafeCheckOpNoThrow(
            "android:access_restricted_settings",
            Process.myUid(),
            context.packageName,
        )
        mode == AppOpsManager.MODE_ALLOWED
    } catch (_: Exception) {
        true
    }
}

private fun readBootLog(context: Context): String {
    return try {
        val file = java.io.File(context.filesDir, "boot.log")
        if (!file.exists()) "" else file.readLines().takeLast(6).joinToString("\n")
    } catch (error: Exception) {
        "boot.log: ${error.message}"
    }
}

private fun localIpv4(): String? {
    return try {
        NetworkInterface.getNetworkInterfaces().toList()
            .flatMap { it.inetAddresses.toList() }
            .filterIsInstance<Inet4Address>()
            .firstOrNull { !it.isLoopbackAddress && !it.isLinkLocalAddress }
            ?.hostAddress
    } catch (_: Exception) {
        null
    }
}
