package com.sdrscan.client

import android.Manifest
import android.content.Context
import android.content.Intent
import android.media.MediaPlayer
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExposedDropdownMenuBox
import androidx.compose.material3.ExposedDropdownMenuDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Tab
import androidx.compose.material3.TabRow
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.util.Locale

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

    Column(Modifier.fillMaxSize().safeDrawingPadding().padding(horizontal = 10.dp, vertical = 6.dp)) {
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
            Button(onClick = {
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
            }) { Text(if (connected) "Off" else "On") }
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

        TabRow(selectedTabIndex = tab) {
            listOf("Сканер", "Профіль", "Записи").forEachIndexed { index, title ->
                Tab(
                    selected = tab == index,
                    onClick = { tab = index },
                    text = { Text(title) },
                )
            }
        }

        when (tab) {
            0 -> ScannerTab(status, signals)
            1 -> ProfileTab(profile)
            else -> RecordingsTab(signals, local)
        }
    }
}

/* ---------------------------------------------------------------------- */
/* Scanner                                                                */
/* ---------------------------------------------------------------------- */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ScannerTab(status: Status, signals: List<Recording>) {
    val context = LocalContext.current
    val live by SdrState.live.collectAsState()
    val manualRecord by SdrState.manualRecord.collectAsState()
    var tune by remember { mutableStateOf("145.500") }
    var mode by remember { mutableStateOf("nfm") }
    var stepKhz by remember { mutableStateOf("5.0") }
    var modeMenu by remember { mutableStateOf(false) }
    val modes = listOf("nfm", "wfm", "am", "usb", "lsb", "p25", "dmr", "nxdn", "nxdn96")

    fun sendTune(mhz: Double) {
        if (mhz < 0.1 || mhz > 2000.0) return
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
            "Сила сигналу: ${"%.1f".format(status.rssi)} dBFS    SNR ${"%.1f".format(status.snr)} дБ",
            fontSize = 13.sp,
            fontWeight = FontWeight.SemiBold,
            color = Color(0xFF39D98A),
            modifier = Modifier.padding(top = 6.dp),
        )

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
            freq = entry.freqMhz?.toString() ?: "",
            start = entry.startMhz?.toString() ?: "",
            end = entry.endMhz?.toString() ?: "",
            step = entry.stepKhz.toString(),
            mode = entry.mode,
            name = entry.name ?: "",
            enabled = entry.enabled,
        )
    }
}

@Composable
fun ProfileTab(profile: Profile) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val entries = remember { mutableStateListOf<UiEntry>() }
    var squelch by remember { mutableStateOf("6") }
    var minSignal by remember { mutableStateOf("400") }
    var hang by remember { mutableStateOf("1200") }

    LaunchedEffect(profile) {
        entries.clear()
        entries.addAll(profile.entries.map { UiEntry.from(it) })
        squelch = profile.squelchDb.toString()
        minSignal = profile.minSignalMs.toString()
        hang = profile.hangMs.toString()
    }

    Column(Modifier.fillMaxSize().padding(top = 8.dp)) {
        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            OutlinedButton(onClick = { entries.add(UiEntry(kind = "freq")) }) { Text("+ Частота") }
            OutlinedButton(onClick = {
                entries.add(UiEntry(kind = "range", start = "144", end = "146", step = "12.5"))
            }) { Text("+ Діапазон") }
        }

        LazyColumn(Modifier.weight(1f).padding(top = 6.dp)) {
            itemsIndexed(entries) { index, entry ->
                EntryRow(
                    entry = entry,
                    onChange = { entries[index] = it },
                    onDelete = { entries.removeAt(index) },
                )
            }
        }

        Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            ParamField("поріг, дБ", squelch, Modifier.weight(1f)) { squelch = it }
            ParamField("мін. сигнал", minSignal, Modifier.weight(1f)) { minSignal = it }
            ParamField("утримання", hang, Modifier.weight(1f)) { hang = it }
        }

        Button(
            onClick = {
                val built = Profile(
                    name = "default",
                    entries = entries.mapNotNull { it.toEntry() },
                    squelchDb = squelch.replace(',', '.').toDoubleOrNull() ?: 6.0,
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
            modifier = Modifier.fillMaxWidth().padding(top = 6.dp),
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
/* Recordings                                                             */
/* ---------------------------------------------------------------------- */
@Composable
fun RecordingsTab(signals: List<Recording>, local: List<LocalRecording>) {
    val context = LocalContext.current
    val prefs = remember {
        context.getSharedPreferences("sdrscan", android.content.Context.MODE_PRIVATE)
    }
    var deleteAfter by remember {
        mutableStateOf(prefs.getBoolean("delete_after_sync", false))
    }

    LaunchedEffect(Unit) {
        SdrService.send(context, SdrService.ACTION_REFRESH)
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

        LazyColumn(Modifier.weight(1f)) {
            item {
                Text("З сервера", color = Muted, fontSize = 12.sp, modifier = Modifier.padding(top = 10.dp))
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
