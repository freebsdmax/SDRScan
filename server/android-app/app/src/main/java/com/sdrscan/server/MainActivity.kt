package com.sdrscan.server

import android.app.AppOpsManager
import android.Manifest
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Process
import android.provider.Settings
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.core.content.ContextCompat
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.net.Inet4Address
import java.net.NetworkInterface

private val Accent = Color(0xFF39D98A)
private val Danger = Color(0xFFFF5D5D)
private val Muted = Color(0xFF8B98A5)
private val Card = Color(0xFF141C26)
private val Console = Color(0xFF0E151D)

class MainActivity : ComponentActivity() {
    private val notifications =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        UsbSdr.init(this)

        if (Build.VERSION.SDK_INT >= 33) {
            notifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        }

        setContent {
            ServerTheme {
                AppScreen()
            }
        }
    }
}

@Composable
fun ServerTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = darkColorScheme(
            primary = Accent,
            onPrimary = Color(0xFF04110A),
            background = Color(0xFF0B1016),
            onBackground = Color(0xFFE6EDF3),
            surface = Card,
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
fun AppScreen() {
    var tab by remember { mutableStateOf(0) }

    Column(Modifier.fillMaxSize().padding(14.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("SDR", fontWeight = FontWeight.Bold, fontSize = 22.sp, color = Color(0xFFE6EDF3))
            Text("Scan", color = Accent, fontWeight = FontWeight.Bold, fontSize = 22.sp)
            Spacer(Modifier.width(8.dp))
            Text("SERVER", color = Muted, fontSize = 11.sp)
        }

        Row(
            Modifier.padding(top = 12.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            TabButton("Сервер", tab == 0) { tab = 0 }
            TabButton("USB / RTL-SDR", tab == 1) { tab = 1 }
        }

        Spacer(Modifier.height(12.dp))

        if (tab == 0) ServerTab() else UsbTab()
    }
}

@Composable
private fun TabButton(text: String, active: Boolean, onClick: () -> Unit) {
    Button(
        onClick = onClick,
        colors = ButtonDefaults.buttonColors(
            containerColor = if (active) Accent else Card,
            contentColor = if (active) Color(0xFF04110A) else Color(0xFFB8C7D6),
        ),
        contentPadding = PaddingValues(horizontal = 14.dp, vertical = 6.dp),
    ) {
        Text(text, fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
    }
}

private fun modeLabel(mode: String): String = when (mode) {
    UsbSdr.MODE_A -> "A: rtl_tcp (окремий процес на кожен донгл)"
    UsbSdr.MODE_B -> "B: JNI (librtlsdr; 1 донгл, 2+ — rtl_tcp)"
    else -> "емулятор (mock)"
}

// =============================================================== СЕРВЕР TAB

@Composable
fun ServerTab() {
    val context = LocalContext.current
    val running by ServerState.running.collectAsState()
    val usbActive by UsbSdr.active.collectAsState()
    val usbStatus by UsbSdr.status.collectAsState()

    val prefs = remember {
        context.getSharedPreferences("sdrscan", Context.MODE_PRIVATE)
    }
    var port by remember { mutableStateOf(ServerState.port.value.toString()) }
    var log by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var backend by remember { mutableStateOf(prefs.getString("backend", UsbSdr.MODE_MOCK) ?: UsbSdr.MODE_MOCK) }
    var autostart by remember { mutableStateOf(prefs.getBoolean("autostart", false)) }
    var bootLog by remember { mutableStateOf("") }
    val listState = rememberLazyListState()
    val scope = rememberCoroutineScope()
    val lan = remember { localIpv4() }

    LaunchedEffect(Unit) {
        while (true) {
            backend = prefs.getString("backend", UsbSdr.MODE_MOCK) ?: UsbSdr.MODE_MOCK
            withContext(Dispatchers.IO) { UsbSdr.tick() }
            bootLog = withContext(Dispatchers.IO) { readBootLog(context) }
            if (ServerState.running.value) {
                log = withContext(Dispatchers.IO) { ServerBridge.logText() }
            }
            delay(1000)
        }
    }

    LaunchedEffect(log) {
        val lines = log.trimEnd().lines()
        if (lines.isNotEmpty() && lines.first().isNotEmpty()) {
            delay(60)
            listState.scrollToItem(lines.size - 1)
        }
    }

    Column(Modifier.fillMaxSize()) {
        Text(
            if (running) "СЕРВЕР ПРАЦЮЄ" else "ЗУПИНЕНО",
            color = if (running) Accent else Danger,
            fontSize = 12.sp,
            fontWeight = FontWeight.SemiBold,
            modifier = Modifier
                .background(Color(0xFF1B2532), RoundedCornerShape(8.dp))
                .padding(horizontal = 10.dp, vertical = 4.dp),
        )

        Row(
            Modifier.padding(top = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            OutlinedTextField(
                value = port,
                onValueChange = { port = it },
                modifier = Modifier.width(110.dp),
                singleLine = true,
                label = { Text("порт") },
            )
            Button(
                enabled = !running && !busy,
                onClick = {
                    val value = port.toIntOrNull() ?: 47391
                    prefs.edit().putInt("port", value).apply()
                    busy = true
                    scope.launch {
                        val mode = prefs.getString("backend", UsbSdr.MODE_MOCK) ?: UsbSdr.MODE_MOCK
                        val rtlPort = prefs.getInt("rtlport", UsbSdr.DEFAULT_PORT)
                        var effective = "mock"
                        if (mode != UsbSdr.MODE_MOCK) {
                            val ok = UsbSdr.startStream(mode, rtlPort)
                            if (ok) {
                                effective = "rtltcp"
                            } else {
                                UsbSdr.appendLog("USB не запущено — сервер стартує в емуляторі")
                            }
                        }
                        ContextCompat.startForegroundService(
                            context,
                            Intent(context, ServerService::class.java)
                                .setAction(ServerService.ACTION_START)
                                .putExtra(ServerService.EXTRA_PORT, value)
                                .putExtra(ServerService.EXTRA_BACKEND, effective)
                                .putExtra(ServerService.EXTRA_RTL_PORT, rtlPort)
                        )
                        UsbSdr.appendLog(
                            "сервер: mode=$mode → backend=$effective (${UsbSdr.endpointSummary()})"
                        )
                        delay(1500)
                        busy = false
                    }
                },
            ) { Text(if (busy) "Запуск…" else "Запустити") }

            OutlinedButton(
                enabled = running || usbActive,
                onClick = {
                    context.startService(
                        Intent(context, ServerService::class.java)
                            .setAction(ServerService.ACTION_STOP)
                    )
                },
            ) { Text("Стоп") }
        }

        Text(
            "Джерело: ${modeLabel(backend)}",
            color = Muted,
            fontSize = 11.sp,
            modifier = Modifier.padding(top = 8.dp),
        )
        if (backend != UsbSdr.MODE_MOCK) {
            Text(
                usbStatus,
                color = if (usbActive) Accent else Danger,
                fontSize = 11.sp,
                fontFamily = FontFamily.Monospace,
                modifier = Modifier.padding(top = 2.dp),
            )
        }

        Row(
            Modifier.fillMaxWidth().padding(top = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f)) {
                Text("Автозапуск при старті системи", fontSize = 13.sp)
                Text(
                    "сервер піднімається після перезавантаження Android",
                    color = Muted,
                    fontSize = 10.sp,
                )
            }
            Switch(
                checked = autostart,
                onCheckedChange = {
                    autostart = it
                    prefs.edit().putBoolean("autostart", it).apply()
                },
            )
        }

        Row(
            Modifier.fillMaxWidth().padding(top = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            OutlinedButton(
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
                contentPadding = PaddingValues(horizontal = 4.dp, vertical = 6.dp),
            ) { Text("Дозволити фон", fontSize = 11.sp, maxLines = 1) }

            OutlinedButton(
                onClick = {
                    runCatching {
                        context.startActivity(
                            Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS)
                                .setData(Uri.parse("package:${context.packageName}"))
                        )
                    }
                },
                modifier = Modifier.weight(1f),
                contentPadding = PaddingValues(horizontal = 4.dp, vertical = 6.dp),
            ) { Text("Налаштування", fontSize = 11.sp, maxLines = 1) }

            OutlinedButton(
                onClick = {
                    context.sendBroadcast(
                        Intent(context, BootReceiver::class.java)
                            .setAction(BootReceiver.ACTION_SIMULATE_BOOT)
                    )
                },
                modifier = Modifier.weight(1f),
                contentPadding = PaddingValues(horizontal = 4.dp, vertical = 6.dp),
            ) { Text("Тест старту", fontSize = 11.sp, maxLines = 1) }
        }

        Text(
            "Автозапуск: останні події",
            color = Muted,
            fontSize = 10.sp,
            modifier = Modifier.padding(top = 6.dp),
        )
        Text(
            bootLog.ifBlank { "подій немає" },
            fontSize = 9.sp,
            fontFamily = FontFamily.Monospace,
            color = Color(0xFFB8C7D6),
            maxLines = 4,
        )

        Text("Адреси для клієнтів", color = Muted, fontSize = 11.sp, modifier = Modifier.padding(top = 10.dp))
        Text(
            "порт $port",
            fontSize = 12.sp,
            fontFamily = FontFamily.Monospace,
            color = Color(0xFFE6EDF3),
        )
        Text(
            "127.0.0.1",
            fontSize = 12.sp,
            fontFamily = FontFamily.Monospace,
            color = Color(0xFFE6EDF3),
        )
        if (lan != null) {
            Text(
                lan,
                fontSize = 12.sp,
                fontFamily = FontFamily.Monospace,
                color = Color(0xFFE6EDF3),
            )
        }
        Text(
            "у клієнті це окремі поля хоста й порту",
            color = Muted,
            fontSize = 10.sp,
            modifier = Modifier.padding(top = 2.dp),
        )

        Text("Журнал", color = Muted, fontSize = 11.sp, modifier = Modifier.padding(top = 10.dp, bottom = 4.dp))

        Box(
            Modifier
                .fillMaxWidth()
                .weight(1f)
                .background(Console, RoundedCornerShape(8.dp))
                .padding(8.dp)
        ) {
            if (log.isBlank()) {
                Text("натисніть «Запустити»", color = Muted, fontSize = 11.sp)
            } else {
                LazyColumn(state = listState) {
                    items(log.lines()) { line ->
                        Text(
                            line,
                            fontFamily = FontFamily.Monospace,
                            fontSize = 10.sp,
                            color = Color(0xFFB8C7D6),
                        )
                    }
                }
            }
        }

        Spacer(Modifier.height(6.dp))
    }
}

// ================================================================== USB TAB

@Composable
fun UsbTab() {
    val context = LocalContext.current
    val prefs = remember {
        context.getSharedPreferences("sdrscan", Context.MODE_PRIVATE)
    }
    val devices by UsbSdr.devices.collectAsState()
    val activeStreams by UsbSdr.streams.collectAsState()
    val statusText by UsbSdr.status.collectAsState()
    val usbLog by UsbSdr.log.collectAsState()
    val active by UsbSdr.active.collectAsState()

    var mode by remember { mutableStateOf(prefs.getString("backend", UsbSdr.MODE_MOCK) ?: UsbSdr.MODE_MOCK) }
    var rtlPort by remember { mutableStateOf(prefs.getInt("rtlport", UsbSdr.DEFAULT_PORT).toString()) }
    var busy by remember { mutableStateOf(false) }
    var details by remember { mutableStateOf("") }
    var usbAuto by remember { mutableStateOf(prefs.getBoolean("usb_auto", false)) }
    var a11yEnabled by remember { mutableStateOf(UsbPermissionService.isEnabled(context)) }
    var restrictedOk by remember { mutableStateOf(restrictedSettingsAllowed(context)) }
    val scope = rememberCoroutineScope()
    val logState = rememberLazyListState()

    LaunchedEffect(Unit) {
        while (true) {
            UsbSdr.refreshDevices()
            withContext(Dispatchers.IO) { UsbSdr.tick() }
            a11yEnabled = UsbPermissionService.isEnabled(context)
            restrictedOk = restrictedSettingsAllowed(context)
            usbAuto = prefs.getBoolean("usb_auto", false)
            delay(2000)
        }
    }

    LaunchedEffect(usbLog) {
        val lines = usbLog.trimEnd().lines()
        if (lines.isNotEmpty() && lines.first().isNotEmpty()) {
            delay(60)
            logState.scrollToItem(lines.size - 1)
        }
    }

    Column(Modifier.fillMaxSize().verticalScroll(rememberScrollState())) {
        Text(
            statusText,
            color = if (active) Accent else Danger,
            fontSize = 12.sp,
            fontWeight = FontWeight.SemiBold,
            modifier = Modifier
                .background(Color(0xFF1B2532), RoundedCornerShape(8.dp))
                .padding(horizontal = 10.dp, vertical = 4.dp),
        )
        if (activeStreams.isNotEmpty()) {
            Text(
                activeStreams.joinToString("\n") { stream ->
                    "${stream.name} → 127.0.0.1:${stream.port} " +
                        "(${if (stream.transport == "jni") "JNI" else "rtl_tcp"})"
                },
                color = Accent,
                fontSize = 10.sp,
                fontFamily = FontFamily.Monospace,
                modifier = Modifier.padding(top = 4.dp),
            )
        }

        Row(
            Modifier.padding(top = 10.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            OutlinedButton(onClick = { UsbSdr.refreshDevices() }) { Text("Оновити") }
            Button(
                enabled = !active && !busy && mode != UsbSdr.MODE_MOCK,
                onClick = {
                    val target = rtlPort.toIntOrNull() ?: UsbSdr.DEFAULT_PORT
                    prefs.edit().putInt("rtlport", target).apply()
                    busy = true
                    scope.launch {
                        val started = UsbSdr.startStream(mode, target)
                        details = if (started) {
                            "локальні rtl_tcp: ${UsbSdr.endpointSummary()} " +
                                "(донглів: ${UsbSdr.streams.value.size})"
                        } else {
                            UsbSdr.status.value.ifBlank { NativeUsb.lastError().ifBlank { "не вдалося запустити" } }
                        }
                        busy = false
                    }
                },
            ) { Text(if (busy) "Запуск…" else "Запустити USB") }
            OutlinedButton(
                enabled = active,
                onClick = { scope.launch(Dispatchers.IO) { UsbSdr.stopStream() } },
            ) { Text("Стоп") }
        }

        Row(
            Modifier.padding(top = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            OutlinedButton(enabled = !active, onClick = {
                scope.launch(Dispatchers.IO) {
                    val lib = runCatching { NativeUsb.selfTest() }
                        .getOrElse { "native: ${it.message}" }
                    val exe = java.io.File(context.applicationInfo.nativeLibraryDir, "libsdr_rtl_tcp.so")
                    val probeLog = java.io.File(context.filesDir, "rtl_tcp_probe.log")
                    val code = runCatching {
                        NativeUsb.execProbe(exe.absolutePath, probeLog.absolutePath)
                    }.getOrElse { -99 }
                    val text = "$lib · exec rc=$code · ${exe.length()} Б"
                    UsbSdr.appendLog("перевірка: $text")
                    withContext(Dispatchers.Main) { details = text }
                }
            }) { Text("Перевірка") }
            Text(
                "librtlsdr + запуск rtl_tcp (без донгла)",
                color = Muted,
                fontSize = 10.sp,
            )
        }

        Row(
            Modifier.padding(top = 6.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            OutlinedButton(enabled = !active, onClick = {
                val target = rtlPort.toIntOrNull() ?: UsbSdr.DEFAULT_PORT
                prefs.edit().putInt("rtlport", target).apply()
                scope.launch(Dispatchers.IO) {
                    val ok = UsbSdr.startFake(target)
                    val text = if (ok) {
                        "тестовий rtl_tcp: 127.0.0.1:$target"
                    } else {
                        "тест не запустився: ${NativeUsb.lastError()}"
                    }
                    withContext(Dispatchers.Main) { details = text }
                }
            }) { Text("Тест стріму") }
            Text(
                "синтетичний IQ (1 кГц FM) для перевірки всього ланцюжка",
                color = Muted,
                fontSize = 10.sp,
            )
        }

        Text(
            "Пристрої USB",
            color = Muted,
            fontSize = 11.sp,
            modifier = Modifier.padding(top = 12.dp, bottom = 4.dp),
        )
        Box(
            Modifier
                .fillMaxWidth()
                .heightIn(min = 52.dp, max = 132.dp)
                .background(Console, RoundedCornerShape(8.dp))
                .padding(8.dp)
        ) {
            if (devices.isEmpty()) {
                Text("нічого не підключено (потрібен OTG)", color = Muted, fontSize = 11.sp)
            } else {
                LazyColumn {
                    items(devices) { dev ->
                        Text(
                            "${if (dev.granted) "✓" else "✗"}  ${dev.name}",
                            fontFamily = FontFamily.Monospace,
                            fontSize = 11.sp,
                            color = if (dev.granted) Accent else Color(0xFFB8C7D6),
                            modifier = Modifier
                                .fillMaxWidth()
                                .clickable {
                                    scope.launch { UsbSdr.requestDevicePermission(dev.deviceId) }
                                }
                                .padding(vertical = 5.dp),
                        )
                    }
                }
            }
        }

        Text(
            "Якщо Android запитає дозвіл — увімкніть «Завжди дозволяти», щоб більше не питав.",
            color = Muted,
            fontSize = 10.sp,
            modifier = Modifier.padding(top = 6.dp),
        )

        Row(
            Modifier.fillMaxWidth().padding(top = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f)) {
                Text("Автопідтвердження USB", fontSize = 13.sp)
                Text(
                    when {
                        !restrictedOk -> "спочатку дозвольте «Обмежені налаштування»"
                        a11yEnabled -> "увімкнено — системний діалог підтверджується сам"
                        else -> "потрібен доступ «Спеціальні можливості»"
                    },
                    color = if (a11yEnabled && restrictedOk) Accent else if (!restrictedOk) Danger else Muted,
                    fontSize = 10.sp,
                )
            }
            Switch(
                checked = usbAuto,
                onCheckedChange = { on ->
                    usbAuto = on
                    prefs.edit().putBoolean("usb_auto", on).apply()
                    if (on && !restrictedSettingsAllowed(context)) {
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
                    } else if (on && !UsbPermissionService.isEnabled(context)) {
                        runCatching {
                            context.startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
                        }
                    }
                },
            )
        }

        Text(
            "Режим USB-стріму",
            color = Muted,
            fontSize = 11.sp,
            modifier = Modifier.padding(top = 12.dp, bottom = 4.dp),
        )
        Text(
            "Застосовується при наступному запуску сервера.",
            color = Muted,
            fontSize = 10.sp,
            modifier = Modifier.padding(bottom = 6.dp),
        )
        Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
            ModeRow("Емулятор (без донгла)", mode == UsbSdr.MODE_MOCK) {
                mode = UsbSdr.MODE_MOCK
                prefs.edit().putString("backend", mode).apply()
            }
            ModeRow("A — rtl_tcp окремим процесом", mode == UsbSdr.MODE_A) {
                mode = UsbSdr.MODE_A
                prefs.edit().putString("backend", mode).apply()
            }
            ModeRow("B — librtlsdr через JNI (у процесі; 1 донгл)", mode == UsbSdr.MODE_B) {
                mode = UsbSdr.MODE_B
                prefs.edit().putString("backend", mode).apply()
            }
        }
        Text(
            "Усі підключені RTL-SDR автоматично зшиваються в одну панораму. " +
                "З 2+ донглами режим B запускає окремі rtl_tcp процеси (як A), " +
                "бо JNI-стрім розрахований на один пристрій.",
            color = Muted,
            fontSize = 10.sp,
            modifier = Modifier.padding(top = 6.dp),
        )

        Row(
            Modifier.padding(top = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            OutlinedTextField(
                value = rtlPort,
                onValueChange = { rtlPort = it },
                modifier = Modifier.width(130.dp),
                singleLine = true,
                enabled = !active,
                label = { Text("rtl_tcp порт") },
            )
            Text(
                "Python-сервер підключається до 127.0.0.1:$rtlPort",
                color = Muted,
                fontSize = 10.sp,
            )
        }

        if (details.isNotBlank()) {
            Text(
                details,
                color = Muted,
                fontSize = 10.sp,
                fontFamily = FontFamily.Monospace,
                modifier = Modifier.padding(top = 8.dp),
            )
        }

        Text(
            "USB журнал",
            color = Muted,
            fontSize = 11.sp,
            modifier = Modifier.padding(top = 12.dp, bottom = 4.dp),
        )
        Box(
            Modifier
                .fillMaxWidth()
                .height(220.dp)
                .background(Console, RoundedCornerShape(8.dp))
                .padding(8.dp)
        ) {
            if (usbLog.isBlank()) {
                Text("тут з'являться події USB, rtl_tcp і помилки", color = Muted, fontSize = 11.sp)
            } else {
                LazyColumn(state = logState) {
                    items(usbLog.lines()) { line ->
                        Text(
                            line,
                            fontFamily = FontFamily.Monospace,
                            fontSize = 10.sp,
                            color = Color(0xFFB8C7D6),
                        )
                    }
                }
            }
        }

        Spacer(Modifier.height(10.dp))
    }
}

@Composable
private fun ModeRow(text: String, selected: Boolean, onClick: () -> Unit) {
    OutlinedButton(
        onClick = onClick,
        colors = ButtonDefaults.outlinedButtonColors(
            containerColor = if (selected) Color(0xFF1B2532) else Color.Transparent,
            contentColor = if (selected) Accent else Color(0xFFB8C7D6),
        ),
        modifier = Modifier.fillMaxWidth(),
        contentPadding = PaddingValues(horizontal = 12.dp, vertical = 8.dp),
    ) {
        Text(
            (if (selected) "●  " else "○  ") + text,
            fontSize = 12.sp,
            modifier = Modifier.fillMaxWidth(),
        )
    }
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
        val file = File(context.filesDir, "boot.log")
        if (!file.exists()) "" else file.readLines().takeLast(4).joinToString("\n")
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
