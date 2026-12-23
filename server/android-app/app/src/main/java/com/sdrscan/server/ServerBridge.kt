// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.server

import android.content.Context
import android.system.Os
import android.util.Log
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File

object ServerBridge {

    private var module: PyObject? = null

    /** Returns false instead of crashing the service when Python refuses to start. */
    fun start(
        context: Context,
        port: Int,
        backend: String = "mock",
        rtlHost: String = "127.0.0.1",
        rtlPort: Int = UsbSdr.DEFAULT_PORT,
    ): Boolean {
        ServerState.starting.value = true
        ServerState.lastError.value = ""
        return try {
            // Must be set before the Python interpreter starts: Python snapshots
            // the C environment into os.environ at startup.
            try {
                val lib = File(context.applicationInfo.nativeLibraryDir, "libfobosusb.so")
                if (lib.isFile) {
                    Os.setenv("SDRSCAN_FOBOS_LIBUSB", lib.absolutePath, true)
                }
            } catch (error: Exception) {
                UsbSdr.appendLog("Fobos libusb setup: ${error.message}")
            }
            try {
                val lib = File(context.applicationInfo.nativeLibraryDir, "libhackrfusb.so")
                if (lib.isFile) {
                    Os.setenv("SDRSCAN_HACKRF_LIB", lib.absolutePath, true)
                }
            } catch (error: Exception) {
                UsbSdr.appendLog("HackRF lib setup: ${error.message}")
            }
            try {
                val lib = File(context.applicationInfo.nativeLibraryDir, "libsdrscan_dsp.so")
                if (lib.isFile) {
                    Os.setenv("SDRSCAN_DSP_LIB", lib.absolutePath, true)
                }
            } catch (error: Exception) {
                UsbSdr.appendLog("DSP lib setup: ${error.message}")
            }
            if (!Python.isStarted()) {
                Python.start(AndroidPlatform(context.applicationContext))
            }

            val launcher = Python.getInstance().getModule("server_launcher")
            module = launcher

            val dataDir = File(context.filesDir, "server-data").apply { mkdirs() }
            val pythonBackend = if (backend == "rtltcp") "rtltcp" else "mock"
            val endpoints = if (backend == "rtltcp") UsbSdr.endpointString(rtlHost) else ""
            if (endpoints.isNotBlank()) {
                UsbSdr.appendLog("Python: USB endpoints = $endpoints")
            }
            val dsdExe = File(context.applicationInfo.nativeLibraryDir, "libsdr_dsd_fme.so")
            if (!dsdExe.isFile) {
                UsbSdr.appendLog("DSD-FME: немає ${dsdExe.absolutePath}")
            }
            launcher.callAttr(
                "start",
                dataDir.absolutePath,
                port,
                pythonBackend,
                rtlHost,
                rtlPort,
                endpoints,
                dsdExe.absolutePath,
            )

            ServerState.port.value = port
            ServerState.running.value = true
            ServerState.starting.value = false
            true
        } catch (error: Throwable) {
            Log.e("SdrScanServer", "python start failed", error)
            UsbSdr.appendLog("сервер не стартував: ${error.message}")
            ServerState.running.value = false
            ServerState.starting.value = false
            ServerState.lastError.value = error.message ?: "невідома помилка Python-сервера"
            false
        }
    }

    fun stop() {
        ServerState.starting.value = false
        try {
            module?.callAttr("stop")
        } catch (error: Throwable) {
            Log.e("SdrScanServer", "python stop failed", error)
        }
        ServerState.running.value = false
    }

    fun logText(): String = try {
        module?.callAttr("log_text")?.toString() ?: ""
    } catch (error: Exception) {
        "log error: ${error.message}"
    }

    fun clearLog() {
        try {
            module?.callAttr("clear_log")
        } catch (_: Exception) {
        }
    }
}
