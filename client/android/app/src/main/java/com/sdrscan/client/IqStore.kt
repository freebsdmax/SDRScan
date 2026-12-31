// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import android.content.Context
import android.os.Environment
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.Base64
import java.util.Locale
import java.util.concurrent.TimeUnit
import kotlin.math.max

data class IqRow(
    val rec: IqRecordingInfo,
    val onServer: Boolean,
    val onClient: Boolean,
    val localPath: String = "",
)

data class IqSession(
    val iqId: String = "",
    val name: String = "",
    val sampleRate: Double = 0.0,
    val centerFreq: Double = 0.0,
    val durationS: Double = 0.0,
    val samples: Long = 0L,
    val sizeBytes: Long = 0L,
    val mode: String = "nfm",
    val offsetHz: Double = 0.0,
    val bandwidthHz: Double = 0.0,
    val fft: Int = 1024,
    val avg: Int = 8,
    val flatten: Boolean = false,
) {
    companion object {
        fun fromJson(json: JSONObject): IqSession {
            val fft = json.optInt("fft", 1024).let { if (it > 0) it else 1024 }
            val avg = json.optInt("avg", 8).let { if (it > 0) it else 8 }
            return IqSession(
                iqId = json.optString("iq_id", ""),
                name = json.optString("name", ""),
                sampleRate = json.optDouble("sample_rate", 0.0),
                centerFreq = json.optDouble("center_freq", 0.0),
                durationS = json.optDouble("duration_s", 0.0),
                samples = json.optLong("samples", 0L),
                sizeBytes = json.optLong("size_bytes", 0L),
                mode = json.optString("mode", "nfm").ifBlank { "nfm" },
                offsetHz = json.optDouble("offset_hz", 0.0),
                bandwidthHz = json.optDouble("bandwidth_hz", 0.0),
                fft = fft,
                avg = avg,
                flatten = json.optBoolean("flatten", false),
            )
        }
    }
}

data class IqSpectrum(
    val iqId: String = "",
    val time: Double = 0.0,
    val fft: Int = 0,
    val sampleRate: Double = 0.0,
    val centerFreq: Double = 0.0,
    val peakOffsetHz: Double = 0.0,
    val peakDb: Double = 0.0,
    val data: ByteArray = ByteArray(0),
)

data class IqWaterfall(
    val iqId: String = "",
    val rows: Int = 0,
    val fft: Int = 0,
    val sampleRate: Double = 0.0,
    val centerFreq: Double = 0.0,
    val data: ByteArray = ByteArray(0),
)

data class IqScanSignal(
    val offsetHz: Double = 0.0,
    val freqHz: Double? = null,
    val db: Double = 0.0,
    val bandwidthHz: Double = 0.0,
)

data class IqSyncResult(
    val downloaded: Int = 0,
    val uploaded: Int = 0,
    val skipped: Int = 0,
    val failed: Int = 0,
    val lastError: String = "",
)

fun iqSafeFileName(name: String, fallback: String = "recording.cu8"): String {
    val leaf = name.replace('\\', '/').substringAfterLast('/').trim()
    val cleaned = leaf.replace(Regex("[^A-Za-z0-9._-]"), "_")
    return cleaned.ifBlank { fallback }
}

fun iqClientDir(context: Context): File {
    val prefs = context.getSharedPreferences("sdrscan", Context.MODE_PRIVATE)
    val custom = prefs.getString("iq_dir", "").orEmpty().trim()
    val target = if (custom.isNotEmpty()) {
        File(custom)
    } else {
        val base = context.getExternalFilesDir(Environment.DIRECTORY_MUSIC) ?: context.filesDir
        File(base, "iq")
    }
    try {
        if (!target.exists()) target.mkdirs()
    } catch (_: Exception) {
    }
    return target
}

fun iqLocationLabel(row: IqRow): String = when {
    row.onServer && row.onClient -> "сервер + клієнт"
    row.onServer -> "сервер"
    row.onClient -> "клієнт"
    else -> ""
}

fun iqFormatTime(seconds: Double): String {
    val s = max(0.0, if (seconds.isFinite()) seconds else 0.0)
    val minutes = (s / 60.0).toInt()
    return String.format(Locale.US, "%d:%04.1f", minutes, s - minutes * 60.0)
}

fun iqFormatFreqRange(center: Double, rate: Double): String {
    if (center > 0.0 && rate > 0.0) {
        val low = max(0.0, center - rate / 2.0) / 1e6
        val high = (center + rate / 2.0) / 1e6
        return String.format(Locale.US, "%.4f–%.4f МГц", low, high)
    }
    if (center > 0.0) return String.format(Locale.US, "%.4f МГц", center / 1e6)
    return "0 МГц"
}

fun formatIqDescription(rec: IqRecordingInfo): String {
    val whenText = if (rec.createdAt.isNotBlank()) {
        try {
            java.time.OffsetDateTime.parse(rec.createdAt)
                .atZoneSameInstant(java.time.ZoneId.systemDefault())
                .format(java.time.format.DateTimeFormatter.ofPattern("dd.MM HH:mm"))
        } catch (_: Exception) {
            rec.name
        }
    } else {
        rec.name
    }
    val rate = rec.sampleRate
    val rateText = if (rate >= 1_000_000.0) {
        String.format(Locale.US, "%.2f МГц/с", rate / 1e6)
    } else {
        String.format(Locale.US, "%.1f кГц/с", rate / 1000.0)
    }
    return "${whenText.ifBlank { rec.name }} · ${iqFormatFreqRange(rec.centerFreq, rate)} · " +
        "${rateText} · ${iqFormatTime(rec.durationS)} · ${String.format(Locale.US, "%.1f МБ", rec.sizeBytes / 1e6)}"
}

fun formatIqRow(row: IqRow): String {
    val label = iqLocationLabel(row)
    return if (label.isBlank()) formatIqDescription(row.rec) else "[$label] ${formatIqDescription(row.rec)}"
}

fun writeLocalIqSidecar(dir: File, rec: IqRecordingInfo, fileName: String): File {
    dir.mkdirs()
    val rid = iqSafeFileName(rec.id.ifBlank { File(fileName).nameWithoutExtension }, "recording")
    val payload = JSONObject().apply {
        put("id", rec.id.ifBlank { rid })
        put("name", fileName)
        put("file", fileName)
        put("format", rec.format.ifBlank { "cu8" })
        put("sample_rate", rec.sampleRate)
        put("center_freq", rec.centerFreq)
        put("freq_low_hz", rec.freqLowHz)
        put("freq_high_hz", rec.freqHighHz)
        put("mode", rec.mode.ifBlank { "nfm" })
        put("offset_hz", rec.offsetHz)
        put("bandwidth_hz", rec.bandwidthHz)
        put("fft", if (rec.fft > 0) rec.fft else 1024)
        put("avg", if (rec.avg > 0) rec.avg else 8)
        put("flatten", rec.flatten)
        put("flatten_ver", 2)
        put("samples", rec.samples)
        put("size_bytes", rec.sizeBytes)
        put("duration_s", rec.durationS)
        put("created_at", rec.createdAt)
        put("device_id", rec.deviceId)
        put("device_name", rec.deviceName)
    }
    val path = File(dir, "$rid.json")
    path.writeText(payload.toString(2))
    return path
}

fun loadLocalIqRecordings(dir: File): List<IqRecordingInfo> {
    if (!dir.isDirectory) return emptyList()
    val out = mutableListOf<IqRecordingInfo>()
    dir.listFiles { file -> file.isFile && file.extension.equals("json", ignoreCase = true) }
        ?.forEach { metaFile ->
            try {
                val raw = JSONObject(metaFile.readText())
                val fileName = iqSafeFileName(
                    raw.optString("file", "").ifBlank { raw.optString("name", "") }, ""
                )
                if (fileName.isBlank()) return@forEach
                val file = File(dir, fileName)
                if (!file.isFile) return@forEach
                val size = file.length()
                if (size < 32L) return@forEach
                val parsed = IqRecordingInfo.fromJson(raw)
                val samples = size / 2L
                val rate = parsed.sampleRate
                val duration = if (rate > 0.0) samples / rate else parsed.durationS
                out.add(
                    parsed.copy(
                        id = parsed.id.ifBlank { metaFile.nameWithoutExtension },
                        name = fileName,
                        file = fileName,
                        format = "cu8",
                        sizeBytes = size,
                        samples = samples,
                        durationS = duration,
                    )
                )
            } catch (_: Exception) {
            }
        }
    out.sortByDescending { it.createdAt }
    return out
}

fun buildIqRows(serverItems: List<IqRecordingInfo>, clientDir: File): List<IqRow> {
    val local = loadLocalIqRecordings(clientDir)
    val byId = local.associateBy { it.id }
    val byName = local.associateBy { it.file.ifBlank { it.name } }
    val used = mutableSetOf<String>()
    val rows = mutableListOf<IqRow>()
    for (item in serverItems) {
        val fileName = item.file.ifBlank { item.name }
        val loc = byId[item.id] ?: byName[fileName]
        val localPath = if (loc != null) {
            File(clientDir, loc.file.ifBlank { loc.name }).absolutePath
        } else {
            ""
        }
        val onClient = loc != null && File(localPath).isFile
        if (loc != null) used.add(loc.id)
        rows.add(
            IqRow(
                rec = item.copy(
                    name = item.name.ifBlank { fileName },
                    file = fileName,
                ),
                onServer = true,
                onClient = onClient,
                localPath = if (onClient) localPath else "",
            )
        )
    }
    for (loc in local) {
        if (loc.id in used) continue
        val path = File(clientDir, loc.file.ifBlank { loc.name })
        if (!path.isFile) continue
        rows.add(
            IqRow(
                rec = loc,
                onServer = false,
                onClient = true,
                localPath = path.absolutePath,
            )
        )
    }
    return rows
}

fun deleteLocalIqRow(row: IqRow, clientDir: File) {
    val path = row.localPath.ifBlank {
        File(clientDir, row.rec.file.ifBlank { row.rec.name }).absolutePath
    }
    try {
        val file = File(path)
        if (file.isFile) file.delete()
    } catch (_: Exception) {
    }
    val rid = iqSafeFileName(row.rec.id.ifBlank { File(path).nameWithoutExtension }, "recording")
    try {
        File(clientDir, "$rid.json").delete()
    } catch (_: Exception) {
    }
}

/* ---------------------------------------------------------------------- */
/* REST client for IQ recordings and server-side IQ analysis              */
/* ---------------------------------------------------------------------- */
private val iqHttp: OkHttpClient by lazy {
    OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(3600, TimeUnit.SECONDS)
        .writeTimeout(3600, TimeUnit.SECONDS)
        .build()
}

private val IQ_OCTET = "application/octet-stream".toMediaType()

private fun iqBaseUrl(baseUrl: String): String {
    val text = baseUrl.trim().trimEnd('/')
    return if (text.startsWith("http://") || text.startsWith("https://")) text else "http://$text"
}

private fun iqErrorDetail(text: String, code: Int): String {
    val detail = try {
        JSONObject(text).optString("detail", "")
    } catch (_: Exception) {
        ""
    }
    return if (detail.isNotBlank()) "Помилка $code: $detail" else "HTTP $code"
}

private fun iqDecodeBase64(text: String): ByteArray =
    if (text.isBlank()) ByteArray(0) else Base64.getDecoder().decode(text)

object IqRest {
    suspend fun fetchRecordings(baseUrl: String): List<IqRecordingInfo> = withContext(Dispatchers.IO) {
        if (baseUrl.isBlank()) return@withContext emptyList()
        val request = Request.Builder()
            .url("${iqBaseUrl(baseUrl)}/api/iq/recordings")
            .get()
            .build()
        iqHttp.newCall(request).execute().use { response ->
            val text = response.body?.string().orEmpty()
            if (!response.isSuccessful) throw IllegalStateException(iqErrorDetail(text, response.code))
            if (text.isBlank()) return@withContext emptyList()
            val array = try {
                JSONArray(text)
            } catch (_: Exception) {
                return@withContext emptyList()
            }
            val out = mutableListOf<IqRecordingInfo>()
            for (index in 0 until array.length()) {
                array.optJSONObject(index)?.let { out.add(IqRecordingInfo.fromJson(it)) }
            }
            out
        }
    }

    suspend fun fetchRecordingsDir(baseUrl: String): String = withContext(Dispatchers.IO) {
        if (baseUrl.isBlank()) return@withContext ""
        val request = Request.Builder()
            .url("${iqBaseUrl(baseUrl)}/api/iq/recordings_dir")
            .get()
            .build()
        iqHttp.newCall(request).execute().use { response ->
            val text = response.body?.string().orEmpty()
            if (!response.isSuccessful) throw IllegalStateException(iqErrorDetail(text, response.code))
            try {
                JSONObject(text).optString("path", "")
            } catch (_: Exception) {
                ""
            }
        }
    }

    suspend fun setRecordingsDir(baseUrl: String, path: String): String = withContext(Dispatchers.IO) {
        if (baseUrl.isBlank()) throw IllegalStateException("немає з'єднання із сервером")
        val url = "${iqBaseUrl(baseUrl)}/api/iq/recordings_dir".toHttpUrl().newBuilder()
            .addQueryParameter("path", path)
            .build()
        val request = Request.Builder()
            .url(url)
            .post(ByteArray(0).toRequestBody(null))
            .build()
        iqHttp.newCall(request).execute().use { response ->
            val text = response.body?.string().orEmpty()
            if (!response.isSuccessful) throw IllegalStateException(iqErrorDetail(text, response.code))
            try {
                JSONObject(text).optString("path", path)
            } catch (_: Exception) {
                path
            }
        }
    }

    suspend fun deleteRecording(baseUrl: String, id: String): Boolean = withContext(Dispatchers.IO) {
        if (baseUrl.isBlank()) return@withContext false
        val request = Request.Builder()
            .url("${iqBaseUrl(baseUrl)}/api/iq/recordings/${iqSafeFileName(id, id)}")
            .delete()
            .build()
        iqHttp.newCall(request).execute().use { response -> response.isSuccessful }
    }

    suspend fun openRecording(baseUrl: String, id: String): IqSession = withContext(Dispatchers.IO) {
        if (baseUrl.isBlank()) throw IllegalStateException("немає з'єднання із сервером")
        val request = Request.Builder()
            .url("${iqBaseUrl(baseUrl)}/api/iq/recordings/${iqSafeFileName(id, id)}/open")
            .post(ByteArray(0).toRequestBody(null))
            .build()
        iqHttp.newCall(request).execute().use { response ->
            val text = response.body?.string().orEmpty()
            if (!response.isSuccessful) throw IllegalStateException(iqErrorDetail(text, response.code))
            val json = JSONObject(text)
            val session = IqSession.fromJson(json)
            if (session.iqId.isBlank()) throw IllegalStateException("сервер не повернув iq_id")
            session
        }
    }

    suspend fun closeSession(baseUrl: String, iqId: String) {
        withContext(Dispatchers.IO) {
            if (baseUrl.isBlank() || iqId.isBlank()) return@withContext
            try {
                val request = Request.Builder()
                    .url("${iqBaseUrl(baseUrl)}/api/iq/${iqSafeFileName(iqId, iqId)}")
                    .delete()
                    .build()
                iqHttp.newCall(request).execute().use { }
            } catch (_: Exception) {
            }
        }
    }

    suspend fun uploadRecording(
        baseUrl: String,
        file: File,
        rec: IqRecordingInfo,
    ): IqRecordingInfo = withContext(Dispatchers.IO) {
        if (baseUrl.isBlank()) throw IllegalStateException("немає з'єднання із сервером")
        if (!file.isFile) throw IllegalStateException("локальний IQ-файл відсутній")
        val rate = if (rec.sampleRate >= 8000.0) rec.sampleRate else 2_400_000.0
        val url = "${iqBaseUrl(baseUrl)}/api/iq/recordings/upload".toHttpUrl().newBuilder()
            .addQueryParameter("name", file.name)
            .addQueryParameter("id", rec.id)
            .addQueryParameter("sample_rate", String.format(Locale.US, "%.3f", rate))
            .addQueryParameter("center_freq", String.format(Locale.US, "%.3f", rec.centerFreq))
            .addQueryParameter("mode", rec.mode.ifBlank { "nfm" })
            .addQueryParameter("offset_hz", String.format(Locale.US, "%.3f", rec.offsetHz))
            .addQueryParameter("bandwidth_hz", String.format(Locale.US, "%.3f", rec.bandwidthHz))
            .addQueryParameter("fft", (if (rec.fft > 0) rec.fft else 1024).toString())
            .addQueryParameter("avg", (if (rec.avg > 0) rec.avg else 8).toString())
            .addQueryParameter("flatten", if (rec.flatten) "true" else "false")
            .addQueryParameter("created_at", rec.createdAt)
            .addQueryParameter("device_id", rec.deviceId)
            .addQueryParameter("device_name", rec.deviceName)
            .build()
        val request = Request.Builder()
            .url(url)
            .post(file.asRequestBody(IQ_OCTET))
            .build()
        iqHttp.newCall(request).execute().use { response ->
            val text = response.body?.string().orEmpty()
            if (!response.isSuccessful) throw IllegalStateException(iqErrorDetail(text, response.code))
            val json = JSONObject(text)
            val saved = IqRecordingInfo.fromJson(json)
            if (saved.id.isBlank()) throw IllegalStateException("сервер не повернув метадані IQ-запису")
            saved
        }
    }

    suspend fun downloadRecording(baseUrl: String, id: String, dest: File): Long =
        withContext(Dispatchers.IO) {
            if (baseUrl.isBlank()) throw IllegalStateException("немає з'єднання із сервером")
            dest.parentFile?.mkdirs()
            val tmp = File(dest.parentFile, dest.name + ".part")
            val request = Request.Builder()
                .url("${iqBaseUrl(baseUrl)}/api/iq/recordings/${iqSafeFileName(id, id)}/file")
                .get()
                .build()
            try {
                iqHttp.newCall(request).execute().use { response ->
                    if (!response.isSuccessful) {
                        val text = response.body?.string().orEmpty()
                        throw IllegalStateException(iqErrorDetail(text, response.code))
                    }
                    val body = response.body ?: throw IllegalStateException("порожня відповідь сервера")
                    var total = 0L
                    body.byteStream().use { input ->
                        tmp.outputStream().use { output ->
                            val buffer = ByteArray(256 * 1024)
                            while (true) {
                                val read = input.read(buffer)
                                if (read <= 0) break
                                output.write(buffer, 0, read)
                                total += read
                            }
                            output.flush()
                        }
                    }
                    if (total < 32L) throw IllegalStateException("сервер повернув порожній IQ-файл")
                    if (dest.exists()) dest.delete()
                    if (!tmp.renameTo(dest)) {
                        tmp.copyTo(dest, overwrite = true)
                        tmp.delete()
                    }
                    total
                }
            } catch (exc: Exception) {
                try {
                    if (tmp.exists()) tmp.delete()
                } catch (_: Exception) {
                }
                throw exc
            }
        }

    suspend fun spectrum(
        baseUrl: String,
        iqId: String,
        time: Double,
        fft: Int = 1024,
        avg: Int = 8,
        flatten: Boolean = false,
    ): IqSpectrum = withContext(Dispatchers.IO) {
        val url = "${iqBaseUrl(baseUrl)}/api/iq/${iqSafeFileName(iqId, iqId)}/spectrum"
            .toHttpUrl().newBuilder()
            .addQueryParameter("time", String.format(Locale.US, "%.3f", time))
            .addQueryParameter("fft", fft.toString())
            .addQueryParameter("avg", avg.toString())
            .addQueryParameter("flatten", if (flatten) "true" else "false")
            .build()
        iqHttp.newCall(Request.Builder().url(url).get().build()).execute().use { response ->
            val text = response.body?.string().orEmpty()
            if (!response.isSuccessful) throw IllegalStateException(iqErrorDetail(text, response.code))
            val json = JSONObject(text)
            IqSpectrum(
                iqId = json.optString("iq_id", iqId),
                time = json.optDouble("time", time),
                fft = json.optInt("fft", fft),
                sampleRate = json.optDouble("sample_rate", 0.0),
                centerFreq = json.optDouble("center_freq", 0.0),
                peakOffsetHz = json.optDouble("peak_offset_hz", 0.0),
                peakDb = json.optDouble("peak_db", 0.0),
                data = iqDecodeBase64(json.optString("data", "")),
            )
        }
    }

    suspend fun waterfall(
        baseUrl: String,
        iqId: String,
        rows: Int = 192,
        fft: Int = 1024,
        avg: Int = 8,
        flatten: Boolean = false,
    ): IqWaterfall = withContext(Dispatchers.IO) {
        val url = "${iqBaseUrl(baseUrl)}/api/iq/${iqSafeFileName(iqId, iqId)}/waterfall"
            .toHttpUrl().newBuilder()
            .addQueryParameter("rows", rows.toString())
            .addQueryParameter("fft", fft.toString())
            .addQueryParameter("avg", avg.toString())
            .addQueryParameter("flatten", if (flatten) "true" else "false")
            .build()
        iqHttp.newCall(Request.Builder().url(url).get().build()).execute().use { response ->
            val text = response.body?.string().orEmpty()
            if (!response.isSuccessful) throw IllegalStateException(iqErrorDetail(text, response.code))
            val json = JSONObject(text)
            val outRows = json.optInt("rows", rows)
            val outFft = json.optInt("fft", fft)
            IqWaterfall(
                iqId = json.optString("iq_id", iqId),
                rows = outRows,
                fft = outFft,
                sampleRate = json.optDouble("sample_rate", 0.0),
                centerFreq = json.optDouble("center_freq", 0.0),
                data = iqDecodeBase64(json.optString("data", "")),
            )
        }
    }

    suspend fun audio(
        baseUrl: String,
        iqId: String,
        start: Double,
        duration: Double,
        offsetHz: Double,
        mode: String,
        bandwidthHz: Double,
    ): ByteArray = withContext(Dispatchers.IO) {
        val url = "${iqBaseUrl(baseUrl)}/api/iq/${iqSafeFileName(iqId, iqId)}/audio"
            .toHttpUrl().newBuilder()
            .addQueryParameter("start", String.format(Locale.US, "%.4f", start))
            .addQueryParameter("duration", String.format(Locale.US, "%.3f", duration))
            .addQueryParameter("offset", String.format(Locale.US, "%.2f", offsetHz))
            .addQueryParameter("mode", mode)
            .addQueryParameter("bw", String.format(Locale.US, "%.2f", bandwidthHz))
            .build()
        iqHttp.newCall(Request.Builder().url(url).get().build()).execute().use { response ->
            val bytes = response.body?.bytes() ?: ByteArray(0)
            if (!response.isSuccessful) {
                throw IllegalStateException(iqErrorDetail(bytes.toString(Charsets.UTF_8), response.code))
            }
            bytes
        }
    }

    suspend fun scan(
        baseUrl: String,
        iqId: String,
        fft: Int = 4096,
        thresholdDb: Double = 10.0,
    ): List<IqScanSignal> = withContext(Dispatchers.IO) {
        val url = "${iqBaseUrl(baseUrl)}/api/iq/${iqSafeFileName(iqId, iqId)}/scan"
            .toHttpUrl().newBuilder()
            .addQueryParameter("fft", fft.toString())
            .addQueryParameter("threshold_db", String.format(Locale.US, "%.1f", thresholdDb))
            .build()
        iqHttp.newCall(Request.Builder().url(url).get().build()).execute().use { response ->
            val text = response.body?.string().orEmpty()
            if (!response.isSuccessful) throw IllegalStateException(iqErrorDetail(text, response.code))
            val array = JSONObject(text).optJSONArray("signals") ?: JSONArray()
            val out = mutableListOf<IqScanSignal>()
            for (index in 0 until array.length()) {
                val item = array.optJSONObject(index) ?: continue
                out.add(
                    IqScanSignal(
                        offsetHz = item.optDouble("offset_hz", 0.0),
                        freqHz = if (item.isNull("freq_hz")) null else item.optDouble("freq_hz", 0.0),
                        db = item.optDouble("db", 0.0),
                        bandwidthHz = item.optDouble("bandwidth_hz", 0.0),
                    )
                )
            }
            out
        }
    }
}

suspend fun syncIqRows(
    baseUrl: String,
    rows: List<IqRow>,
    selectedIds: List<String>,
    clientDir: File,
    onProgress: suspend (String) -> Unit = {},
): IqSyncResult = withContext(Dispatchers.IO) {
    val byId = rows.associateBy { it.rec.id }
    val ids = selectedIds.distinct().filter { it.isNotBlank() }
    var downloaded = 0
    var uploaded = 0
    var skipped = 0
    var failed = 0
    var lastError = ""
    for ((index, id) in ids.withIndex()) {
        val row = byId[id] ?: continue
        val fallbackName = if (id.isNotBlank()) "$id.cu8" else "recording.cu8"
        val fileName = iqSafeFileName(
            row.rec.file.ifBlank { row.rec.name.ifBlank { fallbackName } }, fallbackName
        )
        val dest = if (row.onClient && row.localPath.isNotBlank()) {
            File(row.localPath)
        } else {
            File(clientDir, fileName)
        }
        try {
            if (row.onServer) {
                if (baseUrl.isBlank()) throw IllegalStateException("немає з'єднання із сервером")
                val expected = row.rec.sizeBytes
                if (row.onClient && dest.isFile && (expected <= 0L || dest.length() == expected)) {
                    writeLocalIqSidecar(clientDir, row.rec, dest.name)
                    skipped++
                    continue
                }
                onProgress("Синхронізація з сервера ${index + 1}/${ids.size}: ${dest.name}")
                IqRest.downloadRecording(baseUrl, id, dest)
                writeLocalIqSidecar(clientDir, row.rec, dest.name)
                downloaded++
            } else if (row.onClient) {
                if (baseUrl.isBlank()) throw IllegalStateException("немає з'єднання із сервером")
                if (!dest.isFile) throw IllegalStateException("локальний IQ-файл відсутній")
                onProgress("Синхронізація на сервер ${index + 1}/${ids.size}: ${dest.name}")
                val saved = IqRest.uploadRecording(baseUrl, dest, row.rec)
                if (row.rec.id.isNotBlank() && saved.id.isNotBlank() && row.rec.id != saved.id) {
                    try {
                        File(clientDir, "${iqSafeFileName(row.rec.id, "recording")}.json").delete()
                    } catch (_: Exception) {
                    }
                }
                writeLocalIqSidecar(clientDir, saved, dest.name)
                uploaded++
            }
        } catch (exc: Exception) {
            failed++
            lastError = exc.message ?: exc.toString()
        }
    }
    IqSyncResult(
        downloaded = downloaded,
        uploaded = uploaded,
        skipped = skipped,
        failed = failed,
        lastError = lastError,
    )
}

suspend fun syncIqRowsWithRefresh(
    baseUrl: String,
    rows: List<IqRow>,
    selectedIds: List<String>,
    clientDir: File,
    onProgress: suspend (String) -> Unit = {},
): Pair<List<IqRow>, IqSyncResult> {
    val result = syncIqRows(baseUrl, rows, selectedIds, clientDir, onProgress)
    val server = if (baseUrl.isNotBlank()) {
        try {
            IqRest.fetchRecordings(baseUrl)
        } catch (_: Exception) {
            rows.filter { it.onServer }.map { it.rec }
        }
    } else {
        rows.filter { it.onServer }.map { it.rec }
    }
    return buildIqRows(server, clientDir) to result
}

suspend fun uploadIqRowToServer(
    baseUrl: String,
    row: IqRow,
    clientDir: File,
): IqRecordingInfo {
    val src = File(
        row.localPath.ifBlank {
            File(clientDir, row.rec.file.ifBlank { row.rec.name }).absolutePath
        }
    )
    val saved = IqRest.uploadRecording(baseUrl, src, row.rec)
    if (row.rec.id.isNotBlank() && saved.id.isNotBlank() && row.rec.id != saved.id) {
        try {
            File(clientDir, "${iqSafeFileName(row.rec.id, "recording")}.json").delete()
        } catch (_: Exception) {
        }
    }
    writeLocalIqSidecar(clientDir, saved, src.name)
    return saved
}

suspend fun deleteIqRows(
    baseUrl: String,
    kind: String,
    rows: List<IqRow>,
    clientDir: File,
): String = withContext(Dispatchers.IO) {
    var removed = 0
    var failed = 0
    var lastError = ""
    if (kind == "server") {
        for (row in rows) {
            if (!row.onServer || row.rec.id.isBlank()) continue
            try {
                if (baseUrl.isNotBlank() && IqRest.deleteRecording(baseUrl, row.rec.id)) {
                    removed++
                } else {
                    failed++
                }
            } catch (exc: Exception) {
                failed++
                lastError = exc.message ?: exc.toString()
            }
        }
        val text = "Видалено IQ-записів із сервера: $removed" +
            if (failed > 0) "; не вдалося: $failed" + if (lastError.isNotBlank()) " ($lastError)" else "" else ""
        text
    } else {
        for (row in rows) {
            if (!row.onClient) continue
            try {
                deleteLocalIqRow(row, clientDir)
                removed++
            } catch (exc: Exception) {
                failed++
                lastError = exc.message ?: exc.toString()
            }
        }
        "Видалено IQ-записів з клієнта: $removed" +
            if (failed > 0) "; не вдалося: $failed" + if (lastError.isNotBlank()) " ($lastError)" else "" else ""
    }
}
