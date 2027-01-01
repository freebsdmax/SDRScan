// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import java.time.LocalDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale
import kotlin.math.abs
import kotlin.math.roundToLong

/**
 * ProScan frequency list import/export, ported from shared/proscan.py
 * (CSV and HTML "export list" produced by ProScan for SDS100/SDS200).
 *
 * Understood layout:
 *   Channel Name,Avoid,Frequency
 *   "MP Marina 02.12.26","Off","112.300000"
 */
object ProScanList {
    const val MAX_EXPORT_CHANNELS = 10_000

    data class Channel(
        val name: String = "",
        val frequencyHz: Long = 0L,
        val avoid: Boolean = false,
    )

    fun importChannels(text: String): List<Channel> {
        val trimmed = text.trimStart()
        val isHtml = trimmed.startsWith("<")
        var channels = if (isHtml) parseHtml(text) else parseCsv(text)
        if (channels.isEmpty() && isHtml) channels = parseCsv(stripTags(text))
        if (channels.isEmpty()) {
            throw IllegalArgumentException(
                "У файлі не знайдено таблиці з колонками <Channel Name> і <Frequency>."
            )
        }
        return channels
    }

    private fun stripTags(text: String): String =
        unescapeHtml(text.replace(Regex("<[^>]+>"), " "))

    private fun unescapeHtml(text: String): String = text
        .replace("&nbsp;", " ")
        .replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", "\"")
        .replace("&#39;", "'")

    private val tagRegex = Regex("<[^>]+>")

    private fun htmlCells(row: String): List<String> =
        Regex("<t[hd]\\b[^>]*>(.*?)</t[hd]>", setOf(RegexOption.IGNORE_CASE, RegexOption.DOT_MATCHES_ALL))
            .findAll(row)
            .map { match ->
                val value = unescapeHtml(match.groupValues[1].replace(tagRegex, " "))
                    .replace('\u00a0', ' ')
                value.replace(Regex("\\s+"), " ").trim()
            }
            .toList()

    private fun parseHtml(text: String): List<Channel> {
        val rows = Regex("<tr\\b.*?</tr>", setOf(RegexOption.IGNORE_CASE, RegexOption.DOT_MATCHES_ALL))
            .findAll(text).map { it.value }.toList()
        var headerIndex = -1
        var nameCol = -1
        var freqCol = -1
        var avoidCol = -1
        for ((index, row) in rows.withIndex()) {
            val cells = htmlCells(row).filter { it.isNotEmpty() }
            val name = colIndex(cells, listOf("Channel Name", "Name"))
            val freq = colIndex(cells, listOf("Frequency", "Freq"))
            if (name < 0 || freq < 0) continue
            headerIndex = index
            nameCol = name
            freqCol = freq
            avoidCol = colIndex(cells, listOf("Avoid", "Lockout"))
            break
        }
        if (headerIndex < 0) return emptyList()

        val result = mutableListOf<Channel>()
        for (row in rows.drop(headerIndex + 1)) {
            val cells = htmlCells(row).filter { it.isNotEmpty() }
            if (cells.any { it.lowercase() == "channel name" }) break
            if (cells.size <= freqCol) continue
            val hz = parseMhz(cells[freqCol]) ?: continue
            val name = if (nameCol in cells.indices) cells[nameCol].trim() else ""
            val avoid = avoidCol >= 0 && avoidCol < cells.size &&
                cells[avoidCol].trim().equals("On", ignoreCase = true)
            result.add(Channel(name = name, frequencyHz = hz, avoid = avoid))
        }
        return result
    }

    private fun parseCsv(text: String): List<Channel> {
        val lines = text.replace("\r\n", "\n").replace('\r', '\n').split('\n')
        for ((headerIndex, headerLine) in lines.withIndex()) {
            if (headerLine.isBlank()) continue
            val head = splitCsv(headerLine)
            val nameCol = colIndex(head, listOf("Channel Name", "Name"))
            val freqCol = colIndex(head, listOf("Frequency", "Freq"))
            if (freqCol < 0) continue
            val avoidCol = colIndex(head, listOf("Avoid", "Lockout"))
            val result = mutableListOf<Channel>()
            for (line in lines.drop(headerIndex + 1)) {
                if (line.isBlank()) break
                val cells = splitCsv(line)
                if (cells.size <= freqCol) continue
                val hz = parseMhz(cells[freqCol]) ?: continue
                val name = if (nameCol >= 0 && nameCol < cells.size) cells[nameCol].trim() else ""
                val avoid = avoidCol >= 0 && avoidCol < cells.size &&
                    cells[avoidCol].trim().equals("On", ignoreCase = true)
                result.add(Channel(name = name, frequencyHz = hz, avoid = avoid))
            }
            return result
        }
        return emptyList()
    }

    private fun splitCsv(line: String): List<String> {
        val fields = mutableListOf<String>()
        val field = StringBuilder()
        var quoted = false
        var i = 0
        while (i < line.length) {
            val ch = line[i]
            if (quoted) {
                if (ch == '"') {
                    if (i + 1 < line.length && line[i + 1] == '"') {
                        field.append('"')
                        i++
                    } else {
                        quoted = false
                    }
                } else {
                    field.append(ch)
                }
            } else if (ch == '"') {
                quoted = true
            } else if (ch == ',') {
                fields.add(field.toString())
                field.setLength(0)
            } else {
                field.append(ch)
            }
            i++
        }
        fields.add(field.toString())
        return fields
    }

    private fun colIndex(cells: List<String>, names: List<String>): Int {
        val wanted = names.map { it.lowercase() }
        for ((index, cell) in cells.withIndex()) {
            if (cell.trim().lowercase() in wanted) return index
        }
        return -1
    }

    private fun parseMhz(text: String): Long? {
        val clean = text.trim().replace(',', '.')
            .replace(Regex("(?i)\\s*mhz\\s*$"), "").trim()
        val mhz = clean.toDoubleOrNull() ?: return null
        if (!mhz.isFinite() || mhz < 0.1 || mhz > 2000.0) return null
        val hz = (mhz * 1_000_000.0).roundToLong()
        return if (hz in 100_000L..2_000_000_000L) hz else null
    }

    fun guessMode(hz: Long): String {
        val mhz = hz / 1e6
        return if (mhz in 108.0..137.0 || mhz in 225.0..400.0) "am" else "nfm"
    }

    fun formatMhz(hz: Long): String = String.format(Locale.US, "%.4f", hz / 1e6)

    fun defaultName(hz: Long): String = "${formatMhz(hz)} MHz"

    private fun covers(entries: List<ScanEntry>, hz: Long): Boolean {
        for (entry in entries) {
            if (entry.kind == "freq") {
                val freq = entry.freqMhz?.let { (it * 1e6).roundToLong() }
                if (freq != null && abs(freq - hz) < 1) return true
                continue
            }
            val start = entry.startMhz?.let { (it * 1e6).roundToLong() } ?: continue
            val end = entry.endMhz?.let { (it * 1e6).roundToLong() } ?: continue
            val step = (entry.stepKhz * 1000.0).roundToLong()
            if (step <= 0) continue
            if (hz in start..end && (hz - start) % step == 0L) return true
        }
        return false
    }

    /** Append channels not covered by existing entries; returns (newEntries, duplicates). */
    fun mergeImport(existing: List<ScanEntry>, channels: List<Channel>): Pair<List<ScanEntry>, Int> {
        val added = mutableListOf<ScanEntry>()
        var duplicates = 0
        for (channel in channels) {
            if (covers(existing, channel.frequencyHz) || covers(added, channel.frequencyHz)) {
                duplicates++
                continue
            }
            added.add(
                ScanEntry(
                    kind = "freq",
                    freqMhz = channel.frequencyHz / 1e6,
                    stepKhz = 12.5,
                    mode = guessMode(channel.frequencyHz),
                    name = channel.name.ifBlank { null },
                    enabled = !channel.avoid,
                )
            )
        }
        return Pair(added, duplicates)
    }

    /** Expand profile entries (frequencies and ranges) into ProScan channels. */
    fun expand(entries: List<ScanEntry>): Pair<List<Channel>, Int> {
        var skipped = 0
        val channels = mutableListOf<Channel>()
        for (entry in entries) {
            val name = entry.name?.trim().orEmpty()
            if (entry.kind == "freq") {
                val freq = entry.freqMhz?.let { (it * 1e6).roundToLong() } ?: 0L
                if (freq > 0) {
                    channels.add(
                        Channel(
                            name = name.ifEmpty { defaultName(freq) },
                            frequencyHz = freq,
                            avoid = !entry.enabled,
                        )
                    )
                } else skipped++
                continue
            }
            val start = entry.startMhz?.let { (it * 1e6).roundToLong() }
            val end = entry.endMhz?.let { (it * 1e6).roundToLong() }
            val step = (entry.stepKhz * 1000.0).roundToLong()
            if (start == null || end == null || end <= start || step < 1000) {
                skipped++
                continue
            }
            val count = (end - start) / step + 1
            if (count <= 0 || channels.size + count > MAX_EXPORT_CHANNELS) {
                skipped++
                continue
            }
            var hz = start
            while (hz <= end) {
                val label = if (name.isNotEmpty()) "$name ${formatMhz(hz)}" else defaultName(hz)
                channels.add(Channel(name = label, frequencyHz = hz, avoid = !entry.enabled))
                hz += step
            }
        }
        return Pair(channels, skipped)
    }

    private fun quote(value: String): String = "\"" + value.replace("\"", "\"\"") + "\""

    fun exportCsv(profileName: String, channels: List<Channel>, whenTime: LocalDateTime = LocalDateTime.now()): String {
        val lines = mutableListOf<String>()
        val stamp = whenTime.format(DateTimeFormatter.ofPattern("dd/MM/yy  HH:mm:ss"))
        lines.add("ProScan")
        lines.add("")
        lines.add("Date Generated: $stamp")
        lines.add("Scanner Type: SDS200")
        lines.add("Database File: $profileName.cfg")
        lines.add("")
        lines.add("Number Tags")
        lines.add("Favorite #,Favorite Name,System #,System Name,Channel #,Channel Name")
        lines.add("\"None\",\"Favorite 001\",\"None\",\"\",\"None\",\"\"")
        for (channel in channels) {
            lines.add("\"None\",\"Favorite 001\",\"None\",\"System 001\",\"None\",${quote(channel.name)}")
        }
        lines.add("")
        lines.add("Favorites / Systems")
        lines.add("Favorite Name,Location Control,Quick Key,Number Tag")
        lines.add("\"Favorite 001\",\"Off\",\"None\",\"None\"")
        lines.add("")
        lines.add("System Name,Type,Avoid,Quick Key,Number Tag")
        lines.add("\"System 001\",\"Conventional\",\"Off\",\"None\",\"None\"")
        lines.add("")
        lines.add("Department Name,Avoid,Quick Key")
        lines.add("\"Department 0001\",\"Off\",\"None\"")
        lines.add("")
        lines.add("Channel Name,Avoid,Frequency")
        for (channel in channels) {
            val avoid = if (channel.avoid) "On" else "Off"
            val name = channel.name.trim().ifEmpty { defaultName(channel.frequencyHz) }
            lines.add("${quote(name)},${quote(avoid)},${quote(formatMhz(channel.frequencyHz))}")
        }
        lines.add("")
        return lines.joinToString("\r\n") + "\r\n"
    }

    fun exportHtml(profileName: String, channels: List<Channel>, whenTime: LocalDateTime = LocalDateTime.now()): String {
        fun esc(v: String): String = v
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace("\"", "&quot;").replace("'", "&#39;")
        val lines = mutableListOf<String>()
        val stamp = whenTime.format(DateTimeFormatter.ofPattern("dd/MM/yy HH:mm:ss"))
        lines.add("<html>")
        lines.add("<head>")
        lines.add("<meta charset='utf-8'>")
        lines.add("<title>ProScan</title>")
        lines.add("<style type='text/css'>")
        lines.add("body { font-family: Verdana,Arial,Helvetica,sans-serif; background-color:#FFFFFF; }")
        lines.add("th { text-align:left; font-size:13px; padding:3px 12px 3px 0; }")
        lines.add("td { text-align:left; font-size:13px; padding:1px 12px 1px 0; }")
        lines.add("h1 { font-size:18px; color:#0000FF; }")
        lines.add("h2 { font-size:15px; color:#0000FF; margin-top:18px; }")
        lines.add("</style>")
        lines.add("</head>")
        lines.add("<body>")
        lines.add("<h1>ProScan</h1>")
        lines.add("<div>Date Generated:&nbsp;&nbsp;$stamp</div>")
        lines.add("<div>Scanner Type: SDS200</div>")
        lines.add("<div>Database File: ${esc(profileName)}.cfg</div>")
        lines.add("")
        lines.add("<h2>Number Tags</h2>")
        lines.add("<table>")
        lines.add("<tr><th>Favorite #</th><th>Favorite Name</th><th>System #</th><th>System Name</th><th>Channel #</th><th>Channel Name</th></tr>")
        lines.add("<tr><td class='td2'>None</td><td>Favorite 001</td><td>None</td><td></td><td>None</td><td></td></tr>")
        for (channel in channels) {
            lines.add("<tr><td class='td2'>None</td><td>Favorite 001</td><td>None</td><td>System 001</td><td>None</td><td>${esc(channel.name)}</td></tr>")
        }
        lines.add("</table>")
        lines.add("")
        lines.add("<h2>Favorites / Systems</h2>")
        lines.add("<table>")
        lines.add("<tr><th>Favorite Name</th><th>Location Control</th><th>Quick Key</th><th>Number Tag</th></tr>")
        lines.add("<tr><td>Favorite 001</td><td>Off</td><td>None</td><td>None</td></tr>")
        lines.add("<tr><th>System Name</th><th>Type</th><th>Avoid</th><th>Quick Key</th><th>Number Tag</th></tr>")
        lines.add("<tr><td>System 001</td><td>Conventional</td><td>Off</td><td>None</td><td>None</td></tr>")
        lines.add("<tr><th>Department Name</th><th>Avoid</th><th>Quick Key</th></tr>")
        lines.add("<tr><td>Department 0001</td><td>Off</td><td>None</td></tr>")
        lines.add("</table>")
        lines.add("")
        lines.add("<h2>Channels</h2>")
        lines.add("<table>")
        lines.add("<tr><th>Channel Name</th><th>Avoid</th><th>Frequency</th></tr>")
        for (channel in channels) {
            val name = channel.name.trim().ifEmpty { defaultName(channel.frequencyHz) }
            val avoid = if (channel.avoid) "On" else "Off"
            lines.add("<tr><td>${esc(name)}</td><td>$avoid</td><td>${formatMhz(channel.frequencyHz)}</td></tr>")
        }
        lines.add("</table>")
        lines.add("</body>")
        lines.add("</html>")
        return lines.joinToString("\n") + "\n"
    }
}
