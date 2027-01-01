// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import org.json.JSONArray
import org.json.JSONObject
import java.util.Locale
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
    val bandSearch: Boolean = false,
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
    val maxRecordSeconds: Int = 0,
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
            json.put("band_search", entry.bandSearch && entry.kind == "freq")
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
            .put("max_record_seconds", maxRecordSeconds)
    }

    companion object {
        fun fromJson(json: JSONObject): Profile {
            val entries = mutableListOf<ScanEntry>()
            val array = json.optJSONArray("entries") ?: JSONArray()
            for (index in 0 until array.length()) {
                val item = array.optJSONObject(index) ?: continue
                fun mhz(key: String): Double? {
                    if (item.isNull(key)) return null
                    val raw = item.optDouble(key)
                    return if (raw.isFinite()) raw / 1e6 else null
                }
                val rawStep = item.optDouble("step", 12500.0)
                entries.add(
                    ScanEntry(
                        kind = item.optString("kind", "freq").ifBlank { "freq" },
                        freqMhz = mhz("freq"),
                        startMhz = mhz("start"),
                        endMhz = mhz("end"),
                        stepKhz = if (rawStep.isFinite() && rawStep > 0.0) rawStep / 1000.0 else 12.5,
                        mode = item.optString("mode", "nfm").ifBlank { "nfm" },
                        name = if (item.isNull("name")) null else item.optString("name"),
                        enabled = item.optBoolean("enabled", true),
                        bandSearch = item.optBoolean("band_search", false),
                    )
                )
            }

            val ignored = mutableListOf<Long>()
            val ignoredArray = json.optJSONArray("ignored_freqs") ?: JSONArray()
            for (index in 0 until ignoredArray.length()) {
                ignored.add(ignoredArray.optLong(index))
            }

            val squelch = json.optDouble("squelch_db", 8.5)
            return Profile(
                name = json.optString("name", "default").ifBlank { "default" },
                entries = entries,
                ignoredFreqs = ignored,
                squelchDb = if (squelch.isFinite()) squelch else 8.5,
                minSignalMs = json.optInt("min_signal_ms", 400),
                hangMs = json.optInt("hang_ms", 1200),
                settleMs = json.optInt("settle_ms", 60),
                measureMs = json.optInt("measure_ms", 80),
                maxRecordSeconds = json.optInt("max_record_seconds", 0),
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
    val gainMaxDb: Double = 50.0,
    val lnaChoices: List<Double> = emptyList(),
    val lnaDb: Double? = null,
    val vgaSupported: Boolean = true,
    val vgaDb: Double? = null,
    val vgaMin: Double = 0.0,
    val vgaMax: Double = 62.0,
    val vgaStep: Double = 2.0,
    val ampSupported: Boolean = false,
    val amp: Boolean = false,
    val antennaSupported: Boolean = false,
    val antennaOptions: List<String> = emptyList(),
    val antenna: String = "",
    val basebandFilterSupported: Boolean = false,
    val basebandFilterChoices: List<Double> = emptyList(),
    val basebandFilterHz: Double? = null,
    val biasTeeSupported: Boolean = false,
    val biasTee: Boolean = false,
    val ppmSupported: Boolean = false,
    val ppm: Double = 0.0,
    val offsetTuningSupported: Boolean = false,
    val offsetTuning: Boolean = false,
    val directSamplingSupported: Boolean = false,
    val directSampling: Int = 0,
    val digitalAgcSupported: Boolean = false,
    val digitalAgc: Boolean = false,
    val wireFormatSupported: Boolean = false,
    val wireFormatOptions: List<String> = emptyList(),
    val wireFormat: String = "sc16",
    val numRecvFramesSupported: Boolean = false,
    val numRecvFramesOptions: List<Int> = emptyList(),
    val numRecvFrames: Int? = null,
    val recvFrameSizeSupported: Boolean = false,
    val recvFrameSizeOptions: List<Int> = emptyList(),
    val recvFrameSize: Int? = null,
    val masterClockRateSupported: Boolean = false,
    val masterClockRateChoices: List<Long> = emptyList(),
    val masterClockRate: Long? = null,
    val clockSourceSupported: Boolean = false,
    val clockSourceOptions: List<String> = emptyList(),
    val clockSource: String = "internal",
    val timeSourceSupported: Boolean = false,
    val timeSourceOptions: List<String> = emptyList(),
    val timeSource: String = "internal",
) {
    companion object {
        private fun stringList(json: JSONObject, key: String): List<String> {
            val array = json.optJSONArray(key) ?: return emptyList()
            val out = mutableListOf<String>()
            for (index in 0 until array.length()) {
                val text = array.optString(index, "").trim()
                if (text.isNotEmpty()) out.add(text)
            }
            return out
        }

        private fun doubleList(json: JSONObject, key: String): List<Double> {
            val array = json.optJSONArray(key) ?: return emptyList()
            val out = mutableListOf<Double>()
            for (index in 0 until array.length()) {
                if (!array.isNull(index)) out.add(array.optDouble(index, 0.0))
            }
            return out
        }

        private fun intList(json: JSONObject, key: String): List<Int> {
            val array = json.optJSONArray(key) ?: return emptyList()
            val out = mutableListOf<Int>()
            for (index in 0 until array.length()) {
                val value = array.optInt(index, 0)
                if (value > 0) out.add(value)
            }
            return out
        }

        private fun longList(json: JSONObject, key: String): List<Long> {
            val array = json.optJSONArray(key) ?: return emptyList()
            val out = mutableListOf<Long>()
            for (index in 0 until array.length()) {
                val value = array.optLong(index, 0L)
                if (value > 0L) out.add(value)
            }
            return out
        }

        private fun nullableDouble(json: JSONObject, key: String): Double? =
            if (json.has(key) && !json.isNull(key)) json.optDouble(key, 0.0) else null

        private fun nullableInt(json: JSONObject, key: String): Int? =
            if (json.has(key) && !json.isNull(key)) json.optInt(key, 0) else null

        private fun nullableLong(json: JSONObject, key: String): Long? =
            if (json.has(key) && !json.isNull(key)) json.optLong(key, 0L) else null

        fun fromJson(json: JSONObject): SdrDeviceInfo {
            val sr = json.optInt("sample_rate", 0)
            val rates = intList(json, "rate_choices")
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
                gainMaxDb = json.optDouble("gain_max_db", 50.0),
                lnaChoices = doubleList(json, "lna_choices"),
                lnaDb = nullableDouble(json, "lna_db"),
                vgaSupported = json.optBoolean("vga_supported", true),
                vgaDb = nullableDouble(json, "vga_db"),
                vgaMin = json.optDouble("vga_min", 0.0),
                vgaMax = json.optDouble("vga_max", 62.0),
                vgaStep = json.optDouble("vga_step", 2.0),
                ampSupported = json.optBoolean("amp_supported", false),
                amp = json.optBoolean("amp", false),
                antennaSupported = json.optBoolean("antenna_supported", false),
                antennaOptions = stringList(json, "antenna_options"),
                antenna = json.optString("antenna", ""),
                basebandFilterSupported = json.optBoolean("baseband_filter_supported", false),
                basebandFilterChoices = doubleList(json, "baseband_filter_choices"),
                basebandFilterHz = nullableDouble(json, "baseband_filter_hz"),
                biasTeeSupported = json.optBoolean("bias_tee_supported", false),
                biasTee = json.optBoolean("bias_tee", false),
                ppmSupported = json.optBoolean("ppm_supported", false),
                ppm = json.optDouble("ppm", 0.0),
                offsetTuningSupported = json.optBoolean("offset_tuning_supported", false),
                offsetTuning = json.optBoolean("offset_tuning", false),
                directSamplingSupported = json.optBoolean("direct_sampling_supported", false),
                directSampling = json.optInt("direct_sampling", 0),
                digitalAgcSupported = json.optBoolean("digital_agc_supported", false),
                digitalAgc = json.optBoolean("digital_agc", false),
                wireFormatSupported = json.optBoolean("wire_format_supported", false),
                wireFormatOptions = stringList(json, "wire_format_options"),
                wireFormat = json.optString("wire_format", "sc16"),
                numRecvFramesSupported = json.optBoolean("num_recv_frames_supported", false),
                numRecvFramesOptions = intList(json, "num_recv_frames_options"),
                numRecvFrames = nullableInt(json, "num_recv_frames"),
                recvFrameSizeSupported = json.optBoolean("recv_frame_size_supported", false),
                recvFrameSizeOptions = intList(json, "recv_frame_size_options"),
                recvFrameSize = nullableInt(json, "recv_frame_size"),
                masterClockRateSupported = json.optBoolean("master_clock_rate_supported", false),
                masterClockRateChoices = longList(json, "master_clock_rate_choices"),
                masterClockRate = nullableLong(json, "master_clock_rate"),
                clockSourceSupported = json.optBoolean("clock_source_supported", false),
                clockSourceOptions = stringList(json, "clock_source_options"),
                clockSource = json.optString("clock_source", "internal"),
                timeSourceSupported = json.optBoolean("time_source_supported", false),
                timeSourceOptions = stringList(json, "time_source_options"),
                timeSource = json.optString("time_source", "internal"),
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

data class ScanTileInfo(
    val centerHz: Long = 0,
    val spanHz: Double = 0.0,
    val lowHz: Double = 0.0,
    val highHz: Double = 0.0,
    val bandSearch: Boolean = false,
    val entryFreq: Long? = null,
    val name: String? = null,
    val mode: String = "",
) {
    companion object {
        fun fromJson(json: JSONObject) = ScanTileInfo(
            centerHz = json.optLong("center_hz", 0),
            spanHz = json.optDouble("span_hz", 0.0),
            lowHz = json.optDouble("low_hz", 0.0),
            highHz = json.optDouble("high_hz", 0.0),
            bandSearch = json.optBoolean("band_search", false),
            entryFreq = if (json.has("entry_freq") && !json.isNull("entry_freq")) json.optLong("entry_freq") else null,
            name = if (json.isNull("name")) null else json.optString("name"),
            mode = json.optString("mode", ""),
        )
    }
}

data class ActiveChannelInfo(
    val freq: Long = 0,
    val mode: String = "",
    val name: String? = null,
    val state: String = "",
    val snr: Double? = null,
    val spectralSnr: Double? = null,
    val bandSearch: Boolean = false,
    val kind: String = "",
    val gateKind: String = "",
    val signalMs: Long = 0,
    val evalMs: Long = 0,
    val sharePct: Double? = null,
    val rejectReason: String? = null,
) {
    companion object {
        private fun optDoubleOrNull(json: JSONObject, key: String): Double? =
            if (json.has(key) && !json.isNull(key)) {
                val v = json.optDouble(key, Double.NaN)
                if (v.isFinite()) v else null
            } else null

        fun fromJson(json: JSONObject) = ActiveChannelInfo(
            freq = json.optLong("freq", 0),
            mode = json.optString("mode", ""),
            name = if (json.isNull("name")) null else json.optString("name"),
            state = json.optString("state", ""),
            snr = optDoubleOrNull(json, "snr"),
            spectralSnr = optDoubleOrNull(json, "spectral_snr"),
            bandSearch = json.optBoolean("band_search", false),
            kind = json.optString("kind", ""),
            gateKind = json.optString("gate_kind", ""),
            signalMs = json.optLong("signal_ms", 0),
            evalMs = json.optLong("eval_ms", 0),
            sharePct = optDoubleOrNull(json, "share_pct"),
            rejectReason = if (json.isNull("reject_reason")) null else json.optString("reject_reason"),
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
    val widebandScanChannels: Int? = null,
    val widebandTilePercent: Double? = null,
    val widebandNearestPeak: Boolean? = null,
    val recordFilter: JSONObject? = null,
    val recordFilterBuiltins: JSONObject? = null,
    val recordFilterPresets: JSONObject? = null,
    val channelFilterWindow: String? = null,
    val channelFilterOrder: Int? = null,
    val filterAudio: Boolean? = null,
    val spectrumFps: String? = null,
    val scanTile: ScanTileInfo? = null,
    val activeChannels: List<ActiveChannelInfo> = emptyList(),
    val multi: Boolean? = null,
    val connectedDevices: Int? = null,
    val multiOverlapPercent: Double? = null,
    val spanChoices: List<SpanChoice> = emptyList(),
    val panoramaSlices: List<PanoramaSlice> = emptyList(),
    val devices: List<SdrDeviceInfo> = emptyList(),
    val gainMaxDb: Double = 50.0,
    val uvd: UvdState? = null,
) {
    companion object {
        fun fromJson(json: JSONObject): Status {
            val device = json.optJSONObject("device")
            val rawGain = if (device != null && device.has("gain_db") && !device.isNull("gain_db"))
                device.optDouble("gain_db") else Double.NaN
            val gain = if (rawGain.isFinite()) rawGain else null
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
            val connectedGainMax = devices.filter { it.connected }
                .map { it.gainMaxDb }
                .filter { it.isFinite() && it > 0.0 }
                .minOrNull()
            var gainMaxDb = if (json.has("gain_max_db") && !json.isNull("gain_max_db"))
                json.optDouble("gain_max_db", connectedGainMax ?: 50.0)
            else connectedGainMax ?: 50.0
            if (!gainMaxDb.isFinite() || gainMaxDb <= 0.0) gainMaxDb = 50.0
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
                spectrumFlatten = if (json.has("spectrum_flatten")) json.optBoolean("spectrum_flatten", false) else null,
                squelchDb = if (json.has("squelch_db") && !json.isNull("squelch_db")) json.optDouble("squelch_db") else null,
                noiseGate = if (json.has("noise_gate")) json.optBoolean("noise_gate", true) else null,
                widebandScanChannels = if (json.has("wideband_scan_channels") && !json.isNull("wideband_scan_channels"))
                    json.optInt("wideband_scan_channels", 3) else null,
                widebandTilePercent = if (json.has("wideband_tile_percent") && !json.isNull("wideband_tile_percent"))
                    json.optDouble("wideband_tile_percent", 0.0) else null,
                widebandNearestPeak = if (json.has("wideband_nearest_peak") && !json.isNull("wideband_nearest_peak"))
                    json.optBoolean("wideband_nearest_peak", false) else null,
                recordFilter = json.optJSONObject("record_filter"),
                recordFilterBuiltins = json.optJSONObject("record_filter_builtins"),
                recordFilterPresets = json.optJSONObject("record_filter_presets"),
                channelFilterWindow = if (json.has("channel_filter_window") && !json.isNull("channel_filter_window"))
                    json.optString("channel_filter_window", "blackman-harris-4") else null,
                channelFilterOrder = if (json.has("channel_filter_order") && !json.isNull("channel_filter_order"))
                    json.optInt("channel_filter_order", 0) else null,
                filterAudio = if (json.has("filter_audio") && !json.isNull("filter_audio"))
                    json.optBoolean("filter_audio", true) else null,
                spectrumFps = if (json.has("spectrum_fps") && !json.isNull("spectrum_fps"))
                    json.optString("spectrum_fps", "auto") else null,
                scanTile = json.optJSONObject("scan_tile")?.let { ScanTileInfo.fromJson(it) },
                activeChannels = buildList {
                    json.optJSONArray("active_channels")?.let { array ->
                        for (i in 0 until array.length()) {
                            array.optJSONObject(i)?.let { add(ActiveChannelInfo.fromJson(it)) }
                        }
                    }
                },
                multi = if (json.has("multi") && !json.isNull("multi")) json.optBoolean("multi", false) else null,
                connectedDevices = if (json.has("connected_devices") && !json.isNull("connected_devices"))
                    json.optInt("connected_devices") else null,
                multiOverlapPercent = if (json.has("multi_overlap_percent") && !json.isNull("multi_overlap_percent"))
                    json.optDouble("multi_overlap_percent") else null,
                spanChoices = choices,
                panoramaSlices = panoramaSlices,
                devices = devices,
                gainMaxDb = gainMaxDb.coerceIn(1.0, 100.0),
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

data class IqRecordDevice(
    val id: String = "",
    val name: String = "",
    val driver: String = "",
    val sampleRate: Double = 0.0,
    val centerHz: Double = 0.0,
    val active: Boolean = false,
) {
    fun rangeText(): String = formatIqRange(centerHz, sampleRate)
    fun display(): String {
        val rate = if (sampleRate >= 1_000_000)
            String.format(Locale.US, "%.3g MS/s", sampleRate / 1e6)
        else if (sampleRate > 0)
            String.format(Locale.US, "%.1f кГц", sampleRate / 1000.0)
        else "?"
        val parts = mutableListOf(if (name.isBlank()) id else name)
        if (driver.isNotBlank()) parts.add(driver)
        parts.add(rate)
        parts.add(rangeText())
        return parts.joinToString(" · ")
    }

    companion object {
        fun fromJson(json: JSONObject) = IqRecordDevice(
            id = json.optString("id", ""),
            name = json.optString("name", ""),
            driver = json.optString("driver", ""),
            sampleRate = json.optDouble("sample_rate", 0.0),
            centerHz = json.optDouble("center_hz", 0.0),
            active = json.optBoolean("active", false),
        )
    }
}

data class IqRecordingInfo(
    val id: String = "",
    val name: String = "",
    val sampleRate: Double = 0.0,
    val centerFreq: Double = 0.0,
    val durationS: Double = 0.0,
    val sizeBytes: Long = 0L,
    val deviceId: String = "",
    val deviceName: String = "",
    val freqLowHz: Double = 0.0,
    val freqHighHz: Double = 0.0,
    val file: String = "",
    val format: String = "cu8",
    val mode: String = "nfm",
    val offsetHz: Double = 0.0,
    val bandwidthHz: Double = 0.0,
    val fft: Int = 1024,
    val avg: Int = 8,
    val flatten: Boolean = false,
    val samples: Long = 0L,
    val createdAt: String = "",
) {
    fun display(): String {
        val dur = String.format(Locale.US, "%.1f с", durationS)
        val size = String.format(Locale.US, "%.1f МБ", sizeBytes / 1e6)
        val dev = deviceName.ifBlank { deviceId }
        val suffix = if (dev.isBlank()) "" else " · $dev"
        return "$name · $dur · $size$suffix"
    }

    companion object {
        fun fromJson(json: JSONObject) = IqRecordingInfo(
            id = json.optString("id", ""),
            name = json.optString("name", ""),
            sampleRate = json.optDouble("sample_rate", 0.0),
            centerFreq = json.optDouble("center_freq", 0.0),
            durationS = json.optDouble("duration_s", 0.0),
            sizeBytes = json.optLong("size_bytes", 0L),
            deviceId = json.optString("device_id", ""),
            deviceName = json.optString("device_name", ""),
            freqLowHz = json.optDouble("freq_low_hz", 0.0),
            freqHighHz = json.optDouble("freq_high_hz", 0.0),
            file = json.optString("file", "").ifBlank { json.optString("name", "") },
            format = json.optString("format", "cu8").ifBlank { "cu8" },
            mode = json.optString("mode", "nfm").ifBlank { "nfm" },
            offsetHz = json.optDouble("offset_hz", 0.0),
            bandwidthHz = json.optDouble("bandwidth_hz", 0.0),
            fft = json.optInt("fft", 1024),
            avg = json.optInt("avg", 8),
            flatten = json.optBoolean("flatten", false),
            samples = json.optLong("samples", 0L),
            createdAt = json.optString("created_at", ""),
        )
    }
}

fun formatIqRange(centerHz: Double, rate: Double): String {
    if (centerHz > 0.0 && rate > 0.0) {
        val low = maxOf(0.0, centerHz - rate / 2.0) / 1e6
        val high = (centerHz + rate / 2.0) / 1e6
        return String.format(Locale.US, "%.4f–%.4f МГц", low, high)
    }
    if (centerHz > 0.0) return String.format(Locale.US, "%.4f МГц", centerHz / 1e6)
    return "0 МГц"
}

fun whenText(iso: String): String = try {
    java.time.OffsetDateTime.parse(iso)
        .atZoneSameInstant(java.time.ZoneId.systemDefault())
        .format(java.time.format.DateTimeFormatter.ofPattern("dd.MM.yyyy HH:mm:ss"))
} catch (_: Exception) {
    iso
}
