// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import android.content.SharedPreferences
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.ExposedDropdownMenuBox
import androidx.compose.material3.ExposedDropdownMenuDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import org.json.JSONObject
import kotlin.math.round

private val LiveAccent = Color(0xFF39D98A)
private val LiveMuted = Color(0xFF8B98A5)
private val LivePanel = Color(0xFF0E151D)
private val LiveBorder = Color(0xFF1B2532)

fun loadLiveCustomSettings(prefs: SharedPreferences): AudioFilterSettings {
    val raw = prefs.getString("live_filter_custom", null) ?: return AudioFilterSettings().normalized()
    return try {
        AudioFilterSettings.fromJson(JSONObject(raw)).normalized()
    } catch (_: Exception) {
        AudioFilterSettings().normalized()
    }
}

private fun liveFmt(value: Double): String {
    val rounded = round(value * 1000.0) / 1000.0
    return if (rounded == round(rounded)) rounded.toInt().toString()
    else String.format(java.util.Locale.US, "%.3f", rounded).trimEnd('0').trimEnd('.')
}

private fun liveDenoiseText(value: Double): String {
    val level = when {
        value < 0.34 -> "м’яко"
        value < 0.67 -> "середньо"
        else -> "сильно"
    }
    return "сила: $level (${round(value * 100).toInt()}%)"
}

@Composable
private fun LiveNumField(
    label: String,
    value: Double,
    modifier: Modifier = Modifier,
    onValue: (Double) -> Unit,
) {
    var text by remember(value) { mutableStateOf(liveFmt(value)) }
    OutlinedTextField(
        value = text,
        onValueChange = { raw ->
            text = raw
            val parsed = raw.trim().replace(',', '.').toDoubleOrNull()
            if (parsed != null && parsed.isFinite()) onValue(parsed)
        },
        singleLine = true,
        label = if (label.isNotEmpty()) ({ Text(label, fontSize = 10.sp) }) else null,
        textStyle = MaterialTheme.typography.bodySmall,
        modifier = modifier,
    )
}

@Composable
private fun LiveCheckRow(
    label: String,
    checked: Boolean,
    onChange: (Boolean) -> Unit,
) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Checkbox(checked = checked, onCheckedChange = onChange)
        Text(label, fontSize = 11.sp, color = Color(0xFFE6EDF3))
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun LiveFilterCustomDialog(
    initial: AudioFilterSettings,
    onSettingsChange: (AudioFilterSettings) -> Unit,
    onDismiss: () -> Unit,
) {
    var s by remember { mutableStateOf(initial.normalized()) }
    var presetMenu by remember { mutableStateOf(false) }
    val presetLabel = FILTER_PRESETS.firstOrNull { it.key == s.preset }?.label ?: FILTER_PRESETS[0].label
    LaunchedEffect(s) { onSettingsChange(s.normalized()) }

    Dialog(onDismissRequest = onDismiss) {
        Column(
            Modifier
                .fillMaxWidth()
                .background(Color(0xFF0B1016), RoundedCornerShape(12.dp))
                .padding(12.dp),
        ) {
            Text(
                "КОРИСТУВАЦЬКИЙ ФІЛЬТР ЗВУКУ (LIVE)",
                color = LiveAccent,
                fontSize = 12.sp,
                fontWeight = FontWeight.Bold,
            )
            Text(
                "Зміни застосовуються одразу до живого звуку Live у вкладці «Спектр». Записи на сервері та сканер не змінюються.",
                color = LiveMuted,
                fontSize = 10.sp,
                modifier = Modifier.padding(top = 2.dp, bottom = 6.dp),
            )
            Column(
                Modifier
                    .heightIn(max = 480.dp)
                    .verticalScroll(rememberScrollState()),
                verticalArrangement = Arrangement.spacedBy(3.dp),
            ) {
                ExposedDropdownMenuBox(
                    expanded = presetMenu,
                    onExpandedChange = { presetMenu = !presetMenu },
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    OutlinedTextField(
                        value = presetLabel,
                        onValueChange = {},
                        readOnly = true,
                        singleLine = true,
                        label = { Text("Пресет", fontSize = 10.sp) },
                        textStyle = MaterialTheme.typography.bodySmall,
                        trailingIcon = { ExposedDropdownMenuDefaults.TrailingIcon(expanded = presetMenu) },
                        modifier = Modifier.fillMaxWidth().menuAnchor(),
                    )
                    ExposedDropdownMenu(expanded = presetMenu, onDismissRequest = { presetMenu = false }) {
                        FILTER_PRESETS.forEach { preset ->
                            DropdownMenuItem(
                                text = { Text(preset.label, fontSize = 12.sp) },
                                onClick = {
                                    presetMenu = false
                                    val band = AudioFilter.presetBand(preset.key)
                                    s = if (band != null) {
                                        s.copy(preset = preset.key, highpassHz = band.first, lowpassHz = band.second).normalized()
                                    } else {
                                        s.copy(preset = preset.key).normalized()
                                    }
                                },
                            )
                        }
                    }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                    LiveNumField("HP, Гц", s.highpassHz, Modifier.weight(1f)) {
                        s = s.copy(highpassHz = it, preset = "custom").normalized()
                    }
                    LiveNumField("LP, Гц", s.lowpassHz, Modifier.weight(1f)) {
                        s = s.copy(lowpassHz = it, preset = "custom").normalized()
                    }
                }
                LiveCheckRow("Notch 50 Гц + гармоніки (100/150/200)", s.notch50) {
                    s = s.copy(notch50 = it).normalized()
                }
                LiveCheckRow("Notch 60 Гц + гармоніки (120/180/240)", s.notch60) {
                    s = s.copy(notch60 = it).normalized()
                }
                LiveCheckRow("Видалення тріскоту (de-click)", s.declick) {
                    s = s.copy(declick = it).normalized()
                }
                Row(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalAlignment = Alignment.CenterVertically) {
                    LiveCheckRow("Вузький notch", s.toneNotch) {
                        s = s.copy(toneNotch = it).normalized()
                    }
                    LiveNumField("Гц", s.toneNotchHz, Modifier.weight(1f)) {
                        s = s.copy(toneNotchHz = it).normalized()
                    }
                    LiveNumField("Q", s.toneNotchQ, Modifier.width(76.dp)) {
                        s = s.copy(toneNotchQ = it).normalized()
                    }
                }
                BoxDivider()
                LiveCheckRow("Шумозаглушення (STFT-гейт)", s.denoise) {
                    s = s.copy(denoise = it).normalized()
                }
                Text(liveDenoiseText(s.denoiseStrength), color = LiveAccent, fontSize = 10.sp)
                Slider(
                    value = s.denoiseStrength.toFloat(),
                    onValueChange = { s = s.copy(denoiseStrength = it.toDouble()).normalized() },
                    valueRange = 0f..1f,
                    modifier = Modifier.fillMaxWidth(),
                )
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                    Text("м’яко", color = LiveMuted, fontSize = 9.sp)
                    Text("середньо", color = LiveMuted, fontSize = 9.sp)
                    Text("сильно", color = LiveMuted, fontSize = 9.sp)
                }
                BoxDivider()
                LiveCheckRow("AGC / нормалізатор гучності", s.agc) {
                    s = s.copy(agc = it).normalized()
                }
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("Ціль, dBFS", color = LiveMuted, fontSize = 10.sp, modifier = Modifier.width(82.dp))
                    LiveNumField("", s.agcTargetDb, Modifier.width(96.dp)) {
                        s = s.copy(agcTargetDb = it).normalized()
                    }
                }
                BoxDivider()
                Text("Еквалайзер, ±12 дБ", color = LiveMuted, fontSize = 10.sp)
                for (i in EQ_FREQS.indices) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(EQ_LABELS[i], color = LiveMuted, fontSize = 10.sp, modifier = Modifier.width(30.dp))
                        Slider(
                            value = s.eq.getOrElse(i) { 0.0 }.toFloat(),
                            onValueChange = { value ->
                                val eq = s.eq.toMutableList()
                                while (eq.size < EQ_BANDS) eq.add(0.0)
                                eq[i] = value.toDouble()
                                s = s.copy(eq = eq).normalized()
                            },
                            valueRange = -12f..12f,
                            modifier = Modifier.weight(1f),
                        )
                        Text(
                            String.format(java.util.Locale.US, "%+.0f", s.eq.getOrElse(i) { 0.0 }),
                            color = LiveAccent,
                            fontSize = 10.sp,
                            modifier = Modifier.width(32.dp),
                        )
                    }
                }
                Text(
                    "Нормалізація піку для живого звуку не застосовується; гучність вирівнює AGC, піки обмежує лімітер.",
                    color = LiveMuted,
                    fontSize = 9.sp,
                    modifier = Modifier.padding(top = 2.dp),
                )
            }
            Row(
                Modifier.fillMaxWidth().padding(top = 8.dp),
                horizontalArrangement = Arrangement.spacedBy(6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                OutlinedButton(onClick = { s = AudioFilterSettings().normalized() }) {
                    Text("Скинути", fontSize = 11.sp)
                }
                Spacer(Modifier.weight(1f))
                Button(onClick = onDismiss) { Text("Готово", fontSize = 11.sp) }
            }
        }
    }
}

@Composable
private fun BoxDivider() {
    androidx.compose.foundation.layout.Box(
        Modifier.fillMaxWidth().heightIn(min = 1.dp).background(LiveBorder),
    )
}
