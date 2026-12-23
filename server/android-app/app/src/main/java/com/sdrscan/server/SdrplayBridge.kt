// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.server

import android.content.Context
import android.system.Os
import java.io.File

/**
 * Launcher for the bundled glibc SDRplay helper.
 *
 * `sdrplay_apiService` and `libsdrplay_api.so.3` from SDRplay are glibc ARM64
 * binaries, so they cannot run under the app's bionic linker.  The APK ships
 * them together with a pinned Ubuntu 22.04 arm64 glibc runtime under
 * `jniLibs/arm64-v8a`.  Android only executes files inside
 * `nativeLibraryDir`, while the dynamic loader searches exact SONAMEs
 * (`libc.so.6`, `libsdrplay_api.so.3`, ...).  A small directory of symlinks in
 * app storage bridges those two requirements without copying binaries.
 */
object SdrplayBridge {

    private data class RuntimeLink(val loaderName: String, val packagedName: String)

    private val links = listOf(
        RuntimeLink("libc.so.6", "libc_glibc.so"),
        RuntimeLink("libm.so.6", "libm_glibc.so"),
        RuntimeLink("libdl.so.2", "libdl_glibc.so"),
        RuntimeLink("libgcc_s.so.1", "libgcc_s_glibc.so"),
        RuntimeLink("libpthread.so.0", "libpthread_glibc.so"),
        RuntimeLink("librt.so.1", "librt_glibc.so"),
        RuntimeLink("libstdc++.so.6", "libstdcpp_glibc.so"),
        RuntimeLink("libsdrplay_api.so.3", "libsdrplay_api_3.so"),
        RuntimeLink("libusb-1.0.so.0", "libsdrusb_glibc.so"),
    )

    fun logFile(ctx: Context, port: Int): File = File(ctx.filesDir, "sdrplay_$port.log")

    /** Creates loader-name symlinks pointing at nativeLibraryDir; null on failure. */
    private fun prepareRuntime(ctx: Context): File? {
        val nativeDir = File(ctx.applicationInfo.nativeLibraryDir)
        val runtime = File(ctx.filesDir, "sdrplay_runtime")
        if (!runtime.isDirectory && !runtime.mkdirs()) {
            UsbSdr.appendLog("SDRplay: не вдалося створити ${runtime.absolutePath}")
            return null
        }
        for (link in links) {
            val target = File(nativeDir, link.packagedName)
            if (!target.isFile) {
                UsbSdr.appendLog("SDRplay: у APK немає ${link.packagedName}")
                return null
            }
            val path = File(runtime, link.loaderName)
            val wanted = target.absolutePath
            try {
                val current = try {
                    Os.readlink(path.absolutePath)
                } catch (_: Exception) {
                    null
                }
                if (current == wanted) continue
                if (path.exists() || current != null) {
                    path.delete()
                }
                Os.symlink(wanted, path.absolutePath)
            } catch (error: Exception) {
                UsbSdr.appendLog(
                    "SDRplay: symlink ${link.loaderName} -> ${target.name}: ${error.message}"
                )
                return null
            }
        }
        return runtime
    }

    /**
     * Starts one glibc helper (which in turn starts its own
     * sdrplay_apiService) for the USB fd owned by the app.
     * Returns the child pid or a negative error code (see NativeUsb.lastError).
     */
    fun start(ctx: Context, usbFd: Int, port: Int): Int {
        val nativeDir = File(ctx.applicationInfo.nativeLibraryDir)
        val loader = File(nativeDir, "libld_glibc.so")
        val helper = File(nativeDir, "libsdrplay_bridge_glibc.so")
        val service = File(nativeDir, "libsdrplay_apiService.so")
        val preload = File(nativeDir, "libsdrshim.so")
        val missing = listOf(loader, helper, service, preload).firstOrNull { !it.isFile }
        if (missing != null) {
            UsbSdr.appendLog("SDRplay: у APK немає ${missing.name}")
            return -1
        }
        val runtime = prepareRuntime(ctx) ?: return -2
        val shmDir = File(ctx.filesDir, "sdrplay_shm/$port")
        shmDir.deleteRecursively()
        if (!shmDir.mkdirs()) {
            UsbSdr.appendLog("SDRplay: не вдалося створити ${shmDir.absolutePath}")
            return -3
        }
        val logFile = logFile(ctx, port)
        val pid = NativeUsb.sdrplayStart(
            usbFd,
            port,
            loader.absolutePath,
            helper.absolutePath,
            runtime.absolutePath,
            service.absolutePath,
            shmDir.absolutePath,
            logFile.absolutePath,
            preload.absolutePath,
        )
        if (pid <= 0) {
            UsbSdr.appendLog("SDRplay bridge не запустився: ${NativeUsb.lastError()} (код $pid)")
        } else {
            UsbSdr.appendLog("SDRplay bridge: pid=$pid, порт=$port, runtime=${runtime.absolutePath}")
        }
        return pid
    }

    /**
     * Debug-only probe: launches the helper without a USB fd so the glibc
     * loader/symlink setup and SDRplay API service IPC can be verified on a
     * phone with no RSP attached.  Returns the helper log tail.
     */
    fun probe(ctx: Context): String {
        val nativeDir = File(ctx.applicationInfo.nativeLibraryDir)
        val loader = File(nativeDir, "libld_glibc.so")
        val helper = File(nativeDir, "libsdrplay_bridge_glibc.so")
        val service = File(nativeDir, "libsdrplay_apiService.so")
        val preload = File(nativeDir, "libsdrshim.so")
        val missing = listOf(loader, helper, service, preload).firstOrNull { !it.isFile }
        if (missing != null) return "missing packaged file: ${missing.name}"
        val runtime = prepareRuntime(ctx) ?: return "runtime symlink setup failed"
        val shmDir = File(ctx.filesDir, "sdrplay_shm/probe")
        shmDir.deleteRecursively()
        if (!shmDir.mkdirs()) return "cannot create ${shmDir.absolutePath}"
        val logFile = File(ctx.filesDir, "sdrplay_probe.log")
        logFile.writeText("")
        val pid = NativeUsb.sdrplayStart(
            -1, 45999, loader.absolutePath, helper.absolutePath, runtime.absolutePath,
            service.absolutePath, shmDir.absolutePath, logFile.absolutePath, preload.absolutePath,
        )
        if (pid <= 0) return "start failed: ${NativeUsb.lastError()} (code $pid)"
        val deadline = System.currentTimeMillis() + 12_000
        while (System.currentTimeMillis() < deadline && NativeUsb.rtlTcpAlive(pid)) {
            Thread.sleep(100)
        }
        if (NativeUsb.rtlTcpAlive(pid)) NativeUsb.rtlTcpStop(pid)
        return logFile.readText().takeLast(8000)
    }

    fun stop(pid: Int) {
        if (pid > 0) {
            try {
                NativeUsb.rtlTcpStop(pid)
            } catch (_: Exception) {
            }
        }
    }

    fun alive(pid: Int): Boolean =
        pid > 0 && try {
            NativeUsb.rtlTcpAlive(pid)
        } catch (_: Exception) {
            false
        }
}
