// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import androidx.compose.foundation.BorderStroke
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
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

internal val IqBg = Color(0xFF0B1016)
internal val IqPanel = Color(0xFF0E151D)
internal val IqCard = Color(0xFF1B2532)
internal val IqBorder = Color(0xFF24313F)
internal val IqText = Color(0xFFE6EDF3)
internal val IqMuted = Color(0xFF8B98A5)
internal val IqAccent = Color(0xFF39D98A)
internal val IqDanger = Color(0xFFFF5D5D)

@Composable
fun IqManagerDialog(
    baseUrl: String,
    onDismiss: () -> Unit,
    onChanged: () -> Unit,
    onDeleteRequested: (String, List<IqRow>) -> Unit,
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val clientDir = remember { iqClientDir(context) }
    var rows by remember { mutableStateOf<List<IqRow>>(emptyList()) }
    var serverDir by remember { mutableStateOf("") }
    var checked by remember { mutableStateOf<Set<String>>(emptySet()) }
    var loading by remember { mutableStateOf(true) }
    var busy by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf("Завантаження списку…") }
    var pendingDeleteKind by remember { mutableStateOf<String?>(null) }
    var editServerDir by remember { mutableStateOf(false) }
    var serverDirInput by remember { mutableStateOf("") }

    suspend fun reload(showStatus: Boolean = true) {
        loading = true
        var loadError = ""
        val serverItems = if (baseUrl.isNotBlank()) {
            try {
                IqRest.fetchRecordings(baseUrl)
            } catch (exc: Exception) {
                loadError = exc.message ?: exc.toString()
                emptyList()
            }
        } else {
            emptyList()
        }
        serverDir = if (baseUrl.isNotBlank()) {
            try {
                IqRest.fetchRecordingsDir(baseUrl)
            } catch (_: Exception) {
                ""
            }
        } else {
            ""
        }
        val built = withContext(Dispatchers.IO) { buildIqRows(serverItems, clientDir) }
        rows = built
        val valid = built.map { it.rec.id }.toSet()
        checked = checked.intersect(valid)
        loading = false
        if (showStatus) {
            status = if (loadError.isNotBlank()) {
                "Сервер недоступний ($loadError) — показано локальні записи"
            } else {
                "Записів: ${built.size}"
            }
        }
    }

    LaunchedEffect(baseUrl) {
        reload(true)
    }

    val selectedRows = rows.filter { it.rec.id in checked }
    val serverCount = selectedRows.count { it.onServer }
    val clientCount = selectedRows.count { it.onClient }
    val hasServer = baseUrl.isNotBlank()

    Dialog(
        onDismissRequest = { if (!busy) onDismiss() },
        properties = DialogProperties(usePlatformDefaultWidth = false),
    ) {
        Box(
            Modifier.fillMaxSize().padding(8.dp),
            contentAlignment = Alignment.Center,
        ) {
            Surface(
                modifier = Modifier.fillMaxSize(),
                shape = RoundedCornerShape(14.dp),
                color = IqBg,
                border = BorderStroke(1.dp, IqBorder),
            ) {
                Column(Modifier.fillMaxSize().padding(12.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(
                            "Керування IQ-записами",
                            color = IqText,
                            fontSize = 16.sp,
                            fontWeight = FontWeight.Bold,
                            modifier = Modifier.weight(1f),
                        )
                        TextButton(onClick = onDismiss, enabled = !busy) {
                            Text("Закрити", color = IqMuted, fontSize = 12.sp)
                        }
                    }
                    Text(
                        "Позначте IQ-записи (у дужках — де зараз лежить файл):\n" +
                            "Сервер: ${serverDir.ifBlank { "—" }}\n" +
                            "Клієнт: ${clientDir.absolutePath}",
                        color = IqMuted,
                        fontSize = 10.sp,
                        lineHeight = 14.sp,
                    )
                    Spacer(Modifier.height(6.dp))

                    Box(Modifier.weight(1f).fillMaxWidth()) {
                        if (loading) {
                            CircularProgressIndicator(
                                color = IqAccent,
                                modifier = Modifier.align(Alignment.Center),
                            )
                        } else if (rows.isEmpty()) {
                            Text(
                                "Збережених IQ-записів немає.",
                                color = IqMuted,
                                fontSize = 12.sp,
                                modifier = Modifier.align(Alignment.Center),
                            )
                        } else {
                            LazyColumn(Modifier.fillMaxSize()) {
                                items(rows, key = { "${it.rec.id}|${it.onServer}|${it.onClient}" }) { row ->
                                    val recId = row.rec.id
                                    Row(
                                        Modifier.fillMaxWidth()
                                            .clickable(enabled = !busy) {
                                                checked = if (recId in checked) checked - recId else checked + recId
                                            }
                                            .padding(vertical = 3.dp),
                                        verticalAlignment = Alignment.CenterVertically,
                                    ) {
                                        Checkbox(
                                            checked = recId in checked,
                                            onCheckedChange = { value ->
                                                if (!busy) {
                                                    checked = if (value) checked + recId else checked - recId
                                                }
                                            },
                                            enabled = !busy,
                                        )
                                        Column(Modifier.weight(1f)) {
                                            Text(
                                                formatIqRow(row),
                                                color = IqText,
                                                fontSize = 11.sp,
                                            )
                                            if (row.onClient && row.localPath.isNotBlank()) {
                                                Text(
                                                    row.localPath,
                                                    color = IqMuted,
                                                    fontSize = 9.sp,
                                                    maxLines = 2,
                                                    overflow = TextOverflow.Ellipsis,
                                                )
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }

                    Text(
                        status,
                        color = IqMuted,
                        fontSize = 10.sp,
                        lineHeight = 14.sp,
                        modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp),
                    )

                    Row(
                        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(4.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        TextButton(
                            onClick = {
                                val allIds = rows.map { it.rec.id }.toSet()
                                checked = if (checked.size == allIds.size && allIds.isNotEmpty()) emptySet() else allIds
                            },
                            enabled = !busy && rows.isNotEmpty(),
                        ) { Text("Вибрати всі", fontSize = 11.sp) }
                        TextButton(
                            onClick = { checked = emptySet() },
                            enabled = !busy && checked.isNotEmpty(),
                        ) { Text("Зняти вибір", fontSize = 11.sp) }
                        TextButton(
                            onClick = {
                                scope.launch {
                                    busy = true
                                    reload(true)
                                    busy = false
                                }
                            },
                            enabled = !busy,
                        ) { Text("Оновити", fontSize = 11.sp) }
                        TextButton(
                            onClick = {
                                serverDirInput = serverDir
                                editServerDir = true
                            },
                            enabled = !busy && hasServer,
                        ) { Text("Тека сервера…", fontSize = 11.sp) }
                    }

                    Spacer(Modifier.height(4.dp))
                    Row(
                        Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Button(
                            onClick = {
                                val ids = checked.toList()
                                if (ids.isEmpty() || busy) return@Button
                                scope.launch {
                                    busy = true
                                    status = "Синхронізація…"
                                    try {
                                        val (newRows, result) = syncIqRowsWithRefresh(
                                            baseUrl, rows, ids, clientDir,
                                        ) { message ->
                                            withContext(Dispatchers.Main) { status = message }
                                        }
                                        rows = newRows
                                        val valid = newRows.map { it.rec.id }.toSet()
                                        checked = checked.intersect(valid)
                                        val text = buildString {
                                            append("Синхронізовано: з сервера ${result.downloaded}, ")
                                            append("на сервер ${result.uploaded}, пропущено ${result.skipped}")
                                            append(" → ${clientDir.absolutePath}")
                                            if (result.failed > 0) {
                                                append("; помилок: ${result.failed}")
                                                if (result.lastError.isNotBlank()) {
                                                    append(" (${result.lastError})")
                                                }
                                            }
                                        }
                                        status = text
                                        onChanged()
                                    } catch (exc: Exception) {
                                        status = "Помилка синхронізації: ${exc.message ?: exc}"
                                    } finally {
                                        busy = false
                                    }
                                }
                            },
                            enabled = !busy && !loading && hasServer && selectedRows.isNotEmpty(),
                        ) {
                            Text(
                                if (selectedRows.isNotEmpty()) "Синхронізувати вибрані (${selectedRows.size})"
                                else "Синхронізувати вибрані",
                                fontSize = 11.sp,
                            )
                        }
                        OutlinedButton(
                            onClick = { pendingDeleteKind = "server" },
                            enabled = !busy && !loading && hasServer && serverCount > 0,
                            border = BorderStroke(1.dp, IqDanger.copy(alpha = 0.7f)),
                        ) {
                            Text(
                                if (serverCount > 0) "Видалити із сервера ($serverCount)"
                                else "Видалити із сервера",
                                color = IqDanger,
                                fontSize = 11.sp,
                            )
                        }
                        OutlinedButton(
                            onClick = { pendingDeleteKind = "client" },
                            enabled = !busy && !loading && clientCount > 0,
                            border = BorderStroke(1.dp, IqDanger.copy(alpha = 0.7f)),
                        ) {
                            Text(
                                if (clientCount > 0) "Видалити з клієнта ($clientCount)"
                                else "Видалити з клієнта",
                                color = IqDanger,
                                fontSize = 11.sp,
                            )
                        }
                    }
                }
            }
        }
    }

    pendingDeleteKind?.let { kind ->
        val affected = rows.filter {
            it.rec.id in checked && if (kind == "server") it.onServer else it.onClient
        }
        val count = affected.size
        val isServer = kind == "server"
        AlertDialog(
            onDismissRequest = { pendingDeleteKind = null },
            title = {
                Text(
                    if (isServer) "Видалення файлів із СЕРВЕРА ($count)"
                    else "Видалення файлів з клієнта ($count)",
                    fontSize = 15.sp,
                    fontWeight = FontWeight.Bold,
                )
            },
            text = {
                Text(
                    if (isServer) {
                        "Ви видаляєте $count IQ-запис(ів) із сервера.\n" +
                            "Файли буде стерто з диска сервера без можливості відновлення.\n" +
                            "Ви точно впевнені, що це потрібно?"
                    } else {
                        "Ви видаляєте $count локальних IQ-запис(ів) з цього пристрою.\n" +
                            "Локальні файли буде стерто без можливості відновлення.\n" +
                            "Ви точно впевнені, що це потрібно?"
                    },
                    fontSize = 12.sp,
                )
            },
            confirmButton = {
                TextButton(onClick = {
                    pendingDeleteKind = null
                    val target = affected
                    onDismiss()
                    onDeleteRequested(kind, target)
                }) {
                    Text("Так, видалити", color = IqDanger, fontWeight = FontWeight.Bold)
                }
            },
            dismissButton = {
                TextButton(onClick = { pendingDeleteKind = null }) {
                    Text("Скасувати")
                }
            },
        )
    }

    if (editServerDir) {
        AlertDialog(
            onDismissRequest = { editServerDir = false },
            title = { Text("Тека IQ-записів сервера") },
            text = {
                Column {
                    Text(
                        "Порожнє поле повертає типову теку. Не можна змінювати під час активного запису IQ.",
                        color = IqMuted,
                        fontSize = 10.sp,
                    )
                    Spacer(Modifier.height(6.dp))
                    OutlinedTextField(
                        value = serverDirInput,
                        onValueChange = { serverDirInput = it },
                        singleLine = true,
                        label = { Text("Тека на сервері", fontSize = 11.sp) },
                    )
                }
            },
            confirmButton = {
                TextButton(onClick = {
                    editServerDir = false
                    val path = serverDirInput.trim()
                    scope.launch {
                        busy = true
                        try {
                            serverDir = IqRest.setRecordingsDir(baseUrl, path)
                            status = "Теку IQ-записів сервера змінено: $serverDir"
                            reload(false)
                            onChanged()
                        } catch (exc: Exception) {
                            status = "Тека сервера: ${exc.message ?: exc}"
                        } finally {
                            busy = false
                        }
                    }
                }) { Text("Зберегти") }
            },
            dismissButton = {
                TextButton(onClick = { editServerDir = false }) { Text("Скасувати") }
            },
        )
    }
}
