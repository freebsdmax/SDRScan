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
import androidx.compose.ui.platform.LocalDensity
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
private const val TAB_SETTINGS = 3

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
private data class LocalStatus(
    val state: String = "idle",
    val freq: Long = 0,
    val mode: String = "nfm",
    val rssi: Double = -100.0,
    val snr: Double = 0.0,
    val sampleRate: Int = 0,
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

private fun parseLocalStatus(o: JSONObject?) = o?.let {
    LocalStatus(
        state = it.optString("state", "idle"),
        freq = it.optLong("freq", 0),
        mode = it.optString("mode", "nfm"),
        rssi = it.optDouble("rssi", -100.0),
        snr = it.optDouble("snr", 0.0),
        sampleRate = it.optInt("sample_rate", 0),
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
    val tabTitles = listOf("Сервер", "Сканування", "Пристрої", "Налаштування")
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
                onClearLog = {
                    ServerBridge.clearLog()
                    serverLog = ""
                },
            )

            TAB_SCAN -> ScanTab(
                running = running,
                starting = starting,
                local = local,
            )

            TAB_DEVICES -> DevicesTab(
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
                backend = backend,
                engine = engine,
                running = running,
                versionName = versionName,
                autostart = autostart,
                usbAuto = usbAuto,
                a11yEnabled = a11yEnabled,
                restrictedOk = restrictedOk,
                bootLog = bootLog,
                onPortChange = ::changePort,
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
                    when {
                        running -> StatusBadge("ПРАЦЮЄ", Accent)
                        starting -> StatusBadge("ЗАПУСК…", Warn)
                        else -> StatusBadge("ЗУПИНЕНО", Danger)
                    }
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
                    when {
                        running -> StatusBadge("ПРАЦЮЄ", Accent)
                        starting -> StatusBadge("ЗАПУСК…", Warn)
                        else -> StatusBadge("ЗУПИНЕНО", Danger)
                    }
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
        val tabWeights = listOf(0.85f, 1.05f, 0.82f, 1.25f)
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
    onClearLog: () -> Unit,
) {
    LazyVerticalGrid(
        columns = GridCells.Fixed(if (LocalConfiguration.current.screenWidthDp >= 700) 2 else 1),
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(bottom = 20.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        item {
            SectionCard {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f)) {
                        Text(
                            when {
                                running -> "Сервер працює"
                                starting -> "Запуск сервера…"
                                else -> "Сервер зупинено"
                            },
                            color = TextMain,
                            fontSize = 16.sp,
                            fontWeight = FontWeight.Bold,
                        )
                        Text(
                            "Порт $port · ${modeLabel(backend)}",
                            color = Muted,
                            fontSize = 11.sp,
                        )
                    }
                }
                Spacer(Modifier.height(12.dp))
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    PrimaryActionButton(
                        text = when {
                            running -> "●  Працює"
                            starting -> "⏳  Запуск…"
                            else -> "▶  Запустити"
                        },
                        onClick = onStart,
                        enabled = !running && !starting && !actionBusy,
                        modifier = Modifier.weight(1f),
                    )
                    SecondaryButton(
                        text = "■  Зупинити",
                        onClick = onStop,
                        enabled = (running || starting) && !actionBusy,
                        tint = Danger,
                        modifier = Modifier.weight(1f),
                    )
                }
                if (error.isNotBlank()) {
                    Spacer(Modifier.height(8.dp))
                    Text(
                        error,
                        color = Danger,
                        fontSize = 11.sp,
                        lineHeight = 16.sp,
                    )
                } else if (starting) {
                    Spacer(Modifier.height(8.dp))
                    Text(
                        "Запуск Rust-ядра — швидкий; Python-ядро (numpy/FastAPI) може зайняти кілька секунд…",
                        color = Warn,
                        fontSize = 11.sp,
                    )
                }
            }
        }

        item {
            SectionCard(title = "Сигнал зараз") {
                val st = local?.status
                when {
                    !running && !starting -> Text(
                        "Сервер зупинено",
                        color = Muted,
                        fontSize = 12.sp,
                    )
                    st == null -> Text(
                        if (starting) "Очікування запуску…" else "Очікування даних від сервера…",
                        color = Warn,
                        fontSize = 12.sp,
                    )
                    else -> {
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            StatusBadge(st.state.uppercase(Locale.UK), Accent)
                            Spacer(Modifier.width(10.dp))
                            Text(
                                if (st.freq > 0) String.format(Locale.US, "%.4f MHz", st.freq / 1e6) else "—",
                                color = TextMain,
                                fontSize = 19.sp,
                                fontWeight = FontWeight.Bold,
                                fontFamily = FontFamily.Monospace,
                            )
                            Spacer(Modifier.width(8.dp))
                            Text(st.mode.uppercase(Locale.UK), color = Muted, fontSize = 11.sp)
                        }
                        Spacer(Modifier.height(8.dp))
                        MetricRow("RSSI", String.format(Locale.US, "%.1f dBFS", st.rssi))
                        MetricRow("SNR", String.format(Locale.US, "%.1f дБ", st.snr))
                        if (st.sampleRate > 0) {
                            MetricRow(
                                "Ширина панорами",
                                String.format(Locale.US, "%.3f МГц", st.sampleRate / 1e6),
                                mono = true,
                            )
                        }
                    }
                }
            }
        }

        item {
            SectionCard(title = "Підключені клієнти") {
                val clients = local?.clients
                Text(
                    when {
                        !running && !starting -> "Сервер зупинено"
                        clients == null -> "Очікування даних…"
                        clients == 0 -> "Немає підключених клієнтів"
                        clients == 1 -> "1 клієнт онлайн"
                        else -> "$clients клієнтів онлайн"
                    },
                    color = if ((clients ?: 0) > 0) Accent else Muted,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.SemiBold,
                )
            }
        }

        item {
            SectionCard(title = "Адреси для клієнтів") {
                Text(
                    "${lanIp ?: "IP телефона"}:$port",
                    color = Accent,
                    fontSize = 16.sp,
                    fontWeight = FontWeight.Bold,
                    fontFamily = FontFamily.Monospace,
                )
                Spacer(Modifier.height(4.dp))
                Text(
                    "127.0.0.1:$port  (на самому телефоні)",
                    color = TextMain,
                    fontSize = 11.sp,
                    fontFamily = FontFamily.Monospace,
                )
                Spacer(Modifier.height(6.dp))
                Text(
                    "У клієнті введіть хост і порт окремими полями. Порт змінюється на вкладці «Налаштування».",
                    color = Muted,
                    fontSize = 10.sp,
                    lineHeight = 14.sp,
                )
            }
        }

        item {
            SectionCard(title = "Джерело") {
                MetricRow("Режим", modeLabel(backend))
                if (backend != UsbSdr.MODE_MOCK) {
                    MetricRow(
                        "USB",
                        usbStatus,
                        valueColor = if (usbActive) Accent else Danger,
                    )
                    if (!usbProgress.isNullOrBlank()) {
                        Text(
                            usbProgress,
                            color = Warn,
                            fontSize = 11.sp,
                            modifier = Modifier.padding(top = 4.dp),
                        )
                    }
                    if (streams.isNotEmpty()) {
                        Spacer(Modifier.height(6.dp))
                        streams.forEach { stream ->
                            Text(
                                "• ${stream.name} → 127.0.0.1:${stream.port} " +
                                    "(${when (stream.transport) {
                                        "jni" -> "JNI"
                                        "sdrplay" -> "SDRplay bridge"
                                        "fobos" -> "Fobos libusb"
                                        "hackrf" -> "HackRF libusb"
                                        else -> "rtl_tcp"
                                    }})",
                                color = Accent,
                                fontSize = 10.sp,
                                lineHeight = 15.sp,
                                fontFamily = FontFamily.Monospace,
                            )
                        }
                    }
                } else {
                    Text(
                        "Демо-режим вибрано явно: реальні SDR не використовуються.",
                        color = Muted,
                        fontSize = 11.sp,
                    )
                }
            }
        }

        item {
            LogCard(
                title = "Журнал сервера",
                text = serverLog.ifBlank {
                    "Сервер ще не запускався або журнал порожній."
                },
                height = 230.dp,
                onClear = onClearLog,
            )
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
) {
    val profile = local?.profile
    val status = local?.status
    LazyVerticalGrid(
        columns = GridCells.Fixed(if (LocalConfiguration.current.screenWidthDp >= 700) 2 else 1),
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(bottom = 20.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        item {
            SectionCard(title = "Стан сканування") {
                when {
                    !running && !starting -> Text("Сервер зупинено", color = Muted, fontSize = 12.sp)
                    status == null -> Text("Очікування даних від сервера…", color = Warn, fontSize = 12.sp)
                    else -> {
                        MetricRow("Стан", status.state)
                        MetricRow(
                            "Частота",
                            if (status.freq > 0) String.format(Locale.US, "%.4f МГц", status.freq / 1e6) else "—",
                            mono = true,
                        )
                        MetricRow("Режим", status.mode.uppercase(Locale.UK))
                        MetricRow("RSSI", String.format(Locale.US, "%.1f dBFS", status.rssi))
                        MetricRow("SNR", String.format(Locale.US, "%.1f дБ", status.snr))
                        if (status.sampleRate > 0) {
                            MetricRow(
                                "Ширина панорами",
                                String.format(Locale.US, "%.3f МГц", status.sampleRate / 1e6),
                                mono = true,
                            )
                        }
                    }
                }
            }
        }

        item {
            SectionCard(title = "Профіль сканування") {
                val p = profile
                if (p == null) {
                    Text(
                        if (running || starting) "Очікування профілю…" else "Сервер зупинено",
                        color = Muted,
                        fontSize = 12.sp,
                    )
                } else {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(
                            p.name,
                            color = TextMain,
                            fontSize = 14.sp,
                            fontWeight = FontWeight.SemiBold,
                            modifier = Modifier.weight(1f),
                        )
                        Text(
                            "${p.entries.size} точок",
                            color = Accent,
                            fontSize = 11.sp,
                            fontWeight = FontWeight.SemiBold,
                        )
                    }
                    Spacer(Modifier.height(6.dp))
                    MetricRow("Поріг SNR", String.format(Locale.US, "%.1f дБ", p.squelchDb))
                    MetricRow("Мін. сигнал", "${p.minSignalMs} мс")
                    MetricRow("Утримання", "${p.hangMs} мс")
                    if (p.entries.isEmpty()) {
                        Spacer(Modifier.height(8.dp))
                        Text(
                            "Профіль порожній. Додайте частоти або діапазони в клієнті.",
                            color = Muted,
                            fontSize = 11.sp,
                        )
                    } else {
                        ThinDivider()
                        p.entries.forEach { entry ->
                            Row(
                                Modifier.fillMaxWidth().padding(vertical = 4.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Box(
                                    Modifier
                                        .size(7.dp)
                                        .clip(RoundedCornerShape(4.dp))
                                        .background(if (entry.enabled) Accent else Line)
                                )
                                Spacer(Modifier.width(8.dp))
                                Column(Modifier.weight(1f)) {
                                    Text(
                                        entry.freqText,
                                        color = if (entry.enabled) TextMain else Muted,
                                        fontSize = 12.sp,
                                        fontFamily = FontFamily.Monospace,
                                    )
                                    if (entry.name.isNotBlank()) {
                                        Text(
                                            entry.name,
                                            color = Muted,
                                            fontSize = 10.sp,
                                        )
                                    }
                                }
                                Text(
                                    entry.mode,
                                    color = Accent,
                                    fontSize = 10.sp,
                                    fontWeight = FontWeight.SemiBold,
                                    modifier = Modifier
                                        .clip(RoundedCornerShape(6.dp))
                                        .background(PanelHi)
                                        .padding(horizontal = 6.dp, vertical = 3.dp),
                                )
                            }
                        }
                    }
                }
            }
        }

        item {
            SectionCard(title = "Керування") {
                Text(
                    "Редагування профілю, запуск/зупинка сканування та прослуховування " +
                        "виконуються в клієнті SDR Scan (Windows, Linux або Android). " +
                        "Ця вкладка показує поточний стан сервера.",
                    color = Muted,
                    fontSize = 11.sp,
                    lineHeight = 16.sp,
                )
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Tab: Пристрої (USB / RTL-SDR / SDRplay / Fobos / HackRF)
// ---------------------------------------------------------------------------
@Composable
private fun DevicesTab(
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
    LazyVerticalGrid(
        columns = GridCells.Fixed(if (LocalConfiguration.current.screenWidthDp >= 700) 2 else 1),
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(bottom = 20.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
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
                                Modifier
                                    .size(7.dp)
                                    .clip(RoundedCornerShape(4.dp))
                                    .background(Accent)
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
                if (error.isNotBlank()) {
                    Spacer(Modifier.height(6.dp))
                    Text(error, color = Danger, fontSize = 11.sp, lineHeight = 16.sp)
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
                    if (BuildConfig.SDRPLAY_SUPPORTED) {
                        "SDRplay RSP завжди працює через власний місток SDRplay API (glibc helper) " +
                            "і не залежить від режиму A/B."
                    } else {
                        "Ця 32-бітна збірка (armeabi-v7a) — без підтримки SDRplay RSP. " +
                            "Доступні RTL-SDR, Fobos SDR і HackRF One."
                    },
                    color = Muted,
                    fontSize = 10.sp,
                    lineHeight = 14.sp,
                )
                Spacer(Modifier.height(6.dp))
                Text(
                    if (usbActive) "Зупиніть USB, щоб змінити режим."
                    else "Режим застосовується під час наступного запуску USB або сервера.",
                    color = Muted,
                    fontSize = 10.sp,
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
            SectionCard(title = "Пристрої USB (${devices.size})") {
                if (devices.isEmpty()) {
                    Text(
                        (if (BuildConfig.SDRPLAY_SUPPORTED) "RTL-SDR, SDRplay, Fobos або HackRF не знайдено. "
                        else "RTL-SDR, Fobos або HackRF не знайдено (збірка без SDRplay RSP). ") +
                            "Підключіть приймач через OTG-перехідник " +
                            "або USB-хаб із живленням і натисніть «Оновити».",
                        color = Muted,
                        fontSize = 11.sp,
                        lineHeight = 16.sp,
                    )
                } else {
                    devices.forEach { dev ->
                        val activeStream = streams.firstOrNull { it.deviceId == dev.deviceId }
                        Row(
                            Modifier
                                .fillMaxWidth()
                                .padding(vertical = 3.dp)
                                .clip(RoundedCornerShape(9.dp))
                                .background(PanelHi)
                                .clickable(enabled = !dev.granted) {
                                    onRequestPermission(dev.deviceId)
                                }
                                .padding(horizontal = 10.dp, vertical = 8.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                if (dev.granted) "✓" else "✗",
                                color = if (dev.granted) Accent else Danger,
                                fontWeight = FontWeight.Bold,
                                fontSize = 14.sp,
                                modifier = Modifier.width(22.dp),
                            )
                            Column(Modifier.weight(1f)) {
                                Text(
                                    dev.name,
                                    color = TextMain,
                                    fontSize = 11.sp,
                                    fontWeight = FontWeight.SemiBold,
                                    maxLines = 2,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                Text(
                                    when {
                                        activeStream != null ->
                                            "Активний · 127.0.0.1:${activeStream.port} (" +
                                                when (activeStream.transport) {
                                                    "jni" -> "JNI"
                                                    "sdrplay" -> "SDRplay bridge"
                                                    "fobos" -> "Fobos libusb"
                                                    "hackrf" -> "HackRF libusb"
                                                    else -> "rtl_tcp"
                                                } + ")"
                                        dev.granted -> "Дозвіл надано · готовий до запуску"
                                        else -> "Немає дозволу USB — натисніть, щоб дозволити"
                                    },
                                    color = if (activeStream != null) Accent else Muted,
                                    fontSize = 10.sp,
                                )
                            }
                        }
                    }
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
// Tab: Налаштування
// ---------------------------------------------------------------------------
@Composable
private fun SettingsTab(
    portText: String,
    backend: String,
    engine: String,
    running: Boolean,
    versionName: String,
    autostart: Boolean,
    usbAuto: Boolean,
    a11yEnabled: Boolean,
    restrictedOk: Boolean,
    bootLog: String,
    onPortChange: (String) -> Unit,
    onEngineChange: (String) -> Unit,
    onDemoChange: (Boolean) -> Unit,
    onAutostartChange: (Boolean) -> Unit,
    onUsbAutoChange: (Boolean) -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val port = portText.toIntOrNull() ?: 47391
    var mockFolder by remember { mutableStateOf("") }
    var mockStations by remember { mutableStateOf("4") }
    var mockModulation by remember { mutableStateOf("random") }
    var mockSnr by remember { mutableStateOf("22") }
    var mockSeed by remember { mutableStateOf("0") }
    var mockSubdirs by remember { mutableStateOf(true) }
    var mockStatus by remember { mutableStateOf("") }
    var mockBusy by remember { mutableStateOf(false) }
    var showFolderDialog by remember { mutableStateOf(false) }
    var pickerPath by remember { mutableStateOf("") }
    var storageGranted by remember {
        val permission = if (Build.VERSION.SDK_INT >= 33) {
            Manifest.permission.READ_MEDIA_AUDIO
        } else {
            Manifest.permission.READ_EXTERNAL_STORAGE
        }
        mutableStateOf(
            ContextCompat.checkSelfPermission(context, permission) ==
                PackageManager.PERMISSION_GRANTED
        )
    }
    val storagePermission = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        storageGranted = storageGranted || granted
    }
    fun openFolderPicker() {
        val current = mockFolder.trim()
        val root = Environment.getExternalStorageDirectory()?.absolutePath ?: "/storage/emulated/0"
        pickerPath = if (current.isNotEmpty() && File(current).isDirectory) current else root
        showFolderDialog = true
        if (!storageGranted) {
            val permission = if (Build.VERSION.SDK_INT >= 33) {
                Manifest.permission.READ_MEDIA_AUDIO
            } else {
                Manifest.permission.READ_EXTERNAL_STORAGE
            }
            storagePermission.launch(permission)
        }
    }

    fun applyMockResponse(resp: JSONObject?): Boolean {
        if (resp == null) {
            mockStatus = "Демо-сервер недоступний (запустіть сервер у демо-режимі)"
            return false
        }
        val settings = resp.optJSONObject("settings")
        if (settings != null) {
            mockFolder = settings.optString("folder", "")
            mockStations = settings.optInt("stations", 4).toString()
            mockModulation = settings.optString("modulation", "random")
            mockSnr = settings.optDouble("snr_db", 22.0)
                .let { if (it == it.toLong().toDouble()) it.toLong().toString() else String.format(Locale.US, "%.1f", it) }
            mockSeed = settings.optInt("seed", 0).toString()
            mockSubdirs = settings.optBoolean("subdirs", true)
        }
        val status = resp.optJSONObject("status")
        if (status != null) {
            val files = status.optInt("files", 0)
            val stations = status.optJSONArray("stations")?.length() ?: 0
            mockStatus = if (status.optBoolean("active", false)) {
                "Файлів: $files, станцій: $stations"
            } else {
                "Демо-сервер не активний"
            }
        } else if (!resp.optBoolean("ok", false)) {
            mockStatus = resp.optString("detail", "Помилка демо-сервера")
        }
        return resp.optBoolean("ok", false)
    }

    LaunchedEffect(running, portText, backend) {
        if (running && backend == UsbSdr.MODE_MOCK) {
            val resp = withContext(Dispatchers.IO) { fetchJson(port, "/api/mock/config") }
            applyMockResponse(resp)
        }
    }

    LazyVerticalGrid(
        columns = GridCells.Fixed(if (LocalConfiguration.current.screenWidthDp >= 700) 2 else 1),
        modifier = Modifier.fillMaxSize(),
        contentPadding = PaddingValues(bottom = 20.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
        horizontalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        item {
            SectionCard(title = "Сервер") {
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    CompactField(
                        value = portText,
                        onValueChange = onPortChange,
                        label = "Порт",
                        modifier = Modifier.width(120.dp),
                    )
                    Text(
                        "Адреса 0.0.0.0 · типово 47391. Новий порт застосовується після перезапуску сервера.",
                        color = Muted,
                        fontSize = 10.sp,
                        lineHeight = 14.sp,
                        modifier = Modifier.weight(1f),
                    )
                }
                ThinDivider()
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Text(
                            "Демо-режим (емулятор)",
                            color = TextMain,
                            fontSize = 13.sp,
                            fontWeight = FontWeight.SemiBold,
                        )
                        Text(
                            "Примусово працювати без реальних SDR",
                            color = Muted,
                            fontSize = 10.sp,
                        )
                    }
                    Switch(
                        checked = backend == UsbSdr.MODE_MOCK,
                        onCheckedChange = onDemoChange,
                    )
                }
                Spacer(Modifier.height(4.dp))
                Text(
                    (if (BuildConfig.SDRPLAY_SUPPORTED)
                        "Реальні RTL-SDR / SDRplay / Fobos / HackRF використовуються завжди, коли підключені. "
                    else
                        "Реальні RTL-SDR / Fobos / HackRF використовуються завжди, коли підключені " +
                            "(SDRplay RSP у цій збірці не підтримується). ") +
                        "Сервер більше не переходить у демо-режим сам: якщо USB не запустився, він покаже " +
                        "причину і чекатиме виправлення.",
                    color = Muted,
                    fontSize = 10.sp,
                    lineHeight = 14.sp,
                )
            }
        }

        item {
            SectionCard(title = "Ядро сервера") {
                ModeOption(
                    title = "Авто (рекомендовано)",
                    subtitle = "Rust для RTL-SDR, B200, Fobos, HackRF і демо; Python — для SDRplay RSP або якщо Rust-бінарник відсутній.",
                    selected = engine == "auto",
                    enabled = !running,
                    onClick = { onEngineChange("auto") },
                )
                Spacer(Modifier.height(6.dp))
                ModeOption(
                    title = "Rust (нативне ARM-ядро)",
                    subtitle = "Швидкий старт, RTL-SDR / B200 / Fobos / HackRF / демо. SDRplay RSP не обслуговує.",
                    selected = engine == "rust",
                    enabled = !running,
                    onClick = { onEngineChange("rust") },
                )
                Spacer(Modifier.height(6.dp))
                ModeOption(
                    title = "Python (Chaquopy + FastAPI)",
                    subtitle = "Повна сумісність, зокрема SDRplay RSP через glibc-місток.",
                    selected = engine == "python",
                    enabled = !running,
                    onClick = { onEngineChange("python") },
                )
                Spacer(Modifier.height(6.dp))
                Text(
                    if (running) "Зупиніть сервер, щоб змінити ядро."
                    else "Ядро застосовується під час наступного запуску сервера.",
                    color = Muted,
                    fontSize = 10.sp,
                )
            }
        }

        if (backend == UsbSdr.MODE_MOCK) {
            item {
                SectionCard(title = "Демо-режим (WAV)") {
                    Text(
                        "Сервер у демо-режимі може програвати WAV-файли як віртуальні станції. " +
                            "Порожня тека — вбудовані синтетичні тони. Шлях — тека на пристрої " +
                            "(наприклад /storage/emulated/0/Music/records).",
                        color = Muted,
                        fontSize = 10.sp,
                        lineHeight = 14.sp,
                    )
                    Spacer(Modifier.height(8.dp))
                    PathPickerField(
                        value = mockFolder,
                        label = "Тека WAV — торкніться, щоб вибрати",
                        enabled = !mockBusy,
                        onPick = { openFolderPicker() },
                    )
                    Spacer(Modifier.height(6.dp))
                    Row(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        CompactField(
                            value = mockStations,
                            onValueChange = { mockStations = it.filter { ch -> ch.isDigit() } },
                            label = "Станцій 1-12",
                            modifier = Modifier.weight(1f),
                            enabled = !mockBusy,
                        )
                        CompactField(
                            value = mockSnr,
                            onValueChange = { mockSnr = it },
                            label = "SNR дБ",
                            modifier = Modifier.weight(1f),
                            enabled = !mockBusy,
                        )
                        CompactField(
                            value = mockSeed,
                            onValueChange = { mockSeed = it.filter { ch -> ch.isDigit() } },
                            label = "Seed",
                            modifier = Modifier.weight(1f),
                            enabled = !mockBusy,
                        )
                    }
                    Spacer(Modifier.height(6.dp))
                    CompactField(
                        value = mockModulation,
                        onValueChange = { mockModulation = it },
                        label = "Модуляція: random / am / nfm / wfm / usb / lsb",
                        modifier = Modifier.fillMaxWidth(),
                        enabled = !mockBusy,
                    )
                    Spacer(Modifier.height(6.dp))
                    Row(
                        Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(Modifier.weight(1f)) {
                            Text("Підтеки", color = TextMain, fontSize = 13.sp)
                            Text("Шукати WAV також у підтеках", color = Muted, fontSize = 10.sp)
                        }
                        Switch(
                            checked = mockSubdirs,
                            onCheckedChange = { mockSubdirs = it },
                            enabled = !mockBusy,
                        )
                    }
                    Spacer(Modifier.height(8.dp))
                    Row(
                        Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        SecondaryButton(
                            text = "Зберегти",
                            enabled = !mockBusy && running,
                            onClick = {
                                mockBusy = true
                                scope.launch {
                                    val body = JSONObject()
                                        .put("folder", mockFolder.trim())
                                        .put("stations", mockStations.toDoubleOrNull() ?: 4.0)
                                        .put(
                                            "modulation",
                                            mockModulation.trim().lowercase(Locale.US),
                                        )
                                        .put(
                                            "snr_db",
                                            mockSnr.replace(',', '.').toDoubleOrNull() ?: 22.0,
                                        )
                                        .put("seed", mockSeed.toIntOrNull() ?: 0)
                                        .put("subdirs", mockSubdirs)
                                    val resp = withContext(Dispatchers.IO) {
                                        postJson(port, "/api/mock/config", body)
                                    }
                                    if (applyMockResponse(resp)) {
                                        mockStatus = "Збережено. $mockStatus"
                                    }
                                    mockBusy = false
                                }
                            },
                            modifier = Modifier.weight(1f),
                        )
                        SecondaryButton(
                            text = "Перемішати",
                            enabled = !mockBusy && running,
                            onClick = {
                                mockBusy = true
                                scope.launch {
                                    val resp = withContext(Dispatchers.IO) {
                                        postJson(port, "/api/mock/reshuffle", JSONObject())
                                    }
                                    applyMockResponse(resp)
                                    mockBusy = false
                                }
                            },
                            modifier = Modifier.weight(1f),
                        )
                    }
                    if (!running) {
                        Spacer(Modifier.height(4.dp))
                        Text(
                            "Запустіть сервер, щоб змінити налаштування демо-режиму.",
                            color = Muted,
                            fontSize = 10.sp,
                        )
                    }
                    if (mockStatus.isNotBlank()) {
                        Spacer(Modifier.height(4.dp))
                        Text(mockStatus, color = Accent, fontSize = 10.sp)
                    }
                }
            }
        }

        item {
            SectionCard(title = "Автозапуск при старті системи") {
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Text("Автозапуск", color = TextMain, fontSize = 13.sp)
                        Text(
                            "Піднімати USB і сервер після перезавантаження Android",
                            color = Muted,
                            fontSize = 10.sp,
                        )
                    }
                    Switch(checked = autostart, onCheckedChange = onAutostartChange)
                }
                Spacer(Modifier.height(8.dp))
                Text(
                    "Після перезавантаження Android скидає дозвіл USB; на заблокованому екрані " +
                        "сервер чекає розблокування, а потім сам підключає донгл і стартує.",
                    color = Muted,
                    fontSize = 10.sp,
                    lineHeight = 14.sp,
                )
                Spacer(Modifier.height(10.dp))
                Row(
                    Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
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
                Spacer(Modifier.height(8.dp))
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
                Spacer(Modifier.height(10.dp))
                Text(
                    "Останні події автозапуску",
                    color = Muted,
                    fontSize = 10.sp,
                    fontWeight = FontWeight.Bold,
                )
                Spacer(Modifier.height(4.dp))
                Text(
                    bootLog.ifBlank { "подій немає" },
                    color = Color(0xFFB8C7D6),
                    fontSize = 9.sp,
                    lineHeight = 13.sp,
                    fontFamily = FontFamily.Monospace,
                )
            }
        }

        item {
            SectionCard(title = "Автопідтвердження USB") {
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Text(
                            "Автопідтвердження USB",
                            color = TextMain,
                            fontSize = 13.sp,
                            fontWeight = FontWeight.SemiBold,
                        )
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
                                runCatching {
                                    context.startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
                                }
                            }
                        },
                    )
                }
                if (!a11yEnabled) {
                    Spacer(Modifier.height(8.dp))
                    SecondaryButton(
                        text = "Відкрити спеціальні можливості",
                        onClick = {
                            runCatching {
                                context.startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
                            }
                        },
                        modifier = Modifier.fillMaxWidth(),
                    )
                }
                Spacer(Modifier.height(6.dp))
                Text(
                    "Для Android 13+ спершу дозвольте обмежені налаштування для застосунку. " +
                        "Служба сама натискає системний діалог USB — зручно для автозапуску.",
                    color = Muted,
                    fontSize = 10.sp,
                    lineHeight = 14.sp,
                )
            }
        }

        item {
            SectionCard(title = "Про програму") {
                Text(
                    "SDR Scan Server" + if (versionName.isNotBlank()) " $versionName" else "",
                    color = TextMain,
                    fontSize = 13.sp,
                    fontWeight = FontWeight.SemiBold,
                )
                Spacer(Modifier.height(4.dp))
                Text(
                    "Android-сервер: нативне Rust-ядро (ARM/ARM64/x86_64) і Python-ядро (Chaquopy + FastAPI), " +
                        "librtlsdr, rtl_tcp, DSD-FME та UHD-місток для USRP B200. " +
                        "Налаштування зберігаються локально й застосовуються після перезапуску.",
                    color = Muted,
                    fontSize = 10.sp,
                    lineHeight = 14.sp,
                )
                Spacer(Modifier.height(4.dp))
                Text(
                    "SDRplay RSP: " +
                        if (BuildConfig.SDRPLAY_SUPPORTED) "підтримується (arm64-v8a / x86_64)"
                        else "не підтримується (збірка без SDRplay RSP: arm64-v8a / x86_64 / armeabi-v7a)",
                    color = if (BuildConfig.SDRPLAY_SUPPORTED) Accent else Warn,
                    fontSize = 10.sp,
                    fontWeight = FontWeight.SemiBold,
                )
                Spacer(Modifier.height(4.dp))
                Text(
                    "USRP B200 (UHD): " +
                        if (BuildConfig.SDRPLAY_SUPPORTED) "arm64-v8a"
                        else "arm64-v8a (UHD-місток); x86_64/armeabi-v7a — емулятор і USB-приймачі",
                    color = Muted,
                    fontSize = 10.sp,
                    fontWeight = FontWeight.SemiBold,
                )
            }
        }
    }

    if (showFolderDialog) {
        val folders = remember(pickerPath, storageGranted) { listSubdirectories(pickerPath) }
        AlertDialog(
            onDismissRequest = { showFolderDialog = false },
            title = { Text("Вибір теки WAV") },
            text = {
                Column(Modifier.fillMaxWidth()) {
                    Text(
                        pickerPath.ifBlank { "/" },
                        color = Accent,
                        fontSize = 12.sp,
                        fontFamily = FontFamily.Monospace,
                        modifier = Modifier.padding(bottom = 2.dp),
                    )
                    Text("Папок: ${folders.size}", color = Muted, fontSize = 10.sp)
                    Row(
                        Modifier.fillMaxWidth().padding(vertical = 6.dp),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        OutlinedButton(
                            onClick = {
                                val parent = File(pickerPath).parent
                                if (!parent.isNullOrBlank()) pickerPath = parent
                            },
                            contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
                        ) { Text("↑ Вгору", fontSize = 11.sp) }
                        OutlinedButton(
                            onClick = {
                                pickerPath = Environment.getExternalStorageDirectory()?.absolutePath ?: "/"
                            },
                            contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
                        ) { Text("/sdcard", fontSize = 11.sp) }
                        OutlinedButton(
                            onClick = { pickerPath = context.filesDir.absolutePath },
                            contentPadding = PaddingValues(horizontal = 8.dp, vertical = 4.dp),
                        ) { Text("Дані", fontSize = 11.sp) }
                    }
                    Column(
                        Modifier
                            .fillMaxWidth()
                            .heightIn(max = 320.dp)
                            .verticalScroll(rememberScrollState()),
                    ) {
                        folders.forEach { dir ->
                            Text(
                                "📁 ${dir.name}",
                                color = TextMain,
                                fontSize = 13.sp,
                                modifier = Modifier
                                    .fillMaxWidth()
                                    .clip(RoundedCornerShape(8.dp))
                                    .clickable { pickerPath = dir.absolutePath }
                                    .padding(horizontal = 8.dp, vertical = 10.dp),
                            )
                        }
                        if (folders.isEmpty()) {
                            Text(
                                "Підтек не знайдено (або немає дозволу на сховище)",
                                color = Muted,
                                fontSize = 11.sp,
                                modifier = Modifier.padding(8.dp),
                            )
                        }
                    }
                }
            },
            confirmButton = {
                Button(onClick = {
                    val chosen = pickerPath.ifBlank { "/" }
                    mockFolder = chosen
                    mockStatus = "Обрано теку: $chosen"
                    showFolderDialog = false
                }) { Text("Вибрати цю теку") }
            },
            dismissButton = {
                TextButton(onClick = { showFolderDialog = false }) { Text("Скасувати") }
            },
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
