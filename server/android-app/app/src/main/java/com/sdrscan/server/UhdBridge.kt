// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.server

import android.content.Context
import android.system.Os
import java.io.File

/**
 * Launcher for the bundled glibc UHD bridge (USRP B200/B200mini).
 *
 * Ubuntu ARM64 libuhd + Boost + the Android-patched glibc runtime are packaged
 * under jniLibs; the helper runs through the glibc loader with the USB fd
 * inherited at descriptor 198 and speaks the SDR Scan UHD bridge protocol on
 * two localhost ports.
 */
object UhdBridge {

    private data class RuntimeLink(val loaderName: String, val packagedName: String)

    private val links = listOf(
        RuntimeLink("libc.so.6", "libc_glibc.so"),
        RuntimeLink("libm.so.6", "libm_glibc.so"),
        RuntimeLink("libdl.so.2", "libdl_glibc.so"),
        RuntimeLink("libgcc_s.so.1", "libgcc_s_glibc.so"),
        RuntimeLink("libpthread.so.0", "libpthread_glibc.so"),
        RuntimeLink("librt.so.1", "librt_glibc.so"),
        RuntimeLink("libstdc++.so.6", "libstdcpp_glibc.so"),
        RuntimeLink("libusb-1.0.so.0", "libsdrusb_glibc.so"),
        RuntimeLink("libuhd.so.4.1.0", "libuhd_glibc.so"),
        RuntimeLink("libboost_atomic.so.1.74.0", "libboost_atomic_glibc.so"),
        RuntimeLink("libboost_chrono.so.1.74.0", "libboost_chrono_glibc.so"),
        RuntimeLink("libboost_date_time.so.1.74.0", "libboost_date_time_glibc.so"),
        RuntimeLink("libboost_filesystem.so.1.74.0", "libboost_filesystem_glibc.so"),
        RuntimeLink("libboost_serialization.so.1.74.0", "libboost_serialization_glibc.so"),
        RuntimeLink("libboost_system.so.1.74.0", "libboost_system_glibc.so"),
        RuntimeLink("libboost_thread.so.1.74.0", "libboost_thread_glibc.so"),
        RuntimeLink("libpython3.10.so.1.0", "libpython310_glibc.so"),
        RuntimeLink("libexpat.so.1", "libexpat_glibc.so"),
        RuntimeLink("libz.so.1", "libz_glibc.so"),
    )

    fun logFile(ctx: Context, ctrlPort: Int): File = File(ctx.filesDir, "b200_$ctrlPort.log")

    private fun prepareRuntime(ctx: Context): File? {
        val nativeDir = File(ctx.applicationInfo.nativeLibraryDir)
        val runtime = File(ctx.filesDir, "uhd_runtime")
        if (!runtime.isDirectory && !runtime.mkdirs()) {
            UsbSdr.appendLog("B200: cannot create ${runtime.absolutePath}")
            return null
        }
        for (link in links) {
            val target = File(nativeDir, link.packagedName)
            if (!target.isFile) {
                UsbSdr.appendLog("B200: missing ${link.packagedName} in APK")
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
                if (path.exists() || current != null) path.delete()
                Os.symlink(wanted, path.absolutePath)
            } catch (error: Exception) {
                UsbSdr.appendLog(
                    "B200: symlink ${link.loaderName} -> ${target.name}: ${error.message}"
                )
                return null
            }
        }
        return runtime
    }

    private fun prepareImages(ctx: Context): File? {
        val dir = File(ctx.filesDir, "uhd-images")
        if (!dir.isDirectory && !dir.mkdirs()) {
            UsbSdr.appendLog("B200: cannot create ${dir.absolutePath}")
            return null
        }
        // B200 and B200mini use the same firmware but different FPGA images.
        // Always overwrite so an updated APK's UHD 4.1 images replace any
        // older extracted images from a previous install.
        val names = listOf(
            "usrp_b200_fw.hex",
            "usrp_b200mini_fpga.bin",
            "usrp_b200_fpga.bin",
        )
        for (name in names) {
            val dst = File(dir, name)
            try {
                val want = ctx.assets.open("uhd-images/$name").use { input ->
                    dst.outputStream().use { out -> input.copyTo(out) }
                    dst.length()
                }
                if (want <= 0L) {
                    UsbSdr.appendLog("B200: empty image $name")
                    return null
                }
            } catch (error: Exception) {
                UsbSdr.appendLog("B200: cannot extract $name: ${error.message}")
                return null
            }
        }
        return dir
    }

    /** Starts one glibc UHD helper process for the USB fd. Returns pid or negative code. */
    fun start(ctx: Context, usbFd: Int, ctrlPort: Int, dataPort: Int): Int {
        val nativeDir = File(ctx.applicationInfo.nativeLibraryDir)
        val loader = File(nativeDir, "libld_glibc.so")
        val helper = File(nativeDir, "libsdrscan_uhd_bridge_glibc.so")
        val missing = listOf(loader, helper).firstOrNull { !it.isFile }
        if (missing != null) {
            UsbSdr.appendLog("B200: missing ${missing.name} in APK")
            return -1
        }
        val runtime = prepareRuntime(ctx) ?: return -2
        val images = prepareImages(ctx) ?: return -3
        val logFile = logFile(ctx, ctrlPort)
        val pid = NativeUsb.b200Start(
            usbFd,
            loader.absolutePath,
            helper.absolutePath,
            runtime.absolutePath,
            ctrlPort,
            dataPort,
            images.absolutePath,
            logFile.absolutePath,
        )
        if (pid <= 0) {
            UsbSdr.appendLog("B200 bridge failed: ${NativeUsb.lastError()} (code $pid)")
        } else {
            UsbSdr.appendLog(
                "B200 bridge: pid=$pid, ctrl=$ctrlPort, data=$dataPort, runtime=${runtime.absolutePath}"
            )
        }
        return pid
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
