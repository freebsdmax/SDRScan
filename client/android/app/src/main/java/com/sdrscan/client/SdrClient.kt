// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import org.json.JSONArray
import org.json.JSONObject
import java.net.URLEncoder
import java.nio.charset.StandardCharsets
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit

class SdrClient(private val listener: Listener) {

    interface Listener {
        fun onHello(device: String, profile: Profile, status: Status)
        fun onStatus(status: Status)
        fun onSignalStart(rec: Recording)
        fun onSignalEnd(rec: Recording)
        fun onSignalDiscard(id: String)
        fun onAudio(recId: String, pcm: ByteArray)
        fun onSpectrum(spec: SpectrumMsg)
        fun onUvd(uvd: UvdState)
        fun onRecordFilter(filter: JSONObject?, builtins: JSONObject?, presets: JSONObject?)
        fun onError(message: String)
        fun onServerError(message: String)
        fun onReconnecting()
        fun onClosed()
    }

    companion object {
        private const val RECONNECT_DELAY_SECONDS = 5L
        private const val CONNECT_TIMEOUT_SECONDS = 5L
        private const val KEEPALIVE_SECONDS = 10L
    }

    private val http = OkHttpClient.Builder()
        .connectTimeout(CONNECT_TIMEOUT_SECONDS, TimeUnit.SECONDS)
        .pingInterval(KEEPALIVE_SECONDS, TimeUnit.SECONDS)
        .build()
    private val scheduler = Executors.newSingleThreadScheduledExecutor { runnable ->
        Thread(runnable, "sdrscan-reconnect").apply { isDaemon = true }
    }
    private val lock = Any()

    private var webSocket: WebSocket? = null
    private var baseUrl = ""
    private var pendingRecId = ""
    private var generation = 0
    private var manualDisconnect = false
    private var reconnectScheduled = false

    val serverUrl: String get() = synchronized(lock) { baseUrl }

    fun connect(url: String) {
        val normalized = url.trim().removeSuffix("/").let {
            if (it.startsWith("http")) it else "http://$it"
        }
        val gen: Int
        val old: WebSocket?
        synchronized(lock) {
            manualDisconnect = false
            generation += 1
            gen = generation
            reconnectScheduled = false
            old = webSocket
            webSocket = null
            baseUrl = normalized
        }
        old?.close(1000, "reconnect")
        scheduler.execute { openSocket(gen, normalized) }
    }

    private fun openSocket(gen: Int, targetBase: String) {
        synchronized(lock) {
            if (gen != generation || manualDisconnect) return
            reconnectScheduled = false
        }

        val socketUrl = targetBase
            .replace("https://", "wss://")
            .replace("http://", "ws://") + "/ws"
        val request = Request.Builder().url(socketUrl).build()
        val ws = http.newWebSocket(request, object : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) {
                synchronized(lock) {
                    if (gen != generation) return
                }
                handleText(text)
            }

            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                synchronized(lock) {
                    if (gen != generation) return
                }
                listener.onAudio(pendingRecId, bytes.toByteArray())
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                handleDrop(gen, t.message ?: "websocket failure")
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                handleDrop(gen, null)
            }
        })
        synchronized(lock) {
            if (gen != generation || manualDisconnect) {
                ws.cancel()
            } else {
                webSocket = ws
            }
        }
    }

    private fun handleDrop(gen: Int, error: String?) {
        synchronized(lock) {
            if (gen != generation || manualDisconnect) return
            webSocket = null
        }
        listener.onClosed()
        if (!error.isNullOrBlank()) listener.onError(error)
        scheduleReconnect(gen)
    }

    private fun scheduleReconnect(gen: Int) {
        val target: String
        synchronized(lock) {
            if (gen != generation || manualDisconnect || reconnectScheduled) return
            reconnectScheduled = true
            target = baseUrl
        }
        listener.onReconnecting()
        try {
            scheduler.schedule({
                synchronized(lock) {
                    if (gen != generation || manualDisconnect) {
                        reconnectScheduled = false
                        return@schedule
                    }
                    reconnectScheduled = false
                }
                openSocket(gen, target)
            }, RECONNECT_DELAY_SECONDS, TimeUnit.SECONDS)
        } catch (_: Exception) {
            synchronized(lock) { reconnectScheduled = false }
        }
    }

    private fun handleText(text: String) {
        try {
            val json = JSONObject(text)
            when (json.optString("type")) {
                "hello" -> {
                    val device = json.optJSONObject("device")?.optString("name") ?: "SDR"
                    val stateJson = json.optJSONObject("state") ?: JSONObject()
                    val state = Status.fromJson(stateJson)
                    listener.onHello(
                        device,
                        Profile.fromJson(json.optJSONObject("profile") ?: JSONObject()),
                        state.copy(
                            recordFilter = json.optJSONObject("record_filter") ?: state.recordFilter,
                            recordFilterBuiltins = json.optJSONObject("record_filter_builtins")
                                ?: state.recordFilterBuiltins,
                            recordFilterPresets = json.optJSONObject("record_filter_presets")
                                ?: state.recordFilterPresets,
                        ),
                    )
                }

                "state" -> listener.onStatus(Status.fromJson(json))
                "profile" -> listener.onHello(
                    "", Profile.fromJson(json.optJSONObject("profile") ?: JSONObject()), Status()
                )

                "signal_start" -> json.optJSONObject("recording")?.let {
                    listener.onSignalStart(Recording.fromJson(it))
                }

                "signal_end" -> json.optJSONObject("recording")?.let {
                    listener.onSignalEnd(Recording.fromJson(it))
                }

                "signal_discard" -> listener.onSignalDiscard(json.optString("rec_id"))

                "audio" -> pendingRecId = json.optString("rec_id")
                "spectrum" -> listener.onSpectrum(SpectrumMsg.fromJson(json))
                "uvd" -> UvdState.fromJson(json.optJSONObject("uvd"))?.let { listener.onUvd(it) }
                "record_filter" -> listener.onRecordFilter(
                    json.optJSONObject("filter"),
                    json.optJSONObject("builtins"),
                    json.optJSONObject("presets"),
                )

                "error", "warn" -> listener.onServerError(json.optString("message", "error"))
            }
        } catch (e: Exception) {
            listener.onServerError("parse: ${e.message}")
        }
    }

    fun send(json: JSONObject) {
        val ws: WebSocket?
        synchronized(lock) { ws = webSocket }
        ws?.send(json.toString())
    }

    fun fetchRecordings(sinceMs: Long): List<Recording> {
        val request = Request.Builder()
            .url("${serverUrl}/api/recordings?since_ms=$sinceMs&limit=500")
            .build()
        http.newCall(request).execute().use { response ->
            if (!response.isSuccessful) return emptyList()
            val array = JSONArray(response.body?.string() ?: "[]")
            val result = mutableListOf<Recording>()
            for (index in 0 until array.length()) {
                result.add(Recording.fromJson(array.getJSONObject(index)))
            }
            return result
        }
    }

    fun download(id: String): ByteArray? {
        val request = Request.Builder().url("${serverUrl}/api/recordings/$id/audio").build()
        http.newCall(request).execute().use { response ->
            return if (response.isSuccessful) response.body?.bytes() else null
        }
    }

    fun deleteRecording(id: String): Boolean {
        val request = Request.Builder().url("${serverUrl}/api/recordings/$id").delete().build()
        http.newCall(request).execute().use { response ->
            return response.isSuccessful
        }
    }

    /* ------------------------------------------------------------------ */
    /* live IQ recording (multi-SDR aware)                                 */
    /* ------------------------------------------------------------------ */
    private fun encodeQuery(value: String): String =
        URLEncoder.encode(value, StandardCharsets.UTF_8.toString())

    private fun apiUrl(path: String, params: List<Pair<String, String>> = emptyList()): String {
        val base = serverUrl.trimEnd('/') + path
        if (params.isEmpty()) return base
        return base + "?" + params.joinToString("&") {
            "${encodeQuery(it.first)}=${encodeQuery(it.second)}"
        }
    }

    private fun executeJson(
        method: String,
        path: String,
        params: List<Pair<String, String>> = emptyList(),
    ): JSONObject {
        val body = if (method.equals("GET", ignoreCase = true)) {
            null
        } else {
            ByteArray(0).toRequestBody(null)
        }
        val request = Request.Builder()
            .url(apiUrl(path, params))
            .method(method, body)
            .build()
        http.newCall(request).execute().use { response ->
            val text = response.body?.string().orEmpty()
            if (!response.isSuccessful) {
                val detail = try {
                    JSONObject(text).optString("detail", "")
                } catch (_: Exception) {
                    ""
                }
                throw IllegalStateException(detail.ifBlank { "HTTP ${response.code}" })
            }
            if (text.isBlank()) return JSONObject()
            return JSONObject(text)
        }
    }

    fun iqRecordStatus(): JSONObject = executeJson("GET", "/api/iq/record/status")

    fun fetchIqDevices(): List<IqRecordDevice> {
        val json = executeJson("GET", "/api/iq/record/devices")
        val array = json.optJSONArray("devices") ?: return emptyList()
        val out = mutableListOf<IqRecordDevice>()
        for (index in 0 until array.length()) {
            array.optJSONObject(index)?.let { out.add(IqRecordDevice.fromJson(it)) }
        }
        return out
    }

    fun fetchIqRecordings(): List<IqRecordingInfo> {
        val request = Request.Builder()
            .url(apiUrl("/api/iq/recordings"))
            .get()
            .build()
        http.newCall(request).execute().use { response ->
            if (!response.isSuccessful) return emptyList()
            val text = response.body?.string().orEmpty()
            val array = try {
                JSONArray(text)
            } catch (_: Exception) {
                return emptyList()
            }
            val out = mutableListOf<IqRecordingInfo>()
            for (index in 0 until array.length()) {
                array.optJSONObject(index)?.let { out.add(IqRecordingInfo.fromJson(it)) }
            }
            return out
        }
    }

    fun startIqRecord(deviceIds: List<String>): JSONObject {
        val ids = deviceIds.map { it.trim() }.filter { it.isNotEmpty() }
        val params = mutableListOf<Pair<String, String>>()
        if (ids.size == 1) {
            params.add("device_id" to ids[0])
        } else if (ids.size > 1) {
            params.add("device_ids" to ids.joinToString(","))
        }
        return executeJson("POST", "/api/iq/record/start", params)
    }

    fun stopIqRecord(): JSONObject = executeJson("POST", "/api/iq/record/stop")

    fun deleteIqRecording(id: String): Boolean {
        val request = Request.Builder()
            .url(apiUrl("/api/iq/recordings/${encodeQuery(id)}"))
            .delete()
            .build()
        http.newCall(request).execute().use { response ->
            return response.isSuccessful
        }
    }

    fun disconnect() {
        val old: WebSocket?
        synchronized(lock) {
            manualDisconnect = true
            generation += 1
            reconnectScheduled = false
            old = webSocket
            webSocket = null
        }
        old?.close(1000, "bye")
    }

    fun shutdown() {
        disconnect()
        scheduler.shutdownNow()
        http.dispatcher.executorService.shutdown()
        http.connectionPool.evictAll()
    }
}
