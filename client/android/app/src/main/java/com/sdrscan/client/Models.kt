package com.sdrscan.client

import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.roundToLong

data class ScanEntry(
    val kind: String = "freq",
    val freqMhz: Double? = 145.5,
    val startMhz: Double? = null,
    val endMhz: Double? = null,
    val stepKhz: Double = 12.5,
    val mode: String = "nfm",
    val name: String? = null,
    val enabled: Boolean = true,
)

data class Profile(
    val name: String = "default",
    val entries: List<ScanEntry> = emptyList(),
    val squelchDb: Double = 6.0,
    val minSignalMs: Int = 400,
    val hangMs: Int = 1200,
    val settleMs: Int = 60,
    val measureMs: Int = 80,
) {
    fun toJson(): JSONObject {
        val array = JSONArray()
        entries.forEach { entry ->
            val json = JSONObject()
            json.put("kind", entry.kind)
            json.put(
                "freq",
                if (entry.kind == "freq" && entry.freqMhz != null)
                    (entry.freqMhz * 1e6).roundToLong() else JSONObject.NULL
            )
            json.put(
                "start",
                if (entry.kind == "range" && entry.startMhz != null)
                    (entry.startMhz * 1e6).roundToLong() else JSONObject.NULL
            )
            json.put(
                "end",
                if (entry.kind == "range" && entry.endMhz != null)
                    (entry.endMhz * 1e6).roundToLong() else JSONObject.NULL
            )
            json.put("step", (entry.stepKhz * 1000.0).roundToLong())
            json.put("mode", entry.mode)
            json.put("name", entry.name ?: JSONObject.NULL)
            json.put("enabled", entry.enabled)
            array.put(json)
        }

        return JSONObject()
            .put("name", name)
            .put("entries", array)
            .put("squelch_db", squelchDb)
            .put("min_signal_ms", minSignalMs)
            .put("hang_ms", hangMs)
            .put("settle_ms", settleMs)
            .put("measure_ms", measureMs)
    }

    companion object {
        fun fromJson(json: JSONObject): Profile {
            val entries = mutableListOf<ScanEntry>()
            val array = json.optJSONArray("entries") ?: JSONArray()
            for (index in 0 until array.length()) {
                val item = array.getJSONObject(index)
                entries.add(
                    ScanEntry(
                        kind = item.optString("kind", "freq"),
                        freqMhz = if (item.isNull("freq")) null else item.optDouble("freq") / 1e6,
                        startMhz = if (item.isNull("start")) null else item.optDouble("start") / 1e6,
                        endMhz = if (item.isNull("end")) null else item.optDouble("end") / 1e6,
                        stepKhz = item.optDouble("step", 12500.0) / 1000.0,
                        mode = item.optString("mode", "nfm"),
                        name = if (item.isNull("name")) null else item.optString("name"),
                        enabled = item.optBoolean("enabled", true),
                    )
                )
            }

            return Profile(
                name = json.optString("name", "default"),
                entries = entries,
                squelchDb = json.optDouble("squelch_db", 6.0),
                minSignalMs = json.optInt("min_signal_ms", 400),
                hangMs = json.optInt("hang_ms", 1200),
                settleMs = json.optInt("settle_ms", 60),
                measureMs = json.optInt("measure_ms", 80),
            )
        }
    }
}

data class DecoderStatus(
    val available: Boolean = false,
    val running: Boolean = false,
    val mode: String = "",
    val trunking: Boolean = false,
    val sync: Boolean = false,
    val tg: Int? = null,
    val src: Int? = null,
    val nac: String? = null,
    val ran: Int? = null,
    val cc: Int? = null,
) {
    companion object {
        fun fromJson(json: JSONObject?): DecoderStatus? {
            if (json == null || json == JSONObject.NULL) return null
            fun optIntOrNull(key: String): Int? =
                if (json.has(key) && !json.isNull(key)) json.optInt(key) else null
            return DecoderStatus(
                available = json.optBoolean("available", false),
                running = json.optBoolean("running", false),
                mode = json.optString("mode", ""),
                trunking = json.optBoolean("trunking", false),
                sync = json.optBoolean("sync", false),
                tg = optIntOrNull("tg"),
                src = optIntOrNull("src"),
                nac = if (json.has("nac") && !json.isNull("nac")) json.optString("nac", "") else null,
                ran = optIntOrNull("ran"),
                cc = optIntOrNull("cc"),
            )
        }
    }
}

data class Status(
    val state: String = "idle",
    val freq: Long = 0,
    val mode: String = "nfm",
    val rssi: Double = -100.0,
    val snr: Double = 0.0,
    val noiseFloor: Double = -80.0,
    val manualRecord: Boolean = false,
    val decoder: DecoderStatus? = null,
) {
    companion object {
        fun fromJson(json: JSONObject) = Status(
            state = json.optString("state", "idle"),
            freq = json.optLong("freq", 0),
            mode = json.optString("mode", "nfm"),
            rssi = json.optDouble("rssi", -100.0),
            snr = json.optDouble("snr", 0.0),
            noiseFloor = json.optDouble("noise_floor", -80.0),
            manualRecord = json.optBoolean("manual_record", false),
            decoder = DecoderStatus.fromJson(json.optJSONObject("decoder")),
        )
    }
}

data class Recording(
    val id: String,
    val freq: Long,
    val mode: String,
    val name: String?,
    val startedAt: String,
    val durationMs: Int,
    val sizeBytes: Long,
) {
    fun display(): String {
        val mhz = String.format("%.4f MHz", freq / 1e6)
        val label = if (name.isNullOrBlank()) mhz else "$name ($mhz)"
        val duration = if (durationMs > 0) String.format("%.1fs", durationMs / 1000.0) else "запис…"
        return "${whenText(startedAt)}   $label   ${mode.uppercase()}   $duration"
    }

    companion object {
        fun fromJson(json: JSONObject) = Recording(
            id = json.optString("id"),
            freq = json.optLong("freq"),
            mode = json.optString("mode", "nfm"),
            name = if (json.isNull("name")) null else json.optString("name"),
            startedAt = json.optString("started_at"),
            durationMs = json.optInt("duration_ms"),
            sizeBytes = json.optLong("size_bytes"),
        )
    }
}

data class LocalRecording(
    val id: String,
    val freq: Long,
    val mode: String,
    val name: String?,
    val startedAt: String,
    val durationMs: Int,
    val source: String,
    val path: String = "",
) {
    fun display(): String {
        val mhz = String.format("%.4f MHz", freq / 1e6)
        val label = if (name.isNullOrBlank()) mhz else "$name ($mhz)"
        val duration = if (durationMs > 0) String.format("%.1fs", durationMs / 1000.0) else "запис…"
        return "${whenText(startedAt)}   $label   ${mode.uppercase()}   $duration   $source"
    }

    fun toJson() = JSONObject()
        .put("id", id)
        .put("freq", freq)
        .put("mode", mode)
        .put("name", name ?: JSONObject.NULL)
        .put("started_at", startedAt)
        .put("duration_ms", durationMs)
        .put("source", source)
        .put("path", path)

    companion object {
        fun fromJson(json: JSONObject) = LocalRecording(
            id = json.optString("id"),
            freq = json.optLong("freq"),
            mode = json.optString("mode", "nfm"),
            name = if (json.isNull("name")) null else json.optString("name"),
            startedAt = json.optString("started_at"),
            durationMs = json.optInt("duration_ms"),
            source = json.optString("source", "local"),
            path = json.optString("path"),
        )
    }
}

fun whenText(iso: String): String = try {
    java.time.OffsetDateTime.parse(iso)
        .atZoneSameInstant(java.time.ZoneId.systemDefault())
        .format(java.time.format.DateTimeFormatter.ofPattern("dd.MM.yyyy HH:mm:ss"))
} catch (_: Exception) {
    iso
}
