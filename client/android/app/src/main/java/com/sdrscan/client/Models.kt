// SPDX-License-Identifier: GPL-3.0-or-later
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
    val ignoredFreqs: List<Long> = emptyList(),
    val squelchDb: Double = 8.5,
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

        val ignored = JSONArray()
        ignoredFreqs.forEach { ignored.put(it) }

        return JSONObject()
            .put("name", name)
            .put("entries", array)
            .put("ignored_freqs", ignored)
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

            val ignored = mutableListOf<Long>()
            val ignoredArray = json.optJSONArray("ignored_freqs") ?: JSONArray()
            for (index in 0 until ignoredArray.length()) {
                ignored.add(ignoredArray.optLong(index))
            }

            return Profile(
                name = json.optString("name", "default"),
                entries = entries,
                ignoredFreqs = ignored,
                squelchDb = json.optDouble("squelch_db", 8.5),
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

data class SpectrumMsg(
    val freq: Long = 0,
    val tuned: Long = 0,
    val offset: Double = 0.0,
    val mode: String = "nfm",
    val sr: Double = 240000.0,
    val bins: Int = 0,
    val lo: Double = -10.0,
    val hi: Double = 30.0,
    val squelchDb: Double? = null,
    val data: ByteArray = ByteArray(0),
) {
    companion object {
        fun fromJson(json: JSONObject): SpectrumMsg {
            val raw = try {
                android.util.Base64.decode(json.optString("data", ""), android.util.Base64.DEFAULT)
            } catch (_: Exception) {
                ByteArray(0)
            }
            return SpectrumMsg(
                freq = json.optLong("freq", 0),
                tuned = json.optLong("tuned", 0),
                offset = json.optDouble("offset", 0.0),
                mode = json.optString("mode", "nfm"),
                sr = json.optDouble("sr", 240000.0),
                bins = json.optInt("bins", raw.size),
                lo = json.optDouble("lo", -10.0),
                hi = json.optDouble("hi", 30.0),
                squelchDb = if (json.has("squelch_db") && !json.isNull("squelch_db")) json.optDouble("squelch_db") else null,
                data = raw,
            )
        }
    }
}

data class SpanChoice(
    val percent: Double = 0.0,
    val spanHz: Long = 0L,
) {
    companion object {
        fun fromJson(json: JSONObject) = SpanChoice(
            percent = json.optDouble("percent", 0.0),
            spanHz = json.optLong("span_hz", 0L),
        )
    }
}

data class SdrDeviceInfo(
    val id: String = "",
    val name: String = "",
    val driver: String = "",
    val tuner: String = "",
    val sampleRate: Int = 0,
    val maxSampleRate: Int = 0,
    val connected: Boolean = true,
    val workRole: String = "both",
    val activity: String = "",
    val desiredRate: Int = 0,
    val rateChoices: List<Int> = emptyList(),
    val centerHz: Double = 0.0,
    val spanHz: Double = 0.0,
) {
    companion object {
        fun fromJson(json: JSONObject): SdrDeviceInfo {
            val sr = json.optInt("sample_rate", 0)
            val rates = mutableListOf<Int>()
            json.optJSONArray("rate_choices")?.let { array ->
                for (index in 0 until array.length()) {
                    val value = array.optInt(index, 0)
                    if (value > 0) rates.add(value)
                }
            }
            return SdrDeviceInfo(
                id = json.optString("id", ""),
                name = json.optString("name", ""),
                driver = json.optString("driver", ""),
                tuner = json.optString("tuner", ""),
                sampleRate = sr,
                maxSampleRate = json.optInt("max_sample_rate", 0),
                connected = if (json.has("connected") && !json.isNull("connected"))
                    json.optBoolean("connected", true) else true,
                workRole = json.optString("work_role", "both").ifBlank { "both" },
                activity = json.optString("activity", ""),
                desiredRate = json.optInt("desired_rate", sr),
                rateChoices = rates,
                centerHz = json.optDouble("center_hz", 0.0),
                spanHz = json.optDouble("span_hz", 0.0),
            )
        }
    }
}

data class UvdMessage(
    val id: Long = 0,
    val time: String = "",
    val type: String = "",
    val raw: String = "",
    val details: String = "",
) {
    companion object {
        fun fromJson(json: JSONObject) = UvdMessage(
            id = json.optLong("id", 0),
            time = json.optString("time", ""),
            type = json.optString("type", ""),
            raw = json.optString("raw", ""),
            details = json.optString("details", ""),
        )
    }
}

data class UvdState(
    val selected: Boolean = false,
    val running: Boolean = false,
    val status: String = "",
    val scannerId: String = "",
    val scannerName: String = "",
    val freqHz: Long = 740_000_000L,
    val sampleRate: Int = 0,
    val messagesTotal: Long = 0,
    val messages: List<UvdMessage> = emptyList(),
) {
    companion object {
        fun fromJson(json: JSONObject?): UvdState? {
            if (json == null) return null
            val messages = mutableListOf<UvdMessage>()
            json.optJSONArray("messages")?.let { array ->
                for (index in 0 until array.length()) {
                    array.optJSONObject(index)?.let { messages.add(UvdMessage.fromJson(it)) }
                }
            }
            return UvdState(
                selected = json.optBoolean("selected", false),
                running = json.optBoolean("running", false),
                status = json.optString("status", ""),
                scannerId = json.optString("scanner_id", ""),
                scannerName = json.optString("scanner_name", ""),
                freqHz = json.optLong("freq_hz", 740_000_000L),
                sampleRate = json.optInt("sample_rate", 0),
                messagesTotal = json.optLong("messages_total", 0),
                messages = messages,
            )
        }
    }
}

data class PanoramaSlice(
    val id: String = "",
    val name: String = "",
    val driver: String = "",
    val centerHz: Double = 0.0,
    val spanHz: Double = 0.0,
    val loHz: Double = 0.0,
    val hiHz: Double = 0.0,
) {
    companion object {
        fun fromJson(json: JSONObject) = PanoramaSlice(
            id = json.optString("id", ""),
            name = json.optString("name", ""),
            driver = json.optString("driver", ""),
            centerHz = json.optDouble("center_hz", 0.0),
            spanHz = json.optDouble("span_hz", 0.0),
            loHz = json.optDouble("lo_hz", 0.0),
            hiHz = json.optDouble("hi_hz", 0.0),
        )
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
    val gainDb: Double? = null,
    val fft: Int? = null,
    val bandwidthHz: Int? = null,
    val bandwidthByMode: Map<String, Int> = emptyMap(),
    val sampleRate: Int? = null,
    val spectrumAvg: Int? = null,
    val spectrumFlatten: Boolean? = null,
    val squelchDb: Double? = null,
    val noiseGate: Boolean? = null,
    val multi: Boolean? = null,
    val connectedDevices: Int? = null,
    val multiOverlapPercent: Double? = null,
    val spanChoices: List<SpanChoice> = emptyList(),
    val panoramaSlices: List<PanoramaSlice> = emptyList(),
    val devices: List<SdrDeviceInfo> = emptyList(),
    val uvd: UvdState? = null,
) {
    companion object {
        fun fromJson(json: JSONObject): Status {
            val device = json.optJSONObject("device")
            val gain = if (device != null && device.has("gain_db") && !device.isNull("gain_db"))
                device.optDouble("gain_db") else null
            val bws = mutableMapOf<String, Int>()
            json.optJSONObject("bandwidth_by_mode")?.let { obj ->
                val keys = obj.keys()
                while (keys.hasNext()) {
                    val key = keys.next()
                    bws[key] = obj.optInt(key, 0)
                }
            }
            val choices = mutableListOf<SpanChoice>()
            json.optJSONArray("span_choices")?.let { array ->
                for (index in 0 until array.length()) {
                    array.optJSONObject(index)?.let { choices.add(SpanChoice.fromJson(it)) }
                }
            }
            val panoramaSlices = mutableListOf<PanoramaSlice>()
            json.optJSONArray("panorama_slices")?.let { array ->
                for (index in 0 until array.length()) {
                    array.optJSONObject(index)?.let { panoramaSlices.add(PanoramaSlice.fromJson(it)) }
                }
            }
            val devices = mutableListOf<SdrDeviceInfo>()
            json.optJSONArray("devices")?.let { array ->
                for (index in 0 until array.length()) {
                    array.optJSONObject(index)?.let { devices.add(SdrDeviceInfo.fromJson(it)) }
                }
            }
            return Status(
                state = json.optString("state", "idle"),
                freq = json.optLong("freq", 0),
                mode = json.optString("mode", "nfm"),
                rssi = json.optDouble("rssi", -100.0),
                snr = json.optDouble("snr", 0.0),
                noiseFloor = json.optDouble("noise_floor", -80.0),
                manualRecord = json.optBoolean("manual_record", false),
                decoder = DecoderStatus.fromJson(json.optJSONObject("decoder")),
                gainDb = gain,
                fft = if (json.has("fft")) json.optInt("fft", 1024) else null,
                bandwidthHz = if (json.has("bandwidth_hz")) json.optInt("bandwidth_hz", 12500) else null,
                bandwidthByMode = bws,
                sampleRate = if (json.has("sample_rate")) json.optInt("sample_rate", 240000) else null,
                spectrumAvg = if (json.has("spectrum_avg")) json.optInt("spectrum_avg", 8) else null,
                spectrumFlatten = if (json.has("spectrum_flatten")) json.optBoolean("spectrum_flatten", true) else null,
                squelchDb = if (json.has("squelch_db") && !json.isNull("squelch_db")) json.optDouble("squelch_db") else null,
                noiseGate = if (json.has("noise_gate")) json.optBoolean("noise_gate", true) else null,
                multi = if (json.has("multi") && !json.isNull("multi")) json.optBoolean("multi", false) else null,
                connectedDevices = if (json.has("connected_devices") && !json.isNull("connected_devices"))
                    json.optInt("connected_devices") else null,
                multiOverlapPercent = if (json.has("multi_overlap_percent") && !json.isNull("multi_overlap_percent"))
                    json.optDouble("multi_overlap_percent") else null,
                spanChoices = choices,
                panoramaSlices = panoramaSlices,
                devices = devices,
                uvd = UvdState.fromJson(json.optJSONObject("uvd")),
            )
        }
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
    val wideband: Boolean = false,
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
            wideband = json.optBoolean("wideband", false),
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
