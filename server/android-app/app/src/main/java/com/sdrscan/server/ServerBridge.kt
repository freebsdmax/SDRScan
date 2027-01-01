// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.server

import android.content.Context
import android.system.Os
import android.util.Log
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import com.chaquo.python.android.AndroidPlatform
import java.io.File

/**
 * Starts the Android server core inside the app process.
 *
 * Two cores are bundled:
 *  - Rust (`libsdrscan_server_rust.so`), a native ARM/ARM64/x86_64 executable
 *    launched through [NativeUsb.daemonStart]; fast startup, supports RTL-SDR,
 *    RTL-TCP, Fobos, HackRF, USRP B200 (UHD bridge) and the mock backend;
 *  - Python (Chaquopy + FastAPI), which also drives the SDRplay RSP glibc
 *    bridge.
 */
object ServerBridge {

    private var module: PyObject? = null
    private var rustPid: Int = 0
    private var rustLogFile: File? = null
    @Volatile
    private var rustActive: Boolean = false
    @Volatile
    private var activeEngine: String = ""

    fun currentEngine(): String = activeEngine

    /** Returns false instead of crashing the service when the core fails to start. */
    fun start(
        context: Context,
        port: Int,
        backend: String = "mock",
        rtlHost: String = "127.0.0.1",
        rtlPort: Int = UsbSdr.DEFAULT_PORT,
        engine: String = "auto",
    ): Boolean {
        ServerState.starting.value = true
        ServerState.lastError.value = ""
        return try {
            if (rustPid > 0) {
                try {
                    if (NativeUsb.rtlTcpAlive(rustPid)) NativeUsb.rtlTcpStop(rustPid)
                } catch (_: Exception) {
                }
                rustPid = 0
                rustActive = false
            }
            // Must be set before Python starts and before the Rust daemon is
            // forked: Python snapshots the C environment at interpreter startup
            // and the native child inherits the app environment.
            setLibEnv(context, "SDRSCAN_FOBOS_LIBUSB", "libfobosusb.so", "Fobos libusb")
            setLibEnv(context, "SDRSCAN_HACKRF_LIB", "libhackrfusb.so", "HackRF lib")
            setLibEnv(context, "SDRSCAN_DSP_LIB", "libsdrscan_dsp.so", "DSP lib")

            val dataDir = File(context.filesDir, "server-data").apply { mkdirs() }
            val pythonBackend = if (backend == "rtltcp") "rtltcp" else "mock"
            val endpoints = if (backend == "rtltcp") UsbSdr.endpointString(rtlHost) else ""
            val nativeDir = File(context.applicationInfo.nativeLibraryDir)
            val rustExe = File(nativeDir, "libsdrscan_server_rust.so")
            val dsdExe = File(nativeDir, "libsdr_dsd_fme.so")
            val engineNorm = engine.trim().lowercase()
            val hasSdrplayEndpoint = endpoints
                .split(',', '\n')
                .any { it.trim().startsWith("sdrplay", ignoreCase = true) }
            val wantsRust = engineNorm != "python" && rustExe.isFile && !hasSdrplayEndpoint
            if (engineNorm == "rust" && !rustExe.isFile) {
                UsbSdr.appendLog("Rust-ядро відсутнє в APK (${rustExe.absolutePath}) — запускаю Python")
            }
            if (engineNorm == "rust" && hasSdrplayEndpoint) {
                UsbSdr.appendLog("SDRplay RSP обслуговує лише Python-ядро — запускаю Python")
            }

            if (wantsRust) {
                // A previously running Python core (if any) must release its
                // port and HTTP server before the Rust core binds the port.
                stopPython()
                val logFile = File(context.filesDir, "server_rust.log")
                runCatching { logFile.writeText("") }
                configureRustEnv(
                    context, dataDir, port, pythonBackend, rtlHost, rtlPort,
                    endpoints, dsdExe,
                )
                val pid = try {
                    NativeUsb.daemonStart(rustExe.absolutePath, logFile.absolutePath)
                } catch (error: Throwable) {
                    UsbSdr.appendLog("Rust daemonStart: ${error.message}")
                    -1
                }
                if (pid <= 0) {
                    val reason = NativeUsb.lastError().ifBlank { "код $pid" }
                    throw IllegalStateException("Rust-сервер не стартував: $reason")
                }
                rustPid = pid
                rustLogFile = logFile
                rustActive = true
                activeEngine = "rust"
                ServerState.port.value = port
                ServerState.running.value = true
                ServerState.starting.value = false
                UsbSdr.appendLog("Rust-core: pid=$pid, backend=$pythonBackend, port=$port")
                if (endpoints.isNotBlank()) {
                    UsbSdr.appendLog("Rust: USB endpoints = $endpoints")
                }
                return true
            }

            if (!Python.isStarted()) {
                Python.start(AndroidPlatform(context.applicationContext))
            }
            val launcher = Python.getInstance().getModule("server_launcher")
            module = launcher
            rustActive = false
            activeEngine = "python"

            if (endpoints.isNotBlank()) {
                UsbSdr.appendLog("Python: USB endpoints = $endpoints")
            }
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
            Log.e("SdrScanServer", "server start failed", error)
            UsbSdr.appendLog("сервер не стартував: ${error.message}")
            ServerState.running.value = false
            ServerState.starting.value = false
            ServerState.lastError.value = error.message ?: "невідома помилка сервера"
            false
        }
    }

    private fun setLibEnv(context: Context, name: String, libName: String, label: String) {
        try {
            val lib = File(context.applicationInfo.nativeLibraryDir, libName)
            if (lib.isFile) {
                Os.setenv(name, lib.absolutePath, true)
            }
        } catch (error: Exception) {
            UsbSdr.appendLog("$label setup: ${error.message}")
        }
    }

    private fun setEnv(name: String, value: String) {
        try {
            Os.setenv(name, value, true)
        } catch (error: Exception) {
            UsbSdr.appendLog("env $name: ${error.message}")
        }
    }

    private fun configureRustEnv(
        context: Context,
        dataDir: File,
        port: Int,
        backend: String,
        rtlHost: String,
        rtlPort: Int,
        endpoints: String,
        dsdExe: File,
    ) {
        val endpointFile = File(context.filesDir, "rtl_endpoints.txt")
        setEnv("SDRSCAN_DATA", dataDir.absolutePath)
        setEnv("SDRSCAN_BACKEND", backend)
        setEnv("SDRSCAN_HOST", "0.0.0.0")
        setEnv("SDRSCAN_PORT", port.toString())
        setEnv("SDRSCAN_RTL_TCP_HOST", rtlHost)
        setEnv("SDRSCAN_RTL_TCP_PORT", rtlPort.toString())
        val prefs = context.getSharedPreferences("sdrscan", Context.MODE_PRIVATE)
        setEnv("SDRSCAN_RTL_GAIN", prefs.getString("rtl_gain", "auto") ?: "auto")
        setEnv("SDRSCAN_MULTI_OVERLAP", prefs.getString("multi_overlap", "25") ?: "25")
        setEnv("SDRSCAN_RETENTION_HOURS", prefs.getString("retention_hours", "72") ?: "72")
        setEnv("SDRSCAN_MAX_RECORD_SECONDS", prefs.getString("max_record_seconds", "300") ?: "300")
        val dataDirPref = prefs.getString("data_dir", "").orEmpty().trim()
        if (dataDirPref.isNotEmpty()) setEnv("SDRSCAN_DATA", dataDirPref)
        val iqDirPref = prefs.getString("iq_recordings_dir", "").orEmpty().trim()
        if (iqDirPref.isNotEmpty()) {
            setEnv("SDRSCAN_IQ_RECORDINGS_DIR", iqDirPref)
        } else {
            try { Os.unsetenv("SDRSCAN_IQ_RECORDINGS_DIR") } catch (_: Exception) { }
        }
        setEnv(
            "SDRSCAN_RTL_TCP_ENDPOINTS",
            if (backend == "rtltcp") endpoints.ifBlank { "$rtlHost:$rtlPort" } else "",
        )
        setEnv("SDRSCAN_RTL_TCP_ENDPOINTS_FILE", endpointFile.absolutePath)
        setEnv("SDRSCAN_RTL_SAMPLE_RATE", "240000")
        if (dsdExe.isFile) {
            setEnv("SDRSCAN_DSD_FME", dsdExe.absolutePath)
        } else {
            try {
                Os.unsetenv("SDRSCAN_DSD_FME")
            } catch (_: Exception) {
            }
        }
    }

    private fun stopPython() {
        val mod = module ?: return
        try {
            mod.callAttr("stop")
        } catch (error: Throwable) {
            Log.e("SdrScanServer", "python stop failed", error)
        }
        module = null
    }

    fun stop() {
        ServerState.starting.value = false
        if (rustPid > 0) {
            try {
                NativeUsb.rtlTcpStop(rustPid)
            } catch (error: Throwable) {
                Log.e("SdrScanServer", "rust stop failed", error)
            }
            rustPid = 0
        }
        rustActive = false
        activeEngine = ""
        stopPython()
        ServerState.running.value = false
    }

    private fun readLogTail(file: File?, maxChars: Int = 12_000): String {
        val target = file ?: return ""
        return try {
            if (!target.isFile) "" else target.readText(Charsets.UTF_8).takeLast(maxChars)
        } catch (error: Exception) {
            "log error: ${error.message}"
        }
    }

    fun logText(): String {
        if (rustActive) return readLogTail(rustLogFile)
        return try {
            module?.callAttr("log_text")?.toString() ?: ""
        } catch (error: Exception) {
            "log error: ${error.message}"
        }
    }

    fun clearLog() {
        if (rustActive) {
            try {
                rustLogFile?.writeText("")
            } catch (_: Exception) {
            }
        }
        try {
            module?.callAttr("clear_log")
        } catch (_: Exception) {
        }
    }
}
