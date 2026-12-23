// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import org.json.JSONArray
import java.io.Closeable
import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter

class LocalStore(indexFile: File, directory: File) {
    private val indexFile: File = indexFile
    private val lock = Any()
    private var items: MutableList<LocalRecording> = mutableListOf()
    private var dir: File = directory.also { it.mkdirs() }

    init {
        load()
    }

    fun changeDirectory(directory: File) {
        dir = directory.also { it.mkdirs() }
    }

    val directoryPath: String get() = dir.absolutePath

    fun find(id: String): LocalRecording? = synchronized(lock) {
        items.firstOrNull { it.id == id }
    }

    fun has(id: String): Boolean =
        find(id)?.let { it.path.isNotBlank() && File(it.path).exists() } ?: false

    /** 2026-12-13_14-35-22_VHF-call.wav - readable and sortable. */
    fun newPath(startedAt: String, freq: Long, name: String?): File {
        val stamp = try {
            OffsetDateTime.parse(startedAt)
                .atZoneSameInstant(ZoneId.systemDefault())
                .format(DateTimeFormatter.ofPattern("yyyy-MM-dd_HH-mm-ss"))
        } catch (_: Exception) {
            "rec"
        }

        val raw = if (name.isNullOrBlank()) String.format("%.4fMHz", freq / 1e6) else name
        val label = raw.replace(Regex("[^\\p{L}\\p{N}_-]+"), "_")
            .trim('_')
            .take(40)
            .ifBlank { "recording" }

        val day = if (stamp.length >= 10 && stamp[4] == '-') {
            stamp.substring(0, 10)
        } else {
            java.time.LocalDate.now().toString()
        }
        val dayDir = File(dir, day).apply { mkdirs() }

        var file = File(dayDir, "${stamp}_${label}.wav")
        var counter = 1
        while (file.exists()) {
            file = File(dayDir, "${stamp}_${label}_$counter.wav")
            counter++
        }
        return file
    }

    fun all(): List<LocalRecording> = synchronized(lock) {
        val missing = items.filter { it.path.isBlank() || !File(it.path).exists() }
        if (missing.isNotEmpty()) {
            items.removeAll(missing.toSet())
            save()
        }
        // Compare instants, not raw ISO strings: local entries may carry
        // +02:00 while server-synced ones end in Z (e.g. 21:39+02:00 vs
        // 19:46Z, which is actually 21:46 local and must sort higher).
        items.sortedWith(
            compareByDescending<LocalRecording> { instantMillis(it.startedAt) }
                .thenByDescending { it.id }
        )
    }

    private fun instantMillis(text: String): Long =
        try {
            OffsetDateTime.parse(text).toInstant().toEpochMilli()
        } catch (_: Exception) {
            Long.MIN_VALUE
        }

    /** Drop deleted files from the list and add WAV files found on disk. */
    fun reconcile() {
        synchronized(lock) {
            var changed = false

            val missing = items.filter { it.path.isBlank() || !File(it.path).exists() }
            if (missing.isNotEmpty()) {
                items.removeAll(missing.toSet())
                changed = true
            }

            if (dir.exists()) {
                val known = items.map { File(it.path).absolutePath }.toHashSet()
                dir.walkTopDown()
                    .filter { it.isFile && it.extension.equals("wav", ignoreCase = true) }
                    .forEach { file ->
                        val full = file.absolutePath
                        if (known.add(full)) {
                            val rec = fromFile(file)
                            if (rec != null) {
                                items.add(rec)
                                changed = true
                            }
                        }
                    }
            }

            if (changed) save()
        }
    }

    private fun fromFile(file: File): LocalRecording? {
        return try {
            val size = file.length()
            if (size <= 44) return null

            val name = file.nameWithoutExtension
            var epoch = file.lastModified()
            var freq = 0L
            var label: String? = null

            if (name.length >= 19) {
                try {
                    val parsed = java.time.LocalDateTime.parse(
                        name.substring(0, 19),
                        java.time.format.DateTimeFormatter.ofPattern("yyyy-MM-dd_HH-mm-ss")
                    )
                    epoch = parsed.atZone(java.time.ZoneId.systemDefault()).toInstant().toEpochMilli()
                    val rest = if (name.length > 20) name.substring(20) else ""
                    if (rest.endsWith("MHz", ignoreCase = true)) {
                        rest.dropLast(3).toDoubleOrNull()?.let { freq = (it * 1e6).toLong() }
                    } else if (rest.isNotBlank()) {
                        label = rest.replace('_', ' ')
                    }
                } catch (_: Exception) {
                }
            }

            val started = java.time.Instant.ofEpochMilli(epoch)
                .atZone(java.time.ZoneId.systemDefault())
                .toOffsetDateTime()
                .toString()

            LocalRecording(
                id = name,
                freq = freq,
                mode = "nfm",
                name = label,
                startedAt = started,
                durationMs = ((size - 44) / 32).toInt(),
                source = "local",
                path = file.absolutePath,
            )
        } catch (_: Exception) {
            null
        }
    }

    fun add(recording: LocalRecording) {
        synchronized(lock) {
            items.removeAll { it.id == recording.id }
            items.add(recording)
            save()
        }
    }

    fun delete(id: String) {
        var path: String? = null
        synchronized(lock) {
            path = items.firstOrNull { it.id == id }?.path
            items.removeAll { it.id == id }
            save()
        }
        if (!path.isNullOrBlank()) {
            try {
                File(path).delete()
            } catch (_: Exception) {
            }
        }
    }

    fun clearAll() {
        val paths: List<String>
        synchronized(lock) {
            paths = items.mapNotNull { it.path.takeIf { value -> value.isNotBlank() } }
            items.clear()
            save()
        }
        paths.forEach {
            try {
                File(it).delete()
            } catch (_: Exception) {
            }
        }
        try {
            dir.listFiles()?.filter { it.isDirectory && it.listFiles().isNullOrEmpty() }
                ?.forEach { it.delete() }
        } catch (_: Exception) {
        }
    }

    private fun load() {
        try {
            if (!indexFile.exists()) return
            val array = JSONArray(indexFile.readText())
            items = mutableListOf()
            for (index in 0 until array.length()) {
                items.add(LocalRecording.fromJson(array.getJSONObject(index)))
            }
        } catch (_: Exception) {
            items = mutableListOf()
        }
    }

    private fun save() {
        try {
            val array = JSONArray()
            items.forEach { array.put(it.toJson()) }
            indexFile.writeText(array.toString())
        } catch (_: Exception) {
            // storage full or locked - ignore in v0.1
        }
    }
}

/** Streaming 16 kHz mono PCM16 WAV writer with a fixed header patched on close. */
class WavWriter(file: File, private val sampleRate: Int = 16000) : Closeable {
    private val raf = RandomAccessFile(file, "rw").apply {
        setLength(0)
        write(ByteArray(44))
        seek(44)
    }

    var dataBytes: Long = 0
        private set

    fun write(pcm: ByteArray) {
        raf.write(pcm)
        dataBytes += pcm.size
    }

    override fun close() {
        try {
            raf.seek(0)
            raf.write(header(dataBytes.toInt()))
            raf.close()
        } catch (_: Exception) {
        }
    }

    private fun header(dataSize: Int): ByteArray {
        val buffer = ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN)
        buffer.put("RIFF".toByteArray())
        buffer.putInt(36 + dataSize)
        buffer.put("WAVE".toByteArray())
        buffer.put("fmt ".toByteArray())
        buffer.putInt(16)
        buffer.putShort(1)
        buffer.putShort(1)
        buffer.putInt(sampleRate)
        buffer.putInt(sampleRate * 2)
        buffer.putShort(2)
        buffer.putShort(16)
        buffer.put("data".toByteArray())
        buffer.putInt(dataSize)
        return buffer.array()
    }
}
