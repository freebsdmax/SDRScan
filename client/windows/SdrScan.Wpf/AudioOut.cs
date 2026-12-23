// SPDX-License-Identifier: GPL-3.0-or-later
using NAudio.Wave;

namespace SdrScan.Wpf;

/// <summary>Live PCM playback and WAV file playback, one at a time.</summary>
public sealed class AudioOut : IDisposable
{
    private readonly object _sync = new();

    private WaveOutEvent? _liveOut;
    private BufferedWaveProvider? _liveBuffer;

    private WaveOutEvent? _fileOut;
    private AudioFileReader? _fileReader;

    /// <summary>Raised when a file finishes playing (not when replaced/stopped).</summary>
    public event Action? FilePlaybackStopped;

    public bool HasFile
    {
        get { lock (_sync) return _fileOut != null; }
    }

    public bool IsFilePaused
    {
        get { lock (_sync) return _fileOut?.PlaybackState == PlaybackState.Paused; }
    }

    public void StartLive()
    {
        lock (_sync)
        {
            StopFileLocked();
            if (_liveOut != null) return;

            _liveBuffer = new BufferedWaveProvider(new WaveFormat(16000, 16, 1))
            {
                BufferDuration = TimeSpan.FromSeconds(3),
                DiscardOnBufferOverflow = true,
            };
            _liveOut = new WaveOutEvent { DesiredLatency = 150 };
            _liveOut.Init(_liveBuffer);
            _liveOut.Play();
        }
    }

    public void StopLive()
    {
        lock (_sync) StopLiveLocked();
    }

    public void AddLive(byte[] pcm)
    {
        lock (_sync)
        {
            _liveBuffer?.AddSamples(pcm, 0, pcm.Length);
        }
    }

    public void PlayFile(string path)
    {
        lock (_sync)
        {
            StopLiveLocked();
            StopFileLocked();

            var reader = new AudioFileReader(path);
            var output = new WaveOutEvent();
            output.PlaybackStopped += OnFilePlaybackStopped;
            try
            {
                output.Init(reader);
                _fileReader = reader;
                _fileOut = output;
                output.Play();
            }
            catch
            {
                output.PlaybackStopped -= OnFilePlaybackStopped;
                output.Dispose();
                reader.Dispose();
                _fileOut = null;
                _fileReader = null;
                throw;
            }
        }
    }

    /// <summary>Toggle pause/resume of the file playback; returns true when paused.</summary>
    public bool TogglePauseFile()
    {
        lock (_sync)
        {
            if (_fileOut == null) return false;
            if (_fileOut.PlaybackState == PlaybackState.Playing)
            {
                _fileOut.Pause();
                return true;
            }
            if (_fileOut.PlaybackState == PlaybackState.Paused)
            {
                _fileOut.Play();
                return false;
            }
            return false;
        }
    }

    public void StopAll()
    {
        lock (_sync)
        {
            StopLiveLocked();
            StopFileLocked();
        }
    }

    private void OnFilePlaybackStopped(object? sender, StoppedEventArgs e)
    {
        WaveOutEvent? finishedOut = null;
        AudioFileReader? finishedReader = null;
        lock (_sync)
        {
            if (ReferenceEquals(sender, _fileOut))
            {
                finishedOut = _fileOut;
                finishedReader = _fileReader;
                _fileOut = null;
                _fileReader = null;
            }
        }
        if (finishedOut == null) return;
        try { finishedOut.PlaybackStopped -= OnFilePlaybackStopped; } catch { }
        try { finishedOut.Dispose(); } catch { }
        try { finishedReader?.Dispose(); } catch { }
        FilePlaybackStopped?.Invoke();
    }

    private void StopLiveLocked()
    {
        if (_liveOut != null)
        {
            try { _liveOut.Stop(); } catch { }
            _liveOut.Dispose();
            _liveOut = null;
        }
        _liveBuffer = null;
    }

    private void StopFileLocked()
    {
        var output = _fileOut;
        var reader = _fileReader;
        _fileOut = null;
        _fileReader = null;
        if (output != null)
        {
            try { output.PlaybackStopped -= OnFilePlaybackStopped; } catch { }
            try { output.Stop(); } catch { }
            try { output.Dispose(); } catch { }
        }
        try { reader?.Dispose(); } catch { }
    }

    public void Dispose()
    {
        lock (_sync)
        {
            StopLiveLocked();
            StopFileLocked();
        }
    }
}
