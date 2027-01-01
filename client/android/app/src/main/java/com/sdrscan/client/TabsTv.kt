// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import android.content.Context
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import java.util.Locale
import java.util.concurrent.TimeUnit
import kotlin.math.abs
import kotlin.math.roundToInt

private val TabPanel = Color(0xFF141C26)
private val TabLine = Color(0xFF2A3948)
private val TabText = Color(0xFFE6EDF3)
private val TabMuted = Color(0xFF8B98A5)

/* ====================================================================== */
/* Devices (Windows layout)                                               */
/* ====================================================================== */

@Composable
fun DevicesTab(status: Status) {
    if (LocalConfiguration.current.screenWidthDp >= 700) {
        TvDevicesTab(status)
    } else {
        DevicesPhoneTab(status)
    }
}

@Composable
private fun DevicesPhoneTab(status: Status) {
    val context = LocalContext.current
    val devices = status.devices
    val multi = devices.size > 1 || status.multi == true
    Column(Modifier.fillMaxSize().padding(top = 8.dp)) {
        Text(
            "Пристрої та розподіл роботи",
            fontSize = 15.sp,
            fontWeight = FontWeight.SemiBold,
            color = TabText,
        )
        Text(
            "Роль визначає, чим займається приймач: «Спектр» тримає панораму й ручне " +
                "прослуховування, «Сканер» ходить по частотах профілю та записує сигнали, " +
                "«UVD-декодер» приймає 740 МГц для однойменної вкладки (без вибраного сканера декодер не працює). " +
                "Смуга (Fs) задається окремо для кожного приймача.",
            fontSize = 11.sp,
            color = TabMuted,
            modifier = Modifier.padding(top = 4.dp, bottom = 6.dp),
        )
        if (devices.isEmpty()) {
            Text("Немає підключених пристроїв.", color = TabMuted, fontSize = 12.sp)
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

@Composable
private fun TvDevicesTab(status: Status) {
    val context = LocalContext.current
    val devices = status.devices
    val connectedCount = devices.count { it.connected }
    Column(Modifier.fillMaxSize().padding(top = 4.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Column(
            Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(10.dp))
                .background(TabPanel)
                .padding(horizontal = 12.dp, vertical = 8.dp),
        ) {
            Text(
                "Пристрої та розподіл роботи",
                fontSize = 14.sp,
                fontWeight = FontWeight.SemiBold,
                color = TabText,
            )
            Text(
                "$connectedCount з ${devices.size} підключено · " +
                    (if (devices.size > 1) "мульти-SDR: ролі та смуга налаштовуються окремо для кожного приймача."
                    else "один приймач: можна призначити роль «UVD-декодер (740 МГц)» або користуватись як універсальним."),
                color = TabMuted,
                fontSize = 9.sp,
                modifier = Modifier.padding(top = 2.dp),
            )
            Text(
                "Роль визначає, чим займається приймач: «Спектр» — панорама й ручне прослуховування, " +
                    "«Сканер» — частоти профілю та запис, «Універсальний» — усе разом. " +
                    "«UVD-декодер» приймає 740 МГц для окремої вкладки UVD (без вибраного сканера декодер не працює). " +
                    "Смуга (Fs) задається окремо для кожного приймача.",
                color = TabMuted,
                fontSize = 9.sp,
            )
        }
        LazyColumn(
            Modifier.fillMaxSize(),
            verticalArrangement = Arrangement.spacedBy(6.dp),
            contentPadding = PaddingValues(bottom = 10.dp),
        ) {
            items(devices, key = { it.id.ifBlank { it.name } }) { dev ->
                TvDeviceCard(dev, context)
            }
            if (devices.isEmpty()) item {
                Column(
                    Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(TabPanel).padding(12.dp),
                ) {
                    Text("Пристрої не знайдені. Підключіть SDR до сервера.", color = TabMuted, fontSize = 11.sp)
                }
            }
        }
    }
}

@Composable
private fun DevCell(label: String, width: Dp = 132.dp, content: @Composable () -> Unit) {
    Column(Modifier.width(width)) {
        Text(label, color = TabMuted, fontSize = 8.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
        content()
    }
}

@Composable
private fun SmallCheck(label: String, checked: Boolean, enabled: Boolean, onChange: (Boolean) -> Unit) {
    Row(
        Modifier.fillMaxWidth().height(28.dp).clickable(enabled = enabled) { onChange(!checked) },
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Checkbox(checked = checked, onCheckedChange = onChange, enabled = enabled, modifier = Modifier.size(24.dp))
        Text(label, color = TabText, fontSize = 9.sp, maxLines = 1)
    }
}

@Composable
private fun LnaControl(dev: SdrDeviceInfo, context: Context) {
    val values = dev.lnaChoices
    if (values.isEmpty()) return
    val initial = dev.lnaDb ?: 0.0
    var lna by remember(dev.id, dev.lnaDb) {
        mutableStateOf(values.minByOrNull { abs(it - initial) } ?: values.first())
    }
    val isUhd = dev.driver.lowercase(Locale.US) in listOf("b200", "uhd")
    DevCell(if (isUhd) "Підсилення RX" else "LNA") {
        TvMenuButton(
            String.format(Locale.US, "%.1f дБ", lna),
            values.map { v -> v.toString() to String.format(Locale.US, "%.1f дБ", v) },
            onSelect = { raw ->
                raw.toDoubleOrNull()?.let { v ->
                    lna = v
                    sendDeviceFields(context, dev.id, JSONObject().put("lna_gain", v))
                }
            },
            modifier = Modifier.fillMaxWidth(),
        )
    }
}

@Composable
private fun VgaControl(dev: SdrDeviceInfo, context: Context) {
    if (!dev.vgaSupported) return
    val step = if (dev.vgaStep > 0.0) dev.vgaStep else 2.0
    val values = buildList {
        var v = dev.vgaMin
        var guard = 0
        while (v <= dev.vgaMax + 1e-6 && guard < 200) {
            add((v * 10.0).roundToInt() / 10.0)
            v += step
            guard++
        }
    }
    if (values.isEmpty()) return
    val initial = dev.vgaDb ?: 0.0
    var vga by remember(dev.id, dev.vgaDb) {
        mutableStateOf(values.minByOrNull { abs(it - initial) } ?: values.first())
    }
    DevCell("VGA") {
        TvMenuButton(
            String.format(Locale.US, "%.1f дБ", vga),
            values.map { v -> v.toString() to String.format(Locale.US, "VGA %.1f дБ", v) },
            onSelect = { raw ->
                raw.toDoubleOrNull()?.let { v ->
                    vga = v
                    sendDeviceFields(context, dev.id, JSONObject().put("vga_gain", v))
                }
            },
            modifier = Modifier.fillMaxWidth(),
        )
    }
}

private fun tvDeviceRateChoices(dev: SdrDeviceInfo): List<Int> {
    val explicit = dev.rateChoices.filter { it > 0 }.distinct().sorted()
    if (explicit.isNotEmpty()) return explicit
    val maxRate = maxOf(dev.maxSampleRate, dev.sampleRate, dev.desiredRate, 240_000)
    val generated = buildSpanRateItems(maxRate, dev.driver).map { it.hz }.toMutableList()
    if (dev.desiredRate > 0 && dev.desiredRate !in generated) generated.add(dev.desiredRate)
    if (dev.sampleRate > 0 && dev.sampleRate !in generated) generated.add(dev.sampleRate)
    return generated.distinct().sorted()
}

@Composable
private fun TvDeviceCard(dev: SdrDeviceInfo, context: Context) {
    var role by remember(dev.id, dev.workRole) { mutableStateOf(dev.workRole.ifBlank { "both" }) }
    var rate by remember(dev.id, dev.desiredRate) {
        mutableStateOf(if (dev.desiredRate > 0) dev.desiredRate else dev.sampleRate)
    }
    val roleOptions = listOf("both", "spectrum", "scan", "uvd")
    val rates = tvDeviceRateChoices(dev)

    Column(
        Modifier
            .fillMaxWidth()
            .clip(RoundedCornerShape(10.dp))
            .background(TabPanel)
            .padding(horizontal = 12.dp, vertical = 8.dp),
        verticalArrangement = Arrangement.spacedBy(5.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Column(Modifier.weight(1f)) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text(
                        dev.name.ifBlank { dev.id },
                        fontWeight = FontWeight.SemiBold,
                        fontSize = 13.sp,
                        color = TabText,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Text(
                        listOf(dev.driver, dev.id, dev.tuner).filter { it.isNotBlank() && it != dev.driver }.joinToString(" · "),
                        color = TabMuted,
                        fontSize = 9.sp,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                Text(
                    deviceActivityLabel(dev),
                    color = if (dev.connected) Accent else TabMuted,
                    fontSize = 10.sp,
                    modifier = Modifier.padding(top = 1.dp),
                )
                val summary = mutableListOf<String>()
                if (dev.centerHz > 0) summary.add(String.format(Locale.US, "центр %.4f МГц", dev.centerHz / 1e6))
                val span = if (dev.spanHz > 0) dev.spanHz else dev.desiredRate.toDouble()
                if (span > 0) summary.add(String.format(Locale.US, "смуга %.3f МГц", span / 1e6))
                dev.lnaDb?.let { summary.add(String.format(Locale.US, "підсилення %.1f дБ", it)) }
                dev.vgaDb?.let { summary.add(String.format(Locale.US, "VGA %.1f дБ", it)) }
                if (dev.ampSupported) summary.add(if (dev.amp) "AMP увімк." else "AMP вимк.")
                if (dev.antennaSupported && dev.antenna.isNotBlank()) summary.add("антена ${dev.antenna}")
                if (dev.numRecvFramesSupported) summary.add(dev.numRecvFrames?.let { "буфери $it" } ?: "буфери Авто")
                if (dev.recvFrameSizeSupported) summary.add(dev.recvFrameSize?.let { "кадр $it Б" } ?: "кадр Авто")
                if (dev.masterClockRateSupported) {
                    summary.add(dev.masterClockRate?.let { String.format(Locale.US, "MCLK %.3f МГц", it / 1e6) } ?: "MCLK Авто")
                }
                if (dev.biasTeeSupported) summary.add(if (dev.biasTee) "Bias tee увімк." else "Bias tee вимк.")
                if (dev.basebandFilterSupported) {
                    summary.add(dev.basebandFilterHz?.let { String.format(Locale.US, "фільтр %.2f МГц", it / 1e6) } ?: "фільтр Авто")
                }
                if (dev.offsetTuningSupported) summary.add(if (dev.offsetTuning) "offset tuning увімк." else "offset tuning вимк.")
                if (dev.digitalAgcSupported) summary.add(if (dev.digitalAgc) "цифровий AGC увімк." else "цифровий AGC вимк.")
                if (summary.isNotEmpty()) {
                    Text(summary.joinToString(" · "), color = TabMuted, fontSize = 9.sp, maxLines = 2, overflow = TextOverflow.Ellipsis)
                }
            }
            DevCell("Роль у мульти-SDR", 190.dp) {
                TvMenuButton(
                    deviceRoleLabel(role),
                    roleOptions.map { it to deviceRoleLabel(it) },
                    onSelect = { option ->
                        role = option
                        SdrService.send(context, SdrService.ACTION_DEVICE_CONFIG) {
                            putExtra(SdrService.EXTRA_ID, dev.id)
                            putExtra(SdrService.EXTRA_MODE, option)
                        }
                    },
                    modifier = Modifier.fillMaxWidth(),
                    enabled = dev.connected,
                )
            }
            DevCell("Смуга (Fs), MS/s", 116.dp) {
                if (rates.size > 1 && role != "uvd") {
                    TvMenuButton(
                        String.format(Locale.US, "%.3f", rate / 1e6),
                        rates.map { r -> r.toString() to String.format(Locale.US, "%.3f", r / 1e6) },
                        onSelect = { raw ->
                            raw.toIntOrNull()?.let { option ->
                                rate = option
                                SdrService.send(context, SdrService.ACTION_DEVICE_CONFIG) {
                                    putExtra(SdrService.EXTRA_ID, dev.id)
                                    putExtra(SdrService.EXTRA_HZ, option)
                                }
                            }
                        },
                        modifier = Modifier.fillMaxWidth(),
                        enabled = dev.connected,
                    )
                } else {
                    Text(
                        String.format(Locale.US, "%.3f MS/s", rate / 1e6),
                        color = TabText,
                        fontSize = 10.sp,
                        modifier = Modifier.padding(top = 7.dp),
                    )
                }
            }
        }

        if (dev.connected) {
            Row(
                Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalAlignment = Alignment.Bottom,
            ) {
                LnaControl(dev, context)
                VgaControl(dev, context)
                if (dev.ampSupported) {
                    var amp by remember(dev.id, dev.amp) { mutableStateOf(dev.amp) }
                    DevCell("Підсилювач", 150.dp) {
                        SmallCheck("AMP (+14 дБ)", amp, dev.connected) { checked ->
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
                    DevCell("Антена") {
                        TvMenuButton(
                            antenna,
                            names.map { it to it },
                            onSelect = { value ->
                                antenna = value
                                sendDeviceFields(context, dev.id, JSONObject().put("antenna", value))
                            },
                            modifier = Modifier.fillMaxWidth(),
                            enabled = dev.connected,
                        )
                    }
                }
                if (dev.wireFormatSupported) {
                    val wires = dev.wireFormatOptions.ifEmpty { listOf("sc16", "sc12", "sc8") }.map { it.lowercase(Locale.US) }
                    var wire by remember(dev.id, dev.wireFormat) { mutableStateOf(dev.wireFormat.lowercase(Locale.US)) }
                    val labels = mapOf("sc16" to "sc16 (16 біт)", "sc12" to "sc12 (12 біт)", "sc8" to "sc8 (8 біт)")
                    DevCell("Формат IQ (USB)", 150.dp) {
                        TvMenuButton(
                            labels[wire] ?: wire,
                            wires.map { it to (labels[it] ?: it) },
                            onSelect = { value ->
                                wire = value
                                sendDeviceFields(context, dev.id, JSONObject().put("wire_format", value))
                            },
                            modifier = Modifier.fillMaxWidth(),
                            enabled = dev.connected,
                        )
                    }
                }
                if (dev.ppmSupported) {
                    var ppmText by remember(dev.id, dev.ppm) { mutableStateOf(String.format(Locale.US, "%.0f", dev.ppm)) }
                    DevCell("PPM-корекція", 142.dp) {
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(3.dp)) {
                            CompactField(ppmText, { ppmText = it }, Modifier.weight(1f), fontSize = 10)
                            TvButton("OK", {
                                val value = ppmText.trim().replace(',', '.').toDoubleOrNull()?.roundToInt()
                                if (value != null && value in -1000..1000) {
                                    sendDeviceFields(context, dev.id, JSONObject().put("ppm", value))
                                }
                            }, Modifier.width(34.dp), fontSize = 9)
                        }
                    }
                }
                if (dev.offsetTuningSupported) {
                    var offsetTuning by remember(dev.id, dev.offsetTuning) { mutableStateOf(dev.offsetTuning) }
                    DevCell("Налаштування R820T", 120.dp) {
                        SmallCheck("Зсув увімк.", offsetTuning, dev.connected) { checked ->
                            offsetTuning = checked
                            sendDeviceFields(context, dev.id, JSONObject().put("offset_tuning", checked))
                        }
                    }
                }
                if (dev.directSamplingSupported) {
                    var direct by remember(dev.id, dev.directSampling) { mutableStateOf(dev.directSampling) }
                    val labels = mapOf(0 to "Вимк", 1 to "I", 2 to "Q (HF)")
                    DevCell("Direct sampling") {
                        TvMenuButton(
                            labels[direct] ?: "Вимк",
                            listOf("0" to "Вимк", "1" to "I", "2" to "Q (HF)"),
                            onSelect = { raw ->
                                raw.toIntOrNull()?.let { value ->
                                    direct = value
                                    sendDeviceFields(context, dev.id, JSONObject().put("direct_sampling", value))
                                }
                            },
                            modifier = Modifier.fillMaxWidth(),
                            enabled = dev.connected,
                        )
                    }
                }
                if (dev.digitalAgcSupported) {
                    var agc by remember(dev.id, dev.digitalAgc) { mutableStateOf(dev.digitalAgc) }
                    DevCell("Цифровий AGC", 110.dp) {
                        SmallCheck("AGC увімк.", agc, dev.connected) { checked ->
                            agc = checked
                            sendDeviceFields(context, dev.id, JSONObject().put("digital_agc", checked))
                        }
                    }
                }
            }

            val hasAdvanced = dev.basebandFilterSupported || dev.biasTeeSupported ||
                dev.numRecvFramesSupported || dev.recvFrameSizeSupported ||
                dev.masterClockRateSupported || dev.clockSourceSupported || dev.timeSourceSupported
            if (hasAdvanced) {
                Row(
                    Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalAlignment = Alignment.Bottom,
                ) {
                    if (dev.basebandFilterSupported) {
                        var filterHz by remember(dev.id, dev.basebandFilterHz) { mutableStateOf(dev.basebandFilterHz) }
                        val options = mutableListOf("" to "Авто")
                        dev.basebandFilterChoices.forEach { hz ->
                            options.add(String.format(Locale.US, "%.6f", hz) to String.format(Locale.US, "%.2f МГц", hz / 1e6))
                        }
                        DevCell("Апаратний фільтр", 130.dp) {
                            TvMenuButton(
                                filterHz?.let { String.format(Locale.US, "%.2f МГц", it / 1e6) } ?: "Авто",
                                options,
                                onSelect = { raw ->
                                    val hz = raw.toDoubleOrNull()
                                    filterHz = hz
                                    val payload = JSONObject()
                                    payload.put("baseband_filter_hz", if (hz == null) JSONObject.NULL else hz.toLong())
                                    sendDeviceFields(context, dev.id, payload)
                                },
                                modifier = Modifier.fillMaxWidth(),
                                enabled = dev.connected,
                            )
                        }
                    }
                    if (dev.biasTeeSupported) {
                        var bias by remember(dev.id, dev.biasTee) { mutableStateOf(dev.biasTee) }
                        DevCell("Живлення антени", 130.dp) {
                            SmallCheck("Bias tee 3.3 В", bias, dev.connected) { checked ->
                                bias = checked
                                sendDeviceFields(context, dev.id, JSONObject().put("bias_tee", checked))
                            }
                        }
                    }
                    if (dev.numRecvFramesSupported) {
                        val frames = dev.numRecvFramesOptions.ifEmpty { listOf(16, 32, 64, 128, 256, 512, 1024) }
                        var framesValue by remember(dev.id, dev.numRecvFrames) { mutableStateOf(dev.numRecvFrames) }
                        val options = mutableListOf("" to "Авто")
                        frames.forEach { options.add(it.toString() to it.toString()) }
                        DevCell("USB-буфери, кадрів", 120.dp) {
                            TvMenuButton(
                                framesValue?.toString() ?: "Авто",
                                options,
                                onSelect = { raw ->
                                    val value = raw.toIntOrNull()
                                    framesValue = value
                                    val payload = JSONObject()
                                    payload.put("num_recv_frames", if (value == null) JSONObject.NULL else value)
                                    sendDeviceFields(context, dev.id, payload)
                                },
                                modifier = Modifier.fillMaxWidth(),
                                enabled = dev.connected,
                            )
                        }
                    }
                    if (dev.recvFrameSizeSupported) {
                        val sizes = dev.recvFrameSizeOptions.ifEmpty { listOf(8176, 16360) }
                        var sizeValue by remember(dev.id, dev.recvFrameSize) { mutableStateOf(dev.recvFrameSize) }
                        val options = mutableListOf("" to "Авто")
                        sizes.forEach { options.add(it.toString() to "$it Б") }
                        DevCell("USB-буфер, байт", 120.dp) {
                            TvMenuButton(
                                sizeValue?.let { "$it Б" } ?: "Авто",
                                options,
                                onSelect = { raw ->
                                    val value = raw.toIntOrNull()
                                    sizeValue = value
                                    val payload = JSONObject()
                                    payload.put("recv_frame_size", if (value == null) JSONObject.NULL else value)
                                    sendDeviceFields(context, dev.id, payload)
                                },
                                modifier = Modifier.fillMaxWidth(),
                                enabled = dev.connected,
                            )
                        }
                    }
                    if (dev.masterClockRateSupported) {
                        val clocks = dev.masterClockRateChoices.toMutableList()
                        dev.masterClockRate?.let { if (it > 0L && it !in clocks) clocks.add(it) }
                        clocks.sort()
                        var mclk by remember(dev.id, dev.masterClockRate) { mutableStateOf(dev.masterClockRate) }
                        val options = mutableListOf("" to "Авто")
                        clocks.forEach { hz -> options.add(hz.toString() to String.format(Locale.US, "%.3g МГц", hz / 1e6)) }
                        DevCell("Master clock", 120.dp) {
                            TvMenuButton(
                                mclk?.let { String.format(Locale.US, "%.3g МГц", it / 1e6) } ?: "Авто",
                                options,
                                onSelect = { raw ->
                                    val value = raw.toLongOrNull()
                                    mclk = value
                                    val payload = JSONObject()
                                    payload.put("master_clock_rate", if (value == null) JSONObject.NULL else value)
                                    sendDeviceFields(context, dev.id, payload)
                                },
                                modifier = Modifier.fillMaxWidth(),
                                enabled = dev.connected,
                            )
                        }
                    }
                    if (dev.clockSourceSupported) {
                        val optionsList = dev.clockSourceOptions.ifEmpty { listOf("internal", "external") }
                        var clockSource by remember(dev.id, dev.clockSource) {
                            mutableStateOf(dev.clockSource.ifBlank { "internal" })
                        }
                        DevCell("Джерело такту (REF)", 130.dp) {
                            TvMenuButton(
                                clockSource,
                                optionsList.map { it to it },
                                onSelect = { value ->
                                    clockSource = value
                                    sendDeviceFields(context, dev.id, JSONObject().put("clock_source", value))
                                },
                                modifier = Modifier.fillMaxWidth(),
                                enabled = dev.connected,
                            )
                        }
                    }
                    if (dev.timeSourceSupported) {
                        val optionsList = dev.timeSourceOptions.ifEmpty { listOf("internal", "external") }
                        var timeSource by remember(dev.id, dev.timeSource) {
                            mutableStateOf(dev.timeSource.ifBlank { "internal" })
                        }
                        DevCell("Джерело часу (PPS)", 130.dp) {
                            TvMenuButton(
                                timeSource,
                                optionsList.map { it to it },
                                onSelect = { value ->
                                    timeSource = value
                                    sendDeviceFields(context, dev.id, JSONObject().put("time_source", value))
                                },
                                modifier = Modifier.fillMaxWidth(),
                                enabled = dev.connected,
                            )
                        }
                    }
                }
            }
        }
    }
}

/* ====================================================================== */
/* UVD decoder                                                            */
/* ====================================================================== */

@Composable
fun UvdTab(status: Status) {
    if (LocalConfiguration.current.screenWidthDp >= 700) {
        TvUvdTab(status)
    } else {
        UvdPhoneTab(status)
    }
}

@Composable
private fun TvUvdTab(status: Status) {
    val liveUvd by SdrState.uvd.collectAsState()
    val uvd = liveUvd ?: status.uvd
    val statusText = when {
        uvd == null -> "UVD-декодер: немає даних від сервера — підключіться до сервера."
        !uvd.selected -> "Сканер не вибраний. Декодер не працює. Виберіть роль «UVD-декодер (740 МГц)» для потрібного SDR у вкладці «Пристрої»."
        else -> {
            val name = uvd.scannerName.ifBlank { uvd.scannerId.ifBlank { "—" } }
            val rate = if (uvd.sampleRate > 0) String.format(Locale.US, "%.0f MS/s", uvd.sampleRate / 1e6) else "—"
            String.format(
                Locale.US,
                "Приймач: %s · %.4f МГц · %s · %s · повідомлень: %d",
                name, uvd.freqHz / 1e6, rate, uvd.status.ifBlank { "—" }, uvd.messagesTotal,
            )
        }
    }
    Column(Modifier.fillMaxSize().padding(top = 4.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Column(
            Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(TabPanel)
                .padding(horizontal = 12.dp, vertical = 8.dp),
        ) {
            Text("UVD-декодер · 740 МГц", fontSize = 14.sp, fontWeight = FontWeight.SemiBold, color = TabText)
            Text(
                statusText,
                fontSize = 10.sp,
                color = if (uvd?.running == true) Accent else TabMuted,
                modifier = Modifier.padding(top = 2.dp),
            )
            Text(
                "Щоб увімкнути декодер, відкрийте вкладку «Пристрої» і виберіть для потрібного SDR роль «UVD-декодер (740 МГц)».\n" +
                    "Без вибраного сканера декодер не працює. Приймач автоматично настроюється на 740 МГц " +
                    "(2 MS/s; для Fobos — 8 MS/s із програмною децимацією).",
                fontSize = 9.sp,
                color = TabMuted,
                modifier = Modifier.padding(top = 2.dp),
            )
        }
        Column(
            Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(TabPanel).padding(horizontal = 10.dp, vertical = 6.dp),
        ) {
            Row(Modifier.fillMaxWidth().padding(bottom = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                Text("ЧАС", color = TabMuted, fontSize = 9.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.width(92.dp))
                Text("ТИП", color = TabMuted, fontSize = 9.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.width(74.dp))
                Text("ДАНІ", color = TabMuted, fontSize = 9.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
                Text("СИРИЙ КОД", color = TabMuted, fontSize = 9.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.width(300.dp))
            }
            Box(Modifier.fillMaxWidth().height(1.dp).background(TabLine))
            val data = uvd
            if (data != null && data.selected && data.messages.isNotEmpty()) {
                LazyColumn(Modifier.fillMaxSize(), contentPadding = PaddingValues(top = 2.dp, bottom = 8.dp)) {
                    items(data.messages.asReversed(), key = { it.id }) { msg ->
                        Row(
                            Modifier.fillMaxWidth().padding(vertical = 2.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(msg.time, color = TabMuted, fontSize = 9.sp, maxLines = 1, modifier = Modifier.width(92.dp))
                            Text(
                                msg.type,
                                color = Accent,
                                fontSize = 9.sp,
                                fontWeight = FontWeight.SemiBold,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.width(74.dp),
                            )
                            Text(
                                msg.details.ifBlank { "—" },
                                color = TabText,
                                fontSize = 9.sp,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f).padding(end = 6.dp),
                            )
                            Text(
                                msg.raw,
                                color = TabMuted,
                                fontSize = 9.sp,
                                fontFamily = FontFamily.Monospace,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.width(300.dp),
                            )
                        }
                    }
                }
            } else {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.TopCenter) {
                    Text(
                        if (data?.selected == true) "Повідомлень поки немає — очікування посилок на 740 МГц."
                        else "Декодер не активний.",
                        color = TabMuted,
                        fontSize = 10.sp,
                        modifier = Modifier.padding(top = 18.dp),
                    )
                }
            }
        }
    }
}

/* ====================================================================== */
/* Analysis entry                                                         */
/* ====================================================================== */

@Composable
fun AnalysisScreen(signals: List<Recording>, local: List<LocalRecording>) {
    if (LocalConfiguration.current.screenWidthDp >= 700) {
        TvAnalysisTab(signals, local)
    } else {
        AnalysisTab(signals, local)
    }
}

/* ====================================================================== */
/* Server (agent) tab                                                     */
/* ====================================================================== */

private val AgentHttpClient: OkHttpClient = OkHttpClient.Builder()
    .connectTimeout(2, TimeUnit.SECONDS)
    .readTimeout(4, TimeUnit.SECONDS)
    .writeTimeout(3, TimeUnit.SECONDS)
    .build()

internal val SharedHttp: OkHttpClient = OkHttpClient.Builder()
    .connectTimeout(2, TimeUnit.SECONDS)
    .readTimeout(3, TimeUnit.SECONDS)
    .build()

internal fun httpGetJsonObject(url: String): JSONObject {
    val req = Request.Builder().url(url).get().build()
    SharedHttp.newCall(req).execute().use { resp ->
        val body = resp.body?.string().orEmpty()
        if (!resp.isSuccessful) throw IllegalStateException("HTTP ${resp.code}: ${body.take(160)}")
        return JSONObject(body)
    }
}

@Composable
fun SysMonitorButton(connected: Boolean, baseUrl: String, onClick: () -> Unit) {
    var snap by remember { mutableStateOf<JSONObject?>(null) }
    LaunchedEffect(connected, baseUrl) {
        if (!connected || baseUrl.isBlank()) {
            snap = null
            return@LaunchedEffect
        }
        while (true) {
            try {
                snap = withContext(Dispatchers.IO) {
                    httpGetJsonObject("${baseUrl.trimEnd('/')}/api/system")
                }
            } catch (_: Exception) {
            }
            delay(2000)
        }
    }
    val cpu = snap?.optDouble("cpu_percent", Double.NaN)
    val ram = snap?.optDouble("mem_percent", Double.NaN)
    val rx = snap?.optDouble("net_rx_mbps", Double.NaN)
    val tx = snap?.optDouble("net_tx_mbps", Double.NaN)
    val text = if (cpu != null && cpu.isFinite()) {
        "CPU ${fmtNum(cpu)}% · RAM ${fmtNum(ram ?: 0.0)}% · ↓${fmtNum(rx ?: 0.0)} ↑${fmtNum(tx ?: 0.0)}"
    } else {
        "CPU — · RAM — · ↓— ↑—"
    }
    TvButton(text, onClick, fontSize = 8, enabled = connected)
}

@Composable
fun TaskManagerDialog(baseUrl: String, initial: JSONObject?, onDismiss: () -> Unit) {
    var snapshot by remember { mutableStateOf(initial) }
    var error by remember { mutableStateOf("") }
    var loading by remember { mutableStateOf(initial == null) }
    LaunchedEffect(baseUrl) {
        if (baseUrl.isBlank()) {
            error = "Немає адреси сервера"
            loading = false
            return@LaunchedEffect
        }
        while (true) {
            try {
                val obj = withContext(Dispatchers.IO) { httpGetJsonObject("${baseUrl.trimEnd('/')}/api/system") }
                snapshot = obj
                error = ""
            } catch (e: Exception) {
                if (snapshot == null) error = e.message ?: "Немає зв'язку з сервером"
            }
            loading = false
            delay(1500)
        }
    }
    val snap = snapshot
    val processes = remember(snap) {
        val arr = snap?.optJSONArray("processes")
        val out = mutableListOf<JSONObject>()
        if (arr != null) for (i in 0 until arr.length()) arr.optJSONObject(i)?.let { out.add(it) }
        out.sortedByDescending { it.optDouble("cpu_percent", 0.0) }
    }
    fun fmt(v: Double, decimals: Int = 1): String = String.format(Locale.US, "%.${decimals}f", v)
    fun fmtRate(v: Double): String = if (v >= 100.0) fmt(v, 0) else fmt(v, 1)
    Dialog(
        onDismissRequest = onDismiss,
        properties = DialogProperties(usePlatformDefaultWidth = false),
    ) {
        Column(
            Modifier
                .fillMaxWidth(0.86f)
                .fillMaxHeight(0.84f)
                .clip(RoundedCornerShape(12.dp))
                .background(Color(0xFF101922))
                .border(1.dp, TabLine, RoundedCornerShape(12.dp))
                .padding(horizontal = 14.dp, vertical = 10.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text("Диспетчер задач сервера", color = TabText, fontSize = 16.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
                TvButton("Закрити", onDismiss, fontSize = 10)
            }
            if (snap == null) {
                Text(
                    if (loading) "Отримання даних…" else "Немає звʼязку з сервером: ${error.ifBlank { "GET /api/system" }}",
                    color = TabMuted,
                    fontSize = 10.sp,
                )
            } else {
                val host = snap.optString("hostname", "")
                val os = snap.optString("os", "")
                val cpus = snap.optInt("cpu_count", 0)
                val cpu = snap.optDouble("cpu_percent", 0.0)
                val memUsed = snap.optLong("mem_used", 0L) / 1048576.0
                val memTotal = snap.optLong("mem_total", 0L) / 1048576.0
                val memPct = snap.optDouble("mem_percent", 0.0)
                val rx = snap.optDouble("net_rx_mbps", 0.0)
                val tx = snap.optDouble("net_tx_mbps", 0.0)
                val dr = snap.optDouble("disk_read_mbps", 0.0)
                val dw = snap.optDouble("disk_write_mbps", 0.0)
                Text(
                    "$host · ОС: $os · ядер: $cpus · процесів: ${processes.size}",
                    color = TabMuted,
                    fontSize = 10.sp,
                )
                Row(horizontalArrangement = Arrangement.spacedBy(20.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text("CPU ${fmt(cpu)}%", color = Accent, fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                    Text("RAM ${fmt(memUsed, 0)} / ${fmt(memTotal, 0)} МБ (${fmt(memPct)}%)", color = TabText, fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                    Text("Мережа ↓${fmtRate(rx)} ↑${fmtRate(tx)} Мбіт/с", color = TabText, fontSize = 13.sp)
                    Text("Диск R ${fmt(dr, 2)} / W ${fmt(dw, 2)} МБ/с", color = TabMuted, fontSize = 11.sp)
                }
                Text("GET /api/system · опитування кожні 1.5 с${if (error.isNotBlank()) " · повторна спроба…" else ""}", color = TabMuted, fontSize = 9.sp)
                Row(
                    Modifier.fillMaxWidth().padding(top = 4.dp).background(Color(0xFF16212D)).padding(horizontal = 8.dp, vertical = 5.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("ПРОЦЕС", color = TabMuted, fontSize = 9.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(1f))
                    Text("PID", color = TabMuted, fontSize = 9.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.width(64.dp))
                    Text("CPU %", color = TabMuted, fontSize = 9.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.width(64.dp))
                    Text("RAM", color = TabMuted, fontSize = 9.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.width(190.dp))
                    Text("ДИСК R/W, МБ/с", color = TabMuted, fontSize = 9.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.width(150.dp))
                    Text("МЕРЕЖА ↓/↑, Мбіт/с", color = TabMuted, fontSize = 9.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.width(170.dp))
                }
                LazyColumn(Modifier.fillMaxWidth().weight(1f)) {
                    items(processes.take(300)) { p ->
                        val ownNetRx = if (p.has("net_rx_mbps") && !p.isNull("net_rx_mbps")) p.optDouble("net_rx_mbps", 0.0) else null
                        val ownNetTx = if (p.has("net_tx_mbps") && !p.isNull("net_tx_mbps")) p.optDouble("net_tx_mbps", 0.0) else null
                        val memMb = p.optLong("mem_bytes", 0L) / 1048576.0
                        val procCpu = p.optDouble("cpu_percent", 0.0)
                        Row(
                            Modifier.fillMaxWidth().padding(vertical = 2.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text(
                                p.optString("name", "?").ifBlank { "?" },
                                color = TabText,
                                fontSize = 10.sp,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                                modifier = Modifier.weight(1f),
                            )
                            Text(p.optInt("pid", 0).toString(), color = TabMuted, fontSize = 10.sp, modifier = Modifier.width(64.dp))
                            Text(fmt(procCpu, 1), color = if (procCpu > 10.0) Color(0xFFFFB020) else TabText, fontSize = 10.sp, modifier = Modifier.width(64.dp))
                            Text(
                                "${fmt(memMb, 1)} МБ (${fmt(p.optDouble("mem_percent", 0.0), 1)}%)",
                                color = TabMuted,
                                fontSize = 10.sp,
                                maxLines = 1,
                                modifier = Modifier.width(190.dp),
                            )
                            Text(
                                "${fmt(p.optDouble("disk_read_mbps", 0.0), 2)} / ${fmt(p.optDouble("disk_write_mbps", 0.0), 2)}",
                                color = TabMuted,
                                fontSize = 10.sp,
                                modifier = Modifier.width(150.dp),
                            )
                            Text(
                                if (ownNetRx != null || ownNetTx != null) {
                                    "↓${fmtRate(ownNetRx ?: 0.0)} ↑${fmtRate(ownNetTx ?: 0.0)}"
                                } else "—",
                                color = TabMuted,
                                fontSize = 10.sp,
                                modifier = Modifier.width(170.dp),
                            )
                        }
                    }
                }
            }
        }
    }
}

private fun agentBaseUrl(): String? {
    val base = SdrState.baseUrl.value.trim().trimEnd('/')
    if (!base.startsWith("http://")) return null
    val hostPort = base.removePrefix("http://").substringBefore('/')
    val host = hostPort.substringBeforeLast(':', "")
    if (host.isBlank()) return null
    val port = hostPort.substringAfterLast(':', "47391").toIntOrNull() ?: 47391
    return "http://$host:${port + 1}"
}

private fun agentGet(url: String): String {
    val req = Request.Builder().url(url).get().build()
    AgentHttpClient.newCall(req).execute().use { resp ->
        val body = resp.body?.string().orEmpty()
        if (!resp.isSuccessful) throw IllegalStateException("HTTP ${resp.code}: ${body.take(200)}")
        return body
    }
}

private fun agentPost(url: String, json: JSONObject? = null): String {
    val body = (json?.toString() ?: "{}").toRequestBody("application/json".toMediaType())
    val req = Request.Builder().url(url).post(body).build()
    AgentHttpClient.newCall(req).execute().use { resp ->
        val text = resp.body?.string().orEmpty()
        if (!resp.isSuccessful) throw IllegalStateException("HTTP ${resp.code}: ${text.take(200)}")
        return text
    }
}

@Composable
fun ServerTab() {
    val scope = rememberCoroutineScope()
    var health by remember { mutableStateOf<JSONObject?>(null) }
    var logs by remember { mutableStateOf("") }
    var message by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    var showSettings by remember { mutableStateOf(false) }
    var logLoading by remember { mutableStateOf(false) }

    fun loadHealth() {
        scope.launch {
            val base = agentBaseUrl() ?: return@launch
            try {
                val text = withContext(Dispatchers.IO) { agentGet("$base/agent/health") }
                health = JSONObject(text)
            } catch (_: Exception) {
                health = null
            }
        }
    }
    fun loadLogs() {
        scope.launch {
            val base = agentBaseUrl() ?: return@launch
            logLoading = true
            try {
                val text = withContext(Dispatchers.IO) { agentGet("$base/agent/logs?lines=400") }
                val obj = JSONObject(text)
                val arr = obj.optJSONArray("lines")
                logs = if (arr != null) {
                    buildString {
                        for (i in 0 until arr.length()) {
                            append(arr.optString(i))
                            append('\n')
                        }
                    }
                } else obj.optString("lines", "")
            } catch (e: Exception) {
                logs = "Не вдалося прочитати журнал: ${e.message}"
            }
            logLoading = false
        }
    }
    fun action(cmd: String) {
        val base = agentBaseUrl() ?: return
        if (busy) return
        busy = true
        message = when (cmd) {
            "start" -> "Агент: запуск ядра…"
            "stop" -> "Агент: зупинка ядра…"
            else -> "Агент: перезапуск ядра…"
        }
        scope.launch {
            try {
                withContext(Dispatchers.IO) { agentPost("$base/agent/$cmd") }
                message = "Команду надіслано"
                delay(600)
                loadHealth()
                loadLogs()
            } catch (e: Exception) {
                message = "Агент: помилка — ${e.message}"
            }
            busy = false
        }
    }

    LaunchedEffect(Unit) {
        loadHealth()
        loadLogs()
        while (true) {
            delay(1500)
            loadHealth()
        }
    }

    val h = health
    val running = h?.optBoolean("core_running", false) == true
    val coreState = h?.optString("core_state", "") ?: ""
    val agentVersion = h?.optString("agent_version", "") ?: ""
    val engine = h?.optString("engine", "") ?: ""
    val lastEvent = h?.optString("last_event", "") ?: ""
    val host = h?.optString("host", "") ?: ""
    val port = h?.optInt("port", 0) ?: 0
    val agentPort = h?.optInt("agent_port", 0) ?: 0
    val lan = h?.optString("lan_address", "") ?: ""
    val configPath = h?.optString("config_path", "") ?: ""
    val logPath = h?.optString("log_path", "") ?: ""
    val stateText = when {
        h == null -> "агент не підключений"
        running -> "працює · ${engine.ifBlank { "?" }}"
        coreState.equals("failed", true) -> "ядро не запущене (помилка)"
        else -> "зупинено"
    }
    val detail = buildString {
        if (h != null) {
            append("стан: ${coreState.ifBlank { "?" }} · ядро: ${engine.ifBlank { "?" }}")
            h.optLong("core_pid", 0L).takeIf { it > 0 }?.let { append(" · PID $it") }
            if (agentVersion.isNotBlank()) append(" · агент v$agentVersion")
            if (lastEvent.isNotBlank()) append(" · $lastEvent")
        } else {
            append("фоновий sdrscan-agent.exe не відповідає (порт ядра + 1)")
        }
    }
    val addresses = if (h != null) {
        "Клієнт: ${host.ifBlank { "0.0.0.0" }}:$port · агент: ${host.ifBlank { "0.0.0.0" }}:$agentPort" +
            (if (lan.isNotBlank()) " · LAN: $lan" else "") +
            (if (configPath.isNotBlank()) "\nconfig: $configPath" else "") +
            (if (logPath.isNotBlank()) "\nlog: $logPath" else "")
    } else "—"

    val controls: @Composable ColumnScope.() -> Unit = {
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.spacedBy(4.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            TvButton("▶ Старт", { action("start") }, Modifier.weight(1f), primary = true, fontSize = 10, enabled = !busy)
            TvButton("■ Стоп", { action("stop") }, Modifier.weight(1f), fontSize = 10, enabled = !busy)
            TvButton("⟳ Рестарт", { action("restart") }, Modifier.weight(1f), fontSize = 10, enabled = !busy)
        }
        if (message.isNotBlank()) {
            Spacer(Modifier.height(3.dp))
            Text(message, color = Color(0xFFFFB020), fontSize = 9.sp, maxLines = 2)
        }
        Spacer(Modifier.height(6.dp))
        Column(
            Modifier.fillMaxWidth().clip(RoundedCornerShape(8.dp)).background(Color(0xFF1B2532))
                .padding(horizontal = 9.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(3.dp),
        ) {
            Text("СТАН ЯДРА", color = TabMuted, fontSize = 8.sp, fontWeight = FontWeight.SemiBold)
            Text(
                stateText,
                color = when {
                    running -> Accent
                    coreState.equals("failed", true) -> Danger
                    else -> TabText
                },
                fontSize = 12.sp,
                fontWeight = FontWeight.SemiBold,
            )
            Text(detail, color = TabMuted, fontSize = 9.sp)
        }
        Spacer(Modifier.height(6.dp))
        TvButton(
            "⚙ Налаштування сервера",
            { showSettings = true },
            Modifier.fillMaxWidth(),
            fontSize = 10,
        )
        Spacer(Modifier.height(8.dp))
        Text("АДРЕСИ ТА ШЛЯХИ", color = TabMuted, fontSize = 8.sp, fontWeight = FontWeight.SemiBold)
        Spacer(Modifier.height(2.dp))
        Text(addresses, color = TabMuted, fontSize = 9.sp, fontFamily = FontFamily.Monospace)
        Spacer(Modifier.height(6.dp))
        Text(
            "Агент працює на порту ядра + 1 (типово 47392) і доступний навіть коли ядро зупинене або впало. " +
                "Налаштування записуються в config.json сервера; для застосування потрібен перезапуск ядра.",
            color = TabMuted,
            fontSize = 8.sp,
        )
    }

    val logBlock: @Composable (Modifier) -> Unit = { modifier ->
        Column(
            modifier.clip(RoundedCornerShape(10.dp)).background(TabPanel).padding(horizontal = 10.dp, vertical = 8.dp),
        ) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                Text(
                    "ЖУРНАЛ ЯДРА / АГЕНТА",
                    color = TabMuted,
                    fontSize = 9.sp,
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.weight(1f),
                )
                TvButton(if (logLoading) "…" else "Оновити", { loadLogs() }, fontSize = 9, enabled = !logLoading)
            }
            Spacer(Modifier.height(4.dp))
            Box(
                Modifier.weight(1f).fillMaxWidth().clip(RoundedCornerShape(6.dp))
                    .background(Color(0xFF0E151D)).border(1.dp, TabLine, RoundedCornerShape(6.dp))
                    .verticalScroll(rememberScrollState()).padding(6.dp),
            ) {
                Text(
                    logs.ifBlank { "Журнал порожній або агент не підключений." },
                    color = Color(0xFFB8C7D6),
                    fontSize = 9.sp,
                    fontFamily = FontFamily.Monospace,
                )
            }
        }
    }

    if (LocalConfiguration.current.screenWidthDp >= 700) {
        Row(
            Modifier.fillMaxSize().padding(top = 4.dp, bottom = 4.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Column(
                Modifier.width(410.dp).fillMaxHeight().clip(RoundedCornerShape(10.dp))
                    .background(TabPanel).verticalScroll(rememberScrollState())
                    .padding(horizontal = 10.dp, vertical = 8.dp),
                content = controls,
            )
            logBlock(Modifier.weight(1f).fillMaxHeight())
        }
    } else {
        Column(
            Modifier.fillMaxSize().padding(top = 4.dp, bottom = 4.dp)
                .verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Column(
                Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(TabPanel)
                    .padding(horizontal = 10.dp, vertical = 8.dp),
                content = controls,
            )
            logBlock(Modifier.fillMaxWidth().height(260.dp))
        }
    }

    if (showSettings) {
        ServerSettingsDialog(
            onDismiss = { showSettings = false },
            onSaved = { msg ->
                message = msg
                loadHealth()
                loadLogs()
            },
        )
    }
}

private fun configText(obj: JSONObject, name: String, fallback: String): String {
    if (!obj.has(name) || obj.isNull(name)) return fallback
    val v = obj.opt(name) ?: return fallback
    return when (v) {
        is Number -> {
            val d = v.toDouble()
            if (d == d.toLong().toDouble()) d.toLong().toString() else d.toString()
        }
        else -> v.toString()
    }
}

@Composable
private fun ServerSettingsDialog(onDismiss: () -> Unit, onSaved: (String) -> Unit) {
    var loaded by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf("") }
    var host by remember { mutableStateOf("0.0.0.0") }
    var port by remember { mutableStateOf("47391") }
    var backend by remember { mutableStateOf("auto") }
    var engine by remember { mutableStateOf("rust") }
    var rtlTcpPort by remember { mutableStateOf("1234") }
    var rtlGain by remember { mutableStateOf("auto") }
    var overlap by remember { mutableStateOf("25") }
    var retention by remember { mutableStateOf("72") }
    var maxRecord by remember { mutableStateOf("300") }
    var dataDir by remember { mutableStateOf("") }
    var iqDir by remember { mutableStateOf("") }
    var mockFolder by remember { mutableStateOf("") }
    var mockStations by remember { mutableStateOf("4") }
    var mockModulation by remember { mutableStateOf("random") }
    var mockSnr by remember { mutableStateOf("22") }
    var mockSeed by remember { mutableStateOf("0") }
    var mockSubdirs by remember { mutableStateOf(true) }
    var restart by remember { mutableStateOf(true) }
    val mockMods = listOf("random", "am", "nfm", "wfm", "usb", "lsb")

    LaunchedEffect(Unit) {
        val base = agentBaseUrl()
        if (base == null) {
            error = "Немає адреси сервера"
            loaded = true
            return@LaunchedEffect
        }
        try {
            val obj = JSONObject(withContext(Dispatchers.IO) { agentGet("$base/agent/config") })
            host = configText(obj, "host", "0.0.0.0")
            port = configText(obj, "port", "47391")
            val rawBackend = obj.optString("backend", "auto").lowercase(Locale.US)
            backend = if (rawBackend in listOf("auto", "mock", "b200")) rawBackend else "auto"
            val rawEngine = obj.optString("server_engine", obj.optString("engine", "rust")).lowercase(Locale.US)
            engine = if (rawEngine == "python") "python" else "rust"
            rtlTcpPort = configText(obj, "rtl_tcp_port", "1234")
            rtlGain = configText(obj, "rtl_gain", "auto")
            overlap = configText(obj, "multi_overlap_percent", "25")
            retention = configText(obj, "retention_hours", "72")
            maxRecord = configText(obj, "max_record_seconds", "300")
            dataDir = obj.optString("data_dir", "")
            iqDir = obj.optString("iq_recordings_dir", "")
            mockFolder = obj.optString("mock_folder", "")
            mockStations = configText(obj, "mock_stations", "4")
            val rawMod = obj.optString("mock_modulation", "random").lowercase(Locale.US)
            mockModulation = if (rawMod in mockMods) rawMod else "random"
            mockSnr = configText(obj, "mock_snr_db", "22")
            mockSeed = configText(obj, "mock_seed", "0")
            mockSubdirs = !(obj.has("mock_subdirs") && !obj.isNull("mock_subdirs") && !obj.optBoolean("mock_subdirs", true))
        } catch (e: Exception) {
            error = "Не вдалося прочитати config.json: ${e.message}"
        }
        loaded = true
    }

    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Налаштування сервера") },
        text = {
            Column(Modifier.width(620.dp).verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                Text(
                    "Зміни записуються в config.json на сервері через агента. Для застосування потрібен перезапуск ядра.",
                    color = TabMuted,
                    fontSize = 9.sp,
                )
                if (!loaded) {
                    Text("Читання…", color = TabMuted, fontSize = 10.sp)
                } else {
                    if (error.isNotBlank()) Text(error, color = Danger, fontSize = 10.sp)
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        Column(Modifier.weight(1f)) {
                            Text("Адреса сервера (host)", color = TabMuted, fontSize = 8.sp)
                            CompactField(host, { host = it }, Modifier.fillMaxWidth(), fontSize = 10)
                            Text("0.0.0.0 — слухати всі інтерфейси", color = TabMuted, fontSize = 8.sp)
                        }
                        Column(Modifier.width(96.dp)) {
                            Text("Порт сервера", color = TabMuted, fontSize = 8.sp)
                            CompactField(port, { port = it }, Modifier.fillMaxWidth(), fontSize = 10)
                            Text("типово 47391", color = TabMuted, fontSize = 8.sp)
                        }
                    }
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        Column(Modifier.weight(1f)) {
                            Text("Режим приймачів (backend)", color = TabMuted, fontSize = 8.sp)
                            TvMenuButton(
                                backend,
                                listOf("auto" to "auto", "mock" to "mock", "b200" to "b200"),
                                onSelect = { backend = it },
                                modifier = Modifier.fillMaxWidth(),
                            )
                        }
                        Column(Modifier.weight(1f)) {
                            Text("Ядро сервера", color = TabMuted, fontSize = 8.sp)
                            TvMenuButton(
                                engine,
                                listOf("rust" to "rust (типово)", "python" to "python"),
                                onSelect = { engine = it },
                                modifier = Modifier.fillMaxWidth(),
                            )
                        }
                    }
                    Text(
                        "auto — розпізнати SDR; b200 — лише USRP B200mini (UHD); mock — емулятор. " +
                            "rust (типово) — sdrscan-server-rust.exe; python — sdrscan-server.exe",
                        color = TabMuted,
                        fontSize = 8.sp,
                    )
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        Column(Modifier.width(140.dp)) {
                            Text("Базовий порт RTL-TCP", color = TabMuted, fontSize = 8.sp)
                            CompactField(rtlTcpPort, { rtlTcpPort = it }, Modifier.fillMaxWidth(), fontSize = 10)
                        }
                        Column(Modifier.width(140.dp)) {
                            Text("Підсилення RTL-SDR, дБ", color = TabMuted, fontSize = 8.sp)
                            CompactField(rtlGain, { rtlGain = it }, Modifier.fillMaxWidth(), fontSize = 10)
                        }
                        Column(Modifier.width(140.dp)) {
                            Text("Перекриття панорами, %", color = TabMuted, fontSize = 8.sp)
                            CompactField(overlap, { overlap = it }, Modifier.fillMaxWidth(), fontSize = 10)
                        }
                    }
                    Text(
                        "Підсилення: auto або число 0…50. Перекриття: 0…50, типово 25 (менше — ширша панорама).",
                        color = TabMuted,
                        fontSize = 8.sp,
                    )
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        Column(Modifier.width(150.dp)) {
                            Text("Зберігати записи, год", color = TabMuted, fontSize = 8.sp)
                            CompactField(retention, { retention = it }, Modifier.fillMaxWidth(), fontSize = 10)
                        }
                        Column(Modifier.width(130.dp)) {
                            Text("Макс. запис, с", color = TabMuted, fontSize = 8.sp)
                            CompactField(maxRecord, { maxRecord = it }, Modifier.fillMaxWidth(), fontSize = 10)
                        }
                    }
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        Column(Modifier.weight(1f)) {
                            Text("Тека даних сервера (порожньо = типово)", color = TabMuted, fontSize = 8.sp)
                            CompactField(dataDir, { dataDir = it }, Modifier.fillMaxWidth(), fontSize = 10)
                        }
                        Column(Modifier.weight(1f)) {
                            Text("Тека IQ-записів сервера (порожньо = типово)", color = TabMuted, fontSize = 8.sp)
                            CompactField(iqDir, { iqDir = it }, Modifier.fillMaxWidth(), fontSize = 10)
                        }
                    }
                    Spacer(Modifier.height(2.dp))
                    Text("Емулятор SDR (mock)", color = TabMuted, fontSize = 9.sp, fontWeight = FontWeight.SemiBold)
                    Column(Modifier.fillMaxWidth()) {
                        Text("Тека з WAV-файлами (порожньо — тестові тони)", color = TabMuted, fontSize = 8.sp)
                        CompactField(mockFolder, { mockFolder = it }, Modifier.fillMaxWidth(), fontSize = 10)
                    }
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        Column(Modifier.width(120.dp)) {
                            Text("Станцій (1…12)", color = TabMuted, fontSize = 8.sp)
                            CompactField(mockStations, { mockStations = it }, Modifier.fillMaxWidth(), fontSize = 10)
                        }
                        Column(Modifier.width(110.dp)) {
                            Text("Модуляція", color = TabMuted, fontSize = 8.sp)
                            TvMenuButton(
                                mockModulation,
                                mockMods.map { it to it },
                                onSelect = { mockModulation = it },
                                modifier = Modifier.fillMaxWidth(),
                            )
                        }
                        Column(Modifier.width(100.dp)) {
                            Text("SNR, дБ (5…50)", color = TabMuted, fontSize = 8.sp)
                            CompactField(mockSnr, { mockSnr = it }, Modifier.fillMaxWidth(), fontSize = 10)
                        }
                        Column(Modifier.width(110.dp)) {
                            Text("Seed (0 = випадк.)", color = TabMuted, fontSize = 8.sp)
                            CompactField(mockSeed, { mockSeed = it }, Modifier.fillMaxWidth(), fontSize = 10)
                        }
                    }
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        modifier = Modifier.clickable { mockSubdirs = !mockSubdirs },
                    ) {
                        Checkbox(checked = mockSubdirs, onCheckedChange = { mockSubdirs = it }, modifier = Modifier.size(24.dp))
                        Text("Включати підтеки", color = TabText, fontSize = 10.sp)
                    }
                    Row(
                        verticalAlignment = Alignment.CenterVertically,
                        modifier = Modifier.clickable { restart = !restart },
                    ) {
                        Checkbox(checked = restart, onCheckedChange = { restart = it }, modifier = Modifier.size(24.dp))
                        Text("Перезапустити ядро після збереження", color = TabText, fontSize = 10.sp)
                    }
                }
            }
        },
        confirmButton = {
            Button(enabled = loaded && error.isBlank(), onClick = {
                val base = agentBaseUrl() ?: return@Button
                val p = port.trim().toIntOrNull()
                val rp = rtlTcpPort.trim().toIntOrNull()
                val ov = overlap.trim().replace(',', '.').toDoubleOrNull()
                val rt = retention.trim().toIntOrNull()
                val mr = maxRecord.trim().toIntOrNull()
                val ms = mockStations.trim().toIntOrNull()
                val msnr = mockSnr.trim().replace(',', '.').toDoubleOrNull()
                val mseed = mockSeed.trim().toIntOrNull()
                val gainText = rtlGain.trim()
                var gainOk = true
                var gainVal: Any = "auto"
                if (gainText.isNotEmpty() && !gainText.equals("auto", true)) {
                    val g = gainText.replace(',', '.').toDoubleOrNull()
                    if (g == null || !g.isFinite() || g < 0.0 || g > 50.0) gainOk = false
                    else gainVal = Math.round(g * 10.0) / 10.0
                }
                error = when {
                    host.isBlank() || p == null || p !in 1..65535 -> "Перевірте адресу та порт сервера."
                    rp == null || rp !in 1..65535 -> "Некоректний базовий порт RTL-TCP."
                    ov == null || !ov.isFinite() || ov < 0.0 || ov > 50.0 -> "Перекриття панорами має бути 0…50 %."
                    rt == null || rt < 1 || mr == null || mr < 0 -> "Перевірте значення зберігання та максимального запису."
                    !gainOk -> "Підсилення RTL-SDR: auto або число 0…50."
                    ms == null || ms !in 1..12 -> "Емулятор SDR: кількість станцій 1…12."
                    msnr == null || !msnr.isFinite() || msnr < 5.0 || msnr > 50.0 -> "Емулятор SDR: SNR 5…50 дБ."
                    mseed == null || mseed !in 0..999999 -> "Емулятор SDR: seed 0…999999."
                    else -> ""
                }
                if (error.isNotBlank()) return@Button
                scopeLaunchSave(
                    base = base,
                    patch = JSONObject()
                        .put("host", host.trim())
                        .put("port", p)
                        .put("backend", backend)
                        .put("server_engine", engine)
                        .put("rtl_tcp_port", rp)
                        .put("rtl_gain", gainVal)
                        .put("multi_overlap_percent", ov)
                        .put("retention_hours", rt)
                        .put("max_record_seconds", mr)
                        .put("data_dir", dataDir.trim())
                        .put("iq_recordings_dir", iqDir.trim())
                        .put("mock_folder", mockFolder.trim())
                        .put("mock_stations", ms)
                        .put("mock_modulation", mockModulation)
                        .put("mock_snr_db", Math.round(msnr!! * 10.0) / 10.0)
                        .put("mock_seed", mseed)
                        .put("mock_subdirs", mockSubdirs),
                    restart = restart,
                    onError = { error = it },
                    onDone = {
                        onSaved(if (restart) "Налаштування сервера збережено; ядро перезапускається" else "Налаштування сервера збережено (потрібен перезапуск ядра)")
                        onDismiss()
                    },
                )
            }) { Text("Зберегти") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Скасувати") } },
    )
}

private fun scopeLaunchSave(
    base: String,
    patch: JSONObject,
    restart: Boolean,
    onError: (String) -> Unit,
    onDone: () -> Unit,
) {
    kotlinx.coroutines.CoroutineScope(Dispatchers.IO).launch {
        try {
            agentPost("$base/agent/config", patch)
            if (restart) agentPost("$base/agent/restart")
            withContext(Dispatchers.Main) { onDone() }
        } catch (e: Exception) {
            withContext(Dispatchers.Main) { onError("Не вдалося зберегти: ${e.message}") }
        }
    }
}
