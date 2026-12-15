package com.sdrscan.server

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.usb.UsbDevice
import android.hardware.usb.UsbManager
import android.os.Build
import android.util.Log
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.io.File
import java.net.InetSocketAddress
import java.net.Socket

data class UsbDeviceInfo(
    val name: String,
    val vendorId: Int,
    val productId: Int,
    val deviceId: Int,
    val granted: Boolean,
)

/**
 * Owns the RTL-SDR dongle attached over OTG and exposes it as a local rtl_tcp
 * stream.  Two interchangeable backends are supported:
 *
 *  A - the bundled rtl_tcp executable runs as a child process
 *  B - an in-process server inside libsdrusb.so (librtlsdr + JNI)
 *
 * Both speak the rtl_tcp protocol, so the Python server does not care which
 * one is active.
 */
object UsbSdr {
    const val MODE_MOCK = "mock"
    const val MODE_A = "a"
    const val MODE_B = "b"

    const val DEFAULT_PORT = 1234
    const val SAMPLE_RATE = 240_000
    private const val ACTION_PERMISSION = "com.sdrscan.server.USB_PERMISSION"
    private const val MAX_LOG = 12_000

    val devices = MutableStateFlow<List<UsbDeviceInfo>>(emptyList())
    val status = MutableStateFlow("USB не запущено")
    val log = MutableStateFlow("")
    val active = MutableStateFlow(false)

    @Volatile
    var running: Boolean = false
        private set

    @Volatile
    var activeMode: String = MODE_A
        private set

    private var appContext: Context? = null
    private var connection: android.hardware.usb.UsbDeviceConnection? = null
    private var device: UsbDevice? = null
    private var pid: Int = 0
    private var fakeActive: Boolean = false
    private var port: Int = DEFAULT_PORT
    private var logFile: File? = null
    private var logOffset: Long = 0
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

    private fun pickDevice(manager: UsbManager): UsbDevice? {
        val list = manager.deviceList.values
        manager.deviceList.values.firstOrNull { manager.hasPermission(it) && isRtl(it) }?.let { return it }
        return list.firstOrNull { isRtl(it) }
    }

    // -------------------------------------------------------------- lifecycle

    suspend fun startStream(
        mode: String,
        requestedPort: Int,
        askPermission: Boolean = true,
    ): Boolean = withContext(Dispatchers.IO) {
        val ctx = appContext ?: return@withContext false
        appendLog("startStream(mode=$mode, port=$requestedPort, fake=$fakeActive, running=$running)")

        val targetPort = if (requestedPort in 1024..65535) requestedPort else DEFAULT_PORT

        // Starting the Python server calls startStream() again.  Do not tear
        // down a working USB stream in that case: closing the device is what
        // made the dongle "disappear" right after pressing Start.
        if (running && activeMode == mode && port == targetPort) {
            appendLog("USB-стрім уже працює — залишаю як є")
            return@withContext true
        }

        if (mode == MODE_B && fakeActive && running) {
            appendLog("використовую вже запущений тестовий стрім")
            return@withContext true
        }

        if (running) stopStream()

        activeMode = mode
        port = targetPort

        val manager = ctx.getSystemService(Context.USB_SERVICE) as? UsbManager
        if (manager == null) {
            appendLog("UsbManager недоступний")
            return@withContext false
        }

        val dev = pickDevice(manager)
        if (dev == null) {
            status.value = "RTL-SDR не знайдено"
            appendLog("RTL-SDR не знайдено. Підключіть донгл через OTG.")
            refreshDevices()
            return@withContext false
        }

        if (!manager.hasPermission(dev)) {
            if (!askPermission) {
                // At boot there is nobody to tap the system dialog.  If the
                // user chose "Always" earlier, hasPermission() is already true;
                // otherwise fall back to the mock backend until the app is
                // opened manually.
                appendLog("немає постійного дозволу USB — відкрийте застосунок вручну")
                status.value = "немає дозволу USB"
                return@withContext false
            }
            if (BootReceiver.isLocked(ctx)) {
                // The confirmation dialog lives behind the keyguard, so asking
                // now would just wait 30 s for nothing.
                appendLog("екран заблоковано — дозвіл USB запитаю після розблокування")
                status.value = "очікую розблокування"
                return@withContext false
            }
            appendLog("запит дозволу USB для ${describe(dev)}…")
            if (!requestPermission(ctx, manager, dev)) {
                status.value = "немає дозволу USB"
                appendLog("дозвіл USB відхилено")
                return@withContext false
            }
        }

        val conn = manager.openDevice(dev)
        if (conn == null) {
            status.value = "не вдалося відкрити USB"
            appendLog("openDevice() повернув null")
            return@withContext false
        }

        connection = conn
        device = dev
        val fd = conn.fileDescriptor
        val target = NativeUsb.fdTarget(fd)
        appendLog("USB fd=$fd → ${target.ifBlank { "?" }}")

        if (!NativeUsb.fdIsUsbDevice(fd)) {
            status.value = "USB fd недійсний"
            appendLog("fd не вказує на /dev/bus/usb — пристрій не підходить")
            stopStream()
            return@withContext false
        }

        val ok = when (mode) {
            MODE_B -> startNative(fd)
            else -> startRtlTcp(ctx, fd)
        }
        if (!ok) {
            stopStream()
            return@withContext false
        }

        if (!waitForPort(port, 4000)) {
            status.value = "rtl_tcp не відповідає"
            appendLog("порт $port не відкрився")
            readChildLog()
            stopStream()
            return@withContext false
        }

        running = true
        active.value = true
        status.value = if (mode == MODE_B)
            "працює: JNI (librtlsdr) на 127.0.0.1:$port"
        else
            "працює: rtl_tcp (процес) на 127.0.0.1:$port"
        appendLog("стрім готовий на 127.0.0.1:$port")
        true
    }

    private fun startRtlTcp(ctx: Context, fd: Int): Boolean {
        val exe = File(ctx.applicationInfo.nativeLibraryDir, "libsdr_rtl_tcp.so")
        if (!exe.exists()) {
            status.value = "немає rtl_tcp"
            appendLog("не знайдено ${exe.absolutePath}")
            return false
        }
        appendLog("варіант A: ${exe.name} (${exe.length()} байт)")

        val file = File(ctx.filesDir, "rtl_tcp.log")
        logFile = file
        logOffset = file.length()

        val child = NativeUsb.rtlTcpStart(fd, exe.absolutePath, port, SAMPLE_RATE, file.absolutePath)
        if (child <= 0) {
            appendLog("не вдалося запустити rtl_tcp: ${NativeUsb.lastError()} (код $child)")
            return false
        }
        pid = child
        appendLog("rtl_tcp запущено, pid=$child")
        return true
    }

    private fun startNative(fd: Int): Boolean {
        appendLog("варіант B: librtlsdr у процесі застосунку")
        val rc = NativeUsb.nativeStart(fd, port, SAMPLE_RATE, 433_500_000, -1, 0)
        if (rc != 0) {
            appendLog("nativeStart: ${NativeUsb.lastError()} (код $rc)")
            return false
        }
        appendLog("native-стрім запущено")
        return true
    }

    fun startFake(port: Int): Boolean {
        if (running) stopStream()
        val target = if (port in 1024..65535) port else DEFAULT_PORT
        val rc = NativeUsb.nativeFakeStart(target, SAMPLE_RATE)
        if (rc != 0) {
            appendLog("тест: ${NativeUsb.lastError()} (код $rc)")
            status.value = "тестовий стрім не запустився"
            return false
        }

        fakeActive = true
        activeMode = MODE_B
        this.port = target
        running = true
        active.value = true
        status.value = "тестовий стрім (без донгла) на 127.0.0.1:$target"
        appendLog("тестовий IQ-стрім (1 кГц FM) на 127.0.0.1:$target")
        return true
    }

    fun stopStream() {
        try {
            if (activeMode == MODE_B) {
                NativeUsb.nativeStop()
            } else if (pid > 0) {
                NativeUsb.rtlTcpStop(pid)
            }
        } catch (error: Exception) {
            appendLog("stop: ${error.message}")
        }
        pid = 0
        fakeActive = false
        readChildLog()

        connection?.close()
        connection = null
        device = null
        running = false
        active.value = false
        status.value = "USB не запущено"
        appendLog("USB-стрім зупинено")
    }

    fun tick() {
        if (!running) return
        if (activeMode == MODE_A) {
            if (pid > 0 && !NativeUsb.rtlTcpAlive(pid)) {
                appendLog("rtl_tcp завершився несподівано")
                readChildLog()
                stopStream()
                return
            }
            readChildLog()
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
        granted
    }

    private suspend fun requestPermission(
        ctx: Context,
        manager: UsbManager,
        dev: UsbDevice,
    ): Boolean {
        val result = CompletableDeferred<Boolean>()
        val receiver = object : BroadcastReceiver() {
            override fun onReceive(context: Context?, intent: Intent?) {
                if (intent?.action != ACTION_PERMISSION) return
                @Suppress("DEPRECATION")
                val got = intent.getParcelableExtra(UsbManager.EXTRA_DEVICE) as? UsbDevice
                if (got != null && got.deviceId != dev.deviceId) return
                result.complete(intent.getBooleanExtra(UsbManager.EXTRA_PERMISSION_GRANTED, false))
            }
        }

        val filter = IntentFilter(ACTION_PERMISSION)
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

            val granted = withTimeoutOrNull(30_000) { result.await() } ?: false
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

    private fun readChildLog() {
        val file = logFile ?: return
        if (!file.exists()) return
        try {
            if (file.length() < logOffset) logOffset = 0
            if (file.length() == logOffset) return
            file.inputStream().use { input ->
                input.skip(logOffset)
                val fresh = input.readBytes().toString(Charsets.UTF_8)
                logOffset = file.length()
                fresh.lineSequence().filter { it.isNotBlank() }.forEach { appendLog("rtl_tcp: $it") }
            }
        } catch (error: Exception) {
            appendLog("лог rtl_tcp: ${error.message}")
        }
    }
}
