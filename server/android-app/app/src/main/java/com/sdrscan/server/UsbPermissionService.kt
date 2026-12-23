// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.server

import android.accessibilityservice.AccessibilityService
import android.content.Context
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo

/**
 * Android clears USB permissions on reboot and has no API for a normal app to
 * grant them silently.  This accessibility service only watches for the system
 * "Allow ... USB device" dialog and clicks the positive button, which lets the
 * server come back after an unattended reboot.
 */
class UsbPermissionService : AccessibilityService() {

    companion object {
        private const val TAG = "SdrScanUsbA11y"

        fun isEnabled(context: Context): Boolean {
            val enabled = Settings.Secure.getString(
                context.contentResolver,
                Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES,
            ) ?: return false
            return enabled.split(':').any {
                it.contains(context.packageName) && it.contains("UsbPermissionService")
            }
        }
    }

    private var lastAction = 0L
    private val handler = Handler(Looper.getMainLooper())

    override fun onServiceConnected() {
        super.onServiceConnected()
        // The permission dialog may already be on screen when the service is
        // connected (for example right after boot), so check the current
        // window a few times instead of waiting for a new event.
        for (delay in longArrayOf(500, 1_500, 3_000, 6_000)) {
            handler.postDelayed({
                rootInActiveWindow?.let { handleWindow(it) }
            }, delay)
        }
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event == null) return
        if (event.eventType != AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED &&
            event.eventType != AccessibilityEvent.TYPE_WINDOW_CONTENT_CHANGED
        ) {
            return
        }

        rootInActiveWindow?.let { handleWindow(it) }
    }

    private fun handleWindow(root: AccessibilityNodeInfo) {
        val text = StringBuilder()
        collectText(root, text, 0)
        val blob = text.toString().lowercase()

        // Only the USB permission dialog for our dongle, never app buttons.
        if (!blob.contains("usb")) return
        if (!(blob.contains("sdr") || blob.contains("rtl") || blob.contains("realtek"))) return

        val now = System.currentTimeMillis()
        if (now - lastAction < 2_000) return
        val clicked = clickAllow(root)
        if (clicked) {
            lastAction = now
            UsbSdr.appendLog("USB-діалог підтверджено автоматично")
        }
    }

    private fun collectText(node: AccessibilityNodeInfo?, out: StringBuilder, depth: Int) {
        if (node == null || depth > 25) return
        node.text?.let { out.append(it).append(' ') }
        node.contentDescription?.let { out.append(it).append(' ') }
        for (index in 0 until node.childCount) {
            collectText(node.getChild(index), out, depth + 1)
        }
    }

    private fun clickAllow(root: AccessibilityNodeInfo): Boolean {
        val allowWords = listOf("дозволити", "разрешить", "allow", "ok", "гаразд", "так")
        val alwaysWords = listOf("завжди", "always", "запомнить", "запам'ятати")

        var clicked = false
        val queue = ArrayDeque<AccessibilityNodeInfo>()
        queue.add(root)

        while (queue.isNotEmpty()) {
            val node = queue.removeFirst()
            val label = (
                (node.text?.toString() ?: "") + " " +
                    (node.contentDescription?.toString() ?: "")
                ).lowercase()

            if (node.isCheckable && alwaysWords.any { label.contains(it) } && !node.isChecked) {
                node.performAction(AccessibilityNodeInfo.ACTION_CLICK)
            }

            if (node.isClickable &&
                allowWords.any { label.contains(it) } &&
                !label.contains("cancel") && !label.contains("скасувати")
            ) {
                if (node.performAction(AccessibilityNodeInfo.ACTION_CLICK)) {
                    clicked = true
                }
            }

            for (index in 0 until node.childCount) {
                node.getChild(index)?.let { queue.add(it) }
            }
        }

        return clicked
    }

    override fun onInterrupt() {
        // nothing to interrupt
    }
}
