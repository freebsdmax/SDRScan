// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.server

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import androidx.core.app.NotificationCompat

class ServerService : Service() {

    companion object {
        const val ACTION_START = "com.sdrscan.server.START"
        const val ACTION_STOP = "com.sdrscan.server.STOP"
        const val ACTION_RESTART = "com.sdrscan.server.RESTART"
        const val EXTRA_PORT = "port"
        const val EXTRA_BACKEND = "backend"
        const val EXTRA_RTL_PORT = "rtl_port"
        const val EXTRA_ENGINE = "engine"

        private const val CHANNEL_ID = "sdrscan-server"
        private const val NOTIFICATION_ID = 1

        @Volatile
        private var liveBackend = "none"

        fun liveBackend(): String = liveBackend
    }

    private val main = Handler(Looper.getMainLooper())

    override fun onCreate() {
        super.onCreate()
        createChannel()
        startForeground(NOTIFICATION_ID, buildNotification("Сервер запускається…"))
        // Keeps watching for the first unlock / dongle attach even when the app
        // was not started by BootReceiver (for example after a manual launch).
        BootReceiver.watchUnlock(this)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        when (intent?.action) {
            ACTION_START -> {
                val port = intent.getIntExtra(EXTRA_PORT, 47391)
                val backend = intent.getStringExtra(EXTRA_BACKEND) ?: "mock"
                val rtlPort = intent.getIntExtra(EXTRA_RTL_PORT, UsbSdr.DEFAULT_PORT)
                val prefs = getSharedPreferences("sdrscan", Context.MODE_PRIVATE)
                val engine = intent.getStringExtra(EXTRA_ENGINE)
                    ?: prefs.getString("engine", "auto")
                    ?: "auto"
                val source = if (backend == "rtltcp") "USB SDR" else "емулятор"

                // Core startup and shutdown can take a few seconds; never run
                // them on the main thread or Android kills the FGS/process.
                Thread {
                    if (ServerState.running.value && liveBackend != backend) {
                        UsbSdr.appendLog("перемикаю сервер: $liveBackend → $backend")
                        ServerBridge.stop()
                    }
                    val ok = ServerBridge.start(this, port, backend, "127.0.0.1", rtlPort, engine)
                    if (ok) {
                        liveBackend = backend
                    } else {
                        ServerState.lastError.value = ServerState.lastError.value
                            .ifBlank { "Сервер не запустився — див. журнал" }
                    }
                    val core = ServerBridge.currentEngine().ifBlank { engine }
                    main.post {
                        updateNotification(
                            if (ok) "Сервер працює: порт $port ($source, $core)"
                            else "Сервер не запустився — див. журнал"
                        )
                    }
                    if (!ok) {
                        // A previous core may still be marked running after a
                        // partial start attempt; make the UI reflect reality.
                        ServerState.running.value = false
                    }
                }.start()
            }

            ACTION_RESTART -> {
                val port = intent.getIntExtra(EXTRA_PORT, 47391)
                val backend = intent.getStringExtra(EXTRA_BACKEND) ?: "mock"
                val rtlPort = intent.getIntExtra(EXTRA_RTL_PORT, UsbSdr.DEFAULT_PORT)
                val prefs = getSharedPreferences("sdrscan", Context.MODE_PRIVATE)
                val engine = intent.getStringExtra(EXTRA_ENGINE)
                    ?: prefs.getString("engine", "auto")
                    ?: "auto"
                Thread {
                    ServerState.running.value = false
                    ServerBridge.stop()
                    val ok = ServerBridge.start(this, port, backend, "127.0.0.1", rtlPort, engine)
                    if (ok) {
                        liveBackend = backend
                    } else {
                        ServerState.running.value = false
                    }
                    main.post {
                        updateNotification(
                            if (ok) "Ядро перезапущено: порт $port" else "Ядро не перезапустилось — див. журнал"
                        )
                    }
                }.start()
            }

            ACTION_STOP -> {
                ServerState.running.value = false
                ServerState.starting.value = false
                ServerState.lastError.value = ""
                liveBackend = "none"
                Thread {
                    ServerBridge.stop()
                    UsbSdr.stopStream()
                    main.post {
                        updateNotification("Сервер зупинено")
                        stopForeground(STOP_FOREGROUND_REMOVE)
                        stopSelf()
                    }
                }.start()
            }
        }
        return START_NOT_STICKY
    }

    private fun createChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val manager = getSystemService(NotificationManager::class.java)
            manager.createNotificationChannel(
                NotificationChannel(CHANNEL_ID, "SDR Scan Server", NotificationManager.IMPORTANCE_LOW)
            )
        }
    }

    private fun buildNotification(text: String): Notification {
        val intent = Intent(this, MainActivity::class.java)
        val pending = PendingIntent.getActivity(
            this, 0, intent, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )

        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("SDR Scan Server")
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
}
