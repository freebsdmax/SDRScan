// SPDX-License-Identifier: GPL-3.0-or-later
using System;
using System.Globalization;
using System.IO;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using Microsoft.Win32;
using NAudio.Wave;

namespace SdrScan.Wpf;

public partial class MainWindow
{
    private const int WaveWidth = 1024;
    private const int WaveHeight = 120;
    private const int AnalysisSpecWidth = 1024;
    private const int AnalysisSpecHeight = 256;

    private string? _analysisPath;
    private short[]? _analysisSamples;
    private int _analysisSampleRate = 16000;
    private int _analysisChannels = 1;
    private double _analysisDuration;
    private double _analysisPosSeconds;
    private int _analysisGeneration;

    private WriteableBitmap? _waveBitmap;
    private WriteableBitmap? _analysisSpecBitmap;

    private WaveOutEvent? _analysisOut;
    private WaveFileReader? _analysisReader;
    private readonly DispatcherTimer _analysisTimer = new() { Interval = TimeSpan.FromMilliseconds(60) };
    private bool _analysisComboBusy;

    // display controls for the recording analysis tab
    private double _analysisZoom = 1.0;
    private double _analysisWaveHeight = 120;
    private string? _analysisScaleKey;
    private const double DefaultAnalysisContrast = 3.218840579710143;
    private const double DefaultAnalysisOffset = 0.4707246376811602;
    private double _analysisContrast = DefaultAnalysisContrast;
    private double _analysisOffset = DefaultAnalysisOffset;
    private double _analysisVolume = 1.0;
    private double _analysisViewStart;
    private double _analysisPeakDb;
    private double _analysisRmsDb;
    private bool _analysisReady;
    private bool _analysisSyncingSliders;
    private readonly byte[] _analysisDisplayLut = new byte[256];
    private DispatcherTimer? _analysisRenderTimer;
    private DispatcherTimer? _analysisSaveTimer;

    private void InitAnalysis()
    {
        _waveBitmap = new WriteableBitmap(WaveWidth, WaveHeight, 96, 96, PixelFormats.Bgra32, null);
        _analysisSpecBitmap = new WriteableBitmap(AnalysisSpecWidth, AnalysisSpecHeight, 96, 96, PixelFormats.Bgra32, null);
        WaveImage.Source = _waveBitmap;
        SpecImage.Source = _analysisSpecBitmap;
        AnalysisCombo.ItemsSource = _local;
        _analysisTimer.Tick += (_, _) => OnAnalysisTimer();
        _analysisRenderTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(140) };
        _analysisRenderTimer.Tick += async (_, _) =>
        {
            _analysisRenderTimer?.Stop();
            await RenderAnalysisBuffersAsync();
        };
        _analysisSaveTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(500) };
        _analysisSaveTimer.Tick += (_, _) =>
        {
            _analysisSaveTimer?.Stop();
            SaveSettings();
        };
        SyncIqWfControls();
        _analysisReady = true;
        ApplyAnalysisSettings(_analysisZoom, _analysisContrast, _analysisOffset, _analysisVolume, 512);
        Loaded += (_, _) => UpdateAnalysisCursors();
    }

    private double AnalysisViewDuration =>
        _analysisZoom > 0.01 ? _analysisDuration / _analysisZoom : _analysisDuration;

    private void BuildAnalysisLut()
    {
        for (var i = 0; i < 256; i++)
        {
            var v = i / 255.0;
            var x = (v - _analysisOffset) * _analysisContrast;
            x = Math.Clamp(x, 0.0, 1.0);
            _analysisDisplayLut[i] = (byte)Math.Round(x * 255.0);
        }
    }

    private void UpdateAnalysisLabels()
    {
        if (AnalysisZoomValue != null)
            AnalysisZoomValue.Text = string.Format(CultureInfo.InvariantCulture, "×{0:0.##}", _analysisZoom);
        if (AnalysisContrastValue != null)
            AnalysisContrastValue.Text = string.Format(CultureInfo.InvariantCulture, "{0:0.00}", _analysisContrast);
        if (AnalysisOffsetValue != null)
            AnalysisOffsetValue.Text = string.Format(CultureInfo.InvariantCulture, "{0:+0.00;-0.00;0.00}", _analysisOffset);
        if (AnalysisVolumeValue != null)
            AnalysisVolumeValue.Text = string.Format(CultureInfo.InvariantCulture, "{0:0}%",
                Math.Round(Math.Clamp(_analysisVolume, 0.0, 1.0) * 100.0));
    }

    private void ApplyAnalysisSettings(double zoom, double contrast, double offset, double volume, int? fft = null)
    {
        if (!_analysisReady) return;
        _analysisSyncingSliders = true;
        try
        {
            _analysisZoom = Math.Clamp(double.IsFinite(zoom) ? zoom : 1.0, 1.0, 8.0);
            _analysisContrast = Math.Clamp(double.IsFinite(contrast) ? contrast : 1.0, 0.5, 4.0);
            _analysisOffset = Math.Clamp(double.IsFinite(offset) ? offset : 0.0, -0.5, 0.9);
            _analysisVolume = Math.Clamp(double.IsFinite(volume) ? volume : 1.0, 0.0, 1.0);
            if (AnalysisZoomSlider != null) AnalysisZoomSlider.Value = _analysisZoom;
            if (AnalysisContrastSlider != null) AnalysisContrastSlider.Value = _analysisContrast;
            if (AnalysisOffsetSlider != null) AnalysisOffsetSlider.Value = _analysisOffset;
            if (AnalysisVolumeSlider != null) AnalysisVolumeSlider.Value = _analysisVolume;
            if (fft.HasValue && fft.Value > 0 && AnalysisFftBox != null)
            {
                var text = fft.Value.ToString();
                if (AnalysisFftBox.Items.Contains(text)) AnalysisFftBox.SelectedItem = text;
            }
        }
        finally
        {
            _analysisSyncingSliders = false;
        }
        BuildAnalysisLut();
        UpdateAnalysisLabels();
        if (_analysisOut != null) _analysisOut.Volume = (float)_analysisVolume;
        if (_iqOut != null) _iqOut.Volume = (float)_analysisVolume;
        if (_analysisSamples != null && _iqInfo == null)
        {
            CenterAnalysisViewOnPosition();
            ScheduleAnalysisRender();
        }
    }

    private void AnalysisSlider_Changed(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (!_analysisReady || _analysisSyncingSliders || AnalysisZoomSlider == null) return;
        _analysisZoom = Math.Clamp(AnalysisZoomSlider.Value, 1.0, 8.0);
        _analysisContrast = Math.Clamp(AnalysisContrastSlider.Value, 0.5, 4.0);
        _analysisOffset = Math.Clamp(AnalysisOffsetSlider.Value, -0.5, 0.9);
        _analysisVolume = Math.Clamp(AnalysisVolumeSlider.Value, 0.0, 1.0);
        BuildAnalysisLut();
        UpdateAnalysisLabels();
        if (_analysisOut != null) _analysisOut.Volume = (float)_analysisVolume;
        if (_iqOut != null) _iqOut.Volume = (float)_analysisVolume;
        if (_iqInfo != null)
        {
            OnIqDisplayChanged(sender);
            _analysisSaveTimer?.Stop();
            _analysisSaveTimer?.Start();
            return;
        }
        if (ReferenceEquals(sender, AnalysisZoomSlider))
            CenterAnalysisViewOnPosition();
        if (_analysisSamples != null)
        {
            UpdateAnalysisCursors();
            ScheduleAnalysisRender();
        }
        _analysisSaveTimer?.Stop();
        _analysisSaveTimer?.Start();
    }

    private void AnalysisSlider_MouseUp(object sender, MouseButtonEventArgs e) => SaveSettings();

    private void AnalysisReset_Click(object sender, RoutedEventArgs e)
    {
        if (_iqInfo != null)
        {
            ApplyAnalysisSettings(1.0, 2.3428571428571434, 0.2857142857142859, 1.0, null);
            OnIqDisplayChanged(null);
            SaveSettings();
            return;
        }
        ApplyAnalysisSettings(1.0, DefaultAnalysisContrast, DefaultAnalysisOffset, 1.0, 512);
        _analysisViewStart = 0;
        if (_analysisSamples != null)
        {
            UpdateAnalysisCursors();
            ScheduleAnalysisRender();
        }
        SaveSettings();
    }

    private void CenterAnalysisViewOnPosition()
    {
        if (_analysisDuration <= 0)
        {
            _analysisViewStart = 0;
            return;
        }
        var dur = AnalysisViewDuration;
        if (_analysisZoom <= 1.001)
        {
            _analysisViewStart = 0;
            return;
        }
        var start = _analysisPosSeconds - dur * 0.5;
        _analysisViewStart = Math.Clamp(start, 0.0, Math.Max(0.0, _analysisDuration - dur));
    }

    private void EnsureAnalysisPositionVisible()
    {
        if (_analysisSamples == null || _analysisZoom <= 1.001) return;
        var dur = AnalysisViewDuration;
        if (dur <= 0) return;
        var end = _analysisViewStart + dur;
        if (_analysisPosSeconds >= _analysisViewStart && _analysisPosSeconds <= end) return;
        var start = _analysisPosSeconds - dur * 0.05;
        _analysisViewStart = Math.Clamp(start, 0.0, Math.Max(0.0, _analysisDuration - dur));
        ScheduleAnalysisRender();
    }

    private (int Start, int End) AnalysisSampleRange(short[] samples)
    {
        var n = samples.Length;
        if (n == 0 || _analysisZoom <= 1.001 || AnalysisViewDuration >= _analysisDuration)
            return (0, n);
        var start = (int)Math.Round(_analysisViewStart * _analysisSampleRate);
        var length = (int)Math.Round(AnalysisViewDuration * _analysisSampleRate);
        start = Math.Clamp(start, 0, Math.Max(0, n - 1));
        var end = Math.Clamp(start + Math.Max(1, length), 1, n);
        return (start, end);
    }

    private void ScheduleAnalysisRender()
    {
        if (_analysisSamples == null || _analysisRenderTimer == null) return;
        _analysisRenderTimer.Stop();
        _analysisRenderTimer.Start();
    }

    private int SelectedFftSize()
    {
        if (AnalysisFftBox.SelectedItem is string text && int.TryParse(text, out var size) && size >= 64)
            return size;
        return 1024;
    }

    private async void AnalysisOpen_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFileDialog
        {
            Title = "Відкрити запис WAV",
            Filter = "WAV-файли (*.wav)|*.wav|Усі файли (*.*)|*.*",
        };
        if (_analysisPath != null && File.Exists(_analysisPath))
            dialog.InitialDirectory = Path.GetDirectoryName(_analysisPath);
        if (dialog.ShowDialog(this) != true) return;
        _analysisComboBusy = true;
        AnalysisCombo.SelectedIndex = -1;
        _analysisComboBusy = false;
        await LoadAnalysisFileAsync(dialog.FileName);
    }

    private async void AnalysisCombo_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (_analysisComboBusy) return;
        if (AnalysisCombo.SelectedItem is not LocalRow row) return;
        var path = row.Rec.Path;
        if (string.IsNullOrWhiteSpace(path) || !File.Exists(path))
        {
            SetStatus("Файл запису не знайдено: " + path);
            return;
        }
        await LoadAnalysisFileAsync(path);
    }

    private async void AnalysisFft_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_analysisReady || _analysisSyncingSliders) return;
        SaveSettings();
        if (_iqInfo != null)
        {
            ClearIqWaterfall();
            await Task.WhenAll(
                RequestIqWaterfallAsync(),
                RequestIqSpectrumAsync(_analysisPosSeconds, appendRow: false));
            return;
        }
        if (_analysisSamples == null || !IsLoaded) return;
        await RenderAnalysisBuffersAsync();
    }

    private void ApplyAnalysisWaveHeight(double height)
    {
        _analysisWaveHeight = Math.Clamp(height, 70, 2000);
        if (IsInitialized && AnalysisWaveRow != null)
            AnalysisWaveRow.Height = new GridLength(_analysisWaveHeight);
    }

    private void AnalysisSplitter_DragCompleted(
        object sender, System.Windows.Controls.Primitives.DragCompletedEventArgs e)
    {
        if (AnalysisWaveRow == null) return;
        _analysisWaveHeight = Math.Clamp(AnalysisWaveRow.ActualHeight, 70, 2000);
        SaveSettings();
    }

    private void AnalysisHost_SizeChanged(object sender, SizeChangedEventArgs e)
    {
        UpdateAnalysisCursors();
        UpdateAnalysisFrequencyScale();
    }

    private async Task LoadAnalysisFileAsync(string path)
    {
        var generation = ++_analysisGeneration;
        IqCloseActive();
        try
        {
            StopAnalysisPlayback(resetCursor: true);
            AnalysisInfo.Text = "читання файлу…";
            var fftSize = SelectedFftSize();
            var (samples, sampleRate, channels, peakDb, rmsDb) = await Task.Run(() =>
            {
                var mono = ReadWavMono(path, out var sr, out var ch);
                double peak = 0;
                double sumSq = 0;
                foreach (var s in mono)
                {
                    var v = Math.Abs(s / 32768.0);
                    if (v > peak) peak = v;
                    sumSq += v * v;
                }
                var peakDb = 20.0 * Math.Log10(peak + 1e-9);
                var rmsDb = 20.0 * Math.Log10(Math.Sqrt(sumSq / Math.Max(1, mono.Length)) + 1e-9);
                return (mono, sr, ch, peakDb, rmsDb);
            });

            if (generation != _analysisGeneration) return;

            _analysisPath = path;
            _analysisSamples = samples;
            _analysisSampleRate = sampleRate;
            _analysisChannels = channels;
            _analysisDuration = samples.Length / (double)Math.Max(1, sampleRate);
            _analysisPosSeconds = 0;
            _analysisViewStart = 0;
            _analysisPeakDb = peakDb;
            _analysisRmsDb = rmsDb;

            await RenderAnalysisBuffersAsync();
            if (generation != _analysisGeneration) return;
            UpdateAnalysisInfoText();
            AnalysisPeak.Text = string.Format(CultureInfo.InvariantCulture, "смуга 0…{0:0.#} кГц", sampleRate / 2000.0);
            UpdateAnalysisCursors();
            SetStatus("Завантажено: " + Path.GetFileName(path));
        }
        catch (Exception ex)
        {
            AnalysisInfo.Text = "Не вдалося прочитати WAV: " + ex.Message;
            SetStatus("Аналіз: " + ex.Message);
        }
    }

    private async Task RenderAnalysisBuffersAsync()
    {
        var samples = _analysisSamples;
        if (samples == null) return;
        var generation = _analysisGeneration;
        var fftSize = SelectedFftSize();
        var (start, end) = AnalysisSampleRange(samples);
        var lut = (byte[])_analysisDisplayLut.Clone();
        var waveBuf = await Task.Run(() => BuildWaveBuffer(samples, WaveWidth, WaveHeight, start, end));
        if (generation != _analysisGeneration || !ReferenceEquals(samples, _analysisSamples)) return;
        if (_waveBitmap != null)
            _waveBitmap.WritePixels(new Int32Rect(0, 0, WaveWidth, WaveHeight), waveBuf, WaveWidth * 4, 0);

        var specBuf = await Task.Run(() =>
            BuildSpectrogramBuffer(samples, fftSize, AnalysisSpecWidth, AnalysisSpecHeight, start, end, lut));
        if (generation != _analysisGeneration || !ReferenceEquals(samples, _analysisSamples)) return;
        if (_analysisSpecBitmap != null)
            _analysisSpecBitmap.WritePixels(new Int32Rect(0, 0, AnalysisSpecWidth, AnalysisSpecHeight), specBuf, AnalysisSpecWidth * 4, 0);
        UpdateAnalysisInfoText();
    }

    private void UpdateAnalysisInfoText()
    {
        if (_iqInfo != null)
        {
            UpdateIqInfoText();
            return;
        }
        if (_analysisPath == null) return;
        var fftSize = SelectedFftSize();
        var channels = _analysisChannels == 1 ? "моно" : $"{_analysisChannels} кан.";
        var zoomText = _analysisZoom > 1.001
            ? string.Format(CultureInfo.InvariantCulture, " · зум ×{0:0.##} ({1:0.0}–{2:0.0} с)",
                _analysisZoom, _analysisViewStart,
                Math.Min(_analysisDuration, _analysisViewStart + AnalysisViewDuration))
            : "";
        AnalysisInfo.Text = string.Format(CultureInfo.InvariantCulture,
            "{0} · {1} Гц · {2:0.0} с · {3} · FFT {4} · пік {5:0.0} dBFS · RMS {6:0.0} dBFS{7}",
            Path.GetFileName(_analysisPath), _analysisSampleRate, _analysisDuration,
            channels, fftSize, _analysisPeakDb, _analysisRmsDb, zoomText);
    }

    private static short[] ReadWavMono(string path, out int sampleRate, out int channels)
    {
        using var reader = new WaveFileReader(path);
        var format = reader.WaveFormat;
        sampleRate = format.SampleRate;
        channels = Math.Max(1, format.Channels);
        if (format.Encoding != WaveFormatEncoding.Pcm || format.BitsPerSample != 16)
        {
            throw new InvalidOperationException(
                $"підтримуються лише WAV PCM 16 біт (тут {format.Encoding}, {format.BitsPerSample} біт)");
        }

        var bytes = new byte[reader.Length];
        var total = 0;
        while (total < bytes.Length)
        {
            var n = reader.Read(bytes, total, bytes.Length - total);
            if (n <= 0) break;
            total += n;
        }

        var frames = total / (2 * channels);
        var mono = new short[frames];
        for (var i = 0; i < frames; i++)
        {
            var sum = 0;
            for (var c = 0; c < channels; c++)
            {
                var o = (i * channels + c) * 2;
                sum += (short)(bytes[o] | (bytes[o + 1] << 8));
            }
            mono[i] = (short)(sum / channels);
        }
        return mono;
    }

    private static byte[] BuildWaveBuffer(short[] samples, int width, int height,
        int startSample = 0, int endSample = -1)
    {
        var buffer = new byte[width * height * 4];
        FillBackground(buffer, width, height, 13, 20, 28);
        DrawHLine(buffer, width, height, height / 2, 32, 45, 60);
        var n = samples.Length;
        if (n == 0) return buffer;
        if (endSample < 0 || endSample > n) endSample = n;
        if (startSample < 0) startSample = 0;
        if (startSample >= endSample) startSample = Math.Max(0, endSample - 1);
        var span = Math.Max(1, endSample - startSample);

        var half = height / 2.0 - 2;
        for (var x = 0; x < width; x++)
        {
            var start = startSample + (int)((long)x * span / width);
            var end = startSample + (int)((long)(x + 1) * span / width);
            if (end <= start) end = Math.Min(endSample, start + 1);
            if (start >= end) continue;
            short min = short.MaxValue, max = short.MinValue;
            for (var i = start; i < end; i++)
            {
                var s = samples[i];
                if (s < min) min = s;
                if (s > max) max = s;
            }
            if (min > max) continue;

            var yTop = (int)Math.Round(height / 2.0 - max / 32768.0 * half);
            var yBot = (int)Math.Round(height / 2.0 - min / 32768.0 * half);
            yTop = Math.Clamp(yTop, 1, height - 2);
            yBot = Math.Clamp(yBot, 1, height - 2);
            if (yBot < yTop) (yTop, yBot) = (yBot, yTop);
            for (var y = yTop; y <= yBot; y++)
                SetPixel(buffer, width, height, x, y, 57, 217, 138);
        }
        return buffer;
    }

    private static byte[] BuildSpectrogramBuffer(short[] samples, int fftSize, int width, int height,
        int startSample = 0, int endSample = -1, byte[]? displayLut = null)
    {
        var buffer = new byte[width * height * 4];
        FillBackground(buffer, width, height, 10, 15, 23);
        var n = samples.Length;
        if (n == 0) return buffer;
        if (endSample < 0 || endSample > n) endSample = n;
        if (startSample < 0) startSample = 0;
        if (startSample >= endSample) startSample = Math.Max(0, endSample - 1);
        var span = Math.Max(1, endSample - startSample);

        // fftSize must be a power of two
        if ((fftSize & (fftSize - 1)) != 0) fftSize = 1024;

        var hop = Math.Max(1, span / width);
        var window = new double[fftSize];
        double cg = 0;
        for (var i = 0; i < fftSize; i++)
        {
            window[i] = 0.5 - 0.5 * Math.Cos(2.0 * Math.PI * i / (fftSize - 1));
            cg += window[i];
        }
        cg = Math.Max(1.0, cg);

        var re = new double[fftSize];
        var im = new double[fftSize];
        var halfBins = fftSize / 2;
        const double loDb = -95.0;
        const double hiDb = -5.0;
        const double dbRange = hiDb - loDb;

        // frequency limits (fraction of the Nyquist bin) for each display row
        var rowLo = new int[height];
        var rowHi = new int[height];
        for (var y = 0; y < height; y++)
        {
            var fHigh = (height - y) / (double)height * halfBins;
            var fLow = (height - y - 1) / (double)height * halfBins;
            var k0 = (int)Math.Floor(fLow);
            var k1 = (int)Math.Ceiling(fHigh) - 1;
            if (k1 < k0) k1 = k0;
            rowLo[y] = Math.Clamp(k0, 0, halfBins - 1);
            rowHi[y] = Math.Clamp(k1, 0, halfBins - 1);
        }

        for (var x = 0; x < width; x++)
        {
            var start = startSample + x * hop - fftSize / 2;
            Array.Clear(re, 0, fftSize);
            Array.Clear(im, 0, fftSize);
            for (var i = 0; i < fftSize; i++)
            {
                var idx = start + i;
                if (idx >= 0 && idx < n) re[i] = samples[idx] / 32768.0 * window[i];
            }
            Fft.Transform(re, im);

            for (var y = 0; y < height; y++)
            {
                double maxMag = 0;
                for (var k = rowLo[y]; k <= rowHi[y]; k++)
                {
                    var mag = Math.Sqrt(re[k] * re[k] + im[k] * im[k]);
                    if (mag > maxMag) maxMag = mag;
                }
                var amp = 2.0 * maxMag / cg;
                var db = 20.0 * Math.Log10(amp + 1e-12);
                var sv = (int)Math.Round((db - loDb) / dbRange * 255.0);
                sv = Math.Clamp(sv, 0, 255);
                var v = displayLut != null ? displayLut[sv] : sv;
                var o = (y * width + x) * 4;
                buffer[o] = SpectrumPalette.B[v];
                buffer[o + 1] = SpectrumPalette.G[v];
                buffer[o + 2] = SpectrumPalette.R[v];
                buffer[o + 3] = 255;
            }
        }
        return buffer;
    }

    /* -------------------------------------------------------------- playback */

    private void AnalysisPlay_Click(object sender, RoutedEventArgs e)
    {
        if (_iqInfo != null)
        {
            IqPlayToggle();
            return;
        }
        if (_analysisPath == null || _analysisSamples == null)
        {
            SetStatus("Спочатку відкрийте WAV-файл");
            return;
        }
        if (_analysisOut is { PlaybackState: PlaybackState.Playing })
        {
            StopAnalysisPlayback(resetCursor: false);
            return;
        }
        try
        {
            StopAnalysisPlayback(resetCursor: false);
            _analysisReader = new WaveFileReader(_analysisPath);
            var total = _analysisReader.TotalTime.TotalSeconds;
            if (_analysisPosSeconds >= total - 0.05) _analysisPosSeconds = 0;
            _analysisReader.CurrentTime = TimeSpan.FromSeconds(Math.Clamp(_analysisPosSeconds, 0, Math.Max(0, total)));
            _analysisOut = new WaveOutEvent { Volume = (float)Math.Clamp(_analysisVolume, 0.0, 1.0) };
            _analysisOut.PlaybackStopped += OnAnalysisPlaybackStopped;
            _analysisOut.Init(_analysisReader);
            _analysisOut.Play();
            AnalysisPlayBtn.Content = "⏸  Пауза";
            _analysisTimer.Start();
        }
        catch (Exception ex)
        {
            StopAnalysisPlayback(resetCursor: false);
            SetStatus("Відтворення: " + ex.Message);
        }
    }

    private void AnalysisStop_Click(object sender, RoutedEventArgs e)
    {
        if (_iqInfo != null)
        {
            StopIqPlayback(keepPosition: false);
            UpdateAnalysisCursors();
            _ = RequestIqSpectrumAsync(0.0, appendRow: false);
            return;
        }
        StopAnalysisPlayback(resetCursor: true);
    }

    private void OnAnalysisPlaybackStopped(object? sender, StoppedEventArgs e)
    {
        Dispatcher.BeginInvoke(new Action(() =>
        {
            if (!ReferenceEquals(sender, _analysisOut)) return;
            _analysisPosSeconds = _analysisDuration;
            StopAnalysisPlayback(resetCursor: false);
        }));
    }

    private void StopAnalysisPlayback(bool resetCursor)
    {
        _analysisTimer.Stop();
        var output = _analysisOut;
        _analysisOut = null;
        if (output != null)
        {
            output.PlaybackStopped -= OnAnalysisPlaybackStopped;
            try { output.Stop(); } catch { /* already stopped */ }
            try { output.Dispose(); } catch { /* ignore */ }
        }
        _analysisReader?.Dispose();
        _analysisReader = null;
        if (resetCursor) _analysisPosSeconds = 0;
        AnalysisPlayBtn.Content = "▶  Відтворити";
        UpdateAnalysisCursors();
    }

    private void OnAnalysisTimer()
    {
        if (_iqInfo != null)
        {
            OnIqTimer();
            return;
        }
        if (_analysisReader != null && _analysisOut is { PlaybackState: PlaybackState.Playing })
        {
            _analysisPosSeconds = _analysisReader.CurrentTime.TotalSeconds;
            EnsureAnalysisPositionVisible();
            UpdateAnalysisCursors();
        }
    }

    private void Analysis_MouseDown(object sender, MouseButtonEventArgs e)
    {
        if (_iqInfo != null)
        {
            if (sender is FrameworkElement iqElement)
            {
                if (ReferenceEquals(sender, SpecImage) && iqElement.ActualHeight > 0)
                {
                    var yFrac = Math.Clamp(e.GetPosition(iqElement).Y / iqElement.ActualHeight, 0.0, 1.0);
                    IqSeekTo(yFrac * _iqInfo.DurationS);
                }
                IqPointerAt(iqElement, e.GetPosition(iqElement).X);
            }
            return;
        }
        if (_analysisSamples == null || sender is not FrameworkElement element || element.ActualWidth <= 0)
            return;
        var fraction = Math.Clamp(e.GetPosition(element).X / element.ActualWidth, 0, 1);
        _analysisPosSeconds = Math.Clamp(
            _analysisViewStart + fraction * AnalysisViewDuration, 0.0, _analysisDuration);
        if (_analysisReader != null && _analysisOut is { PlaybackState: PlaybackState.Playing })
        {
            try { _analysisReader.CurrentTime = TimeSpan.FromSeconds(_analysisPosSeconds); }
            catch { /* ignore */ }
        }
        UpdateAnalysisCursors();
    }

    private void UpdateAnalysisCursors()
    {
        if (_iqInfo != null)
        {
            UpdateIqOverlays();
            return;
        }
        if (!IsLoaded && _analysisSamples == null) return;
        if (_analysisSamples == null || _analysisDuration <= 0)
        {
            WaveCursor.Visibility = Visibility.Collapsed;
            SpecCursor.Visibility = Visibility.Collapsed;
            return;
        }

        var viewDuration = AnalysisViewDuration;
        var fraction = viewDuration > 0
            ? (_analysisPosSeconds - _analysisViewStart) / viewDuration
            : -1;
        if (fraction < 0 || fraction > 1)
        {
            WaveCursor.Visibility = Visibility.Collapsed;
            SpecCursor.Visibility = Visibility.Collapsed;
        }
        else
        {
            PlaceCursor(WaveCursor, AnalysisWaveHost, fraction);
            PlaceCursor(SpecCursor, AnalysisSpectrogramHost, fraction);
        }
        AnalysisTime.Text = $"{FormatTime(_analysisPosSeconds)} / {FormatTime(_analysisDuration)}";
    }

    private static void PlaceCursor(System.Windows.Shapes.Line line, FrameworkElement host, double fraction)
    {
        var w = host.ActualWidth;
        var h = host.ActualHeight;
        if (w <= 0 || h <= 0)
        {
            line.Visibility = Visibility.Collapsed;
            return;
        }
        var x = fraction * w;
        line.Visibility = Visibility.Visible;
        line.X1 = x;
        line.X2 = x;
        line.Y1 = 0;
        line.Y2 = h;
    }

    private static string FormatTime(double seconds)
    {
        if (seconds < 0) seconds = 0;
        var ts = TimeSpan.FromSeconds(seconds);
        return $"{(int)ts.TotalMinutes}:{ts.Seconds:00}.{ts.Milliseconds / 100}";
    }

    private void CleanupAnalysis()
    {
        _analysisGeneration++;
        StopAnalysisPlayback(resetCursor: true);
        IqCleanup();
    }
}
