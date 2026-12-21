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
 * Owns every attached RTL-SDR dongle and exposes each one as its own local
 * rtl_tcp-compatible stream.  Two interchangeable backends are supported:
 *
 *  A - the bundled rtl_tcp executable runs as a child process (one per dongle)
 *  B - an in-process server inside libsdrusb.so (librtlsdr + JNI) for a single
 *      dongle; when several dongles are attached, mode B automatically uses
 *      the process transport for all of them because the JNI streamer is a
 *      single-device singleton.
 *
 * The Python server receives the list of local endpoints, stitches them into a
 * MultiDevice panorama and watches [endpointFile] to add/remove receivers on
 * USB attach/detach without restarting the server.
 */
object UsbSdr {
    const val MODE_MOCK = "mock"
    const val MODE_A = "a"
    const val MODE_B = "b"

    const val DEFAULT_PORT = 1234
    const val SAMPLE_RATE = 240_000
    private const val ACTION_PERMISSION = "com.sdrscan.server.USB_PERMISSION"
    private const val MAX_LOG = 12_000
    private const val ENDPOINT_FILE = "rtl_endpoints.txt"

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
        val transport: String, // "jni" or "rtl_tcp"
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
                )
            }
    }

    private fun describe(dev: UsbDevice): String {
        val vendor = String.format("%04x", dev.vendorId)
        val product = String.format("%04x", dev.productId)
        val name = dev.productName?.takeIf { it.isNotBlank() } ?: "USB $vendor:$product"
        return "$name ($vendor:$product)"
    }

    private fun isRtl(dev: UsbDevice): Boolean {
        if (dev.vendorId == 0x0bda) return true
        // A few clones expose the RTL2832 through another vendor id.
        return dev.productId == 0x2832 || dev.productId == 0x2838
    }

    private fun rtlDevices(manager: UsbManager): List<UsbDevice> =
        manager.deviceList.values
            .filter { isRtl(it) }
            .sortedWith(compareBy<UsbDevice> { it.deviceId })

    // -------------------------------------------------------------- endpoints

    /** Comma-separated local endpoints currently exposed to the Python server. */
    fun endpointString(host: String = "127.0.0.1"): String {
        val ports = if (fakeActive) {
            listOf(fakePort)
        } else {
            activeStreams.map { it.port }
        }
        return ports.joinToString(",") { "$host:$it" }
    }

    fun endpointSummary(): String = endpointString().ifEmpty { "—" }

    private fun endpointFile(ctx: Context): File = File(ctx.filesDir, ENDPOINT_FILE)

    private fun writeEndpointsFile() {
        val ctx = appContext ?: return
        val ports = if (fakeActive) listOf(fakePort) else activeStreams.map { it.port }
        val text = if (ports.isEmpty()) {
            ""
        } else {
            ports.joinToString("\n") { "127.0.0.1:$it" } + "\n"
        }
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
            val attached = manager?.let { rtlDevices(it).map { dev -> dev.deviceId }.sorted() } ?: emptyList()
            val current = activeStreams.map { it.deviceId }.sorted()
            if (attached.isNotEmpty() && attached == current) {
                appendLog("USB-стріми вже працюють для ${current.size} RTL-SDR — залишаю як є")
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
        progress.value = "Пошук RTL-SDR…"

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
        if (attachedRtl.isEmpty()) {
            status.value = "RTL-SDR не знайдено"
            appendLog("RTL-SDR не знайдено. Підключіть донгл через OTG.")
            refreshDevices()
            if (!keepSessionOnFailure) sessionActive = false
            progress.value = null
            writeEndpointsFile()
            return false
        }
        appendLog("знайдено RTL-SDR: ${attachedRtl.size} — ${attachedRtl.joinToString { describe(it) }}")

        val candidates = mutableListOf<UsbDevice>()
        var waitingUnlock = false
        for (dev in attachedRtl) {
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
        progress.value = "Запуск RTL-SDR…"

        val exe = File(ctx.applicationInfo.nativeLibraryDir, "libsdr_rtl_tcp.so")
        val useJniForSingle = mode == MODE_B && candidates.size == 1
        if (candidates.size > 1) {
            if (mode == MODE_B) {
                appendLog("режим B: для ${candidates.size} RTL-SDR запускаю окремі rtl_tcp процеси")
            }
            if (!exe.exists()) {
                appendLog("немає rtl_tcp: ${exe.absolutePath}")
                status.value = "немає rtl_tcp"
                if (!keepSessionOnFailure) sessionActive = false
                progress.value = null
                writeEndpointsFile()
                return false
            }
        }

        val usedPorts = mutableSetOf<Int>()
        val started = mutableListOf<ActiveStream>()
        for (dev in candidates) {
            val port = findFreePort(targetPort, usedPorts)
            usedPorts.add(port)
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
            status.value = "RTL-SDR не запущено"
            appendLog("жоден RTL-SDR не запустився")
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
        appendLog("стрім(и) готові: ${endpointSummary()} (${started.size} RTL-SDR)")
        progress.value = null
        publishStreams()
        writeEndpointsFile()
        return true
    }

    private fun statusTextForStreams(): String {
        if (fakeActive) {
            return "тестовий стрім (без донгла) на 127.0.0.1:$fakePort"
        }
        val list = activeStreams
        if (list.isEmpty()) return "USB не запущено"
        if (list.size == 1) {
            val one = list[0]
            return if (one.transport == "jni") {
                "працює: JNI (librtlsdr) на 127.0.0.1:${one.port}"
            } else {
                "працює: rtl_tcp (процес) на 127.0.0.1:${one.port}"
            }
        }
        return "працює: ${list.size} RTL-SDR — " +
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
        appendLog("USB: оновлюю стріми під поточний склад донглів")
        stopStreamInternal(clearFile = false, endSession = false)
        activeMode = savedMode
        basePort = savedPort
        val ok = startStreamsInternal(savedMode, savedPort, askPermission, keepSessionOnFailure = true)
        if (!ok) {
            appendLog("USB: активних RTL-SDR немає — сервер чекатиме на донгл")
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
                    } else if (stream.pid > 0) {
                        NativeUsb.rtlTcpStop(stream.pid)
                    }
                } catch (error: Exception) {
                    appendLog("stop ${stream.name}: ${error.message}")
                }
                readChildLog(stream)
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
            val isAlive = if (stream.transport == "jni") {
                NativeUsb.nativeRunning()
            } else {
                stream.pid > 9 && NativeUsb.rtlTcpAlive(stream.pid)
            }
            if (stream.transport == "rtl_tcp") {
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
                } else if (stream.pid > 0) {
                    NativeUsb.rtlTcpStop(stream.pid)
                }
            } catch (_: Exception) {
            }
            readChildLog(stream)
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
            status.value = if (sessionActive) "очікування RTL-SDR (підключіть донгл)" else "USB не запущено"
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
                    .forEach { appendLog("rtl_tcp[${stream.port}]: $it") }
            }
        } catch (error: Exception) {
            appendLog("лог rtl_tcp[${stream.port}]: ${error.message}")
        }
    }
}
