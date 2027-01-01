// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import android.os.Build
import android.os.IBinder
import android.util.Log
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import org.json.JSONObject
import java.io.File
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

class SdrService : Service(), SdrClient.Listener {

    companion object {
        const val ACTION_CONNECT = "com.sdrscan.CONNECT"
        const val ACTION_DISCONNECT = "com.sdrscan.DISCONNECT"
        const val ACTION_START = "com.sdrscan.START"
        const val ACTION_STOP = "com.sdrscan.STOP"
        const val ACTION_TUNE = "com.sdrscan.TUNE"
        const val ACTION_MODE = "com.sdrscan.MODE"
        const val ACTION_PROFILE = "com.sdrscan.PROFILE"
        const val ACTION_LIVE_ON = "com.sdrscan.LIVE_ON"
        const val ACTION_LIVE_OFF = "com.sdrscan.LIVE_OFF"
        const val ACTION_RECORD = "com.sdrscan.RECORD"
        const val ACTION_SYNC = "com.sdrscan.SYNC"
        const val ACTION_DELETE = "com.sdrscan.DELETE"
        const val ACTION_CLEAR = "com.sdrscan.CLEAR"
        const val ACTION_REFRESH = "com.sdrscan.REFRESH"
        const val ACTION_SET_STORAGE = "com.sdrscan.SET_STORAGE"
        const val ACTION_GAIN = "com.sdrscan.GAIN"
        const val ACTION_DEVICE_CONFIG = "com.sdrscan.DEVICE_CONFIG"
        const val ACTION_SPECTRUM_CONFIG = "com.sdrscan.SPECTRUM_CONFIG"
        const val ACTION_SAMPLE_RATE = "com.sdrscan.SAMPLE_RATE"
        const val ACTION_MULTI_OVERLAP = "com.sdrscan.MULTI_OVERLAP"
        const val ACTION_BANDWIDTH = "com.sdrscan.BANDWIDTH"
        const val ACTION_OFFSET = "com.sdrscan.OFFSET"
        const val ACTION_PAN_TUNE = "com.sdrscan.PAN_TUNE"
        const val ACTION_LIVE_FILTER = "com.sdrscan.LIVE_FILTER"
        const val ACTION_IQ_TOGGLE = "com.sdrscan.IQ_TOGGLE"
        const val ACTION_IQ_START = "com.sdrscan.IQ_START"
        const val ACTION_IQ_STOP = "com.sdrscan.IQ_STOP"
        const val ACTION_IQ_REFRESH = "com.sdrscan.IQ_REFRESH"
        const val ACTION_IQ_DELETE = "com.sdrscan.IQ_DELETE"
        const val ACTION_SPECTRUM_SUBSCRIBE = "com.sdrscan.SPECTRUM_SUBSCRIBE"
        const val ACTION_WIDEBAND_CONFIG = "com.sdrscan.WIDEBAND_CONFIG"
        const val ACTION_RECORD_FILTER = "com.sdrscan.RECORD_FILTER"
        const val ACTION_RECORD_FILTER_PRESET = "com.sdrscan.RECORD_FILTER_PRESET"
        const val ACTION_RECORD_FILTER_PRESET_DELETE = "com.sdrscan.RECORD_FILTER_PRESET_DELETE"
        const val ACTION_SAVE_RECORDING = "com.sdrscan.SAVE_RECORDING"

        const val EXTRA_URL = "url"
        const val EXTRA_FREQ = "freq"
        const val EXTRA_MODE = "mode"
        const val EXTRA_PROFILE = "profile"
        const val EXTRA_ID = "id"
        const val EXTRA_RECORD_ON = "record_on"
        const val EXTRA_DB = "db"
        const val EXTRA_FFT = "fft"
        const val EXTRA_AVG = "avg"
        const val EXTRA_FLATTEN = "flatten"
        const val EXTRA_HZ = "hz"
        const val EXTRA_PERCENT = "percent"
        const val EXTRA_IDS = "ids"
        const val EXTRA_PAYLOAD = "payload"
        const val EXTRA_ON = "on"
        const val EXTRA_CHANNELS = "channels"
        const val EXTRA_TILE_PERCENT = "tile_percent"
        const val EXTRA_NAME = "name"
        const val EXTRA_FPS = "fps"
        const val EXTRA_WINDOW = "window"
        const val EXTRA_ORDER = "order"
        const val EXTRA_AUDIO = "audio"

        const val DEFAULT_PORT = 47391

        private const val CHANNEL_ID = "sdrscan"
        private const val NOTIFICATION_ID = 1

        fun send(context: Context, action: String, configure: Intent.() -> Unit = {}) {
            val intent = Intent(context, SdrService::class.java).setAction(action).apply(configure)
            ContextCompat.startForegroundService(context, intent)
        }
    }

    private lateinit var client: SdrClient
    private lateinit var store: LocalStore
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)

    private val recLock = Any()
    private var wav: WavWriter? = null
    private var wavPath: File? = null
    private var recInfo: Recording? = null
    private var audioTrack: AudioTrack? = null
    private var audioFrames = 0
    // ids currently being pulled after signal_end so concurrent events or a
    // manual sync cannot download the same finished recording twice
    private val autoDownloading = java.util.Collections.synchronizedSet(mutableSetOf<String>())
    private val liveAudioQueue = LinkedBlockingQueue<ByteArray>(16)
    @Volatile private var audioWriterRunning = true
    private var audioThread: Thread? = null
    @Volatile private var lastSpectrumUiMs = 0L
    @Volatile private var lastDevice = ""
    @Volatile private var serverError = false
    private val liveFilterLock = Any()
    @Volatile private var liveFilterMode = "off"
    private var liveCustomSettings = defaultLiveCustomSettings()
    private val liveFilter = LiveAudioFilter("off")

    override fun onCreate() {
        super.onCreate()
        createChannel()
        val prefs = getSharedPreferences("sdrscan", MODE_PRIVATE)
        val savedMode = normalizeLiveMode(prefs.getString("live_filter", "off"))
        liveCustomSettings = loadLiveCustomSettings(prefs)
        liveFilterMode = savedMode
        synchronized(liveFilterLock) {
            liveFilter.setCustomSettings(liveCustomSettings)
            liveFilter.setMode(savedMode)
        }
        client = SdrClient(this)
        store = buildStore()
        SdrState.local.value = store.all()
        audioThread = Thread({ audioWriterLoop() }, "SdrScanAudioWriter").apply {
            isDaemon = true
            start()
        }
        startForeground(NOTIFICATION_ID, buildNotification("очікування"))
    }

    private fun buildStore(): LocalStore {
        val prefs = getSharedPreferences("sdrscan", MODE_PRIVATE)
        val external = prefs.getBoolean("storage_external", false)
        val base = if (external) {
            getExternalFilesDir(null) ?: filesDir
        } else {
            filesDir
        }

        // index used to live inside the recordings folder - move it once
        val indexFile = File(filesDir, "index.json")
        val legacyIndex = File(filesDir, "recordings/index.json")
        if (!indexFile.exists() && legacyIndex.exists()) {
            try { legacyIndex.renameTo(indexFile) } catch (_: Exception) { }
        }

        return LocalStore(indexFile, File(base, "recordings"))
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_CONNECT -> connect(intent.getStringExtra(EXTRA_URL) ?: return START_STICKY)
            ACTION_DISCONNECT -> disconnect()
            ACTION_START -> client.send(JSONObject().put("type", "start"))
            ACTION_STOP -> client.send(JSONObject().put("type", "stop_scan"))
            ACTION_TUNE -> client.send(
                JSONObject()
                    .put("type", "tune")
                    .put("freq", intent.getLongExtra(EXTRA_FREQ, 145_500_000))
                    .put("mode", intent.getStringExtra(EXTRA_MODE) ?: "nfm")
            )
            ACTION_PAN_TUNE -> {
                val mode = intent.getStringExtra(EXTRA_MODE) ?: "nfm"
                client.send(
                    JSONObject()
                        .put("type", "tune")
                        .put("freq", intent.getLongExtra(EXTRA_FREQ, 145_500_000))
                        .put("mode", mode)
                )
                val offset = intent.getLongExtra(EXTRA_HZ, 0L)
                if (offset != 0L) {
                    client.send(JSONObject().put("type", "offset").put("hz", offset))
                }
            }
            ACTION_PROFILE -> {
                val raw = intent.getStringExtra(EXTRA_PROFILE)
                if (raw != null) {
                    client.send(
                        JSONObject()
                            .put("type", "profile")
                            .put("profile", JSONObject(raw))
                    )
                }
            }
            ACTION_LIVE_ON -> {
                Log.i("SdrScanAudio", "ACTION_LIVE_ON")
                liveAudioQueue.clear()
                SdrState.live.value = true
                synchronized(liveFilterLock) { liveFilter.setMode(liveFilterMode) }
            }
            ACTION_LIVE_OFF -> {
                Log.i("SdrScanAudio", "ACTION_LIVE_OFF")
                SdrState.live.value = false
                liveAudioQueue.clear()
                synchronized(liveFilterLock) { liveFilter.setMode(liveFilterMode) }
            }
            ACTION_LIVE_FILTER -> {
                val mode = normalizeLiveMode(intent.getStringExtra(EXTRA_MODE))
                val custom = if (mode == "custom") {
                    loadLiveCustomSettings(getSharedPreferences("sdrscan", MODE_PRIVATE))
                } else null
                if (custom != null) liveCustomSettings = custom
                liveFilterMode = mode
                synchronized(liveFilterLock) {
                    if (custom != null) liveFilter.setCustomSettings(custom)
                    liveFilter.setMode(mode)
                }
            }
            ACTION_RECORD -> {
                val on = intent.getBooleanExtra(EXTRA_RECORD_ON, true)
                SdrState.manualRecord.value = on
                client.send(JSONObject().put("type", "record").put("on", on))
            }
            ACTION_SYNC -> sync()
            ACTION_DELETE -> {
                val id = intent.getStringExtra(EXTRA_ID)
                if (id != null) {
                    store.delete(id)
                    SdrState.local.value = store.all()
                }
            }
            ACTION_CLEAR -> {
                store.clearAll()
                SdrState.local.value = store.all()
            }
            ACTION_REFRESH -> {
                store.reconcile()
                SdrState.local.value = store.all()
            }
            ACTION_SET_STORAGE -> {
                finishRecording(null, partial = true)
                store = buildStore()
                SdrState.local.value = store.all()
            }
            ACTION_GAIN -> {
                val dbValue = intent.getDoubleExtra(EXTRA_DB, Double.NaN)
                val payload = JSONObject().put("type", "gain")
                if (dbValue.isNaN()) payload.put("db", "auto") else payload.put("db", dbValue)
                client.send(payload)
            }
            ACTION_SPECTRUM_SUBSCRIBE -> {
                val on = intent.getBooleanExtra(EXTRA_ON, true)
                client.send(JSONObject().put("type", "spectrum_subscribe").put("on", on))
            }
            ACTION_SPECTRUM_CONFIG -> {
                val payload = JSONObject().put("type", "spectrum_config")
                if (intent.hasExtra(EXTRA_FFT)) payload.put("fft", intent.getIntExtra(EXTRA_FFT, 1024))
                if (intent.hasExtra(EXTRA_AVG)) payload.put("avg", intent.getIntExtra(EXTRA_AVG, 8))
                if (intent.hasExtra(EXTRA_FLATTEN)) payload.put("flatten", intent.getBooleanExtra(EXTRA_FLATTEN, false))
                if (intent.hasExtra(EXTRA_FPS)) payload.put("fps", intent.getStringExtra(EXTRA_FPS) ?: "auto")
                if (intent.hasExtra(EXTRA_WINDOW)) payload.put("window", intent.getStringExtra(EXTRA_WINDOW))
                if (intent.hasExtra(EXTRA_ORDER)) payload.put("order", intent.getIntExtra(EXTRA_ORDER, 0))
                if (intent.hasExtra(EXTRA_AUDIO)) payload.put("audio", intent.getBooleanExtra(EXTRA_AUDIO, true))
                client.send(payload)
            }
            ACTION_SAMPLE_RATE -> client.send(
                JSONObject().put("type", "sample_rate").put("hz", intent.getIntExtra(EXTRA_HZ, 2400000))
            )
            ACTION_MULTI_OVERLAP -> client.send(
                JSONObject().put("type", "multi_overlap")
                    .put("percent", intent.getDoubleExtra(EXTRA_PERCENT, 25.0))
            )
            ACTION_MODE -> client.send(
                JSONObject().put("type", "mode")
                    .put("mode", intent.getStringExtra(EXTRA_MODE) ?: "nfm")
            )
            ACTION_DEVICE_CONFIG -> {
                val deviceId = intent.getStringExtra(EXTRA_ID) ?: return START_STICKY
                val payload = JSONObject().put("type", "device_config").put("id", deviceId)
                if (intent.hasExtra(EXTRA_MODE)) payload.put("role", intent.getStringExtra(EXTRA_MODE))
                if (intent.hasExtra(EXTRA_HZ)) payload.put("sample_rate", intent.getIntExtra(EXTRA_HZ, 0))
                val extraRaw = intent.getStringExtra(EXTRA_PAYLOAD)
                if (!extraRaw.isNullOrBlank()) {
                    try {
                        val extra = JSONObject(extraRaw)
                        val keys = extra.keys()
                        while (keys.hasNext()) {
                            val key = keys.next()
                            payload.put(key, extra.get(key))
                        }
                    } catch (_: Exception) { }
                }
                client.send(payload)
            }
            ACTION_BANDWIDTH -> client.send(
                JSONObject().put("type", "bandwidth")
                    .put("hz", intent.getIntExtra(EXTRA_HZ, 12500))
                    .put("mode", intent.getStringExtra(EXTRA_MODE) ?: "nfm")
            )
            ACTION_WIDEBAND_CONFIG -> {
                val payload = JSONObject().put("type", "wideband_config")
                if (intent.hasExtra(EXTRA_CHANNELS)) {
                    payload.put("channels", intent.getIntExtra(EXTRA_CHANNELS, 3))
                }
                if (intent.hasExtra(EXTRA_TILE_PERCENT)) {
                    payload.put("tile_percent", intent.getDoubleExtra(EXTRA_TILE_PERCENT, 0.0))
                }
                if (intent.hasExtra(EXTRA_ON)) {
                    payload.put("nearest_peak", intent.getBooleanExtra(EXTRA_ON, false))
                }
                client.send(payload)
            }
            ACTION_RECORD_FILTER -> {
                val raw = intent.getStringExtra(EXTRA_PAYLOAD)
                if (raw != null) {
                    try {
                        client.send(
                            JSONObject()
                                .put("type", "record_filter")
                                .put("filter", JSONObject(raw))
                        )
                    } catch (_: Exception) { }
                }
            }
            ACTION_RECORD_FILTER_PRESET -> {
                val raw = intent.getStringExtra(EXTRA_PAYLOAD)
                val name = intent.getStringExtra(EXTRA_NAME)?.trim().orEmpty()
                if (raw != null && name.isNotEmpty()) {
                    try {
                        client.send(
                            JSONObject()
                                .put("type", "record_filter_preset")
                                .put("name", name)
                                .put("filter", JSONObject(raw))
                        )
                    } catch (_: Exception) { }
                }
            }
            ACTION_RECORD_FILTER_PRESET_DELETE -> {
                val name = intent.getStringExtra(EXTRA_NAME)?.trim().orEmpty()
                if (name.isNotEmpty()) {
                    client.send(
                        JSONObject()
                            .put("type", "record_filter_preset_delete")
                            .put("name", name)
                    )
                }
            }
            ACTION_SAVE_RECORDING -> {
                val id = intent.getStringExtra(EXTRA_ID)
                if (!id.isNullOrBlank()) saveRecording(id)
            }
            ACTION_OFFSET -> client.send(
                JSONObject().put("type", "offset").put("hz", intent.getLongExtra(EXTRA_HZ, 0L))
            )
            ACTION_IQ_TOGGLE -> toggleIqRecord()
            ACTION_IQ_START -> {
                val raw = intent.getStringExtra(EXTRA_IDS) ?: ""
                val ids = raw.split(",").map { it.trim() }.filter { it.isNotEmpty() }
                if (ids.isNotEmpty()) {
                    startIqRecord(ids)
                } else {
                    SdrState.iqDevices.value = null
                    SdrState.iqBusy.value = false
                }
            }
            ACTION_IQ_STOP -> stopIqRecord()
            ACTION_IQ_REFRESH -> refreshIqState()
            ACTION_IQ_DELETE -> {
                val id = intent.getStringExtra(EXTRA_ID)
                if (!id.isNullOrBlank()) {
                    scope.launch {
                        try {
                            client.deleteIqRecording(id)
                        } catch (e: Exception) {
                            SdrState.message.value = "IQ-запис: ${e.message}"
                        }
                        refreshIqRecordings()
                    }
                }
            }
        }
        return START_STICKY
    }

    private fun connect(url: String) {
        SdrState.message.value = "підключення…"
        updateNotification("підключення…")
        client.connect(url)
        SdrState.baseUrl.value = client.serverUrl
    }

    private fun disconnect() {
        client.disconnect()
        SdrState.connected.value = false
        SdrState.baseUrl.value = ""
        SdrState.manualRecord.value = false
        SdrState.uvd.value = null
        SdrState.iqActive.value = false
        SdrState.iqBusy.value = false
        SdrState.iqDevices.value = null
        finishRecording(null, partial = true)
        updateNotification("offline")
    }

    /* ------------------------------------------------------------------ */
    /* live IQ recording (single or simultaneous multi-receiver)           */
    /* ------------------------------------------------------------------ */
    private fun extractIqRecordings(resp: JSONObject): List<IqRecordingInfo> {
        val out = mutableListOf<IqRecordingInfo>()
        resp.optJSONArray("recordings")?.let { array ->
            for (index in 0 until array.length()) {
                array.optJSONObject(index)?.let { out.add(IqRecordingInfo.fromJson(it)) }
            }
        }
        if (out.isEmpty()) {
            resp.optJSONObject("recording")?.let { out.add(IqRecordingInfo.fromJson(it)) }
        }
        return out.filter { it.id.isNotBlank() || it.name.isNotBlank() }
    }

    private fun toggleIqRecord() {
        if (SdrState.iqActive.value) {
            stopIqRecord()
            return
        }
        if (SdrState.iqBusy.value) return
        SdrState.iqBusy.value = true
        scope.launch {
            try {
                val devices = client.fetchIqDevices()
                if (devices.size > 1) {
                    SdrState.iqDevices.value = devices
                    SdrState.iqBusy.value = false
                } else {
                    startIqRecord(devices.map { it.id }.filter { it.isNotBlank() })
                }
            } catch (e: Exception) {
                SdrState.message.value = "IQ: ${e.message}"
                SdrState.iqBusy.value = false
            }
        }
    }

    private fun startIqRecord(ids: List<String>) {
        SdrState.iqBusy.value = true
        SdrState.iqDevices.value = null
        scope.launch {
            try {
                val resp = client.startIqRecord(ids)
                val active = resp.optBoolean("active", false)
                SdrState.iqActive.value = active
                if (active) {
                    val recs = extractIqRecordings(resp)
                    val names = recs.map {
                        it.deviceName.ifBlank { it.deviceId }
                    }.filter { it.isNotBlank() }
                    SdrState.message.value = when {
                        names.size > 1 ->
                            "IQ-запис розпочато (${names.size} приймачі: ${names.joinToString(", ")})"
                        names.size == 1 -> "IQ-запис розпочато (${names[0]})"
                        else -> "IQ-запис розпочато"
                    }
                    refreshIqRecordings()
                } else {
                    SdrState.message.value = "Сервер не почав запис IQ"
                }
            } catch (e: Exception) {
                SdrState.message.value = "IQ запис: ${e.message}"
                try {
                    SdrState.iqActive.value = client.iqRecordStatus().optBoolean("active", false)
                } catch (_: Exception) { }
            } finally {
                SdrState.iqBusy.value = false
            }
        }
    }

    private fun stopIqRecord() {
        if (SdrState.iqBusy.value) return
        SdrState.iqBusy.value = true
        scope.launch {
            try {
                val resp = client.stopIqRecord()
                SdrState.iqActive.value = false
                val recs = extractIqRecordings(resp)
                SdrState.message.value = when {
                    recs.size == 1 -> "IQ-запис збережено: ${recs[0].name}"
                    recs.size > 1 -> "IQ-записів збережено: ${recs.size} — " +
                        recs.joinToString("; ") { it.name }
                    else -> "Запис IQ зупинено (файл порожній)"
                }
                refreshIqRecordings()
            } catch (e: Exception) {
                SdrState.message.value = "IQ запис: ${e.message}"
            } finally {
                SdrState.iqBusy.value = false
            }
        }
    }

    private fun refreshIqRecordings() {
        scope.launch {
            try {
                SdrState.iqRecordings.value = client.fetchIqRecordings()
            } catch (_: Exception) {
                // Older server or temporary network error; keep the previous list.
            }
        }
    }

    private fun refreshIqState() {
        scope.launch {
            try {
                SdrState.iqActive.value = client.iqRecordStatus().optBoolean("active", false)
            } catch (_: Exception) { }
            try {
                SdrState.iqRecordings.value = client.fetchIqRecordings()
            } catch (_: Exception) { }
        }
    }

    /* ------------------------------------------------------------------ */
    /* SdrClient.Listener                                                  */
    /* ------------------------------------------------------------------ */
    override fun onHello(device: String, profile: Profile, status: Status) {
        SdrState.profile.value = profile
        if (device.isNotEmpty()) {
            serverError = false
            lastDevice = device
            SdrState.connected.value = true
            SdrState.baseUrl.value = client.serverUrl
            SdrState.status.value = status.copy(
                recordFilter = status.recordFilter ?: SdrState.status.value.recordFilter,
                recordFilterBuiltins = status.recordFilterBuiltins ?: SdrState.status.value.recordFilterBuiltins,
                recordFilterPresets = status.recordFilterPresets ?: SdrState.status.value.recordFilterPresets,
            )
            status.uvd?.let { SdrState.uvd.value = it }
            SdrState.message.value = "онлайн · $device"
            updateNotification("онлайн · $device")
            sync()
        }
    }

    override fun onStatus(status: Status) {
        val current = SdrState.status.value
        SdrState.status.value = status.copy(
            recordFilter = status.recordFilter ?: current.recordFilter,
            recordFilterBuiltins = status.recordFilterBuiltins ?: current.recordFilterBuiltins,
            recordFilterPresets = status.recordFilterPresets ?: current.recordFilterPresets,
        )
        SdrState.manualRecord.value = status.manualRecord
        status.uvd?.let { SdrState.uvd.value = it }
        if (serverError && status.state != "error") {
            serverError = false
            SdrState.message.value =
                if (lastDevice.isNotBlank()) "онлайн · $lastDevice" else "онлайн"
        }
    }

    override fun onRecordFilter(filter: JSONObject?, builtins: JSONObject?, presets: JSONObject?) {
        val current = SdrState.status.value
        SdrState.status.value = current.copy(
            recordFilter = filter ?: current.recordFilter,
            recordFilterBuiltins = builtins ?: current.recordFilterBuiltins,
            recordFilterPresets = presets ?: current.recordFilterPresets,
        )
    }

    override fun onSignalStart(rec: Recording) {
        SdrState.signals.value = (listOf(rec) + SdrState.signals.value).take(100)
        // Wideband channels are recorded on the server without a per-channel
        // live audio stream, so do not create a local mirror that stays empty.
        if (rec.wideband) return
        SdrState.recordingId.value = rec.id

        synchronized(recLock) {
            try {
                wav?.close()
                val file = store.newPath(rec.startedAt, rec.freq, rec.name)
                file.parentFile?.mkdirs()
                wav = WavWriter(file)
                wavPath = file
                recInfo = rec
            } catch (e: Exception) {
                SdrState.message.value = "запис: ${e.message}"
            }
        }
    }

    override fun onSignalEnd(rec: Recording) {
        finishRecording(rec, partial = false)
        if (SdrState.recordingId.value == rec.id) SdrState.recordingId.value = null
        SdrState.signals.value = SdrState.signals.value.map { if (it.id == rec.id) rec else it }
        autoDownload(rec)
    }

    override fun onSignalDiscard(id: String) {
        var path: String? = null
        synchronized(recLock) {
            if (recInfo?.id == id) {
                wav?.close()
                wav = null
                recInfo = null
                path = wavPath?.absolutePath
                wavPath = null
            }
        }
        if (path != null) {
            try { File(path).delete() } catch (_: Exception) { }
        }
        if (SdrState.recordingId.value == id) SdrState.recordingId.value = null
        SdrState.signals.value = SdrState.signals.value.filterNot { it.id == id }
    }

    override fun onAudio(recId: String, pcm: ByteArray) {
        if (pcm.isNotEmpty()) {
            audioFrames++
            if (audioFrames == 1 || audioFrames % 120 == 0) {
                Log.d(
                    "SdrScanAudio",
                    "onAudio frames=$audioFrames bytes=${pcm.size} live=${SdrState.live.value}"
                )
            }
        }
        synchronized(recLock) {
            if (recInfo?.id == recId) wav?.write(pcm)
        }
        val stateText = SdrState.status.value.state
        if (SdrState.live.value && pcm.isNotEmpty() &&
            (recId == "live" || stateText == "listening")
        ) {
            offerLiveAudio(pcm)
        }
    }

    override fun onSpectrum(spec: SpectrumMsg) {
        // The server emits panorama frames at ~15 fps; on slow 32-bit TV boxes
        // recomposing/drawing faster than ~10 fps starves audio and makes both
        // the waterfall and sound stutter.  Keep the UI consumer at ~10 fps.
        val now = System.nanoTime() / 1_000_000L
        if (now - lastSpectrumUiMs < 95L) return
        lastSpectrumUiMs = now
        SdrState.spectrum.value = spec
    }

    private fun offerLiveAudio(pcm: ByteArray) {
        // Never block OkHttp's reader thread on AudioTrack/filter work: handle
        // it on a dedicated writer thread so spectrum JSON frames keep flowing.
        if (!liveAudioQueue.offer(pcm)) {
            liveAudioQueue.poll()
            liveAudioQueue.offer(pcm)
        }
        // If the UI/CPU stalled and the backlog grows, discard the oldest
        // chunks instead of accumulating seconds of delayed audio.
        while (liveAudioQueue.size > 6) liveAudioQueue.poll()
    }

    private fun audioWriterLoop() {
        while (audioWriterRunning) {
            val pcm = try {
                liveAudioQueue.poll(80, TimeUnit.MILLISECONDS)
            } catch (_: InterruptedException) {
                break
            }
            if (!SdrState.live.value) {
                pauseAudioTrack()
                continue
            }
            if (pcm == null) continue
            var livePcm = pcm
            if (liveFilterMode != "off") {
                livePcm = synchronized(liveFilterLock) { liveFilter.processPcm16(pcm) }
            }
            if (livePcm.isEmpty()) continue
            val track = ensureAudio() ?: continue
            try {
                var offset = 0
                while (offset < livePcm.size) {
                    val written = track.write(livePcm, offset, livePcm.size - offset)
                    if (written <= 0) {
                        Log.w("SdrScanAudio", "write=$written state=${track.state}")
                        break
                    }
                    offset += written
                    if (!SdrState.live.value) break
                }
            } catch (error: Exception) {
                Log.e("SdrScanAudio", "write failed", error)
                releaseAudioTrack()
            }
        }
        releaseAudioTrack()
    }

    private fun pauseAudioTrack() {
        val current = audioTrack ?: return
        try {
            if (current.playState == AudioTrack.PLAYSTATE_PLAYING) current.pause()
            current.flush()
        } catch (_: Exception) {
        }
    }

    private fun releaseAudioTrack() {
        val current = audioTrack ?: return
        audioTrack = null
        try {
            current.pause()
            current.flush()
            current.release()
        } catch (_: Exception) {
        }
    }

    override fun onUvd(uvd: UvdState) {
        SdrState.uvd.value = uvd
    }

    override fun onError(message: String) {
        serverError = false
        SdrState.message.value = message
    }

    override fun onServerError(message: String) {
        serverError = true
        SdrState.message.value = message
    }

    override fun onReconnecting() {
        SdrState.connected.value = false
        SdrState.baseUrl.value = ""
        SdrState.manualRecord.value = false
        SdrState.message.value = "перепідключення…"
        updateNotification("перепідключення…")
    }

    override fun onClosed() {
        SdrState.connected.value = false
        SdrState.baseUrl.value = ""
        SdrState.manualRecord.value = false
        SdrState.uvd.value = null
        SdrState.iqActive.value = false
        SdrState.iqBusy.value = false
        SdrState.iqDevices.value = null
        finishRecording(null, partial = true)
        updateNotification("offline")
    }

    /* ------------------------------------------------------------------ */
    private fun finishRecording(rec: Recording?, partial: Boolean) {
        var entry: LocalRecording? = null

        synchronized(recLock) {
            val writer = wav ?: return
            // A late signal_end for another (wideband) channel must not close
            // the locally mirrored recording that is still active.
            if (rec != null && recInfo?.id != rec.id) return
            val info = rec ?: recInfo
            val file = wavPath
                ?: info?.let { store.find(it.id)?.path?.let(::File) }
            writer.close()
            wav = null
            wavPath = null
            recInfo = null
            if (info == null || file == null) return

            if (!file.exists()) return
            val size = file.length()
            if (size <= 44) {
                file.delete()
                return
            }

            entry = LocalRecording(
                id = info.id,
                freq = info.freq,
                mode = info.mode,
                name = info.name,
                startedAt = info.startedAt,
                durationMs = if (partial) ((size - 44) / 32).toInt() else info.durationMs,
                source = if (partial) "local-partial" else "local",
                path = file.absolutePath,
            )
        }

        entry?.let {
            store.add(it)
            SdrState.local.value = store.all()
        }
    }

    // A finished server-side recording (wideband channels never stream live
    // audio, and a client may have joined late) is pulled into the local
    // archive automatically instead of waiting for the manual Sync button.
    private fun autoDownload(rec: Recording) {
        if (rec.id.isBlank() || store.has(rec.id)) return
        if (!autoDownloading.add(rec.id)) return
        scope.launch {
            try {
                if (store.has(rec.id)) return@launch
                val bytes = client.download(rec.id) ?: return@launch
                if (bytes.size <= 44 || store.has(rec.id)) return@launch
                val file = store.newPath(rec.startedAt, rec.freq, rec.name)
                file.parentFile?.mkdirs()
                file.writeBytes(bytes)
                store.add(
                    LocalRecording(
                        id = rec.id,
                        freq = rec.freq,
                        mode = rec.mode,
                        name = rec.name,
                        startedAt = rec.startedAt,
                        durationMs = rec.durationMs,
                        source = "server",
                        path = file.absolutePath,
                    )
                )
                SdrState.local.value = store.all()
            } catch (_: Exception) {
                // The manual Sync button remains available as a fallback.
            } finally {
                autoDownloading.remove(rec.id)
            }
        }
    }

    private fun saveRecording(id: String) {
        scope.launch {
            try {
                if (store.has(id)) {
                    SdrState.message.value = "Запис уже збережено локально"
                    return@launch
                }
                val rec = SdrState.signals.value.firstOrNull { it.id == id }
                val bytes = client.download(id)
                if (bytes == null) {
                    SdrState.message.value = "Не вдалося завантажити запис"
                    return@launch
                }
                val file = store.newPath(
                    rec?.startedAt ?: java.time.OffsetDateTime.now().toString(),
                    rec?.freq ?: 0L,
                    rec?.name,
                )
                file.parentFile?.mkdirs()
                file.writeBytes(bytes)
                store.add(
                    LocalRecording(
                        id = id,
                        freq = rec?.freq ?: 0L,
                        mode = rec?.mode ?: "nfm",
                        name = rec?.name,
                        startedAt = rec?.startedAt ?: java.time.OffsetDateTime.now().toString(),
                        durationMs = rec?.durationMs ?: ((bytes.size - 44).coerceAtLeast(0) / 32),
                        source = "server",
                        path = file.absolutePath,
                    )
                )
                SdrState.local.value = store.all()
                SdrState.message.value = "Збережено: ${file.name}"
            } catch (e: Exception) {
                SdrState.message.value = "Збереження: ${e.message}"
            }
        }
    }

    private fun sync() {
        scope.launch {
            try {
                val deleteAfter = getSharedPreferences("sdrscan", MODE_PRIVATE)
                    .getBoolean("delete_after_sync", false)

                val items = client.fetchRecordings(0)
                SdrState.signals.value = items
                var added = 0

                for (rec in items) {
                    if (!store.has(rec.id)) {
                        val bytes = client.download(rec.id) ?: continue
                        val file = store.newPath(rec.startedAt, rec.freq, rec.name)
                        file.parentFile?.mkdirs()
                        file.writeBytes(bytes)
                        store.add(
                            LocalRecording(
                                id = rec.id,
                                freq = rec.freq,
                                mode = rec.mode,
                                name = rec.name,
                                startedAt = rec.startedAt,
                                durationMs = rec.durationMs,
                                source = "server",
                                path = file.absolutePath,
                            )
                        )
                        added++
                    }

                    // the client keeps the archive; delete on the server only if asked
                    if (deleteAfter) {
                        try {
                            client.deleteRecording(rec.id)
                        } catch (_: Exception) {
                        }
                    }
                }

                SdrState.local.value = store.all()
                try {
                    SdrState.iqRecordings.value = client.fetchIqRecordings()
                    SdrState.iqActive.value = client.iqRecordStatus().optBoolean("active", false)
                } catch (_: Exception) { }
                if (added > 0) SdrState.message.value = "синхронізовано: $added"
            } catch (e: Exception) {
                SdrState.message.value = "синхронізація: ${e.message}"
            }
        }
    }

    private fun ensureAudio(): AudioTrack? {
        val current = audioTrack
        if (current != null && current.state == AudioTrack.STATE_INITIALIZED) {
            if (current.playState != AudioTrack.PLAYSTATE_PLAYING) {
                try { current.play() } catch (_: Exception) { }
            }
            return current
        }

        try {
            val minBuffer = AudioTrack.getMinBufferSize(
                16000, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT
            )

            val track = AudioTrack.Builder()
                .setAudioAttributes(
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_MEDIA)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                        .build()
                )
                .setAudioFormat(
                    AudioFormat.Builder()
                        .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                        .setSampleRate(16000)
                        .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                        .build()
                )
                .setBufferSizeInBytes(maxOf(minBuffer, 48000))
                .setTransferMode(AudioTrack.MODE_STREAM)
                .build()

            track.play()
            audioTrack = track
            Log.d("SdrScanAudio", "AudioTrack created buffer=${maxOf(minBuffer, 48000)}")
            return track
        } catch (error: Exception) {
            Log.e("SdrScanAudio", "AudioTrack create failed", error)
            audioTrack = null
            return null
        }
    }

    /* ------------------------------------------------------------------ */
    private fun createChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val manager = getSystemService(NotificationManager::class.java)
            manager.createNotificationChannel(
                NotificationChannel(CHANNEL_ID, "SDR Scan", NotificationManager.IMPORTANCE_LOW)
            )
        }
    }

    private fun buildNotification(text: String): Notification {
        val intent = Intent(this, MainActivity::class.java)
        val pending = PendingIntent.getActivity(
            this, 0, intent, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("SDR Scan")
            .setContentText(text)
            .setSmallIcon(R.drawable.ic_launcher)
            .setOngoing(true)
            .setContentIntent(pending)
            .build()
    }

    private fun updateNotification(text: String) {
        val manager = getSystemService(NotificationManager::class.java)
        manager.notify(NOTIFICATION_ID, buildNotification(text))
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        audioWriterRunning = false
        liveAudioQueue.clear()
        audioThread?.interrupt()
        try { audioThread?.join(400) } catch (_: InterruptedException) { }
        audioThread = null
        releaseAudioTrack()
        client.shutdown()
        finishRecording(null, partial = true)
        scope.cancel()
        super.onDestroy()
    }
}
