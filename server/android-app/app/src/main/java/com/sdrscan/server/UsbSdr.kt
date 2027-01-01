// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.server

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbDeviceConnection
import android.hardware.usb.UsbManager
import android.os.Build
import android.system.Os
import android.util.Log
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.io.File
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket

data class UsbDeviceInfo(
    val name: String,
    val vendorId: Int,
    val productId: Int,
    val deviceId: Int,
    val granted: Boolean,
    val kind: String = "usb",
)

data class UsbStreamInfo(
    val deviceId: Int,
    val name: String,
    val port: Int,
    val mode: String,
    val transport: String,
    val pid: Int = 0,
)

/**
 * RTL-SDR dongles are exposed as local rtl_tcp-compatible streams in two
 * interchangeable backends:
 *
 *  A - the bundled rtl_tcp executable runs as a child process (one per dongle)
 *  B - an in-process server inside libsdrusb.so (librtlsdr + JNI) for a single
 *      dongle; when several dongles are attached, mode B automatically uses
 *      the process transport for all of them because the JNI streamer is a
 *      single-device singleton.
 *
 * SDRplay RSP receivers use one bundled glibc helper process per device
 * (sdrplay_apiService + libsdrplay_api.so.3 cannot load into bionic); the helper
 * exposes a 16-bit IQ bridge on its own local port. Fobos SDR receivers share
 * the Android USB fd with the bundled libfobosusb.so through FOBOS_USB_FD and
 * run the same async agile protocol as the desktop Python core. HackRF
 * receivers use the bundled libhackrfusb.so through HACKRF_USB_FD. The Python server receives
 * the typed endpoint list, stitches everything into a MultiDevice panorama and
 * watches [ENDPOINT_FILE] to add/remove receivers on USB attach/detach without
 * restarting the server.
 */
object UsbSdr {
    const val MODE_MOCK = "mock"
    const val MODE_A = "a"
    const val MODE_B = "b"

    const val DEFAULT_PORT = 1234
    const val SAMPLE_RATE = 240_000
    const val FOBOS_VENDOR = 0x16D0
    const val FOBOS_PRODUCT = 0x132E
    private const val FOBOS_FD_ENV = "FOBOS_USB_FD"
    const val HACKRF_VENDOR = 0x1D50
    private val HACKRF_PRODUCTS = setOf(0x6089, 0x604B, 0xCC15)
    private const val HACKRF_FD_ENV = "HACKRF_USB_FD"
    const val B200_VENDOR = 0x2500
    private val B200_PRODUCTS = setOf(0x0020, 0x0021)
    private const val ACTION_PERMISSION = "com.sdrscan.server.USB_PERMISSION"
    private const val MAX_LOG = 12_000
    private const val ENDPOINT_FILE = "rtl_endpoints.txt"
    private const val SDRPLAY_WAIT_TIMEOUT = 0
    private const val SDRPLAY_WAIT_READY = 1
    private const val SDRPLAY_WAIT_DETACHED = 2

    /**
     * True only when this build includes the SDRplay RSP bridge AND the
     * device/runtime can actually load it: a 64-bit process (the bridge is
     * ARM64 only) with the SDRplay native libs in the APK for this ABI.
     * A universal APK therefore runs on 32-bit ARM phones/tablets without
     * SDRplay and enables SDRplay automatically on arm64 devices.
     */
    val sdrplaySupported: Boolean
        get() {
            if (!BuildConfig.SDRPLAY_SUPPORTED) return false
            if (sdrplayRuntimeChecked) return sdrplayRuntimeOk
            synchronized(this) {
                if (!sdrplayRuntimeChecked) {
                    sdrplayRuntimeOk = try {
                        val ctx = appContext
                        val dir = ctx?.applicationInfo?.nativeLibraryDir
                        android.os.Process.is64Bit() && dir != null &&
                            File(dir, "libsdrplay_bridge_glibc.so").isFile &&
                            File(dir, "libsdrplay_apiService.so").isFile &&
                            File(dir, "libsdrplay_api_3.so").isFile &&
                            File(dir, "libsdrshim.so").isFile
                    } catch (_: Throwable) {
                        false
                    }
                    sdrplayRuntimeChecked = true
                }
            }
            return sdrplayRuntimeOk
        }

    @Volatile
    private var sdrplayRuntimeChecked = false
    @Volatile
    private var sdrplayRuntimeOk = false

    private val receiverList: String
        get() = if (sdrplaySupported) "RTL-SDR, SDRplay, B200, Fobos або HackRF"
        else "RTL-SDR, B200, Fobos або HackRF"

    private val receiverStatus: String
        get() = if (sdrplaySupported) "RTL-SDR / SDRplay / B200 / Fobos / HackRF"
        else "RTL-SDR / B200 / Fobos / HackRF"

    val devices = MutableStateFlow<List<UsbDeviceInfo>>(emptyList())
    val streams = MutableStateFlow<List<UsbStreamInfo>>(emptyList())
    val status = MutableStateFlow("USB не запущено")
    val progress = MutableStateFlow<String?>(null)
    val log = MutableStateFlow("")
    val active = MutableStateFlow(false)

    /** True while at least one USB stream is currently serving IQ. */
    @Volatile
    var running: Boolean = false
        private set

    /** True from a successful start until an explicit stop; survives all-dongles-unplugged. */
    @Volatile
    var sessionActive: Boolean = false
        private set

    @Volatile
    var activeMode: String = MODE_A
        private set

    private class ActiveStream(
        val deviceId: Int,
        val name: String,
        val port: Int,
        val mode: String,
        val transport: String, // "jni", "rtl_tcp" or "sdrplay"
        val connection: UsbDeviceConnection,
        val device: UsbDevice,
        val pid: Int,
        val logFile: File?,
        var logOffset: Long,
    )

    private var appContext: Context? = null
    @Volatile
    private var activeStreams: List<ActiveStream> = emptyList()
    @Volatile
    private var fakeActive = false
    @Volatile
    private var fakePort = DEFAULT_PORT
    @Volatile
    private var basePort = DEFAULT_PORT
    private val opMutex = Mutex()
    private val buffer = StringBuilder()

    fun init(context: Context) {
        appContext = context.applicationContext
        refreshDevices()
    }

    // ---------------------------------------------------------------- devices

    fun refreshDevices() {
        val ctx = appContext ?: return
        val manager = ctx.getSystemService(Context.USB_SERVICE) as? UsbManager ?: return
        devices.value = manager.deviceList.values
            .sortedBy { it.deviceId }
            .map { dev ->
                UsbDeviceInfo(
                    name = describe(dev),
                    vendorId = dev.vendorId,
                    productId = dev.productId,
                    deviceId = dev.deviceId,
                    granted = manager.hasPermission(dev),
                    kind = when {
                        isFobos(dev) -> "fobos"
                        isHackrf(dev) -> "hackrf"
                        isB200(dev) -> "b200"
                        isSdrplay(dev) -> if (sdrplaySupported) "sdrplay" else "usb"
                        isRtl(dev) -> "rtl"
                        else -> "usb"
                    },
                )
            }
    }

    private fun describe(dev: UsbDevice): String {
        val vendor = String.format("%04x", dev.vendorId)
        val product = String.format("%04x", dev.productId)
        val fallback = when {
            isFobos(dev) -> "Fobos SDR"
            isHackrf(dev) -> "HackRF One"
            isB200(dev) -> "USRP B200"
            isSdrplay(dev) -> "SDRplay RSP"
            else -> "USB $vendor:$product"
        }
        val name = dev.productName?.takeIf { it.isNotBlank() } ?: fallback
        return "$name ($vendor:$product)" +
            if (isSdrplay(dev) && !sdrplaySupported) " — SDRplay RSP не підтримується" else ""
    }

    private fun isRtl(dev: UsbDevice): Boolean {
        if (dev.vendorId == 0x0bda) return true
        // A few clones expose the RTL2832 through another vendor id.
        return dev.productId == 0x2832 || dev.productId == 0x2838
    }

    private fun isSdrplay(dev: UsbDevice): Boolean = dev.vendorId == 0x1df7

    private fun isFobos(dev: UsbDevice): Boolean =
        dev.vendorId == FOBOS_VENDOR && dev.productId == FOBOS_PRODUCT

    private fun isHackrf(dev: UsbDevice): Boolean =
        dev.vendorId == HACKRF_VENDOR && dev.productId in HACKRF_PRODUCTS

    private fun isB200(dev: UsbDevice): Boolean =
        dev.vendorId == B200_VENDOR && dev.productId in B200_PRODUCTS

    private fun rtlDevices(manager: UsbManager): List<UsbDevice> =
        manager.deviceList.values
            .filter { isRtl(it) }
            .sortedWith(compareBy<UsbDevice> { it.deviceId })

    private fun sdrplayDevices(manager: UsbManager): List<UsbDevice> =
        if (!sdrplaySupported) emptyList()
        else manager.deviceList.values
            .filter { isSdrplay(it) }
            .sortedWith(compareBy<UsbDevice> { it.deviceId })

    private fun rawSdrplayDevices(manager: UsbManager): List<UsbDevice> =
        manager.deviceList.values
            .filter { isSdrplay(it) }
            .sortedWith(compareBy<UsbDevice> { it.deviceId })

    private fun fobosDevices(manager: UsbManager): List<UsbDevice> =
        manager.deviceList.values
            .filter { isFobos(it) }
            .sortedWith(compareBy<UsbDevice> { it.deviceId })

    private fun hackrfDevices(manager: UsbManager): List<UsbDevice> =
        manager.deviceList.values
            .filter { isHackrf(it) }
            .sortedWith(compareBy<UsbDevice> { it.deviceId })

    private fun b200Devices(manager: UsbManager): List<UsbDevice> =
        manager.deviceList.values
            .filter { isB200(it) }
            .sortedWith(compareBy<UsbDevice> { it.deviceId })

    private fun attachedSdrDevices(manager: UsbManager): List<UsbDevice> =
        (rtlDevices(manager) + sdrplayDevices(manager) + b200Devices(manager) +
            fobosDevices(manager) + hackrfDevices(manager))
            .sortedBy { it.deviceId }

    // -------------------------------------------------------------- endpoints

    private fun endpointLines(host: String = "127.0.0.1"): List<String> {
        if (fakeActive) {
            return listOf("rtl $host:$fakePort")
        }
        return activeStreams.map { stream ->
            val kind = when (stream.transport) {
                "sdrplay" -> "sdrplay"
                "fobos" -> "fobos"
                "hackrf" -> "hackrf"
                "b200" -> "b200"
                else -> "rtl"
            }
            "$kind $host:${stream.port}"
        }
    }

    /** Comma-separated typed local endpoints exposed to the Python server. */
    fun endpointString(host: String = "127.0.0.1"): String =
        endpointLines(host).joinToString(",")

    fun endpointSummary(): String = endpointString().ifEmpty { "—" }

    private fun endpointFile(ctx: Context): File = File(ctx.filesDir, ENDPOINT_FILE)

    private fun writeEndpointsFile() {
        val ctx = appContext ?: return
        val lines = endpointLines("127.0.0.1")
        val text = if (lines.isEmpty()) "" else lines.joinToString("\n") + "\n"
        try {
            val target = endpointFile(ctx)
            val tmp = File(ctx.filesDir, "$ENDPOINT_FILE.tmp")
            tmp.writeText(text, Charsets.UTF_8)
            if (!tmp.renameTo(target)) {
                target.writeText(text, Charsets.UTF_8)
                tmp.delete()
            }
        } catch (error: Exception) {
            appendLog("файл endpoint'ів: ${error.message}")
        }
    }

    private fun publishStreams() {
        val items = if (fakeActive) {
            listOf(UsbStreamInfo(-1, "Тестовий стрім", fakePort, MODE_B, "fake"))
        } else {
            activeStreams.map {
                UsbStreamInfo(it.deviceId, it.name, it.port, it.mode, it.transport, it.pid)
            }
        }
        streams.value = items
    }

    // -------------------------------------------------------------- lifecycle

    suspend fun startStream(
        mode: String,
        requestedPort: Int,
        askPermission: Boolean = true,
    ): Boolean = opMutex.withLock {
        val ctx = appContext ?: return@withLock false
        val targetPort = if (requestedPort in 1024..65535) requestedPort else DEFAULT_PORT
        appendLog("startStream(mode=$mode, port=$targetPort, running=$running, streams=${activeStreams.size})")
        progress.value = "Підключення USB…"

        // Starting the server calls startStream() again. Keep already working
        // streams when the mode, base port and attached dongle set are unchanged.
        if (fakeActive && mode == MODE_B && basePort == targetPort) {
            appendLog("використовую вже запущений тестовий стрім")
            progress.value = null
            return@withLock true
        }
        if (running && !fakeActive && activeMode == mode && basePort == targetPort) {
            val manager = ctx.getSystemService(Context.USB_SERVICE) as? UsbManager
            val attached = manager?.let { m ->
                attachedSdrDevices(m).map { dev -> dev.deviceId }.sorted()
            } ?: emptyList()
            val current = activeStreams.map { it.deviceId }.sorted()
            if (attached.isNotEmpty() && attached == current) {
                appendLog("USB-стріми вже працюють для ${current.size} приймачів — залишаю як є")
                progress.value = null
                return@withLock true
            }
        }

        stopStreamInternal(clearFile = false, endSession = false)
        return@withLock startStreamsInternal(mode, targetPort, askPermission, keepSessionOnFailure = false)
    }

    private suspend fun startStreamsInternal(
        mode: String,
        targetPort: Int,
        askPermission: Boolean,
        keepSessionOnFailure: Boolean,
    ): Boolean {
        val ctx = appContext ?: return false
        activeMode = mode
        basePort = targetPort
        fakeActive = false
        activeStreams = emptyList()
        running = false
        active.value = false
        publishStreams()
        progress.value = "Пошук $receiverStatus…"

        val manager = ctx.getSystemService(Context.USB_SERVICE) as? UsbManager
        if (manager == null) {
            appendLog("UsbManager недоступний")
            status.value = "USB недоступний"
            if (!keepSessionOnFailure) sessionActive = false
            progress.value = null
            writeEndpointsFile()
            return false
        }

        val attachedRtl = rtlDevices(manager)
        val attachedSdrplay = sdrplayDevices(manager)
        val attachedB200 = b200Devices(manager)
        val attachedFobos = fobosDevices(manager)
        val attachedHackrf = hackrfDevices(manager)
        val unsupportedSdrplay = if (sdrplaySupported) emptyList()
        else rawSdrplayDevices(manager)
        if (unsupportedSdrplay.isNotEmpty()) {
            appendLog(
                "SDRplay RSP знайдено (${unsupportedSdrplay.size}), але ця збірка без підтримки SDRplay RSP"
            )
        }
        if (attachedRtl.isEmpty() && attachedSdrplay.isEmpty() && attachedB200.isEmpty() &&
            attachedFobos.isEmpty() && attachedHackrf.isEmpty()
        ) {
            status.value = "$receiverStatus не знайдено"
            appendLog("$receiverList не знайдено. Підключіть приймач через OTG.")
            refreshDevices()
            if (!keepSessionOnFailure) sessionActive = false
            progress.value = null
            writeEndpointsFile()
            return false
        }
        if (attachedRtl.isNotEmpty()) {
            appendLog("знайдено RTL-SDR: ${attachedRtl.size} — ${attachedRtl.joinToString { describe(it) }}")
        }
        if (attachedSdrplay.isNotEmpty()) {
            appendLog("знайдено SDRplay: ${attachedSdrplay.size} — ${attachedSdrplay.joinToString { describe(it) }}")
        }
        if (attachedB200.isNotEmpty()) {
            appendLog("B200 detected: ${attachedB200.size} -> ${attachedB200.joinToString { describe(it) }}")
        }

        if (attachedFobos.isNotEmpty()) {
            appendLog("Fobos detected: ${attachedFobos.size} -> ${attachedFobos.joinToString { describe(it) }}")
        }
        if (attachedHackrf.isNotEmpty()) {
            appendLog("HackRF detected: ${attachedHackrf.size} -> ${attachedHackrf.joinToString { describe(it) }}")
        }

        val attached = attachedRtl + attachedSdrplay + attachedB200 + attachedFobos + attachedHackrf
        val candidates = mutableListOf<UsbDevice>()
        var waitingUnlock = false
        for (dev in attached) {
            if (!manager.hasPermission(dev)) {
                if (!askPermission) {
                    appendLog("немає дозволу USB для ${describe(dev)} — пропускаю")
                    continue
                }
                if (BootReceiver.isLocked(ctx)) {
                    appendLog("екран заблоковано — дозвіл USB для ${describe(dev)} запитаю після розблокування")
                    waitingUnlock = true
                    continue
                }
                progress.value = "Очікую дозвіл USB: ${describe(dev)}"
                appendLog("запит дозволу USB для ${describe(dev)}…")
                if (!requestPermission(ctx, manager, dev)) {
                    appendLog("дозвіл USB не надано для ${describe(dev)}")
                    continue
                }
            }
            candidates.add(dev)
        }
        if (candidates.isEmpty()) {
            status.value = if (waitingUnlock) "очікую розблокування" else "немає дозволу USB"
            if (!keepSessionOnFailure) sessionActive = false
            progress.value = null
            writeEndpointsFile()
            return false
        }
        progress.value = "Запуск приймачів…"

        val exe = File(ctx.applicationInfo.nativeLibraryDir, "libsdr_rtl_tcp.so")
        val rtlCandidates = candidates.filter {
            !isSdrplay(it) && !isB200(it) && !isFobos(it) && !isHackrf(it)
        }
        val useJniForSingle = mode == MODE_B && rtlCandidates.size == 1
        if (rtlCandidates.size > 1 && mode == MODE_B) {
            appendLog("режим B: для ${rtlCandidates.size} RTL-SDR запускаю окремі rtl_tcp процеси")
        }
        if (rtlCandidates.isNotEmpty() && !useJniForSingle && !exe.exists()) {
            appendLog("немає rtl_tcp: ${exe.absolutePath}")
        }

        val usedPorts = mutableSetOf<Int>()
        val started = mutableListOf<ActiveStream>()
        for (dev in candidates) {
            val port = if (isB200(dev)) {
                findFreePortPair(targetPort, usedPorts)
            } else {
                findFreePort(targetPort, usedPorts)
            }
            usedPorts.add(port)
            if (isSdrplay(dev)) {
                val stream = startSdrplayStream(ctx, manager, dev, port, askPermission)
                if (stream != null) started.add(stream)
                continue
            }
            if (isB200(dev)) {
                usedPorts.add(port + 1)
                val stream = startB200Stream(ctx, manager, dev, port)
                if (stream != null) started.add(stream)
                continue
            }
            if (isFobos(dev)) {
                if (started.any { it.transport == "fobos" }) {
                    appendLog("Fobos: only one receiver is supported at a time; skipping ${describe(dev)}")
                    continue
                }
                val stream = startFobosStream(manager, dev, port)
                if (stream != null) started.add(stream)
                continue
            }
            if (isHackrf(dev)) {
                if (started.any { it.transport == "hackrf" }) {
                    appendLog("HackRF: only one receiver is supported at a time; skipping ${describe(dev)}")
                    continue
                }
                val stream = startHackrfStream(manager, dev, port)
                if (stream != null) started.add(stream)
                continue
            }
            val connection = try {
                manager.openDevice(dev)
            } catch (error: Exception) {
                appendLog("openDevice(${describe(dev)}): ${error.message}")
                null
            }
            if (connection == null) {
                appendLog("не вдалося відкрити USB ${describe(dev)}")
                continue
            }
            val fd = connection.fileDescriptor
            val target = NativeUsb.fdTarget(fd)
            appendLog("${describe(dev)}: fd=$fd → ${target.ifBlank { "?" }}, порт=$port")
            if (!NativeUsb.fdIsUsbDevice(fd)) {
                appendLog("fd не вказує на /dev/bus/usb — пропускаю ${describe(dev)}")
                connection.close()
                continue
            }

            if (useJniForSingle) {
                val rc = NativeUsb.nativeStart(fd, port, SAMPLE_RATE, 433_500_000, -1, 0)
                if (rc != 0) {
                    appendLog("nativeStart: ${NativeUsb.lastError()} (код $rc)")
                    connection.close()
                    continue
                }
                if (!waitForPort(port, 4000)) {
                    appendLog("JNI-порт $port не відкрився")
                    NativeUsb.nativeStop()
                    connection.close()
                    continue
                }
                appendLog("JNI-стрім: ${describe(dev)} → 127.0.0.1:$port")
                started.add(
                    ActiveStream(dev.deviceId, describe(dev), port, mode, "jni",
                        connection, dev, 0, null, 0)
                )
            } else {
                if (!exe.exists()) {
                    appendLog("немає rtl_tcp")
                    connection.close()
                    continue
                }
                val logFile = File(ctx.filesDir, "rtl_tcp_${port}.log")
                val logOffset = logFile.length()
                val child = NativeUsb.rtlTcpStart(fd, exe.absolutePath, port, SAMPLE_RATE, logFile.absolutePath)
                if (child <= 0) {
                    appendLog("не вдалося запустити rtl_tcp для ${describe(dev)}: ${NativeUsb.lastError()} (код $child)")
                    connection.close()
                    continue
                }
                if (!waitForPort(port, 4000)) {
                    appendLog("rtl_tcp порт $port не відповідає")
                    NativeUsb.rtlTcpStop(child)
                    connection.close()
                    continue
                }
                appendLog("rtl_tcp: ${describe(dev)} → 127.0.0.1:$port (pid=$child)")
                started.add(
                    ActiveStream(dev.deviceId, describe(dev), port, mode, "rtl_tcp",
                        connection, dev, child, logFile, logOffset)
                )
            }
        }

        activeStreams = started
        if (started.isEmpty()) {
            running = false
            active.value = false
            status.value = "$receiverStatus не запущено"
            appendLog("жоден приймач не запустився")
            if (!keepSessionOnFailure) sessionActive = false
            publishStreams()
            progress.value = null
            writeEndpointsFile()
            return false
        }

        running = true
        active.value = true
        sessionActive = true
        status.value = statusTextForStreams()
        appendLog("стрім(и) готові: ${endpointSummary()} (${started.size} приймачів)")
        progress.value = null
        publishStreams()
        writeEndpointsFile()
        return true
    }

    // --------------------------------------------------------------- Fobos

    private fun setFobosFd(fd: Int) {
        try {
            Os.setenv(FOBOS_FD_ENV, fd.toString(), true)
        } catch (error: Exception) {
            appendLog("Fobos: cannot set $FOBOS_FD_ENV: ${error.message}")
        }
    }

    private fun clearFobosFd() {
        try {
            Os.unsetenv(FOBOS_FD_ENV)
        } catch (_: Exception) {
        }
    }

    /**
     * Opens a Fobos SDR and hands its Android USB fd to the Python core via
     * FOBOS_USB_FD (read by the bundled libfobosusb.so). The Python
     * FobosDevice then runs the agile protocol, async USB transfers and DSP
     * exactly like on Windows/Linux.
     */
    private fun startFobosStream(
        manager: UsbManager,
        dev: UsbDevice,
        port: Int,
    ): ActiveStream? {
        progress.value = "Fobos SDR (${describe(dev)})..."
        val connection = try {
            manager.openDevice(dev)
        } catch (error: Exception) {
            appendLog("openDevice(${describe(dev)}): ${error.message}")
            null
        }
        if (connection == null) {
            appendLog("Fobos: cannot open USB device ${describe(dev)}")
            return null
        }
        val fd = connection.fileDescriptor
        val target = NativeUsb.fdTarget(fd)
        appendLog("${describe(dev)}: fd=$fd -> ${target.ifBlank { "?" }}, libusb stream")
        if (fd < 0 || !NativeUsb.fdIsUsbDevice(fd)) {
            appendLog("Fobos: fd $fd is not a USB device ($target)")
            connection.close()
            return null
        }
        setFobosFd(fd)
        return ActiveStream(
            dev.deviceId, describe(dev), port, MODE_B, "fobos",
            connection, dev, 0, null, 0
        )
    }

    private fun fobosStreamAlive(stream: ActiveStream): Boolean {
        return libusbStreamAlive(stream)
    }

    // --------------------------------------------------------------- HackRF

    private fun setHackrfFd(fd: Int) {
        try {
            Os.setenv(HACKRF_FD_ENV, fd.toString(), true)
        } catch (error: Exception) {
            appendLog("HackRF: cannot set $HACKRF_FD_ENV: ${error.message}")
        }
    }

    private fun clearHackrfFd() {
        try {
            Os.unsetenv(HACKRF_FD_ENV)
        } catch (_: Exception) {
        }
    }

    /**
     * Opens a HackRF and hands its Android USB fd to the Python core via
     * HACKRF_USB_FD (read by the bundled libhackrfusb.so).
     */
    private fun startHackrfStream(
        manager: UsbManager,
        dev: UsbDevice,
        port: Int,
    ): ActiveStream? {
        progress.value = "HackRF One (${describe(dev)})..."
        val connection = try {
            manager.openDevice(dev)
        } catch (error: Exception) {
            appendLog("openDevice(${describe(dev)}): ${error.message}")
            null
        }
        if (connection == null) {
            appendLog("HackRF: cannot open USB device ${describe(dev)}")
            return null
        }
        val fd = connection.fileDescriptor
        val target = NativeUsb.fdTarget(fd)
        appendLog("${describe(dev)}: fd=$fd -> ${target.ifBlank { "?" }}, libhackrf stream")
        if (fd < 0 || !NativeUsb.fdIsUsbDevice(fd)) {
            appendLog("HackRF: fd $fd is not a USB device ($target)")
            connection.close()
            return null
        }
        setHackrfFd(fd)
        return ActiveStream(
            dev.deviceId, describe(dev), port, MODE_B, "hackrf",
            connection, dev, 0, null, 0
        )
    }

    private fun hackrfStreamAlive(stream: ActiveStream): Boolean {
        return libusbStreamAlive(stream)
    }

    private fun libusbStreamAlive(stream: ActiveStream): Boolean {
        val ctx = appContext ?: return false
        val manager = ctx.getSystemService(Context.USB_SERVICE) as? UsbManager ?: return false
        if (manager.deviceList.values.none { it.deviceId == stream.deviceId }) return false
        return try {
            NativeUsb.fdTarget(stream.connection.fileDescriptor).isNotBlank()
        } catch (_: Exception) {
            false
        }
    }

    // ------------------------------------------------------------- B200 UHD

    private fun startB200Stream(
        ctx: Context,
        manager: UsbManager,
        dev: UsbDevice,
        ctrlPort: Int,
    ): ActiveStream? {
        progress.value = "USRP B200 (${describe(dev)})..."
        val nativeDir = File(ctx.applicationInfo.nativeLibraryDir)
        val helper = File(nativeDir, "libsdrscan_uhd_bridge_glibc.so")
        val loader = File(nativeDir, "libld_glibc.so")
        if (!helper.isFile || !loader.isFile) {
            appendLog(
                "B200: ця збірка/архітектура не містить UHD-містка " +
                    "(${android.os.Build.SUPPORTED_ABIS.joinToString()}); потрібен arm64-v8a"
            )
            return null
        }
        val connection = try {
            manager.openDevice(dev)
        } catch (error: Exception) {
            appendLog("openDevice(${describe(dev)}): ${error.message}")
            null
        }
        if (connection == null) {
            appendLog("B200: cannot open USB device ${describe(dev)}")
            return null
        }
        val fd = connection.fileDescriptor
        val target = NativeUsb.fdTarget(fd)
        val dataPort = ctrlPort + 1
        appendLog("${describe(dev)}: fd=$fd -> ${target.ifBlank { "?" }}, UHD ports $ctrlPort/$dataPort")
        if (fd < 0 || !NativeUsb.fdIsUsbDevice(fd)) {
            appendLog("B200: fd $fd is not a USB device ($target)")
            connection.close()
            return null
        }
        val logFile = UhdBridge.logFile(ctx, ctrlPort)
        val logOffset = logFile.length()
        val child = UhdBridge.start(ctx, fd, ctrlPort, dataPort)
        if (child <= 0) {
            appendLog("B200 bridge failed for ${describe(dev)}")
            connection.close()
            return null
        }
        if (!waitForB200Ready(ctrlPort, dataPort, 45000, child, logFile, logOffset)) {
            appendLog("B200 bridge did not report READY for ports $ctrlPort/$dataPort")
            UhdBridge.stop(child)
            appendLogTail(logFile, logOffset, ctrlPort, "b200")
            connection.close()
            return null
        }
        appendLog("B200 bridge: ${describe(dev)} -> 127.0.0.1:$ctrlPort (data $dataPort, pid=$child)")
        return ActiveStream(
            dev.deviceId, describe(dev), ctrlPort, MODE_B, "b200",
            connection, dev, child, logFile, logOffset
        )
    }

    /**
     * Wait for the helper's `READY <ctrl> <data>` line in its log instead of
     * connecting to the control port: the helper accepts exactly one real
     * client on that port, and a readiness probe would consume the accept.
     */
    private fun waitForB200Ready(
        ctrlPort: Int,
        dataPort: Int,
        timeoutMs: Int,
        pid: Int,
        logFile: File,
        logOffset: Long,
    ): Boolean {
        val deadline = System.currentTimeMillis() + timeoutMs
        val marker = "READY $ctrlPort $dataPort"
        while (System.currentTimeMillis() < deadline) {
            val fresh = readLogSince(logFile, logOffset)
            if (fresh.lineSequence().any { it.trim().startsWith(marker) }) return true
            if (pid > 0 && !NativeUsb.rtlTcpAlive(pid)) {
                return readLogSince(logFile, logOffset)
                    .lineSequence()
                    .any { it.trim().startsWith(marker) }
            }
            Thread.sleep(120)
        }
        return false
    }

    private fun readLogSince(file: File, offset: Long): String {
        if (!file.exists()) return ""
        return try {
            if (file.length() <= offset) return ""
            file.inputStream().use { input ->
                var skipped = 0L
                while (skipped < offset) {
                    val step = input.skip(offset - skipped)
                    if (step <= 0L) break
                    skipped += step
                }
                input.readBytes().toString(Charsets.UTF_8)
            }
        } catch (_: Exception) {
            ""
        }
    }

    // ------------------------------------------------------------- SDRplay

    /**
     * Opens an SDRplay RSP, starts its glibc helper and waits for the local
     * bridge port.  Older RSPs (e.g. RSP1 1df7:2500) re-enumerate once when
     * the API service uploads firmware.  The inherited USB fd becomes stale at
     * that moment, so when the device disappears we stop the helper, wait for
     * the re-enumerated RSP and retry once with the new fd (Android keeps the
     * USB permission for the same receiver).
     */
    private suspend fun startSdrplayStream(
        ctx: Context,
        manager: UsbManager,
        initialDev: UsbDevice,
        port: Int,
        askPermission: Boolean,
    ): ActiveStream? {
        if (!sdrplaySupported) {
            appendLog("SDRplay RSP не підтримується цією збіркою (без SDRplay RSP)")
            return null
        }
        var dev = initialDev
        val triedIds = mutableSetOf<Int>()
        repeat(3) { attempt ->
            if (dev.deviceId in triedIds) return null
            triedIds.add(dev.deviceId)
            progress.value = "Запуск SDRplay (${describe(dev)})…"
            val connection = try {
                manager.openDevice(dev)
            } catch (error: Exception) {
                appendLog("openDevice(${describe(dev)}): ${error.message}")
                null
            }
            if (connection == null) {
                appendLog("не вдалося відкрити USB ${describe(dev)}")
                val next = awaitReenumeratedSdrplay(manager, triedIds, askPermission, ctx, 1500)
                if (next != null) {
                    dev = next
                    return@repeat
                }
                return null
            }
            val fd = connection.fileDescriptor
            val target = NativeUsb.fdTarget(fd)
            appendLog("${describe(dev)}: fd=$fd → ${target.ifBlank { "?" }}, порт=$port")
            if (!NativeUsb.fdIsUsbDevice(fd)) {
                appendLog("fd не вказує на /dev/bus/usb — пропускаю ${describe(dev)}")
                connection.close()
                return null
            }
            val logFile = SdrplayBridge.logFile(ctx, port)
            val logOffset = logFile.length()
            val child = SdrplayBridge.start(ctx, fd, port)
            if (child <= 0) {
                appendLog("не вдалося запустити SDRplay bridge для ${describe(dev)}")
                connection.close()
                val next = awaitReenumeratedSdrplay(manager, triedIds, askPermission, ctx, 1500)
                if (next != null) {
                    dev = next
                    return@repeat
                }
                return null
            }
            val wait = waitForSdrplayPort(port, 8000, manager, dev.deviceId)
            if (wait == SDRPLAY_WAIT_READY) {
                appendLog("SDRplay bridge: ${describe(dev)} → 127.0.0.1:$port (pid=$child)")
                return ActiveStream(
                    dev.deviceId, describe(dev), port, "sdrplay", "sdrplay",
                    connection, dev, child, logFile, logOffset
                )
            }
            if (wait == SDRPLAY_WAIT_DETACHED) {
                appendLog("SDRplay ${describe(dev)}: перерахування під час завантаження прошивки")
            } else {
                appendLog("SDRplay bridge порт $port не відкрився")
            }
            SdrplayBridge.stop(child)
            appendLogTail(logFile, logOffset, port)
            connection.close()
            val next = awaitReenumeratedSdrplay(
                manager, triedIds, askPermission, ctx,
                if (wait == SDRPLAY_WAIT_DETACHED) 6000 else 2500,
            )
            if (next != null) {
                appendLog("SDRplay: повторюю запуск з ${describe(next)} (deviceId=${next.deviceId})")
                dev = next
                return@repeat
            }
            if (attempt == 2) appendLog("SDRplay не запустився після перерахування")
            return null
        }
        return null
    }

    private fun waitForSdrplayPort(
        port: Int,
        timeoutMs: Int,
        manager: UsbManager,
        deviceId: Int,
    ): Int {
        val deadline = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < deadline) {
            try {
                Socket().use { socket ->
                    socket.connect(InetSocketAddress("127.0.0.1", port), 300)
                }
                return SDRPLAY_WAIT_READY
            } catch (_: Exception) {
            }
            // The old device node disappears while the RSP re-enumerates with
            // firmware loaded.  The inherited fd cannot follow that reset.
            if (sdrplayDevices(manager).none { it.deviceId == deviceId }) {
                return SDRPLAY_WAIT_DETACHED
            }
            Thread.sleep(100)
        }
        return SDRPLAY_WAIT_TIMEOUT
    }

    private suspend fun awaitReenumeratedSdrplay(
        manager: UsbManager,
        triedIds: Set<Int>,
        askPermission: Boolean,
        ctx: Context,
        timeoutMs: Int,
    ): UsbDevice? {
        val deadline = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < deadline) {
            val candidate = sdrplayDevices(manager).firstOrNull { it.deviceId !in triedIds }
            if (candidate != null && manager.hasPermission(candidate)) return candidate
            Thread.sleep(100)
        }
        val candidate = sdrplayDevices(manager).firstOrNull { it.deviceId !in triedIds } ?: return null
        if (askPermission && !BootReceiver.isLocked(ctx)) {
            appendLog("SDRplay ${describe(candidate)}: запит дозволу USB…")
            if (requestPermission(ctx, manager, candidate)) return candidate
        }
        return null
    }

    private fun appendLogTail(file: File, startOffset: Long, port: Int, tag: String = "sdrplay") {
        try {
            if (!file.exists()) return
            val from = if (file.length() < startOffset) 0L else startOffset
            if (file.length() == from) return
            file.inputStream().use { input ->
                input.skip(from)
                val fresh = input.readBytes().toString(Charsets.UTF_8)
                fresh.lineSequence().filter { it.isNotBlank() }.toList()
                    .takeLast(25)
                    .forEach { appendLog("$tag[$port]: $it") }
            }
        } catch (error: Exception) {
            appendLog("лог $tag[$port]: ${error.message}")
        }
    }

    private fun statusTextForStreams(): String {
        if (fakeActive) {
            return "тестовий стрім (без донгла) на 127.0.0.1:$fakePort"
        }
        val list = activeStreams
        if (list.isEmpty()) return "USB не запущено"
        if (list.size == 1) {
            val one = list[0]
            return when (one.transport) {
                "jni" -> "працює: JNI (librtlsdr) на 127.0.0.1:${one.port}"
                "sdrplay" -> "працює: SDRplay RSP (bridge) на 127.0.0.1:${one.port}"
                "b200" -> "працює: USRP B200 (UHD bridge) на 127.0.0.1:${one.port}"
                "fobos" -> "працює: Fobos SDR (libusb) на 127.0.0.1:${one.port}"
                "hackrf" -> "працює: HackRF One (libusb) на 127.0.0.1:${one.port}"
                else -> "працює: rtl_tcp (процес) на 127.0.0.1:${one.port}"
            }
        }
        return "працює: ${list.size} приймачів — " +
            list.joinToString(", ") { "127.0.0.1:${it.port}" }
    }

    /**
     * Reconcile streams after an Android USB attach/detach event while a USB
     * session is active. The Python endpoint watcher updates the panorama live;
     * the server itself is not restarted.
     */
    suspend fun reconcile(askPermission: Boolean = false): Boolean = opMutex.withLock {
        if (!sessionActive) return@withLock false
        if (fakeActive) return@withLock NativeUsb.nativeRunning()
        val savedMode = activeMode
        val savedPort = basePort
        appendLog("USB: оновлюю стріми під поточний склад приймачів")
        stopStreamInternal(clearFile = false, endSession = false)
        activeMode = savedMode
        basePort = savedPort
        val ok = startStreamsInternal(savedMode, savedPort, askPermission, keepSessionOnFailure = true)
        if (!ok) {
            appendLog("USB: активних приймачів немає — сервер чекатиме на підключення")
        }
        return@withLock ok
    }

    suspend fun startFake(port: Int): Boolean = opMutex.withLock {
        val target = if (port in 1024..65535) port else DEFAULT_PORT
        stopStreamInternal(clearFile = false, endSession = false)
        val rc = NativeUsb.nativeFakeStart(target, SAMPLE_RATE)
        if (rc != 0) {
            appendLog("тест: ${NativeUsb.lastError()} (код $rc)")
            status.value = "тестовий стрім не запустився"
            sessionActive = false
            progress.value = null
            writeEndpointsFile()
            return@withLock false
        }
        fakeActive = true
        activeStreams = emptyList()
        activeMode = MODE_B
        basePort = target
        fakePort = target
        running = true
        sessionActive = true
        active.value = true
        status.value = "тестовий стрім (без донгла) на 127.0.0.1:$target"
        appendLog("тестовий IQ-стрім (1 кГц FM) на 127.0.0.1:$target")
        publishStreams()
        writeEndpointsFile()
        return@withLock true
    }

    /** Non-suspend wrapper for Android service/receiver callbacks running on worker threads. */
    fun stopStream() {
        runBlocking {
            opMutex.withLock { stopStreamInternal(clearFile = true, endSession = true) }
        }
    }

    private fun stopStreamInternal(clearFile: Boolean, endSession: Boolean) {
        try {
            if (fakeActive) {
                NativeUsb.nativeStop()
            }
            for (stream in activeStreams) {
                try {
                    if (stream.transport == "jni") {
                        NativeUsb.nativeStop()
                    } else if (stream.transport == "fobos") {
                        clearFobosFd()
                    } else if (stream.transport == "hackrf") {
                        clearHackrfFd()
                    } else if (stream.pid > 0) {
                        NativeUsb.rtlTcpStop(stream.pid)
                    }
                } catch (error: Exception) {
                    appendLog("stop ${stream.name}: ${error.message}")
                }
                if (stream.transport != "fobos" && stream.transport != "hackrf") readChildLog(stream)
                try {
                    stream.connection.close()
                } catch (_: Exception) {
                }
            }
        } catch (error: Exception) {
            appendLog("stop: ${error.message}")
        }
        fakeActive = false
        activeStreams = emptyList()
        running = false
        active.value = false
        progress.value = null
        publishStreams()
        if (endSession) {
            sessionActive = false
            status.value = "USB не запущено"
            appendLog("USB-стрім зупинено")
        }
        if (clearFile) {
            writeEndpointsFile()
        }
    }

    fun tick() {
        if (!opMutex.tryLock()) return
        try {
            tickInternal()
        } finally {
            opMutex.unlock()
        }
    }

    private fun tickInternal() {
        if (fakeActive) {
            if (!NativeUsb.nativeRunning()) {
                appendLog("тестовий стрім завершився")
                stopStreamInternal(clearFile = true, endSession = true)
            }
            return
        }
        val current = activeStreams
        if (current.isEmpty()) return
        val alive = mutableListOf<ActiveStream>()
        var changed = false
        for (stream in current) {
            val isAlive = when (stream.transport) {
                "jni" -> NativeUsb.nativeRunning()
                "fobos" -> fobosStreamAlive(stream)
                "hackrf" -> hackrfStreamAlive(stream)
                else -> stream.pid > 9 && NativeUsb.rtlTcpAlive(stream.pid)
            }
            if (stream.transport == "rtl_tcp" || stream.transport == "sdrplay" ||
                stream.transport == "b200"
            ) {
                readChildLog(stream)
            }
            if (isAlive) {
                alive.add(stream)
                continue
            }
            changed = true
            appendLog("${stream.name}: стрім завершився несподівано")
            try {
                if (stream.transport == "jni") {
                    NativeUsb.nativeStop()
                } else if (stream.transport == "fobos") {
                    clearFobosFd()
                } else if (stream.transport == "hackrf") {
                    clearHackrfFd()
                } else if (stream.pid > 0) {
                    NativeUsb.rtlTcpStop(stream.pid)
                }
            } catch (_: Exception) {
            }
            if (stream.transport != "fobos" && stream.transport != "hackrf") readChildLog(stream)
            try {
                stream.connection.close()
            } catch (_: Exception) {
            }
        }
        if (!changed) return
        activeStreams = alive
        publishStreams()
        writeEndpointsFile()
        if (alive.isEmpty()) {
            running = false
            active.value = false
            status.value = if (sessionActive) "очікування $receiverStatus (підключіть приймач)" else "USB не запущено"
            appendLog("усі USB-стріми завершилися")
        } else {
            running = true
            active.value = true
            status.value = statusTextForStreams()
        }
    }

    private fun findFreePort(start: Int, used: MutableSet<Int>): Int {
        var port = if (start in 1024..65535) start else DEFAULT_PORT
        repeat(256) {
            val candidate = port
            if (candidate !in used && isPortFree(candidate)) return candidate
            port = if (port >= 65535) DEFAULT_PORT else port + 1
        }
        // Fall back to a used port only if every candidate was busy; the start
        // probe below will report the error cleanly.
        return port
    }

    private fun findFreePortPair(start: Int, used: MutableSet<Int>): Int {
        var port = if (start in 1024..65534) start else DEFAULT_PORT
        repeat(200) {
            if (port in 1024..65534 && port !in used && (port + 1) !in used &&
                isPortFree(port) && isPortFree(port + 1)
            ) {
                return port
            }
            port = if (port >= 65534) DEFAULT_PORT else port + 1
        }
        return port
    }

    private fun isPortFree(port: Int): Boolean {
        return try {
            ServerSocket().use { socket ->
                socket.reuseAddress = true
                socket.bind(InetSocketAddress("127.0.0.1", port))
            }
            true
        } catch (_: Exception) {
            false
        }
    }

    private fun waitForPort(target: Int, timeoutMs: Int): Boolean {
        val deadline = System.currentTimeMillis() + timeoutMs
        while (System.currentTimeMillis() < deadline) {
            try {
                Socket().use { socket ->
                    socket.connect(InetSocketAddress("127.0.0.1", target), 400)
                }
                return true
            } catch (_: Exception) {
                Thread.sleep(120)
            }
        }
        return false
    }

    // -------------------------------------------------------------- permissions

    suspend fun requestDevicePermission(deviceId: Int): Boolean = withContext(Dispatchers.IO) {
        val ctx = appContext ?: return@withContext false
        val manager = ctx.getSystemService(Context.USB_SERVICE) as? UsbManager
            ?: return@withContext false
        val dev = manager.deviceList.values.firstOrNull { it.deviceId == deviceId }
            ?: return@withContext false
        if (manager.hasPermission(dev)) {
            refreshDevices()
            return@withContext true
        }
        appendLog("запит дозволу USB для ${describe(dev)}…")
        val granted = requestPermission(ctx, manager, dev)
        appendLog(if (granted) "дозвіл надано" else "дозвіл відхилено")
        refreshDevices()
        if (granted && sessionActive && !fakeActive &&
            activeStreams.none { it.deviceId == deviceId }
        ) {
            appendLog("новий дозвіл USB — додаю донгл до активних стрімів")
            reconcile(askPermission = false)
        }
        return@withContext granted
    }

    private suspend fun requestPermission(
        ctx: Context,
        manager: UsbManager,
        dev: UsbDevice,
    ): Boolean {
        val result = CompletableDeferred<Boolean>()
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(context: Context?, intent: Intent?) {
                when (intent?.action) {
                    ACTION_PERMISSION -> {
                        @Suppress("DEPRECATION")
                        val got = intent.getParcelableExtra(UsbManager.EXTRA_DEVICE) as? UsbDevice
                        if (got != null && got.deviceId != dev.deviceId) return
                        result.complete(intent.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false))
                    }
                    UsbManager.ACTION_USB_DEVICE_DETACHED -> {
                        @Suppress("DEPRECATION")
                        val gone = intent.getParcelableExtra(UsbManager.EXTRA_DEVICE) as? UsbDevice
                        if (gone == null || gone.deviceId == dev.deviceId) {
                            appendLog("донгл від'єднано під час очікування дозволу USB")
                            result.complete(false)
                        }
                    }
                }
            }
        }

        val filter = IntentFilter().apply {
            addAction(ACTION_PERMISSION)
            addAction(UsbManager.ACTION_USB_DEVICE_DETACHED)
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            ctx.registerReceiver(receiver, filter, Context.RECEIVER_NOT_EXPORTED)
        } else {
            @Suppress("UnspecifiedRegisterReceiverFlag")
            ctx.registerReceiver(receiver, filter)
        }

        return try {
            var flags = PendingIntent.FLAG_UPDATE_CURRENT
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                flags = flags or PendingIntent.FLAG_MUTABLE
            }
            val intent = Intent(ACTION_PERMISSION).setPackage(ctx.packageName)
            val pending = PendingIntent.getBroadcast(ctx, dev.deviceId, intent, flags)
            manager.requestPermission(dev, pending)

            // A response normally arrives in a second or two. Keep the wait
            // bounded so a missed dialog never turns into a 30-second hang.
            val granted = withTimeoutOrNull(20_000) { result.await() } ?: false
            refreshDevices()
            granted
        } finally {
            try {
                ctx.unregisterReceiver(receiver)
            } catch (_: Exception) {
            }
        }
    }

    // ---------------------------------------------------------------- logging

    fun appendLog(line: String) {
        val stamp = java.text.SimpleDateFormat("dd.MM.yyyy HH:mm:ss", java.util.Locale.US)
            .format(java.util.Date())
        Log.i("SdrScanUsb", line)
        synchronized(buffer) {
            buffer.append(stamp).append("  ").append(line).append('\n')
            if (buffer.length > MAX_LOG) {
                buffer.delete(0, buffer.length - MAX_LOG)
            }
            log.value = buffer.toString()
        }
    }

    fun clearLog() {
        synchronized(buffer) {
            buffer.setLength(0)
            log.value = ""
        }
    }

    private fun readChildLog(stream: ActiveStream) {
        val file = stream.logFile ?: return
        if (!file.exists()) return
        try {
            if (file.length() < stream.logOffset) stream.logOffset = 0
            if (file.length() == stream.logOffset) return
            file.inputStream().use { input ->
                input.skip(stream.logOffset)
                val fresh = input.readBytes().toString(Charsets.UTF_8)
                stream.logOffset = file.length()
                fresh.lineSequence().filter { it.isNotBlank() }
                    .forEach { appendLog("${stream.transport}[${stream.port}]: $it") }
            }
        } catch (error: Exception) {
            appendLog("лог ${stream.transport}[${stream.port}]: ${error.message}")
        }
    }
}
