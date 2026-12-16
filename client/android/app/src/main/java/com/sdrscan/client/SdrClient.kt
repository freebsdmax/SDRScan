package com.sdrscan.client

import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import org.json.JSONArray
import org.json.JSONObject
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
        fun onError(message: String)
        fun onClosed()
    }

    private val http = OkHttpClient.Builder()
        .pingInterval(20, TimeUnit.SECONDS)
        .build()

    private var webSocket: WebSocket? = null
    private var baseUrl = ""
    private var pendingRecId = ""

    val serverUrl: String get() = baseUrl

    fun connect(url: String) {
        disconnect()

        baseUrl = url.trim().removeSuffix("/").let {
            if (it.startsWith("http")) it else "http://$it"
        }

        val socketUrl = baseUrl
            .replace("https://", "wss://")
            .replace("http://", "ws://") + "/ws"

        val request = Request.Builder().url(socketUrl).build()
        webSocket = http.newWebSocket(request, object : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) = handleText(text)

            override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
                listener.onAudio(pendingRecId, bytes.toByteArray())
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                listener.onError(t.message ?: "websocket failure")
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                listener.onClosed()
            }
        })
    }

    private fun handleText(text: String) {
        try {
            val json = JSONObject(text)
            when (json.optString("type")) {
                "hello" -> {
                    val device = json.optJSONObject("device")?.optString("name") ?: "SDR"
                    listener.onHello(
                        device,
                        Profile.fromJson(json.optJSONObject("profile") ?: JSONObject()),
                        Status.fromJson(json.optJSONObject("state") ?: JSONObject()),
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

                "error", "warn" -> listener.onError(json.optString("message", "error"))
            }
        } catch (e: Exception) {
            listener.onError("parse: ${e.message}")
        }
    }

    fun send(json: JSONObject) {
        webSocket?.send(json.toString())
    }

    fun fetchRecordings(sinceMs: Long): List<Recording> {
        val request = Request.Builder()
            .url("$baseUrl/api/recordings?since_ms=$sinceMs&limit=500")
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
        val request = Request.Builder().url("$baseUrl/api/recordings/$id/audio").build()
        http.newCall(request).execute().use { response ->
            return if (response.isSuccessful) response.body?.bytes() else null
        }
    }

    fun deleteRecording(id: String): Boolean {
        val request = Request.Builder().url("$baseUrl/api/recordings/$id").delete().build()
        http.newCall(request).execute().use { response ->
            return response.isSuccessful
        }
    }

    fun disconnect() {
        webSocket?.close(1000, "bye")
        webSocket = null
    }
}
