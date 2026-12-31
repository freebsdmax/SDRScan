// SPDX-License-Identifier: GPL-3.0-or-later
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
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
    private RawSourceWaveStream? _analysisStream;
    private MemoryStream? _analysisMemory;
    private readonly DispatcherTimer _analysisTimer = new() { Interval = TimeSpan.FromMilliseconds(33) };
    private int _analysisFps = 30;
    private static readonly string[] AnalysisFpsChoices = { "5", "10", "15", "20", "25", "30" };
    private bool _syncingAnalysisFps;
    private bool _analysisComboBusy;

    // playback filters (copies in memory only; the source file is never written)
    private AudioFilterSettings _audioFilter = new();
    private double[]? _capturedNoiseProfile;
    private string _noiseProfileLabel = "авто (тихі кадри)";
    private short[]? _analysisFilteredPcm;
    private byte[]? _analysisFilteredBytes;
    private FilterMetrics? _analysisFilterMetrics;
    private double[]? _analysisSpectrumBefore;
    private double[]? _analysisSpectrumAfter;
    private WriteableBitmap? _filterSpecBitmap;
    private Slider[] _eqSliders = Array.Empty<Slider>();
    private TextBlock[] _eqValueTexts = Array.Empty<TextBlock>();
    private DispatcherTimer? _filterDebounceTimer;
    private bool _analysisFilterSyncing;
    private int _analysisFilterGeneration;
    private double _analysisSelectionAnchor = double.NaN;
    private double _analysisSelectionStart = double.NaN;
    private double _analysisSelectionEnd = double.NaN;
    private bool _analysisSelectionDragging;
    private bool _analysisLoop;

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
        if (AnalysisFpsBox != null)
        {
            AnalysisFpsBox.ItemsSource = AnalysisFpsChoices;
        }
        SyncAnalysisFpsBox();
        ApplyAnalysisFps();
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
        InitFilterControls();
        SyncIqWfControls();
        _analysisReady = true;
        ApplyFilterSettingsToControls();
        UpdateFilterLabels();
        UpdateAnalysisLoopButton();
        ApplyAnalysisSettings(_analysisZoom, _analysisContrast, _analysisOffset, _analysisVolume, 512);
        Loaded += (_, _) => UpdateAnalysisCursors();
    }

    private void UpdateAnalysisLoopButton()
    {
        if (AnalysisLoopBtn == null) return;
        AnalysisLoopBtn.Content = _analysisLoop ? "🔁  По колу ✓" : "🔁  По колу";
    }

    private void AnalysisLoop_Click(object sender, RoutedEventArgs e)
    {
        _analysisLoop = !_analysisLoop;
        UpdateAnalysisLoopButton();
        SaveSettings();
        SetStatus(_analysisLoop ? "Повторення по колу: увімкнено" : "Повторення по колу: вимкнено");
    }

    private void InitFilterControls()
    {
        _filterSpecBitmap = new WriteableBitmap(1024, 96, 96, 96, PixelFormats.Bgra32, null);
        AnalysisFilterSpecImage.Source = _filterSpecBitmap;
        var labels = new string[AudioFilter.Presets.Length];
        for (var i = 0; i < labels.Length; i++) labels[i] = AudioFilter.Presets[i].Label;
        AnalysisPresetBox.ItemsSource = labels;
        AnalysisPresetBox.SelectedIndex = 0;

        _eqSliders = new Slider[AudioFilterSettings.EqBands];
        _eqValueTexts = new TextBlock[AudioFilterSettings.EqBands];
        AnalysisEqPanel.Children.Clear();
        for (var i = 0; i < AudioFilterSettings.EqBands; i++)
        {
            var row = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                Margin = new Thickness(0, 0, 0, 0),
                VerticalAlignment = VerticalAlignment.Center,
            };
            row.Children.Add(new TextBlock
            {
                Text = AudioFilter.EqLabels[i],
                Width = 30,
                FontSize = 10,
                Foreground = Muted,
                VerticalAlignment = VerticalAlignment.Center,
            });
            var slider = new Slider
            {
                Width = 150,
                Minimum = -12,
                Maximum = 12,
                Value = 0,
                SmallChange = 1,
                LargeChange = 3,
                Style = (Style)FindResource("DarkSlider"),
                Tag = i,
                VerticalAlignment = VerticalAlignment.Center,
            };
            slider.ValueChanged += AnalysisEqSlider_Changed;
            slider.PreviewMouseLeftButtonUp += AnalysisFilterSlider_MouseUp;
            var valueText = new TextBlock
            {
                Width = 38,
                FontSize = 10,
                Foreground = AccentBrush,
                TextAlignment = TextAlignment.Right,
                VerticalAlignment = VerticalAlignment.Center,
                Text = "+0",
            };
            row.Children.Add(slider);
            row.Children.Add(valueText);
            AnalysisEqPanel.Children.Add(row);
            _eqSliders[i] = slider;
            _eqValueTexts[i] = valueText;
        }

        _filterDebounceTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(140) };
        _filterDebounceTimer.Tick += async (_, _) =>
        {
            _filterDebounceTimer?.Stop();
            await ApplyScheduledFilterChangeAsync();
        };
    }

    private static readonly Brush AccentBrush = new SolidColorBrush(Color.FromRgb(0x39, 0xD9, 0x8A));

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
            ClearAnalysisSelection();
            _filterDebounceTimer?.Stop();
            AnalysisInfo.Text = "читання файлу…";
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
            _analysisFilteredPcm = null;
            _analysisFilteredBytes = null;
            _analysisFilterMetrics = null;
            _analysisSpectrumBefore = null;
            _analysisSpectrumAfter = null;
            AnalysisExportBtn.IsEnabled = true;
            AnalysisFilterSpecInfo.Text = string.Format(CultureInfo.InvariantCulture,
                "0 … {0:0.#} кГц", sampleRate / 2000.0);

            await RebuildFilteredAsync();
            if (generation != _analysisGeneration) return;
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

    private short[]? DisplayAnalysisSamples()
    {
        if (_analysisSamples == null) return null;
        if (!_audioFilter.Bypass && _analysisFilteredPcm != null) return _analysisFilteredPcm;
        return _analysisSamples;
    }

    private async Task RenderAnalysisBuffersAsync()
    {
        var original = _analysisSamples;
        if (original == null) return;
        var samples = DisplayAnalysisSamples();
        if (samples == null) return;
        var generation = _analysisGeneration;
        var fftSize = SelectedFftSize();
        var (start, end) = AnalysisSampleRange(samples);
        var lut = (byte[])_analysisDisplayLut.Clone();
        var waveBuf = await Task.Run(() => BuildWaveBuffer(samples, WaveWidth, WaveHeight, start, end));
        if (generation != _analysisGeneration || !ReferenceEquals(original, _analysisSamples)
            || !ReferenceEquals(samples, DisplayAnalysisSamples())) return;
        if (_waveBitmap != null)
            _waveBitmap.WritePixels(new Int32Rect(0, 0, WaveWidth, WaveHeight), waveBuf, WaveWidth * 4, 0);

        var specBuf = await Task.Run(() =>
            BuildSpectrogramBuffer(samples, fftSize, AnalysisSpecWidth, AnalysisSpecHeight, start, end, lut));
        if (generation != _analysisGeneration || !ReferenceEquals(original, _analysisSamples)
            || !ReferenceEquals(samples, DisplayAnalysisSamples())) return;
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
        var filterText = _audioFilter.Bypass ? " · фільтри: обхід" : " · фільтри: увімкнено";
        AnalysisInfo.Text = string.Format(CultureInfo.InvariantCulture,
            "{0} · {1} Гц · {2:0.0} с · {3} · FFT {4} · пік {5:0.0} dBFS · RMS {6:0.0} dBFS{7}{8}",
            Path.GetFileName(_analysisPath), _analysisSampleRate, _analysisDuration,
            channels, fftSize, _analysisPeakDb, _analysisRmsDb, zoomText, filterText);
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
            SyncAnalysisPosition();
            StopAnalysisPlayback(resetCursor: false);
            return;
        }
        StartAnalysisPlaybackAtCurrent();
    }

    private void StartAnalysisPlaybackAtCurrent()
    {
        if (_analysisSamples == null) return;
        try
        {
            StopAnalysisPlayback(resetCursor: false);
            var pcm = _analysisFilteredPcm ?? _analysisSamples;
            var bytes = ReferenceEquals(pcm, _analysisFilteredPcm) && _analysisFilteredBytes != null
                ? _analysisFilteredBytes
                : PcmToBytes(_analysisSamples);
            if (_analysisPosSeconds >= _analysisDuration - 0.03) _analysisPosSeconds = 0;
            var startSample = (int)Math.Clamp(
                (long)Math.Round(Math.Clamp(_analysisPosSeconds, 0.0, _analysisDuration) * _analysisSampleRate),
                0, Math.Max(0, pcm.Length));
            _analysisMemory = new MemoryStream(bytes, writable: false);
            _analysisMemory.Position = Math.Min(_analysisMemory.Length, (long)startSample * 2);
            _analysisStream = new RawSourceWaveStream(_analysisMemory, new WaveFormat(_analysisSampleRate, 16, 1));
            _analysisOut = new WaveOutEvent { Volume = (float)Math.Clamp(_analysisVolume, 0.0, 1.0) };
            _analysisOut.PlaybackStopped += OnAnalysisPlaybackStopped;
            _analysisOut.Init(_analysisStream);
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

    private void SyncAnalysisPosition()
    {
        if (_analysisMemory != null)
            _analysisPosSeconds = Math.Clamp(
                _analysisMemory.Position / 2.0 / Math.Max(1, _analysisSampleRate), 0.0, _analysisDuration);
    }

    private static byte[] PcmToBytes(short[] pcm)
    {
        var bytes = new byte[pcm.Length * 2];
        Buffer.BlockCopy(pcm, 0, bytes, 0, bytes.Length);
        return bytes;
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
            if (_analysisLoop && _analysisSamples != null)
            {
                _analysisPosSeconds = 0;
                StartAnalysisPlaybackAtCurrent();
                return;
            }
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
        _analysisStream?.Dispose();
        _analysisStream = null;
        _analysisMemory?.Dispose();
        _analysisMemory = null;
        if (resetCursor) _analysisPosSeconds = 0;
        AnalysisPlayBtn.Content = "▶  Відтворити";
        UpdateAnalysisCursors();
    }

    private void SyncAnalysisFpsBox()
    {
        if (AnalysisFpsBox == null) return;
        var label = Math.Clamp(_analysisFps, 5, 30).ToString(System.Globalization.CultureInfo.InvariantCulture);
        if (!AnalysisFpsBox.Items.Contains(label)) return;
        _syncingAnalysisFps = true;
        try
        {
            AnalysisFpsBox.SelectedItem = label;
        }
        finally
        {
            _syncingAnalysisFps = false;
        }
    }

    private void ApplyAnalysisFps()
    {
        _analysisFps = Math.Clamp(_analysisFps, 5, 30);
        if (_analysisTimer != null)
            _analysisTimer.Interval = TimeSpan.FromMilliseconds(Math.Max(10.0, 1000.0 / _analysisFps));
    }

    private void AnalysisFps_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_analysisReady || _syncingAnalysisFps) return;
        if (AnalysisFpsBox?.SelectedItem is not string text || !int.TryParse(text, out var fps)) return;
        fps = Math.Clamp(fps, 5, 30);
        if (fps == _analysisFps) return;
        _analysisFps = fps;
        ApplyAnalysisFps();
        _iqLastPollUtc = DateTime.MinValue;
        SaveSettings();
    }

    private void OnAnalysisTimer()
    {
        if (_iqInfo != null)
        {
            OnIqTimer();
            return;
        }
        if (_analysisMemory != null && _analysisOut is { PlaybackState: PlaybackState.Playing })
        {
            SyncAnalysisPosition();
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
        var time = Math.Clamp(_analysisViewStart + fraction * AnalysisViewDuration, 0.0, _analysisDuration);
        _analysisPosSeconds = time;
        _analysisSelectionAnchor = time;
        _analysisSelectionDragging = true;
        _analysisSelectionStart = double.NaN;
        _analysisSelectionEnd = double.NaN;
        if (_analysisMemory != null && _analysisOut is { PlaybackState: PlaybackState.Playing })
        {
            try
            {
                _analysisMemory.Position = Math.Min(_analysisMemory.Length,
                    (long)Math.Round(time * _analysisSampleRate) * 2);
            }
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
            WaveSelection.Visibility = Visibility.Collapsed;
            SpecSelection.Visibility = Visibility.Collapsed;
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
        UpdateAnalysisSelectionOverlay();
        AnalysisTime.Text = $"{FormatTime(_analysisPosSeconds)} / {FormatTime(_analysisDuration)}";
    }

    private void UpdateAnalysisSelectionOverlay()
    {
        var hasSelection = AnalysisViewDuration > 0 && !double.IsNaN(_analysisSelectionStart)
            && !double.IsNaN(_analysisSelectionEnd) && _analysisSelectionEnd - _analysisSelectionStart >= 0.01;
        if (!hasSelection)
        {
            WaveSelection.Visibility = Visibility.Collapsed;
            SpecSelection.Visibility = Visibility.Collapsed;
            return;
        }
        var viewValue = AnalysisViewDuration;
        var f0 = (_analysisSelectionStart - _analysisViewStart) / viewValue;
        var f1 = (_analysisSelectionEnd - _analysisViewStart) / viewValue;
        f0 = Math.Clamp(f0, 0.0, 1.0);
        f1 = Math.Clamp(f1, 0.0, 1.0);
        if (f1 - f0 < 0.0005)
        {
            WaveSelection.Visibility = Visibility.Collapsed;
            SpecSelection.Visibility = Visibility.Collapsed;
            return;
        }
        PlaceSelection(WaveSelection, AnalysisWaveHost, f0, f1);
        PlaceSelection(SpecSelection, AnalysisSpectrogramHost, f0, f1);
    }

    private static void PlaceSelection(System.Windows.Shapes.Rectangle rect, FrameworkElement host,
        double f0, double f1)
    {
        var w = host.ActualWidth;
        var h = host.ActualHeight;
        if (w <= 0 || h <= 0)
        {
            rect.Visibility = Visibility.Collapsed;
            return;
        }
        Canvas.SetLeft(rect, f0 * w);
        Canvas.SetTop(rect, 0);
        rect.Width = Math.Max(1.0, (f1 - f0) * w);
        rect.Height = h;
        rect.Visibility = Visibility.Visible;
    }

    private void ClearAnalysisSelection()
    {
        _analysisSelectionStart = double.NaN;
        _analysisSelectionEnd = double.NaN;
        _analysisSelectionAnchor = double.NaN;
        _analysisSelectionDragging = false;
        UpdateAnalysisSelectionText();
        UpdateAnalysisSelectionOverlay();
    }

    private void UpdateAnalysisSelectionText()
    {
        if (AnalysisSelectionText == null) return;
        if (!double.IsNaN(_analysisSelectionStart) && !double.IsNaN(_analysisSelectionEnd)
            && _analysisSelectionEnd - _analysisSelectionStart >= 0.01)
            AnalysisSelectionText.Text = string.Format(CultureInfo.InvariantCulture,
                "Виділено {0:0.00}–{1:0.00} с — можна «Запам’ятати шум»",
                _analysisSelectionStart, _analysisSelectionEnd);
        else
            AnalysisSelectionText.Text = "Виділіть мишею фрагмент шуму на графіку";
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

    /* ------------------------------------------------------ playback filters */

    private static string FormatFilterNumber(double value) =>
        value.ToString("0.###", CultureInfo.InvariantCulture);

    private static double ParseFilterNumber(string? text, double fallback)
    {
        if (string.IsNullOrWhiteSpace(text)) return fallback;
        var normalized = text.Trim().Replace(',', '.');
        return double.TryParse(normalized, NumberStyles.Float, CultureInfo.InvariantCulture, out var value)
            && double.IsFinite(value)
            ? value
            : fallback;
    }

    private string SelectedPresetKey()
    {
        var index = AnalysisPresetBox?.SelectedIndex ?? 0;
        if (index < 0 || index >= AudioFilter.PresetKeys.Length) return "wide";
        return AudioFilter.PresetKeys[index];
    }

    private void ApplyFilterSettingsToControls()
    {
        if (AnalysisBypassCheck == null) return;
        _audioFilter = _audioFilter.Sanitized();
        var s = _audioFilter;
        _analysisFilterSyncing = true;
        try
        {
            AnalysisBypassCheck.IsChecked = s.Bypass;
            var presetIndex = Array.IndexOf(AudioFilter.PresetKeys, s.Preset);
            AnalysisPresetBox.SelectedIndex = presetIndex >= 0 ? presetIndex : 0;
            AnalysisHpBox.Text = FormatFilterNumber(s.HighpassHz);
            AnalysisLpBox.Text = FormatFilterNumber(s.LowpassHz);
            AnalysisNotch50Check.IsChecked = s.Notch50;
            AnalysisNotch60Check.IsChecked = s.Notch60;
            AnalysisDeclickCheck.IsChecked = s.Declick;
            AnalysisToneNotchCheck.IsChecked = s.ToneNotch;
            AnalysisToneHzBox.Text = FormatFilterNumber(s.ToneNotchHz);
            AnalysisToneQBox.Text = FormatFilterNumber(s.ToneNotchQ);
            AnalysisDenoiseCheck.IsChecked = s.Denoise;
            AnalysisDenoiseStrengthSlider.Value = s.DenoiseStrength;
            AnalysisAgcCheck.IsChecked = s.Agc;
            AnalysisAgcTargetBox.Text = FormatFilterNumber(s.AgcTargetDb);
            AnalysisNormalizeCheck.IsChecked = s.Normalize;
            for (var i = 0; i < _eqSliders.Length && i < s.Eq.Length; i++)
            {
                _eqSliders[i].Value = s.Eq[i];
                UpdateEqValueLabel(i, s.Eq[i]);
            }
        }
        finally
        {
            _analysisFilterSyncing = false;
        }
        UpdateDenoiseStrengthText();
        UpdateNoiseProfileLabel();
    }

    private void UpdateEqValueLabel(int index, double value)
    {
        if (index < 0 || index >= _eqValueTexts.Length || _eqValueTexts[index] == null) return;
        _eqValueTexts[index].Text = value.ToString("+0.#;-0.#;0", CultureInfo.InvariantCulture);
    }

    private void UpdateDenoiseStrengthText()
    {
        if (AnalysisDenoiseStrengthText == null) return;
        var s = Math.Clamp(AnalysisDenoiseStrengthSlider?.Value ?? _audioFilter.DenoiseStrength, 0.0, 1.0);
        var label = s < 0.34 ? "м’яко" : s < 0.67 ? "середньо" : "сильно";
        AnalysisDenoiseStrengthText.Text = string.Format(CultureInfo.InvariantCulture,
            "сила: {0} ({1:0}%)", label, Math.Round(s * 100.0));
    }

    private void UpdateNoiseProfileLabel()
    {
        if (AnalysisNoiseProfileText != null)
            AnalysisNoiseProfileText.Text = "профіль шуму: " + _noiseProfileLabel;
    }

    private void ReadFilterSettingsFromControls(string? presetOverride = null, bool bandEdited = false)
    {
        var current = _audioFilter;
        var key = presetOverride ?? SelectedPresetKey();
        var hp = ParseFilterNumber(AnalysisHpBox.Text, current.HighpassHz);
        var lp = ParseFilterNumber(AnalysisLpBox.Text, current.LowpassHz);
        if (presetOverride == null && bandEdited && key != "custom"
            && AudioFilter.TryPresetBand(key, out var presetHp, out var presetLp)
            && (Math.Abs(hp - presetHp) > 0.01 || Math.Abs(lp - presetLp) > 0.01))
            key = "custom";
        var eq = new double[AudioFilterSettings.EqBands];
        for (var i = 0; i < _eqSliders.Length && i < eq.Length; i++) eq[i] = _eqSliders[i].Value;
        _audioFilter = new AudioFilterSettings
        {
            Bypass = AnalysisBypassCheck.IsChecked == true,
            Preset = key,
            HighpassHz = hp,
            LowpassHz = lp,
            Notch50 = AnalysisNotch50Check.IsChecked == true,
            Notch60 = AnalysisNotch60Check.IsChecked == true,
            Declick = AnalysisDeclickCheck.IsChecked == true,
            ToneNotch = AnalysisToneNotchCheck.IsChecked == true,
            ToneNotchHz = ParseFilterNumber(AnalysisToneHzBox.Text, current.ToneNotchHz),
            ToneNotchQ = ParseFilterNumber(AnalysisToneQBox.Text, current.ToneNotchQ),
            Denoise = AnalysisDenoiseCheck.IsChecked == true,
            DenoiseStrength = AnalysisDenoiseStrengthSlider.Value,
            Agc = AnalysisAgcCheck.IsChecked == true,
            AgcTargetDb = ParseFilterNumber(AnalysisAgcTargetBox.Text, current.AgcTargetDb),
            Normalize = AnalysisNormalizeCheck.IsChecked == true,
            Eq = eq,
        }.Sanitized();

        _analysisFilterSyncing = true;
        try
        {
            var presetIndex = Array.IndexOf(AudioFilter.PresetKeys, _audioFilter.Preset);
            AnalysisPresetBox.SelectedIndex = presetIndex >= 0 ? presetIndex : 0;
            AnalysisHpBox.Text = FormatFilterNumber(_audioFilter.HighpassHz);
            AnalysisLpBox.Text = FormatFilterNumber(_audioFilter.LowpassHz);
            AnalysisToneHzBox.Text = FormatFilterNumber(_audioFilter.ToneNotchHz);
            AnalysisToneQBox.Text = FormatFilterNumber(_audioFilter.ToneNotchQ);
            AnalysisAgcTargetBox.Text = FormatFilterNumber(_audioFilter.AgcTargetDb);
        }
        finally
        {
            _analysisFilterSyncing = false;
        }
        UpdateDenoiseStrengthText();
    }

    private void AnalysisFilter_Changed(object sender, RoutedEventArgs e)
    {
        if (!_analysisReady || _analysisFilterSyncing) return;
        ReadFilterSettingsFromControls();
        ScheduleFilterRebuild();
    }

    private void AnalysisPreset_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_analysisReady || _analysisFilterSyncing) return;
        var key = SelectedPresetKey();
        if (AudioFilter.TryPresetBand(key, out var hp, out var lp))
        {
            _analysisFilterSyncing = true;
            try
            {
                AnalysisHpBox.Text = FormatFilterNumber(hp);
                AnalysisLpBox.Text = FormatFilterNumber(lp);
            }
            finally
            {
                _analysisFilterSyncing = false;
            }
        }
        ReadFilterSettingsFromControls(key);
        ScheduleFilterRebuild();
    }

    private void AnalysisFilterField_LostFocus(object sender, RoutedEventArgs e) =>
        ApplyFilterNumericFields(sender);

    private void AnalysisFilterField_KeyDown(object sender, KeyEventArgs e)
    {
        if (e.Key != Key.Enter) return;
        ApplyFilterNumericFields(sender);
        e.Handled = true;
    }

    private void ApplyFilterNumericFields(object? sender)
    {
        if (!_analysisReady || _analysisFilterSyncing) return;
        var bandField = ReferenceEquals(sender, AnalysisHpBox) || ReferenceEquals(sender, AnalysisLpBox);
        ReadFilterSettingsFromControls(null, bandEdited: bandField);
        ScheduleFilterRebuild();
    }

    private void AnalysisFilterSlider_Changed(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (!_analysisReady || _analysisFilterSyncing) return;
        _audioFilter.DenoiseStrength = Math.Clamp(AnalysisDenoiseStrengthSlider.Value, 0.0, 1.0);
        UpdateDenoiseStrengthText();
        ScheduleFilterRebuild();
    }

    private void AnalysisEqSlider_Changed(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (sender is not Slider slider) return;
        var index = slider.Tag is int i ? i : -1;
        if (index < 0 || index >= AudioFilterSettings.EqBands) return;
        UpdateEqValueLabel(index, slider.Value);
        if (!_analysisReady || _analysisFilterSyncing) return;
        _audioFilter.Eq[index] = slider.Value;
        ScheduleFilterRebuild();
    }

    private void AnalysisFilterSlider_MouseUp(object sender, MouseButtonEventArgs e)
    {
        SaveSettings();
    }

    private void AnalysisEqReset_Click(object sender, RoutedEventArgs e)
    {
        if (_eqSliders.Length == 0) return;
        _analysisFilterSyncing = true;
        try
        {
            for (var i = 0; i < _eqSliders.Length; i++)
            {
                _eqSliders[i].Value = 0;
                UpdateEqValueLabel(i, 0);
            }
        }
        finally
        {
            _analysisFilterSyncing = false;
        }
        _audioFilter.Eq = new double[AudioFilterSettings.EqBands];
        ScheduleFilterRebuild();
    }

    private void AnalysisFilterReset_Click(object sender, RoutedEventArgs e)
    {
        _audioFilter = new AudioFilterSettings().Sanitized();
        _capturedNoiseProfile = null;
        _noiseProfileLabel = "авто (тихі кадри)";
        ApplyFilterSettingsToControls();
        ScheduleFilterRebuild();
    }

    private async void AnalysisNoiseCapture_Click(object sender, RoutedEventArgs e)
    {
        if (_analysisSamples == null)
        {
            SetStatus("Спочатку відкрийте WAV-файл");
            return;
        }
        var samples = _analysisSamples;
        var sr = _analysisSampleRate;
        var generation = _analysisGeneration;
        double? start = null;
        double? end = null;
        if (!double.IsNaN(_analysisSelectionStart) && !double.IsNaN(_analysisSelectionEnd)
            && _analysisSelectionEnd - _analysisSelectionStart >= 0.01)
        {
            start = _analysisSelectionStart;
            end = _analysisSelectionEnd;
        }
        else if (_analysisZoom > 1.001)
        {
            start = _analysisViewStart;
            end = Math.Min(_analysisDuration, _analysisViewStart + AnalysisViewDuration);
        }
        AnalysisNoiseCaptureBtn.IsEnabled = false;
        try
        {
            var profile = await Task.Run(() => AudioFilter.CaptureNoiseProfile(samples, sr, start, end));
            if (generation != _analysisGeneration || !ReferenceEquals(samples, _analysisSamples)) return;
            _capturedNoiseProfile = profile;
            _noiseProfileLabel = start.HasValue
                ? string.Format(CultureInfo.InvariantCulture, "знято {0:0.00}–{1:0.00} с", start.Value, end ?? 0.0)
                : "тихі кадри (авто)";
            UpdateNoiseProfileLabel();
            if (_audioFilter.Denoise) ScheduleFilterRebuild();
            SetStatus(start.HasValue
                ? "Профіль шуму знято з виділеного фрагмента"
                : "Профіль шуму знято з найтемніших кадрів (виділіть фрагмент для точнішого результату)");
        }
        catch (Exception ex)
        {
            SetStatus("Профіль шуму: " + ex.Message);
        }
        finally
        {
            AnalysisNoiseCaptureBtn.IsEnabled = true;
        }
    }

    private void AnalysisNoiseAuto_Click(object sender, RoutedEventArgs e)
    {
        _capturedNoiseProfile = null;
        _noiseProfileLabel = "авто (тихі кадри)";
        UpdateNoiseProfileLabel();
        if (_audioFilter.Denoise) ScheduleFilterRebuild();
    }

    private void ScheduleFilterRebuild()
    {
        if (!_analysisReady) return;
        _filterDebounceTimer?.Stop();
        _filterDebounceTimer?.Start();
        _analysisSaveTimer?.Stop();
        _analysisSaveTimer?.Start();
    }

    private async Task ApplyScheduledFilterChangeAsync()
    {
        if (_analysisSamples == null)
        {
            UpdateFilterLabels();
            SaveSettings();
            return;
        }
        var generation = _analysisGeneration;
        var wasPlaying = _analysisOut is { PlaybackState: PlaybackState.Playing };
        if (wasPlaying)
        {
            SyncAnalysisPosition();
            StopAnalysisPlayback(resetCursor: false);
        }
        await RebuildFilteredAsync();
        SaveSettings();
        if (wasPlaying && generation == _analysisGeneration && _analysisSamples != null
            && _analysisFilteredPcm != null)
            StartAnalysisPlaybackAtCurrent();
    }

    private async Task RebuildFilteredAsync()
    {
        var original = _analysisSamples;
        if (original == null)
        {
            UpdateFilterLabels();
            return;
        }
        var sampleRate = _analysisSampleRate;
        var loadGeneration = _analysisGeneration;
        var filterGeneration = ++_analysisFilterGeneration;
        var settings = _audioFilter.Sanitized();
        var profile = _capturedNoiseProfile;
        var cachedBefore = _analysisSpectrumBefore;
        const int specPoints = 320;
        AnalysisClipIndicator.Text = "обробка фільтрів…";
        try
        {
            var result = await Task.Run(() =>
            {
                var pcm = AudioFilter.ProcessPcm16(original, sampleRate, settings, profile, out var metrics);
                var specBefore = cachedBefore ?? AudioFilter.ComputeAverageSpectrum(original, sampleRate, specPoints);
                var specAfter = settings.Bypass
                    ? specBefore
                    : AudioFilter.ComputeAverageSpectrum(pcm, sampleRate, specPoints);
                return (pcm, metrics, specBefore, specAfter);
            });
            if (loadGeneration != _analysisGeneration || filterGeneration != _analysisFilterGeneration
                || !ReferenceEquals(original, _analysisSamples)) return;
            _analysisFilteredPcm = result.pcm;
            _analysisFilteredBytes = PcmToBytes(result.pcm);
            _analysisFilterMetrics = result.metrics;
            _analysisSpectrumBefore = result.specBefore;
            _analysisSpectrumAfter = result.specAfter;
            DrawFilterSpectrum();
            UpdateFilterLabels();
            UpdateAnalysisInfoText();
            if (_analysisOut is { PlaybackState: PlaybackState.Playing })
            {
                SyncAnalysisPosition();
                StopAnalysisPlayback(resetCursor: false);
                StartAnalysisPlaybackAtCurrent();
            }
            await RenderAnalysisBuffersAsync();
        }
        catch (Exception ex)
        {
            if (loadGeneration == _analysisGeneration)
            {
                UpdateFilterLabels();
                SetStatus("Фільтри: " + ex.Message);
            }
        }
    }

    private void UpdateFilterLabels()
    {
        if (AnalysisFilterInfo == null || AnalysisClipIndicator == null) return;
        if (AnalysisExportBtn != null) AnalysisExportBtn.IsEnabled = _analysisSamples != null;
        if (_analysisSamples == null)
        {
            AnalysisFilterInfo.Text = "Фільтри: відкрийте WAV-файл";
            AnalysisClipIndicator.Text = "";
            return;
        }
        var metrics = _analysisFilterMetrics;
        if (metrics == null)
        {
            AnalysisFilterInfo.Text = "Фільтри: обробка…";
            return;
        }
        if (_audioFilter.Bypass || !metrics.Active)
        {
            AnalysisFilterInfo.Text = string.Format(CultureInfo.InvariantCulture,
                "Обхід: звук без обробки · пік {0:0.0} dBFS · RMS {1:0.0} dBFS · кліп входу: {2}",
                metrics.PeakInDb, metrics.RmsInDb, metrics.ClipIn);
        }
        else
        {
            AnalysisFilterInfo.Text = string.Format(CultureInfo.InvariantCulture,
                "Фільтри увімкнено · пік {0:0.0} dBFS · RMS {1:0.0} dBFS · тріскоту: {2} · лімітер: {3}",
                metrics.PeakOutDb, metrics.RmsOutDb, metrics.Clicks, metrics.Limited);
        }
        var warnings = new List<string>();
        if (metrics.ClipIn > 0) warnings.Add($"⚠ Кліпінг входу: {metrics.ClipIn} семп.");
        if (metrics.Limited > 0) warnings.Add($"⚠ Лімітер: {metrics.Limited} семп.");
        if (metrics.ClippedOut > 0) warnings.Add($"⚠ Кліпінг виходу: {metrics.ClippedOut} семп.");
        if (warnings.Count > 0)
        {
            AnalysisClipIndicator.Text = string.Join("\n", warnings);
            AnalysisClipIndicator.Foreground = metrics.ClippedOut > 0 ? Red : Orange;
        }
        else
        {
            AnalysisClipIndicator.Text = "✓ Перевантаження немає";
            AnalysisClipIndicator.Foreground = Muted;
        }
    }

    private void DrawFilterSpectrum()
    {
        if (_filterSpecBitmap == null || _analysisSpectrumBefore == null || _analysisSpectrumAfter == null) return;
        const int width = 1024;
        const int height = 96;
        var buffer = BuildFilterSpectrumBuffer(_analysisSpectrumBefore, _analysisSpectrumAfter,
            _analysisSampleRate, width, height);
        _filterSpecBitmap.WritePixels(new Int32Rect(0, 0, width, height), buffer, width * 4, 0);
    }

    private static byte[] BuildFilterSpectrumBuffer(double[] before, double[] after, int sampleRate,
        int width, int height)
    {
        var buffer = new byte[width * height * 4];
        FillBackground(buffer, width, height, 10, 15, 23);
        const int top = 3;
        var bottom = height - 4;
        var nyquist = Math.Max(1.0, sampleRate / 2.0);

        // horizontal grid every 20 dB and vertical grid every 1 kHz
        foreach (var db in new[] { -20.0, -40.0, -60.0, -80.0 })
        {
            var y = DbToY(db, top, bottom);
            for (var x = 0; x < width; x++) SetPixel(buffer, width, height, x, y, 26, 36, 48);
        }
        for (var f = 1000.0; f < nyquist; f += 1000.0)
        {
            var x = (int)Math.Round((f / nyquist) * (width - 1));
            for (var y = top; y <= bottom; y++) SetPixel(buffer, width, height, x, y, 26, 36, 48);
        }

        static int CurveY(double[] values, int x, int width, int top, int bottom)
        {
            var pos = width <= 1 ? 0.0 : x / (double)(width - 1) * (values.Length - 1);
            var lo = Math.Clamp((int)Math.Floor(pos), 0, values.Length - 1);
            var hi = Math.Clamp(lo + 1, 0, values.Length - 1);
            var frac = pos - Math.Floor(pos);
            var db = values[lo] + (values[hi] - values[lo]) * frac;
            return DbToY(db, top, bottom);
        }

        var prevBefore = CurveY(before, 0, width, top, bottom);
        var prevAfter = CurveY(after, 0, width, top, bottom);
        for (var x = 0; x < width; x++)
        {
            var yb = CurveY(before, x, width, top, bottom);
            var ya = CurveY(after, x, width, top, bottom);
            if (x > 0)
            {
                DrawLine(buffer, width, height, x - 1, prevBefore, x, yb, 139, 152, 165);
                DrawLine(buffer, width, height, x - 1, prevAfter, x, ya, 57, 217, 138);
            }
            prevBefore = yb;
            prevAfter = ya;
        }
        return buffer;
    }

    private static int DbToY(double db, int top, int bottom)
    {
        var v = Math.Clamp((db + 100.0) / 100.0, 0.0, 1.0);
        return bottom - (int)Math.Round(v * (bottom - top));
    }

    private static void DrawLine(byte[] buffer, int width, int height,
        int x0, int y0, int x1, int y1, byte r, byte g, byte b)
    {
        var dx = Math.Abs(x1 - x0);
        var dy = Math.Abs(y1 - y0);
        var sx = x0 < x1 ? 1 : -1;
        var sy = y0 < y1 ? 1 : -1;
        var err = dx - dy;
        while (true)
        {
            if (x0 >= 0 && x0 < width && y0 >= 0 && y0 < height)
                SetPixel(buffer, width, height, x0, y0, r, g, b);
            if (x0 == x1 && y0 == y1) break;
            var e2 = 2 * err;
            if (e2 > -dy) { err -= dy; x0 += sx; }
            if (e2 < dx) { err += dx; y0 += sy; }
        }
    }

    private async void AnalysisExport_Click(object sender, RoutedEventArgs e)
    {
        if (_analysisSamples == null || _analysisPath == null)
        {
            SetStatus("Спочатку відкрийте WAV-файл");
            return;
        }
        if (_analysisFilteredPcm == null)
            await RebuildFilteredAsync();
        if (_analysisFilteredPcm == null) return;
        var dialog = new SaveFileDialog
        {
            Title = "Експорт обробленої копії",
            Filter = "WAV-файли (*.wav)|*.wav",
            FileName = Path.GetFileNameWithoutExtension(_analysisPath) + "_filtered.wav",
        };
        try
        {
            var dir = Path.GetDirectoryName(_analysisPath);
            if (!string.IsNullOrEmpty(dir) && Directory.Exists(dir)) dialog.InitialDirectory = dir;
        }
        catch { /* ignore */ }
        if (dialog.ShowDialog(this) != true) return;
        var target = Path.GetFullPath(dialog.FileName);
        var originalPath = Path.GetFullPath(_analysisPath);
        if (string.Equals(target, originalPath, StringComparison.OrdinalIgnoreCase))
        {
            var dir = Path.GetDirectoryName(target) ?? "";
            var stem = Path.GetFileNameWithoutExtension(target);
            target = Path.Combine(dir, stem + "_filtered.wav");
            SetStatus("Оригінал не змінюємо — збережено як: " + target);
        }
        var pcm = (short[])_analysisFilteredPcm.Clone();
        var sampleRate = _analysisSampleRate;
        try
        {
            await Task.Run(() => WritePcm16Wav(target, sampleRate, pcm));
            SetStatus("Експортовано оброблену копію: " + target);
        }
        catch (Exception ex)
        {
            SetStatus("Експорт: " + ex.Message);
        }
    }

    private static void WritePcm16Wav(string path, int sampleRate, short[] pcm)
    {
        using var stream = File.Create(path);
        using var writer = new BinaryWriter(stream);
        var dataLength = pcm.Length * 2;
        writer.Write(Encoding.ASCII.GetBytes("RIFF"));
        writer.Write(36 + dataLength);
        writer.Write(Encoding.ASCII.GetBytes("WAVE"));
        writer.Write(Encoding.ASCII.GetBytes("fmt "));
        writer.Write(16);
        writer.Write((short)1);
        writer.Write((short)1);
        writer.Write(sampleRate);
        writer.Write(sampleRate * 2);
        writer.Write((short)2);
        writer.Write((short)16);
        writer.Write(Encoding.ASCII.GetBytes("data"));
        writer.Write(dataLength);
        foreach (var sample in pcm) writer.Write(sample);
    }

    private void CleanupAnalysis()
    {
        _analysisGeneration++;
        _analysisFilterGeneration++;
        _filterDebounceTimer?.Stop();
        StopAnalysisPlayback(resetCursor: true);
        IqCleanup();
    }
}
