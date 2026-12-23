// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.server

import android.app.KeyguardManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.usb.UsbManager
import android.os.Build
import androidx.core.content.ContextCompat
import kotlinx.coroutines.runBlocking
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Starts the Python server after the device boots, if the user enabled it.
 *
 * Android clears the USB permission on reboot and only shows the confirmation
 * dialog when somebody can see it.  While the phone is locked there is nobody
 * to answer, so boot starts on the emulator and the dongle is picked up later:
 * the first unlock (or the next dongle attach) switches the running server
 * over to the real USB stream without any manual steps.
 */
class BootReceiver : BroadcastReceiver() {

    companion object {
        /** Sent with adb to replay the whole boot sequence without rebooting. */
        const val ACTION_SIMULATE_BOOT = "com.sdrscan.server.action.SIMULATE_BOOT"

        /** Asks for another USB attempt right now (used by the UI / tests). */
        const val ACTION_RETRY_USB = "com.sdrscan.server.action.RETRY_USB"

        /** Debug-only glibc SDRplay helper probe (ignored by release builds). */
        const val ACTION_SDRPLAY_PROBE = "com.sdrscan.server.action.SDRPLAY_PROBE"

        private val watching = AtomicBoolean(false)
        private val retrying = AtomicBoolean(false)

        fun isLocked(context: Context): Boolean {
            val keyguard = context.getSystemService(Context.KEYGUARD_SERVICE) as? KeyguardManager
                ?: return false
            return keyguard.isDeviceLocked
        }

        /** Listens for unlock / dongle attach until the app process dies. */
        fun watchUnlock(context: Context) {
            if (!watching.compareAndSet(false, true)) return
            val app = context.applicationContext
            val filter = IntentFilter().apply {
                addAction(Intent.ACTION_USER_PRESENT)
                addAction(Intent.ACTION_SCREEN_ON)
                addAction(UsbManager.ACTION_USB_DEVICE_ATTACHED)
                addAction(UsbManager.ACTION_USB_DEVICE_DETACHED)
            }
            val receiver = object : BroadcastReceiver() {
                override fun onReceive(ctx: Context?, event: Intent?) {
                    val action = event?.action ?: return
                    val usbSession = UsbSdr.sessionActive ||
                        (ServerState.running.value && ServerService.liveBackend() == "rtltcp")
                    when (action) {
                        UsbManager.ACTION_USB_DEVICE_ATTACHED,
                        UsbManager.ACTION_USB_DEVICE_DETACHED -> {
                            if (usbSession) {
                                val autoUsb = prefs(app).getBoolean("usb_auto", false) &&
                                    UsbPermissionService.isEnabled(app)
                                bootLog(app, "подія $action → оновлюю USB-стріми")
                                reconcileUsb(app, action, askPermission = autoUsb)
                            } else if (!UsbSdr.running) {
                                bootLog(app, "подія $action → пробую USB")
                                retryUsb(app)
                            }
                        }
                        else -> {
                            if (usbSession) {
                                if (!UsbSdr.running) {
                                    bootLog(app, "подія $action → перевіряю USB після розблокування")
                                    reconcileUsb(app, action, askPermission = true)
                                }
                            } else if (!UsbSdr.running) {
                                bootLog(app, "подія $action → пробую USB")
                                retryUsb(app)
                            }
                        }
                    }
                }
            }
            try {
                ContextCompat.registerReceiver(app, receiver, filter, ContextCompat.RECEIVER_NOT_EXPORTED)
            } catch (error: Exception) {
                watching.set(false)
                bootLog(app, "не вдалося слухати розблокування: ${error.message}")
            }
        }

        /** Reconciles all USB receiver streams after a USB topology change. */
        private fun reconcileUsb(app: Context, reason: String, askPermission: Boolean) {
            Thread {
                try {
                    UsbSdr.init(app)
                    val ok = runBlocking { UsbSdr.reconcile(askPermission = askPermission) }
                    bootLog(
                        app,
                        "USB $reason: ${if (ok) "ок (${UsbSdr.endpointSummary()})" else "немає активних"}",
                    )
                } catch (error: Exception) {
                    bootLog(app, "USB reconcile: ${error.message}")
                }
            }.start()
        }

        /** Starts the dongle(s) and, when it works, moves the server onto them. */
        fun retryUsb(context: Context) {
            if (!retrying.compareAndSet(false, true)) return
            val app = context.applicationContext
            Thread {
                try {
                    val prefs = prefs(app)
                    val mode = prefs.getString("backend", UsbSdr.MODE_B) ?: UsbSdr.MODE_B
                    if (mode == UsbSdr.MODE_MOCK) return@Thread
                    if (!prefs.getBoolean("autostart", false)) return@Thread
                    if (isLocked(app)) {
                        bootLog(app, "USB: екран ще заблоковано — чекаю розблокування")
                        return@Thread
                    }

                    UsbSdr.init(app)
                    val rtlPort = prefs.getInt("rtlport", UsbSdr.DEFAULT_PORT)
                    val ok = runBlocking { UsbSdr.startStream(mode, rtlPort, askPermission = true) }
                    bootLog(app, "USB після розблокування: ${if (ok) "ок" else "немає"}")
                    if (!ok) {
                        // A freshly attached dongle may enumerate a moment later.
                        Thread.sleep(4_000)
                        if (!UsbSdr.running) {
                            val again = runBlocking { UsbSdr.startStream(mode, rtlPort, askPermission = true) }
                            bootLog(app, "USB друга спроба: ${if (again) "ок" else "немає"}")
                            if (again) switchServer(app)
                        }
                        return@Thread
                    }
                    switchServer(app)
                } catch (error: Exception) {
                    bootLog(app, "USB retry: ${error.message}")
                } finally {
                    retrying.set(false)
                }
            }.start()
        }

        private fun switchServer(context: Context) {
            val prefs = prefs(context)
            val port = prefs.getInt("port", 47391)
            val rtlPort = prefs.getInt("rtlport", UsbSdr.DEFAULT_PORT)
            startServer(context, port, "rtltcp", rtlPort)
            bootLog(context, "сервер перемкнувся на USB (${UsbSdr.endpointSummary()})")
        }

        fun startServer(context: Context, port: Int, backend: String, rtlPort: Int) {
            val intent = Intent(context, ServerService::class.java)
                .setAction(ServerService.ACTION_START)
                .putExtra(ServerService.EXTRA_PORT, port)
                .putExtra(ServerService.EXTRA_BACKEND, backend)
                .putExtra(ServerService.EXTRA_RTL_PORT, rtlPort)
            try {
                ContextCompat.startForegroundService(context, intent)
            } catch (error: Exception) {
                bootLog(context, "FGS не стартував: ${error.message}")
                try {
                    context.startService(intent)
                } catch (second: Exception) {
                    bootLog(context, "service не стартував: ${second.message}")
                }
            }
        }

        fun prefs(context: Context) =
            context.getSharedPreferences("sdrscan", Context.MODE_PRIVATE)

        fun bootLog(context: Context, text: String) {
            try {
                val file = File(context.filesDir, "boot.log")
                if (file.exists() && file.length() > 32_000) file.writeText("")
                val stamp = SimpleDateFormat("dd.MM.yyyy HH:mm:ss", Locale.US).format(Date())
                file.appendText("$stamp  $text\n")
            } catch (_: Exception) {
                // diagnostics must never break the boot path
            }
        }
    }

    override fun onReceive(context: Context, intent: Intent) {
        when (intent.action) {
            Intent.ACTION_BOOT_COMPLETED,
            ACTION_SIMULATE_BOOT,
            Intent.ACTION_MY_PACKAGE_REPLACED -> {
                val action = intent.action ?: return
                val pending = goAsync()
                Thread {
                    try {
                        boot(context.applicationContext, action)
                    } finally {
                        pending.finish()
                    }
                }.start()
            }

            ACTION_RETRY_USB -> retryUsb(context.applicationContext)

            ACTION_SDRPLAY_PROBE -> {
                val app = context.applicationContext
                val debuggable = (app.applicationInfo.flags and
                    android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0
                if (!debuggable) return
                Thread {
                    try {
                        bootLog(app, "SDRplay probe: починаю")
                        val text = SdrplayBridge.probe(app)
                        UsbSdr.appendLog("SDRplay probe:\n$text")
                        bootLog(app, "SDRplay probe: " + text.takeLast(600))
                    } catch (error: Throwable) {
                        bootLog(app, "SDRplay probe error: ${error.message}")
                    }
                }.start()
            }
        }
    }

    private fun boot(context: Context, action: String) {
        val prefs = prefs(context)
        if (!prefs.getBoolean("autostart", false)) {
            bootLog(context, "autostart вимкнено в налаштуваннях")
            return
        }

        val port = prefs.getInt("port", 47391)
        val mode = prefs.getString("backend", UsbSdr.MODE_B) ?: UsbSdr.MODE_B
        val rtlPort = prefs.getInt("rtlport", UsbSdr.DEFAULT_PORT)

        bootLog(
            context,
            "подія $action: mode=$mode, порт=$port, екран заблоковано=${isLocked(context)}",
        )

        // The unlock watcher is what saves an unattended reboot: the USB dialog
        // can only be answered after the phone is unlocked.
        watchUnlock(context)

        var effective = "mock"
        if (mode != UsbSdr.MODE_MOCK) {
            if (action != Intent.ACTION_MY_PACKAGE_REPLACED) {
                bootLog(context, "очікування 8 с перед USB…")
                Thread.sleep(8_000)
            }
            val usbAuto = prefs.getBoolean("usb_auto", false) &&
                UsbPermissionService.isEnabled(context)
            bootLog(context, "авто-USB=$usbAuto, заблоковано=${isLocked(context)}")
            UsbSdr.init(context)

            var started = false
            for (attempt in 1..3) {
                started = runBlocking {
                    UsbSdr.startStream(mode, rtlPort, askPermission = usbAuto)
                }
                bootLog(
                    context,
                    "USB спроба $attempt: ${if (started) "ок (${UsbSdr.endpointSummary()})" else "немає"}",
                )
                if (started) break
                Thread.sleep(6_000)
            }
            if (started) {
                effective = "rtltcp"
            } else {
                UsbSdr.appendLog("автозапуск: USB недоступний — чекаю донгл/дозвіл (без демо-режиму)")
                bootLog(context, "сервер не стартував у демо-режимі; чекаю USB")
                return
            }
        }

        startServer(context, port, effective, rtlPort)
        bootLog(context, "сервіс запущено, backend=$effective")
    }
}
