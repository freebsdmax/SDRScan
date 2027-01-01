// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import android.content.Context
import android.content.Intent
import android.net.Uri
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

data class UpdateInfo(
    val version: String,
    val pageUrl: String,
    val downloadUrl: String,
    val notes: String,
)

/**
 * Checks the public GitHub Releases feed for a newer version.  Nothing is
 * downloaded or installed automatically: the banner only opens the release
 * page (or the APK asset) in the browser.
 */
object Updater {
    private const val REPO = "freebsdmax/SDRScan"
    private const val ASSET = "SdrScan-Client.apk"

    fun currentVersion(context: Context): String = try {
        context.packageManager.getPackageInfo(context.packageName, 0).versionName ?: "0"
    } catch (_: Exception) {
        "0"
    }

    private fun parse(text: String): List<Int> {
        val clean = text.trim().trimStart('v', 'V')
        val core = clean.substringBefore('-').substringBefore('+')
        val parts = core.split('.')
        val result = MutableList(4) { 0 }
        result[3] = 99 // stable ranks above same-version letter betas
        for (index in 0..2) {
            val chunk = parts.getOrNull(index) ?: ""
            val digits = chunk.takeWhile { it.isDigit() }
            result[index] = digits.toIntOrNull() ?: 0
            if (index == 2 && chunk.length > digits.length) {
                result[3] = suffixRank(chunk.substring(digits.length))
            }
        }
        if (result[3] == 99 && clean.contains('-')) {
            val suffix = clean.substringAfter('-').substringBefore('+')
            if (suffix.isNotBlank()) result[3] = suffixRank(suffix)
        }
        return result
    }

    private fun suffixRank(text: String): Int {
        // 99 = stable; letter betas rank 1..26, so 0.2.6 > 0.2.6f.
        if (text.isBlank()) return 99
        for (ch in text.trim().lowercase()) {
            if (ch in 'a'..'z') return (ch - 'a' + 1).coerceIn(1, 26)
            if (ch in '0'..'9') return (ch.digitToInt() + 1).coerceIn(1, 98)
        }
        return 98
    }

    private fun isNewer(remote: String, current: String): Boolean {
        val remoteParts = parse(remote)
        val currentParts = parse(current)
        for (index in 0..3) {
            if (remoteParts[index] != currentParts[index]) return remoteParts[index] > currentParts[index]
        }
        return false
    }

    /** Blocking network call: run on Dispatchers.IO / a background thread. */
    fun check(context: Context): UpdateInfo? {
        var conn: HttpURLConnection? = null
        try {
            val url = URL("https://api.github.com/repos/$REPO/releases/latest")
            conn = (url.openConnection() as HttpURLConnection).apply {
                connectTimeout = 8000
                readTimeout = 8000
                setRequestProperty("User-Agent", "SDR-Scan-Updater")
                setRequestProperty("Accept", "application/vnd.github+json")
            }
            if (conn.responseCode != 200) return null
            val body = conn.inputStream.bufferedReader(Charsets.UTF_8).use { it.readText() }
            val root = JSONObject(body)
            val version = root.optString("tag_name").trim().trimStart('v', 'V')
            if (version.isEmpty() || !isNewer(version, currentVersion(context.applicationContext))) return null

            val page = root.optString("html_url")
            var download = page
            val assets = root.optJSONArray("assets") ?: JSONArray()
            for (index in 0 until assets.length()) {
                val asset = assets.optJSONObject(index) ?: continue
                if (asset.optString("name").equals(ASSET, ignoreCase = true)) {
                    download = asset.optString("browser_download_url", page)
                    break
                }
            }
            val rawNotes = root.optString("body").trim()
            val notes = if (rawNotes.length > 1400) rawNotes.take(1400).trimEnd() + "…" else rawNotes
            return UpdateInfo(version, page, download.ifBlank { page }, notes)
        } catch (_: Exception) {
            return null
        } finally {
            conn?.disconnect()
        }
    }

    fun openUrl(context: Context, url: String) {
        if (url.isBlank()) return
        try {
            context.startActivity(
                Intent(Intent.ACTION_VIEW, Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            )
        } catch (_: Exception) {
            // no browser installed / blocked link
        }
    }
}
