// SPDX-License-Identifier: GPL-3.0-or-later
package com.sdrscan.client

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.util.concurrent.atomic.AtomicLong
import kotlin.math.max

/**
 * Streaming player for server-demodulated IQ audio (mono PCM16, 16 kHz).
 * AudioTrack playback head keeps the displayed position in sync with the queue.
 */
class IqAudioPlayer {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val lock = Any()
    private var job: Job? = null
    private var monitor: Job? = null
    private var track: AudioTrack? = null
    private var generation = 0

    @Volatile
    var positionSec: Double = 0.0

    @Volatile
    var isRunning: Boolean = false

    @Volatile
    var lastError: String? = null

    fun play(
        baseUrl: String,
        session: IqSession,
        startSec: Double,
        offsetHz: Double,
        mode: String,
        bandwidthHz: Double,
    ) {
        stop()
        val gen: Int
        synchronized(lock) {
            generation += 1
            gen = generation
            lastError = null
        }
        val sampleRate = 16000
        val minBuf = AudioTrack.getMinBufferSize(
            sampleRate, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT
        )
        val bufferSize = max(minBuf, sampleRate * 2)
        val audioTrack = try {
            AudioTrack.Builder()
                .setAudioAttributes(
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_MEDIA)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                        .build()
                )
                .setAudioFormat(
                    AudioFormat.Builder()
                        .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                        .setSampleRate(sampleRate)
                        .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                        .build()
                )
                .setBufferSizeInBytes(bufferSize)
                .setTransferMode(AudioTrack.MODE_STREAM)
                .build()
        } catch (exc: Exception) {
            fail(gen, exc)
            return
        }
        synchronized(lock) {
            if (gen != generation) {
                audioTrack.release()
                return
            }
            track = audioTrack
        }
        isRunning = true
        positionSec = startSec.coerceIn(0.0, max(0.0, session.durationS))
        try {
            audioTrack.play()
        } catch (exc: Exception) {
            fail(gen, exc)
            return
        }
        val startedAt = positionSec
        job = scope.launch {
            try {
                var current = startedAt
                val duration = session.durationS
                val framesWritten = AtomicLong(0L)
                while (isActive && gen == generation && current < duration - 0.001) {
                    val chunkDur = minOf(0.5, duration - current)
                    val pcm = IqRest.audio(
                        baseUrl, session.iqId, current, chunkDur, offsetHz, mode, bandwidthHz
                    )
                    val length = pcm.size - (pcm.size % 2)
                    if (length <= 0) break
                    var offset = 0
                    while (offset < length && isActive && gen == generation) {
                        val part = minOf(4096, length - offset)
                        val written = audioTrack.write(pcm, offset, part, AudioTrack.WRITE_BLOCKING)
                        if (written < 0) throw IllegalStateException("AudioTrack write: $written")
                        if (written == 0) break
                        offset += written
                        framesWritten.addAndGet((written / 2).toLong())
                    }
                    current += chunkDur
                }
                val totalFrames = framesWritten.get()
                while (isActive && gen == generation) {
                    val played = audioTrack.playbackHeadPosition.toLong() and 0xFFFFFFFFL
                    positionSec = (startedAt + played / sampleRate.toDouble())
                        .coerceIn(startedAt, max(startedAt, duration))
                    if (played >= totalFrames) break
                    delay(50)
                }
                if (gen == generation) {
                    positionSec = duration
                    isRunning = false
                }
            } catch (exc: CancellationException) {
                throw exc
            } catch (exc: Exception) {
                if (gen == generation) fail(gen, exc)
            }
        }
        monitor = scope.launch {
            while (isActive && gen == generation && isRunning) {
                val played = audioTrack.playbackHeadPosition.toLong() and 0xFFFFFFFFL
                positionSec = (startedAt + played / sampleRate.toDouble())
                    .coerceIn(startedAt, max(startedAt, session.durationS))
                delay(100)
            }
        }
    }

    private fun fail(gen: Int, exc: Exception) {
        if (gen != generation) return
        lastError = exc.message ?: exc.toString()
        isRunning = false
    }

    fun stop() {
        synchronized(lock) {
            generation += 1
        }
        isRunning = false
        try {
            job?.cancel()
            monitor?.cancel()
        } catch (_: Exception) {
        }
        job = null
        monitor = null
        val audioTrack = synchronized(lock) {
            val current = track
            track = null
            current
        }
        if (audioTrack != null) {
            try {
                if (audioTrack.playState == AudioTrack.PLAYSTATE_PLAYING) audioTrack.pause()
            } catch (_: Exception) {
            }
            try {
                audioTrack.flush()
            } catch (_: Exception) {
            }
            try {
                audioTrack.stop()
            } catch (_: Exception) {
            }
            try {
                audioTrack.release()
            } catch (_: Exception) {
            }
        }
    }

    fun release() {
        stop()
        scope.cancel()
    }
}
