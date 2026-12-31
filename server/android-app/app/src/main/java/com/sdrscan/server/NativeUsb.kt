// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.server

/** Thin wrapper over the native USB bridge (libsdrusb.so). */
object NativeUsb {

    init {
        System.loadLibrary("sdrusb")
    }

    /** Variant A: fork/exec the bundled rtl_tcp. Returns the child pid, or a negative error. */
    external fun rtlTcpStart(
        usbFd: Int,
        execPath: String,
        port: Int,
        sampleRate: Int,
        logPath: String,
    ): Int

    /** SDRplay glibc bridge: start loader -> helper with USB fd at 198. Returns child pid or negative. */
    external fun sdrplayStart(
        usbFd: Int,
        port: Int,
        loaderPath: String,
        helperPath: String,
        libDir: String,
        servicePath: String,
        shmDir: String,
        logPath: String,
        preloadPath: String,
    ): Int

    /** USRP B200 glibc UHD bridge: loader -> helper with USB fd at 198. */
    external fun b200Start(
        usbFd: Int,
        loaderPath: String,
        helperPath: String,
        libDir: String,
        ctrlPort: Int,
        dataPort: Int,
        imagesDir: String,
        logPath: String,
    ): Int

    /** Start a bundled native server executable (inherits the app environment). */
    external fun daemonStart(execPath: String, logPath: String): Int

    external fun rtlTcpAlive(pid: Int): Boolean

    external fun rtlTcpStop(pid: Int)

    /** Variant B: in-process rtl_tcp-compatible server over librtlsdr. 0 = ok. */
    external fun nativeStart(
        usbFd: Int,
        port: Int,
        sampleRate: Int,
        frequency: Int,
        gain: Int,
        ppm: Int,
    ): Int

    external fun nativeStop()

    /** Synthetic IQ source for testing without a dongle. 0 = ok. */
    external fun nativeFakeStart(port: Int, sampleRate: Int): Int

    external fun nativeRunning(): Boolean

    external fun fdIsUsbDevice(fd: Int): Boolean

    external fun fdTarget(fd: Int): String

    external fun lastError(): String

    external fun selfTest(): String

    external fun execProbe(execPath: String, logPath: String): Int
}
