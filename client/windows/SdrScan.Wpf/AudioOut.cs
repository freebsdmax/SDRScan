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

            _fileReader = new AudioFileReader(path);
            _fileOut = new WaveOutEvent();
            _fileOut.Init(_fileReader);
            _fileOut.Play();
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
        if (_fileOut != null)
        {
            try { _fileOut.Stop(); } catch { }
            _fileOut.Dispose();
            _fileOut = null;
        }
        _fileReader?.Dispose();
        _fileReader = null;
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
