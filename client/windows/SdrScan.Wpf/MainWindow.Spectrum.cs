// SPDX-License-Identifier: GPL-3.0-or-later
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Shapes;
using System.Windows.Threading;

namespace SdrScan.Wpf;

/// <summary>Shared colour map for the waterfall and the recording spectrogram.</summary>
internal static class SpectrumPalette
{
    public static readonly byte[] R = new byte[256];
    public static readonly byte[] G = new byte[256];
    public static readonly byte[] B = new byte[256];

    static SpectrumPalette()
    {
        // 0..255 -> dark blue, blue, cyan, green, yellow, red, white
        (int pos, int r, int g, int b)[] stops =
        {
            (0, 6, 10, 26), (55, 14, 44, 116), (105, 0, 132, 205), (150, 30, 200, 160),
            (190, 240, 220, 60), (225, 255, 112, 22), (248, 255, 255, 255), (255, 255, 255, 255),
        };
        for (var v = 0; v < 256; v++)
        {
            var i = 1;
            while (i < stops.Length - 1 && stops[i].pos < v) i++;
            var a = stops[i - 1];
            var b = stops[i];
            var span = Math.Max(1, b.pos - a.pos);
            var t = Math.Clamp((v - a.pos) / (double)span, 0, 1);
            R[v] = (byte)Math.Round(a.r + (b.r - a.r) * t);
            G[v] = (byte)Math.Round(a.g + (b.g - a.g) * t);
            B[v] = (byte)Math.Round(a.b + (b.b - a.b) * t);
        }
    }
}

public partial class MainWindow
{
    private const int SpectrumWidth = 1024;
    private const int SpectrumPlotHeight = 220;
    private const int WaterfallHeight = 220;
    private const int TickCount = 8;

    private WriteableBitmap? _spectrumBitmap;
    private WriteableBitmap? _waterfallBitmap;
    private byte[]? _spectrumPixels;
    private byte[]? _waterfallPixels;
    private byte[]? _spectrumBase;
    private readonly int[] _spectrumYs = new int[SpectrumWidth];
    private readonly Queue<SpectrumMsg> _spectrumPending = new();
    private readonly object _spectrumLock = new();
    private DispatcherTimer? _spectrumTickTimer;

    private long _spectrumFreq;       // hardware centre (waterfall centre, LO)
    private long _tunedFreq;          // software VFO (what the demodulator listens to)
    private double _offsetHz;         // VFO offset from LO
    private const double DefaultDisplayContrast = 2.3428571428571434;
    private const double DefaultDisplayOffset = 0.2857142857142859;
    private const int DefaultWaterfallAvg = 8;

    private double _spectrumSpan = 240_000;
    private double _spectrumLo = -10;
    private double _spectrumHi = 30;
    private int _spectrumBins;
    private double _squelchDb = 8.5;
    private int _waterfallAvg = DefaultWaterfallAvg;
    private bool _waterfallFlatten = false;
    private bool _syncingWaterfall;
    private bool _applyingServerSettings;

    private bool _spectrumReady;
    private bool _syncingMode;
    private bool _syncingSpan;
    private string _liveFilterMode = "off";
    private AudioFilterSettings _liveCustomSettings = LiveAudioFilter.DefaultCustomSettings();
    private readonly LiveAudioFilter _liveFilter = new("off");
    private readonly object _liveFilterLock = new();
    private bool _syncingLiveFilter;
    private DispatcherTimer? _liveCustomSaveTimer;
    private int _bandwidthHz = 12_500;
    private int _spanHz = 240_000;
    private readonly List<SpanOption> _spanChoices = new();
    private sealed record SpanOption(int Hz, string Label, double? OverlapPercent = null);
    private readonly Dictionary<string, double> _bandwidthByMode = new();

    // frequency scale cache
    private long _scaleFreq = -1;
    private double _scaleSpan = -1;
    private double _scaleWidth = -1;
    private List<PanoramaSlice> _panoramaSlices = new();
    private string _sliceBarKey = "";

    // display gain controls: horizontal zoom, contrast and offset (black level)
    private double _displayZoom = 1.0;
    private double _displayContrast = DefaultDisplayContrast;
    private double _displayOffset = DefaultDisplayOffset;
    private bool _syncingDisplay;
    private bool _syncingFps;
    private string _spectrumFps = "auto";
    private static readonly string[] SpectrumFpsChoices = { "Авто", "5", "10", "12", "15", "20", "30" };
    private bool _syncingFilter;
    private string _channelFilterWindow = "blackman-harris-4";
    private int _channelFilterOrder;
    private bool _filterAudio = true;
    private static readonly (string Key, string Label)[] FilterWindowChoices =
    {
        ("blackman-harris-4", "Blackman-Harris 4"),
        ("blackman-harris-7", "Blackman-Harris 7"),
        ("blackman", "Blackman"),
        ("hamming", "Hamming"),
        ("hann", "Hann"),
        ("none", "Без вікна"),
    };
    private static readonly (int Value, string Label)[] FilterOrderChoices =
    {
        (0, "Авто"), (250, "250"), (500, "500"), (1000, "1000"), (2000, "2000"),
    };
    private DispatcherTimer? _displaySaveTimer;
    private DispatcherTimer? _thresholdWheelTimer;
    private readonly byte[] _displayLut = new byte[256];

    // RF gain (dongle hardware gain) slider state
    private bool _syncingRfGain;
    private double _pendingGainDb;
    private DispatcherTimer? _gainSendTimer;
    private SpectrumMsg? _lastSpectrumMsg;
    private byte[] _lastSpectrumBins = Array.Empty<byte>();

    // pointer handling: bandwidth edge drag / click-to-tune / panorama pan
    private const int PointerNone = 0;
    private const int PointerBandwidth = 1;
    private const int PointerClickPending = 2;
    private const int PointerPan = 3;
    private const int PointerThreshold = 4;
    private int _pointerMode;
    private int _dragEdge;
    private long _lastBwSendMs;
    private double _pointerStartX;
    private long _panStartLo;
    private long _panTargetLo;
    private double _panBaseOffset;
    private double _panTargetOffset;
    private double _clickFraction;
    private long _lastPanSendMs;
    // local "grab the panorama" preview while dragging
    private bool _panVisualActive;
    private bool _panReleased;
    private long _panReleaseMs;
    private double _panShiftPx;
    private byte[]? _panBaseWaterfall;

    // resizable spectrum / waterfall panes
    private double _savedSpectrumHeight = 175;

    // Channel bandwidth choices (kHz) and defaults per demodulation mode.
    private static readonly Dictionary<string, double[]> BandwidthChoices = new()
    {
        ["nfm"] = new[] { 6.25, 10.0, 12.5, 15.0, 25.0 },
        ["am"] = new[] { 4.0, 6.0, 9.0, 12.0 },
        ["usb"] = new[] { 2.4, 3.0, 4.0 },
        ["lsb"] = new[] { 2.4, 3.0, 4.0 },
        ["wfm"] = new[] { 120.0, 150.0, 200.0 },
        ["p25"] = new[] { 6.25, 8.0, 10.0, 12.5, 15.0 },
        ["dmr"] = new[] { 6.25, 8.0, 10.0, 12.5, 15.0 },
        ["nxdn"] = new[] { 5.0, 6.25, 8.0, 10.0 },
        ["nxdn96"] = new[] { 8.0, 10.0, 12.5, 15.0 },
    };

    private static readonly Dictionary<string, double> DefaultBandwidth = new()
    {
        ["nfm"] = 12.5,
        ["am"] = 9.0,
        ["usb"] = 3.0,
        ["lsb"] = 3.0,
        ["wfm"] = 200.0,
        ["p25"] = 12.5,
        ["dmr"] = 12.5,
        ["nxdn"] = 8.0,
        ["nxdn96"] = 12.5,
    };

    private static bool IsKnownMode(string mode) =>
        mode is "nfm" or "am" or "usb" or "lsb" or "wfm"
            or "p25" or "dmr" or "nxdn" or "nxdn96";

    private void InitSpectrum()
    {
        _spectrumBitmap = new WriteableBitmap(SpectrumWidth, SpectrumPlotHeight, 96, 96, PixelFormats.Bgra32, null);
        _waterfallBitmap = new WriteableBitmap(SpectrumWidth, WaterfallHeight, 96, 96, PixelFormats.Bgra32, null);
        _spectrumPixels = new byte[SpectrumWidth * SpectrumPlotHeight * 4];
        _waterfallPixels = new byte[SpectrumWidth * WaterfallHeight * 4];
        SpectrumImage.Source = _spectrumBitmap;
        WaterfallImage.Source = _waterfallBitmap;

        // static background with the dB / frequency grid is built once
        _spectrumBase = new byte[SpectrumWidth * SpectrumPlotHeight * 4];
        FillBackground(_spectrumBase, SpectrumWidth, SpectrumPlotHeight, 14, 21, 29);
        for (var y = 0; y < SpectrumPlotHeight; y += SpectrumPlotHeight / 4)
            DrawHLine(_spectrumBase, SpectrumWidth, SpectrumPlotHeight, y, 30, 44, 60);
        for (var x = 0; x < SpectrumWidth; x += SpectrumWidth / TickCount)
            DrawVLine(_spectrumBase, SpectrumWidth, SpectrumPlotHeight, x, 0, SpectrumPlotHeight - 1, 26, 38, 52);
        Array.Copy(_spectrumBase, _spectrumPixels, _spectrumPixels.Length);
        FillBackground(_waterfallPixels, SpectrumWidth, WaterfallHeight, 10, 15, 23);
        PushBitmap(_spectrumBitmap, _spectrumPixels, SpectrumWidth, SpectrumPlotHeight);
        PushBitmap(_waterfallBitmap, _waterfallPixels, SpectrumWidth, WaterfallHeight);

        _displaySaveTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(500) };
        _displaySaveTimer.Tick += (_, _) =>
        {
            _displaySaveTimer?.Stop();
            SaveSettings();
        };
        _gainSendTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(90) };
        _gainSendTimer.Tick += (_, _) =>
        {
            _gainSendTimer?.Stop();
            if (_client.Connected)
                _ = SendSafe(new { type = "gain", db = _pendingGainDb });
        };
        // Pace waterfall rows from a UI timer with a small jitter buffer so
        // USB/network bursts do not make the waterfall jump or freeze.
        _spectrumTickTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(55) };
        _spectrumTickTimer.Tick += (_, _) => OnSpectrumTick();
        _spectrumTickTimer.Start();
        BuildDisplayLut();
        UpdateDisplayLabels();
        ApplyServerGain(null);
        _syncingWaterfall = true;
        try
        {
            SetSpecAvgChoices(_waterfallAvg);
            if (SpecFlattenCheck != null)
                SpecFlattenCheck.IsChecked = _waterfallFlatten;
        }
        finally
        {
            _syncingWaterfall = false;
        }
        _spectrumReady = true;
        if (SpecFpsBox != null)
            SpecFpsBox.ItemsSource = SpectrumFpsChoices;
        if (SpecFilterBox != null)
            SpecFilterBox.ItemsSource = FilterWindowChoices.Select(c => c.Label).ToList();
        if (SpecOrderBox != null)
            SpecOrderBox.ItemsSource = FilterOrderChoices.Select(c => c.Label).ToList();
        ApplyDisplayValues(_displayZoom, _displayContrast, _displayOffset);
        ApplySpectrumFps();
        ApplyChannelFilter();
        var mode = (SpecModeBox.SelectedItem as string) ?? "nfm";
        ApplyModeBandwidth(mode);
        UpdateSpanChoices(_preferredSpanHz);
        ApplySpectrumHeight(_savedSpectrumHeight);
        if (SpecAudioFilterBox != null)
        {
            _syncingLiveFilter = true;
            try
            {
                SpecAudioFilterBox.ItemsSource = LiveAudioFilter.ModeLabels;
                SpecAudioFilterBox.SelectedIndex = Math.Max(0, Array.IndexOf(LiveAudioFilter.ModeKeys, _liveFilterMode));
            }
            finally
            {
                _syncingLiveFilter = false;
            }
        }
        _liveCustomSaveTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(350) };
        _liveCustomSaveTimer.Tick += (_, _) =>
        {
            _liveCustomSaveTimer?.Stop();
            SaveSettings();
        };
        _client.SpectrumReceived += OnSpectrumReceived;
    }

    private void ApplyLiveCustomSettings(AudioFilterSettings settings)
    {
        _liveCustomSettings = LiveAudioFilter.NormalizeCustomSettings(settings);
        lock (_liveFilterLock)
        {
            _liveFilter.SetCustomSettings(_liveCustomSettings);
        }
    }

    private void ApplyLiveFilterMode(string? mode)
    {
        var normalized = LiveAudioFilter.NormalizeMode(mode);
        _liveFilterMode = normalized;
        lock (_liveFilterLock)
        {
            _liveFilter.SetMode(normalized, _liveCustomSettings);
        }
        if (SpecAudioFilterBox != null)
        {
            _syncingLiveFilter = true;
            try
            {
                var index = Array.IndexOf(LiveAudioFilter.ModeKeys, normalized);
                if (index >= 0 && SpecAudioFilterBox.SelectedIndex != index)
                    SpecAudioFilterBox.SelectedIndex = index;
            }
            finally
            {
                _syncingLiveFilter = false;
            }
        }
    }

    private void SpecAudioFilter_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (_syncingLiveFilter || !_spectrumReady) return;
        var index = SpecAudioFilterBox?.SelectedIndex ?? 0;
        var mode = index >= 0 && index < LiveAudioFilter.ModeKeys.Length
            ? LiveAudioFilter.ModeKeys[index]
            : "off";
        if (mode == _liveFilterMode) return;
        if (mode == "custom")
        {
            ApplyLiveFilterMode("custom");
            var dialog = new LiveFilterDialog(_liveCustomSettings, settings =>
            {
                ApplyLiveCustomSettings(settings);
                _liveCustomSaveTimer?.Stop();
                _liveCustomSaveTimer?.Start();
            }) { Owner = this };
            dialog.Resources.MergedDictionaries.Add(Resources);
            dialog.ShowDialog();
            _liveCustomSaveTimer?.Stop();
            ApplyLiveFilterMode("custom");
            SaveSettings();
            SetStatus("Фільтр звуку (Спектр): Користувацький");
            return;
        }
        ApplyLiveFilterMode(mode);
        SaveSettings();
        var labelIndex = Array.IndexOf(LiveAudioFilter.ModeKeys, mode);
        var label = labelIndex >= 0 ? LiveAudioFilter.ModeLabels[labelIndex] : mode;
        SetStatus("Фільтр звуку (Спектр): " + label);
    }

    private byte[] FilterLivePcm(byte[] pcm)
    {
        if (_liveFilterMode == "off" || pcm.Length < 2) return pcm;
        lock (_liveFilterLock)
        {
            return _liveFilter.ProcessPcm16(pcm);
        }
    }

    private void ApplySpectrumHeight(double height)
    {
        _savedSpectrumHeight = Math.Clamp(height, 70, 2000);
        if (IsInitialized && SpectrumRow != null)
            SpectrumRow.Height = new GridLength(_savedSpectrumHeight, GridUnitType.Pixel);
    }

    private void SpecSplitter_DragCompleted(object sender, DragCompletedEventArgs e)
    {
        if (SpectrumRow == null) return;
        _savedSpectrumHeight = Math.Clamp(SpectrumRow.ActualHeight, 70, 2000);
        SaveSettings();
    }

    private static void FillBackground(byte[] buffer, int width, int height, byte r, byte g, byte b)
    {
        for (var i = 0; i < width * height; i++)
        {
            var o = i * 4;
            buffer[o] = b;
            buffer[o + 1] = g;
            buffer[o + 2] = r;
            buffer[o + 3] = 255;
        }
    }

    private void PushBitmap(WriteableBitmap bitmap, byte[] buffer, int width, int height)
    {
        bitmap.WritePixels(new Int32Rect(0, 0, width, height), buffer, width * 4, 0);
    }

    private bool? _spectrumSubscribed;

    /// <summary>Tells the server to stream live spectrum frames only when the
    /// Spectrum tab is active (saves network traffic on mobile/LAN links).</summary>
    private void UpdateSpectrumSubscription()
    {
        var on = MainTabs != null && MainTabs.SelectedIndex == 1;
        if (_spectrumSubscribed == on) return;
        _spectrumSubscribed = on;
        if (!on)
        {
            lock (_spectrumLock) _spectrumPending.Clear();
        }
        if (_client.Connected)
            _ = SendSafe(new { type = "spectrum_subscribe", on });
    }

    private void OnSpectrumReceived(SpectrumMsg msg)
    {
        lock (_spectrumLock)
        {
            if (_spectrumPending.Count >= 4) _spectrumPending.Dequeue();
            _spectrumPending.Enqueue(msg);
        }
    }

    private void OnSpectrumTick()
    {
        if (!_spectrumReady) return;
        var visible = MainTabs.SelectedIndex == 1;
        SpectrumMsg? frame = null;
        lock (_spectrumLock)
        {
            if (visible && _spectrumPending.Count > 0)
                frame = _spectrumPending.Dequeue();
            else if (!visible)
                _spectrumPending.Clear();
        }
        if (frame == null || !visible) return;
        if (_panVisualActive)
        {
            // While dragging we render a local shifted preview; keep it
            // frozen after release until the server confirms the final
            // centre/offset, otherwise the picture snaps back for a moment.
            var matched = Math.Abs(frame.Freq - _panTargetLo) <= 600 &&
                          Math.Abs(frame.Offset - _panTargetOffset) <= 400;
            var timedOut = _panReleased &&
                           Environment.TickCount64 - _panReleaseMs >= 2000;
            if (!_panReleased || (!matched && !timedOut)) return;
            EndPanVisual();
        }
        RenderSpectrum(frame);
    }

    private static byte[] DecodeSpectrum(string? data, out int count)
    {
        count = 0;
        if (string.IsNullOrEmpty(data)) return Array.Empty<byte>();
        try
        {
            var bytes = Convert.FromBase64String(data);
            count = bytes.Length;
            return bytes;
        }
        catch
        {
            return Array.Empty<byte>();
        }
    }

    /// <summary>Focused scanner (recording/scanning) owns the receiver; moving
    /// the waterfall must not turn it into manual listening.</summary>
    private bool ScannerActive => _serverState is "scanning" or "recording";

    private double VisibleSpan => _spectrumSpan / Math.Max(0.1, _displayZoom);

    /// <summary>Shows the live signal level (dBFS) and SNR on the Spectrum tab.</summary>
    private void UpdateSpectrumSignal(double rssi, double snr, string? state)
    {
        if (SpecSignalText == null) return;
        var idle = string.IsNullOrEmpty(state) || state is "idle" or "error";
        if (idle)
        {
            SpecSignalText.Text = "Сигнал: —";
            if (SpecSignalBar != null) SpecSignalBar.Value = SpecSignalBar.Minimum;
            return;
        }
        SpecSignalText.Text = string.Format(CultureInfo.InvariantCulture,
            "Сигнал: {0:0.0} dBFS · SNR {1:0.0} дБ", rssi, Math.Max(0.0, snr));
        if (SpecSignalBar != null)
            SpecSignalBar.Value = Math.Clamp(rssi, SpecSignalBar.Minimum, SpecSignalBar.Maximum);
    }

    private void RenderSpectrum(SpectrumMsg msg, bool advanceWaterfall = true,
        double shiftPx = 0, long? centerOverride = null, double? offsetOverride = null)
    {
        if (_spectrumBitmap == null || _waterfallBitmap == null ||
            _spectrumPixels == null || _waterfallPixels == null || _spectrumBase == null)
            return;

        var bins = DecodeSpectrum(msg.Data, out var count);
        if (count <= 0) return;

        _lastSpectrumMsg = msg;
        _lastSpectrumBins = bins;
        var center = centerOverride ?? msg.Freq;
        var offset = offsetOverride ?? msg.Offset;
        _spectrumFreq = center;
        _spectrumSpan = msg.Sr > 1 ? msg.Sr : 240_000;
        _offsetHz = Math.Clamp(offset, -_spectrumSpan / 2.0, _spectrumSpan / 2.0);
        _tunedFreq = centerOverride.HasValue
            ? (long)Math.Round(center + _offsetHz)
            : (msg.Tuned > 0 ? msg.Tuned : center);
        _spectrumLo = msg.Lo;
        _spectrumHi = msg.Hi > msg.Lo ? msg.Hi : 0;
        _spectrumBins = count;
        var range = _spectrumHi - _spectrumLo;
        var span = _spectrumSpan;
        var visible = VisibleSpan;
        var lo = _spectrumLo;
        var invRange = 1.0 / range;
        var scaleY = SpectrumPlotHeight - 1;
        var zoom = Math.Max(0.1, _displayZoom);
        var halfWidth = (count - 1) / 2.0;
        var lut = _displayLut;

        // ---------------------------------------------------------- spectrum plot
        var sp = _spectrumPixels;
        Buffer.BlockCopy(_spectrumBase, 0, sp, 0, sp.Length);
        var ys = _spectrumYs;
        var hasShift = Math.Abs(shiftPx) > 0.01;
        for (var x = 0; x < SpectrumWidth; x++)
        {
            byte raw = 0;
            var sx = x - shiftPx;
            if ((!hasShift || (sx >= 0 && sx <= SpectrumWidth - 1)))
            {
                var frac = 0.5 + (sx / (double)(SpectrumWidth - 1) - 0.5) / zoom;
                var pos = frac * (count - 1);
                if (pos >= 0 && pos <= count - 1)
                    raw = SampleBins(bins, count, pos);
            }
            var v = lut[raw];
            var db = lo + v / 255.0 * range;
            var y = scaleY - (int)Math.Round((db - lo) * invRange * scaleY);
            ys[x] = y < 1 ? 1 : (y > scaleY ? scaleY : y);
        }

        const int stride = SpectrumWidth * 4;
        // filled area under the trace
        for (var x = 0; x < SpectrumWidth; x++)
        {
            var o = ys[x] * stride + x * 4;
            for (var yy = ys[x]; yy < SpectrumPlotHeight; yy++, o += stride)
            {
                sp[o] = 48;
                sp[o + 1] = 62;
                sp[o + 2] = 16;
                sp[o + 3] = 255;
            }
        }
        // trace itself (bridging gaps between adjacent columns)
        var previousY = scaleY;
        for (var x = 0; x < SpectrumWidth; x++)
        {
            var y = ys[x];
            var y0 = Math.Min(previousY, y);
            var y1 = Math.Max(previousY, y);
            var o = y0 * stride + x * 4;
            for (var yy = y0; yy <= y1; yy++, o += stride)
            {
                sp[o] = 138;
                sp[o + 1] = 217;
                sp[o + 2] = 57;
                sp[o + 3] = 255;
            }
            if (y > 1)
            {
                var oh = (y - 1) * stride + x * 4;
                sp[oh] = 190;
                sp[oh + 1] = 255;
                sp[oh + 2] = 120;
                sp[oh + 3] = 255;
            }
            previousY = y;
        }
        // centre marker (dashed)
        for (var y = 0; y < SpectrumPlotHeight; y += 8)
            DrawVLine(sp, SpectrumWidth, SpectrumPlotHeight, SpectrumWidth / 2, y,
                Math.Min(y + 3, SpectrumPlotHeight - 1), 190, 200, 210);

        // ---------------------------------------------------------- waterfall
        var wf = _waterfallPixels;
        if (advanceWaterfall)
        {
            Buffer.BlockCopy(wf, 0, wf, stride, (WaterfallHeight - 1) * stride);
            var palR = SpectrumPalette.R;
            var palG = SpectrumPalette.G;
            var palB = SpectrumPalette.B;
            for (var x = 0; x < SpectrumWidth; x++)
            {
                var frac = 0.5 + (x / (double)(SpectrumWidth - 1) - 0.5) / zoom;
                var pos = frac * (count - 1);
                var v = lut[SampleBins(bins, count, pos)];
                var o = x * 4;
                wf[o] = palB[v];
                wf[o + 1] = palG[v];
                wf[o + 2] = palR[v];
                wf[o + 3] = 255;
            }
            PushBitmap(_waterfallBitmap, wf, SpectrumWidth, WaterfallHeight);
        }

        PushBitmap(_spectrumBitmap, sp, SpectrumWidth, SpectrumPlotHeight);

        var spanKhz = span / 1000.0;
        var visibleKhz = visible / 1000.0;
        var zoomSuffix = _displayZoom > 1.001
            ? string.Format(CultureInfo.InvariantCulture, " · зум ×{0:0.##}", _displayZoom)
            : "";
        SpecInfo.Text = string.Format(CultureInfo.InvariantCulture,
            "VFO {0:0.0000} МГц · LO {1:0.0000} · ±{2:0.#} кГц{3} · {4} FFT · {5:0.##} кГц · {6}",
            _tunedFreq / 1e6, _spectrumFreq / 1e6, visibleKhz / 2, zoomSuffix, count,
            _bandwidthHz / 1000.0, (msg.Mode ?? "").ToUpperInvariant());
        SpecCenterText.Text = string.Format(CultureInfo.InvariantCulture, "центр (LO) {0:0.0000} МГц", _spectrumFreq / 1e6);
        SpecSpanText.Text = string.Format(CultureInfo.InvariantCulture,
            "−{0:0.#} кГц  …  +{0:0.#} кГц{1}", visibleKhz / 2, zoomSuffix);
        SpecFreqLabel.Text = string.Format(CultureInfo.InvariantCulture,
            "смуга огляду {0:0.#} кГц{1}", spanKhz, zoomSuffix);
        SpecDbLow.Text = string.Format(CultureInfo.InvariantCulture,
            "{0:0.#}…+{1:0.#} дБ над шумом", _spectrumLo, _spectrumHi);
        if (SpecDbHigh != null)
            SpecDbHigh.Text = string.Format(CultureInfo.InvariantCulture, "+{0:0.#} дБ", _spectrumHi);
        UpdateBandwidthOverlay();
        UpdateFrequencyScale();
    }

    private static byte SampleBins(byte[] bins, int count, double pos)
    {
        if (count <= 1) return count == 1 ? bins[0] : (byte)0;
        if (pos <= 0) return bins[0];
        if (pos >= count - 1) return bins[count - 1];
        var i0 = (int)pos;
        var f = pos - i0;
        var v = (int)Math.Round(bins[i0] * (1.0 - f) + bins[i0 + 1] * f);
        return (byte)(v < 0 ? 0 : (v > 255 ? 255 : v));
    }

    /* ------------------------------------------------------ display gain */

    private void BuildDisplayLut()
    {
        for (var i = 0; i < 256; i++)
        {
            var v = i / 255.0;
            var x = (v - _displayOffset) * _displayContrast;
            x = Math.Clamp(x, 0.0, 1.0);
            _displayLut[i] = (byte)Math.Round(x * 255.0);
        }
    }

    private void UpdateDisplayLabels()
    {
        if (ZoomValue != null)
            ZoomValue.Text = string.Format(CultureInfo.InvariantCulture, "×{0:0.##}", _displayZoom);
        if (ContrastValue != null)
            ContrastValue.Text = string.Format(CultureInfo.InvariantCulture, "{0:0.00}", _displayContrast);
        if (OffsetValue != null)
            OffsetValue.Text = string.Format(CultureInfo.InvariantCulture, "{0:+0.00;-0.00;0.00}", _displayOffset);
    }

    private void DisplaySlider_Changed(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (!_spectrumReady || _syncingDisplay || ZoomSlider == null || ContrastSlider == null || OffsetSlider == null)
            return;
        _displayZoom = Math.Clamp(ZoomSlider.Value, 1.0, 8.0);
        _displayContrast = Math.Clamp(ContrastSlider.Value, 0.5, 4.0);
        _displayOffset = Math.Clamp(OffsetSlider.Value, -0.5, 0.9);
        BuildDisplayLut();
        UpdateDisplayLabels();
        UpdateThresholdOverlay();
        if (_lastSpectrumMsg != null)
            RenderSpectrum(_lastSpectrumMsg, advanceWaterfall: false);
        _displaySaveTimer?.Stop();
        _displaySaveTimer?.Start();
    }

    private void DisplaySlider_MouseUp(object sender, MouseButtonEventArgs e) => SaveSettings();

    /// <summary>Mouse wheel over the waterfall zooms the panorama in/out.</summary>
    private void WaterfallImage_MouseWheel(object sender, MouseWheelEventArgs e)
    {
        if (!_spectrumReady || ZoomSlider == null) return;
        e.Handled = true;
        var step = e.Delta > 0 ? 0.25 : -0.25;
        var target = Math.Clamp(Math.Round((_displayZoom + step) * 100.0) / 100.0, 1.0, 8.0);
        if (Math.Abs(target - _displayZoom) < 1e-9) return;
        ApplyDisplayValues(target, _displayContrast, _displayOffset);
        SaveSettings();
    }

    private void DisplayReset_Click(object sender, RoutedEventArgs e)
    {
        ApplyDisplayValues(1.0, DefaultDisplayContrast, DefaultDisplayOffset);
        SaveSettings();
    }

    /* -------------------------------------------------------- RF gain */

    private double _rfGainMaxDb = 50.0;

    private void ApplyRfGainRange(StateMsg state)
    {
        if (RfGainSlider == null) return;
        var max = state.GainMaxDb ?? 0.0;
        if (!double.IsFinite(max) || max <= 0.0)
        {
            // Fallback for older servers: the smallest full range among
            // connected receivers (B200mini is 76 dB, the rest are 50 dB).
            var connected = (state.Devices ?? new List<SdrDevice>())
                .Where(d => d.Connected)
                .Select(d => d.GainMaxDb > 0 ? d.GainMaxDb : 50.0)
                .ToList();
            max = connected.Count > 0 ? connected.Min() : 50.0;
        }
        max = Math.Clamp(max, 1.0, 100.0);
        if (Math.Abs(_rfGainMaxDb - max) < 0.01 &&
            Math.Abs(RfGainSlider.Maximum - max) < 0.01)
            return;
        _rfGainMaxDb = max;
        _syncingRfGain = true;
        try
        {
            RfGainSlider.Maximum = max;
            if (RfGainSlider.Value > max) RfGainSlider.Value = max;
            RfGainSlider.LargeChange = Math.Max(1.0, Math.Round(max / 10.0, 1));
            RfGainSlider.ToolTip =
                $"RF gain (підсилення приймача), дБ: 0…{max:0.#}. " +
                "У мульти-SDR — до меншого максимуму серед підключених приймачів. " +
                "Більше — сильніший сигнал, менше — менше шуму";
        }
        finally
        {
            _syncingRfGain = false;
        }
    }

    private void ApplyServerGain(double? gainDb)
    {
        if (RfGainSlider == null || RfGainValue == null) return;
        _syncingRfGain = true;
        try
        {
            if (gainDb.HasValue && double.IsFinite(gainDb.Value))
            {
                var value = Math.Clamp(gainDb.Value, RfGainSlider.Minimum, RfGainSlider.Maximum);
                RfGainSlider.Value = value;
                RfGainValue.Text = string.Format(CultureInfo.InvariantCulture, "{0:0.0} дБ", value);
            }
            else
            {
                RfGainSlider.Value = 0;
                RfGainValue.Text = "авто";
            }
        }
        finally
        {
            _syncingRfGain = false;
        }
    }

    private void SyncServerGain(double? gainDb)
    {
        if (RfGainSlider == null || RfGainValue == null) return;
        if (_syncingRfGain || _gainSendTimer?.IsEnabled == true) return;
        if (RfGainSlider.IsMouseCaptureWithin) return;
        var localAuto = RfGainValue.Text == "авто";
        if (!gainDb.HasValue || !double.IsFinite(gainDb.Value))
        {
            if (!localAuto)
                ApplyServerGain(null);
            return;
        }
        var value = Math.Clamp(gainDb.Value, RfGainSlider.Minimum, RfGainSlider.Maximum);
        if (localAuto || Math.Abs(RfGainSlider.Value - value) > 0.05)
            ApplyServerGain(value);
    }

    private void RfGainSlider_Changed(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (_syncingRfGain || !_spectrumReady || RfGainSlider == null || RfGainValue == null) return;
        var db = Math.Clamp(RfGainSlider.Value, RfGainSlider.Minimum, RfGainSlider.Maximum);
        RfGainValue.Text = string.Format(CultureInfo.InvariantCulture, "{0:0.0} дБ", db);
        _pendingGainDb = db;
        if (_gainSendTimer != null && !_gainSendTimer.IsEnabled)
            _gainSendTimer.Start();
    }

    private void RfGainSlider_MouseUp(object sender, MouseButtonEventArgs e)
    {
        if (!_spectrumReady || RfGainSlider == null) return;
        _gainSendTimer?.Stop();
        _pendingGainDb = RfGainSlider.Value;
        if (_client.Connected)
            _ = SendSafe(new { type = "gain", db = _pendingGainDb });
    }

    private void RfGainAuto_Click(object sender, RoutedEventArgs e)
    {
        if (!_spectrumReady) return;
        _gainSendTimer?.Stop();
        _pendingGainDb = 0;
        ApplyServerGain(null);
        if (_client.Connected)
            _ = SendSafe(new { type = "gain", db = "auto" });
        SetStatus("RF gain: авто (AGC донгла)");
    }

    private void ApplyDisplayValues(double zoom, double contrast, double offset)
    {
        if (!_spectrumReady) return;
        _syncingDisplay = true;
        try
        {
            _displayZoom = Math.Clamp(double.IsFinite(zoom) ? zoom : 1.0, 1.0, 8.0);
            _displayContrast = Math.Clamp(double.IsFinite(contrast) ? contrast : 1.0, 0.5, 4.0);
            _displayOffset = Math.Clamp(double.IsFinite(offset) ? offset : 0.0, -0.5, 0.9);
            if (ZoomSlider != null) ZoomSlider.Value = _displayZoom;
            if (ContrastSlider != null) ContrastSlider.Value = _displayContrast;
            if (OffsetSlider != null) OffsetSlider.Value = _displayOffset;
        }
        finally
        {
            _syncingDisplay = false;
        }
        BuildDisplayLut();
        UpdateDisplayLabels();
        UpdateThresholdOverlay();
        if (_lastSpectrumMsg != null)
            RenderSpectrum(_lastSpectrumMsg, advanceWaterfall: false);
    }

    private static void SetPixel(byte[] buffer, int width, int height, int x, int y, byte r, byte g, byte b)
    {
        if (x < 0 || x >= width || y < 0 || y >= height) return;
        var o = (y * width + x) * 4;
        buffer[o] = b;
        buffer[o + 1] = g;
        buffer[o + 2] = r;
        buffer[o + 3] = 255;
    }

    private static void DrawVLine(byte[] buffer, int width, int height, int x, int y0, int y1, byte r, byte g, byte b)
    {
        if (x < 0 || x >= width) return;
        if (y0 > y1) (y0, y1) = (y1, y0);
        y0 = Math.Max(0, y0);
        y1 = Math.Min(height - 1, y1);
        for (var y = y0; y <= y1; y++)
        {
            var o = (y * width + x) * 4;
            buffer[o] = b;
            buffer[o + 1] = g;
            buffer[o + 2] = r;
            buffer[o + 3] = 255;
        }
    }

    private static void DrawHLine(byte[] buffer, int width, int height, int y, byte r, byte g, byte b)
    {
        if (y < 0 || y >= height) return;
        for (var x = 0; x < width; x++)
        {
            var o = (y * width + x) * 4;
            buffer[o] = b;
            buffer[o + 1] = g;
            buffer[o + 2] = r;
            buffer[o + 3] = 255;
        }
    }

    /* --------------------------------------------------------- frequency axis */

    private static readonly (byte R, byte G, byte B)[] SliceColors =
    {
        (0x39, 0xD9, 0x8A), (0x7C, 0xC4, 0xFF), (0xFF, 0xB0, 0x20), (0xC7, 0x92, 0xEA),
        (0xFF, 0x6B, 0x9D), (0x4D, 0xD0, 0xE1), (0xFF, 0xD1, 0x66), (0xF2, 0x6D, 0x6D),
    };

    private static string PanoramaSliceShortName(PanoramaSlice slice)
    {
        var name = (slice.Name ?? "").Trim();
        var at = name.IndexOf('@');
        if (at > 0) name = name[..at].Trim();
        var parts = name.Split(' ', StringSplitOptions.RemoveEmptyEntries);
        if (parts.Length >= 2 && parts[^1].Length >= 8 && parts[^1].All(Uri.IsHexDigit))
            name = string.Join(" ", parts.Take(parts.Length - 1));
        if (name.Length > 24) name = name[..24].TrimEnd() + "…";
        if (string.IsNullOrWhiteSpace(name))
            name = string.IsNullOrWhiteSpace(slice.Driver) ? "SDR" : slice.Driver.ToUpperInvariant();
        return name;
    }

    private static string PanoramaSliceIdSuffix(string? id)
    {
        var value = (id ?? "").Trim();
        if (value.Length <= 10) return value;
        return value[^8..];
    }

    private static string PanoramaSliceLabel(PanoramaSlice slice, bool includeId = false)
    {
        var name = PanoramaSliceShortName(slice);
        if (includeId)
        {
            var id = PanoramaSliceIdSuffix(slice.Id);
            if (id.Length > 0) name += $" [{id}]";
        }
        return string.Format(CultureInfo.InvariantCulture,
            "{0} · {1:0.000}–{2:0.000} МГц", name,
            Math.Min(slice.LoHz, slice.HiHz) / 1e6,
            Math.Max(slice.LoHz, slice.HiHz) / 1e6);
    }

    /// <summary>Show which panorama receiver is responsible for each
    /// frequency slice: a colour-matched label strip above the spectrum and
    /// subtle tinted bands / edge markers over the plot itself.</summary>
    private void UpdatePanoramaSliceBar()
    {
        if (!IsInitialized || SpecSliceBar == null) return;
        var driver = (_client.Hello?.Device?.Driver ?? "").ToLowerInvariant();
        var slices = driver == "multi"
            ? _panoramaSlices.Where(s => s.HiHz > s.LoHz).ToList()
            : new List<PanoramaSlice>();
        var width = SpecSliceBar.ActualWidth > 1
            ? SpecSliceBar.ActualWidth
            : (SpectrumImage?.ActualWidth ?? 0);
        var overlayWidth = SpecSliceOverlay?.ActualWidth > 1
            ? SpecSliceOverlay.ActualWidth
            : (SpectrumImage?.ActualWidth ?? width);
        var overlayHeight = SpecSliceOverlay?.ActualHeight > 1
            ? SpecSliceOverlay.ActualHeight
            : (SpectrumImage?.ActualHeight ?? 0);
        var visible = VisibleSpan;
        var center = _spectrumFreq;
        if (slices.Count == 0 || width <= 1 || visible <= 0 || center <= 0)
        {
            if (SpecSliceBar.Visibility != Visibility.Collapsed)
            {
                SpecSliceBar.Visibility = Visibility.Collapsed;
                SpecSliceBar.Height = 0;
                SpecSliceBar.Children.Clear();
            }
            if (SpecSliceOverlay != null && (SpecSliceOverlay.Visibility != Visibility.Collapsed || SpecSliceOverlay.Children.Count > 0))
            {
                SpecSliceOverlay.Visibility = Visibility.Collapsed;
                SpecSliceOverlay.Children.Clear();
            }
            _sliceBarKey = "";
            return;
        }
        var key = string.Format(CultureInfo.InvariantCulture, "{0:0.#}|{1:0.#}|{2:0.#}|{3}|{4:0.#}|{5:0.##}|{6}",
            width, overlayWidth, overlayHeight, center, visible,
            _displayZoom,
            string.Join(";", slices.Select(s => $"{s.Id}:{s.Name}:{s.LoHz:0}:{s.HiHz:0}:{s.CenterHz:0}")));
        if (key == _sliceBarKey && SpecSliceBar.Visibility == Visibility.Visible) return;
        _sliceBarKey = key;

        SpecSliceBar.Visibility = Visibility.Visible;
        SpecSliceBar.Children.Clear();
        if (SpecSliceOverlay != null)
        {
            SpecSliceOverlay.Visibility = Visibility.Visible;
            SpecSliceOverlay.Children.Clear();
        }

        var nameCounts = slices
            .GroupBy(PanoramaSliceShortName)
            .ToDictionary(g => g.Key, g => g.Count());
        var viewLo = center - visible / 2.0;
        var viewHi = center + visible / 2.0;
        var intervals = new List<(int Index, PanoramaSlice Slice, double X1, double X2, string Label, string Compact, string Name)>();
        for (var i = 0; i < slices.Count; i++)
        {
            var slice = slices[i];
            var lo = Math.Max(Math.Min(slice.LoHz, slice.HiHz), viewLo);
            var hi = Math.Min(Math.Max(slice.LoHz, slice.HiHz), viewHi);
            if (hi <= lo) continue;
            var x1 = Math.Clamp((lo - viewLo) / visible * width, 0, width);
            var x2 = Math.Clamp((hi - viewLo) / visible * width, 0, width);
            if (x2 - x1 < 3) x2 = Math.Min(width, x1 + 3);
            if (x2 <= x1) continue;
            var duplicateName = nameCounts.TryGetValue(PanoramaSliceShortName(slice), out var count) && count > 1;
            var name = PanoramaSliceShortName(slice);
            if (duplicateName)
            {
                var id = PanoramaSliceIdSuffix(slice.Id);
                if (id.Length > 0) name += $" [{id}]";
            }
            var label = PanoramaSliceLabel(slice, duplicateName);
            var compact = string.Format(CultureInfo.InvariantCulture,
                "{0} · {1:0.##} МГц", name, (hi - lo) / 1e6);
            intervals.Add((i, slice, x1, x2, label, compact, name));
        }
        if (intervals.Count == 0)
        {
            SpecSliceBar.Visibility = Visibility.Collapsed;
            SpecSliceBar.Height = 0;
            if (SpecSliceOverlay != null)
            {
                SpecSliceOverlay.Visibility = Visibility.Collapsed;
                SpecSliceOverlay.Children.Clear();
            }
            _sliceBarKey = "";
            return;
        }

        // Subtle tinted ownership bands and boundary markers over the plot.
        if (SpecSliceOverlay != null && overlayWidth > 1 && overlayHeight > 1)
        {
            foreach (var item in intervals)
            {
                var color = SliceColors[item.Index % SliceColors.Length];
                var scale = overlayWidth / width;
                var ox1 = item.X1 * scale;
                var ox2 = Math.Max(ox1 + 1.5, item.X2 * scale);
                var band = new Rectangle
                {
                    Width = Math.Max(1.0, ox2 - ox1),
                    Height = overlayHeight,
                    Fill = new SolidColorBrush(Color.FromArgb(22, color.R, color.G, color.B)),
                    Stroke = new SolidColorBrush(Color.FromArgb(90, color.R, color.G, color.B)),
                    StrokeThickness = 1,
                    ToolTip = item.Label,
                    IsHitTestVisible = false,
                };
                Canvas.SetLeft(band, ox1);
                Canvas.SetTop(band, 0);
                SpecSliceOverlay.Children.Add(band);
                var cap = new Rectangle
                {
                    Width = Math.Max(1.0, ox2 - ox1),
                    Height = 3,
                    Fill = new SolidColorBrush(Color.FromArgb(220, color.R, color.G, color.B)),
                    IsHitTestVisible = false,
                };
                Canvas.SetLeft(cap, ox1);
                Canvas.SetTop(cap, 0);
                SpecSliceOverlay.Children.Add(cap);
            }
        }

        const double rowHeight = 22.0;
        var rowEnds = new List<double>();
        foreach (var item in intervals.OrderBy(v => v.X1))
        {
            var row = rowEnds.FindIndex(end => item.X1 >= end + 3);
            if (row < 0)
            {
                row = rowEnds.Count;
                rowEnds.Add(0);
            }
            rowEnds[row] = item.X2;

            var color = SliceColors[item.Index % SliceColors.Length];
            var accent = new SolidColorBrush(Color.FromRgb(color.R, color.G, color.B));
            var fill = new SolidColorBrush(Color.FromArgb(36, color.R, color.G, color.B));
            var boxWidth = Math.Max(2, item.X2 - item.X1 - 2);
            var box = new Border
            {
                Width = boxWidth,
                Height = 18,
                Background = fill,
                BorderBrush = accent,
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(4),
                ToolTip = item.Label,
            };
            if (boxWidth > 42)
            {
                var text = item.Label;
                if (boxWidth - 12 < text.Length * 6.3)
                    text = boxWidth - 12 >= item.Compact.Length * 6.3 ? item.Compact : item.Name;
                box.Child = new TextBlock
                {
                    Text = text,
                    Foreground = accent,
                    FontSize = 10,
                    FontWeight = FontWeights.SemiBold,
                    VerticalAlignment = VerticalAlignment.Center,
                    Margin = new Thickness(6, 0, 4, 0),
                    TextTrimming = TextTrimming.CharacterEllipsis,
                    TextWrapping = TextWrapping.NoWrap,
                    IsHitTestVisible = false,
                };
            }
            Canvas.SetLeft(box, item.X1 + 1);
            Canvas.SetTop(box, 2 + row * rowHeight);
            SpecSliceBar.Children.Add(box);
        }
        SpecSliceBar.Height = Math.Max(1, rowEnds.Count) * rowHeight + 4;
    }

    private void UpdateFrequencyScale()
    {
        if (!IsInitialized || SpecScaleCanvas == null) return;
        UpdatePanoramaSliceBar();
        var width = SpecScaleCanvas.ActualWidth;
        if (width <= 40 || _spectrumFreq <= 0 || _spectrumSpan <= 0) return;
        var visible = VisibleSpan;
        if (_scaleFreq == _spectrumFreq && Math.Abs(_scaleSpan - visible) < 1 &&
            Math.Abs(_scaleWidth - width) < 0.5 && SpecScaleCanvas.Children.Count > 0)
            return;
        _scaleFreq = _spectrumFreq;
        _scaleSpan = visible;
        _scaleWidth = width;

        SpecScaleCanvas.Children.Clear();
        var tickBrush = new SolidColorBrush(Color.FromRgb(0x5B, 0x6B, 0x7C));
        var textBrush = new SolidColorBrush(Color.FromRgb(0xA9, 0xB8, 0xC8));
        var decimals = visible >= 1_000_000 ? 3 : (visible >= 100_000 ? 4 : 5);
        var format = "F" + decimals;

        for (var i = 0; i <= TickCount; i++)
        {
            var fraction = i / (double)TickCount;
            var x = fraction * width;
            var tick = new Line
            {
                X1 = x, X2 = x, Y1 = 0, Y2 = 5,
                Stroke = tickBrush, StrokeThickness = 1,
            };
            SpecScaleCanvas.Children.Add(tick);

            var mhz = (_spectrumFreq + (fraction - 0.5) * visible) / 1e6;
            var label = new TextBlock
            {
                Text = mhz.ToString(format, CultureInfo.InvariantCulture),
                FontSize = 9,
                Foreground = textBrush,
            };
            label.Measure(new Size(double.PositiveInfinity, double.PositiveInfinity));
            var labelWidth = label.DesiredSize.Width;
            var left = x - labelWidth / 2;
            if (i == 0) left = 4;
            if (i == TickCount) left = width - labelWidth - 4;
            Canvas.SetLeft(label, left);
            Canvas.SetTop(label, 4);
            SpecScaleCanvas.Children.Add(label);
        }

    }

    /* ------------------------------------------------------- channel width */

    private void ApplyModeBandwidth(string mode)
    {
        if (!_spectrumReady || SpecBwBox == null) return;
        if (!BandwidthChoices.TryGetValue(mode, out var choices)) choices = BandwidthChoices["nfm"];
        var defaultKhz = DefaultBandwidth.TryGetValue(mode, out var value) ? value : choices[choices.Length / 2];
        var wanted = _bandwidthByMode.TryGetValue(mode, out var remembered) ? remembered : defaultKhz;
        // Heal stale/corrupted very narrow widths (e.g. an accidental 68 kHz
        // WFM drag saved in settings) by falling back to the mode default.
        var minChoiceKhz = choices.Min();
        if (wanted < minChoiceKhz && defaultKhz >= minChoiceKhz) wanted = defaultKhz;

        var list = choices.ToList();
        if (!list.Any(c => Math.Abs(c - wanted) < 0.005)) list.Add(wanted);
        list.Sort();

        var previous = _syncingMode;
        _syncingMode = true;
        try
        {
            SpecBwBox.ItemsSource = list
                .Select(v => v.ToString("0.##", CultureInfo.InvariantCulture))
                .ToList();
            var index = list.FindIndex(c => Math.Abs(c - wanted) < 0.005);
            if (index < 0) index = list.FindIndex(c => Math.Abs(c - defaultKhz) < 0.005);
            SpecBwBox.SelectedIndex = index >= 0 ? index : 0;
            var khz = list[SpecBwBox.SelectedIndex];
            _bandwidthHz = (int)Math.Round(khz * 1000.0);
            _bandwidthByMode[mode] = khz;
        }
        finally
        {
            _syncingMode = previous;
        }
        SyncBandwidthFields();
        UpdateBandwidthOverlay();
    }

    private async void SpecMode_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_spectrumReady || _syncingMode) return;
        var mode = (SpecModeBox.SelectedItem as string) ?? "nfm";
        _syncingMode = true;
        try
        {
            if (!string.Equals(TuneMode.SelectedItem as string, mode, StringComparison.OrdinalIgnoreCase))
                TuneMode.SelectedItem = mode;
        }
        finally
        {
            _syncingMode = false;
        }
        ApplyModeBandwidth(mode);
        SaveSettings();
        await SendBandwidthAsync();
        if (_client.Connected && _settingsLoaded)
            await SendSafe(new { type = "mode", mode });
    }

    private async void TuneMode_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_spectrumReady || _syncingMode) return;
        var mode = (TuneMode.SelectedItem as string) ?? "nfm";
        _syncingMode = true;
        try
        {
            if (!string.Equals(SpecModeBox.SelectedItem as string, mode, StringComparison.OrdinalIgnoreCase))
                SpecModeBox.SelectedItem = mode;
        }
        finally
        {
            _syncingMode = false;
        }
        ApplyModeBandwidth(mode);
        SaveSettings();
        await SendBandwidthAsync();
        if (_client.Connected && _settingsLoaded)
            await SendSafe(new { type = "mode", mode });
    }

    private async void SpecBw_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_spectrumReady || _syncingMode) return;
        if (SpecBwBox.SelectedItem is not string text) return;
        if (!TryParseDouble(text, out var khz) || khz <= 0) return;
        var mode = (SpecModeBox.SelectedItem as string) ?? "nfm";
        _bandwidthByMode[mode] = khz;
        _bandwidthHz = (int)Math.Round(khz * 1000.0);
        SyncBandwidthFields();
        UpdateBandwidthOverlay();
        SaveSettings();
        await SendBandwidthAsync();
    }

    private async void SpecFft_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_spectrumReady || _applyingServerSettings) return;
        SaveSettings();
        await SendSpectrumConfigAsync();
    }

    /* ----------------------------------------------------- panorama span */

    private static string FormatSpanRate(int rate) =>
        rate < 1_000_000
            ? string.Format(CultureInfo.InvariantCulture, "{0} кГц ±{1:0.#}", rate / 1000, rate / 2000.0)
            : string.Format(CultureInfo.InvariantCulture, "{0:0.#} МГц ±{1:0.#}", rate / 1e6, rate / 2e6);

    private List<SpanOption> BuildRateOptions(int maxRate, string driver)
    {
        if (maxRate < 240_000) maxRate = 240_000;
        var rates = new[] { 240_000, 480_000, 960_000, 1_200_000, 2_000_000, 2_400_000, 3_200_000 }
            .Where(r => r <= maxRate);
        if (driver == "fobos")
        {
            var fobosRates = new[]
            {
                8_000_000, 10_000_000, 12_500_000, 16_000_000, 20_000_000,
                25_000_000, 32_000_000, 40_000_000, 50_000_000, 64_000_000,
            };
            rates = fobosRates.Where(r => r <= Math.Clamp(maxRate, 8_000_000, 64_000_000));
        }
        else if (driver == "hackrf")
        {
            var hackrfRates = new[]
            {
                2_000_000, 4_000_000, 8_000_000, 10_000_000, 12_500_000, 16_000_000, 20_000_000,
            };
            rates = hackrfRates.Where(r => r <= Math.Clamp(maxRate, 2_000_000, 20_000_000));
        }
        else if (driver == "sdrplay")
        {
            rates = rates.Where(r => r >= 2_000_000); // SDRplay API min rate 2 MS/s
        }
        else if (driver == "mock")
        {
            var mockRates = new[]
            {
                240_000, 480_000, 960_000, 1_200_000, 2_000_000, 2_400_000, 3_200_000,
                4_800_000, 8_000_000, 10_000_000, 16_000_000, 20_000_000, 25_000_000,
                32_000_000, 40_000_000, 50_000_000,
            };
            rates = mockRates.Where(r => r <= Math.Clamp(maxRate, 240_000, 50_000_000));
        }
        else if (driver == "b200" || driver == "uhd")
        {
            var b200Rates = new[]
            {
                1_000_000, 2_000_000, 4_000_000, 8_000_000, 12_500_000, 16_000_000,
                20_000_000, 25_000_000, 32_000_000, 40_000_000, 50_000_000, 56_000_000,
            };
            rates = b200Rates.Where(r => r <= Math.Clamp(maxRate, 1_000_000, 56_000_000));
        }
        var result = rates.Select(r => new SpanOption(r, FormatSpanRate(r))).ToList();
        if (result.Count == 0)
            result.Add(new SpanOption(maxRate, FormatSpanRate(maxRate)));
        return result;
    }

    private void ApplySpanSelection(int index, int hz)
    {
        _syncingSpan = true;
        try
        {
            SpecSpanBox.ItemsSource = _spanChoices.Select(c => c.Label).ToList();
            SpecSpanBox.SelectedIndex = index;
            _spanHz = hz;
        }
        finally
        {
            _syncingSpan = false;
        }
    }

    private static bool IsPanoramaRole(string? role)
    {
        var value = (role ?? "both").Trim().ToLowerInvariant();
        return value is "both" or "spectrum";
    }

    private static bool IsScanRole(string? role) =>
        string.Equals((role ?? "both").Trim(), "scan", StringComparison.OrdinalIgnoreCase);

    /// <summary>Connected receivers that actually feed the panorama, mirroring
    /// the server's _pano_slots() role selection (including its scan-only
    /// fallback when no spectrum/both receiver is assigned).</summary>
    private List<SdrDevice> ConnectedPanoramaDevices()
    {
        var source = _stateDevices.Count > 0
            ? _stateDevices
            : (_client.Hello?.State?.Devices ?? new List<SdrDevice>());
        var connected = source.Where(d => d.Connected).ToList();
        var pano = connected.Where(d => IsPanoramaRole(d.WorkRole)).ToList();
        if (pano.Count == 0)
            pano = connected.Where(d => IsScanRole(d.WorkRole)).ToList();
        return pano;
    }

    private void UpdateSpanChoices(int? currentHz = null)
    {
        if (!_spectrumReady || SpecSpanBox == null) return;
        var helloDevice = _client.Hello?.Device;
        var driver = (helloDevice?.Driver ?? "").ToLowerInvariant();
        _spanChoices.Clear();
        var target = currentHz ?? _preferredSpanHz;
        if (target < 240_000) target = 240_000;

        if (driver == "multi")
        {
            var pano = ConnectedPanoramaDevices();
            if (pano.Count >= 2)
            {
                var validChoices = _stateSpanChoices
                    .Where(c => c.Percent >= 0 && c.Percent <= 50 && c.SpanHz > 0)
                    .OrderBy(c => c.Percent)
                    .ToList();
                if (validChoices.Count > 0 && validChoices.Select(c => c.SpanHz).Distinct().Count() == 1)
                {
                    // Odd receiver count (3, 5, ...): one receiver sits in
                    // the centre, so the overlap percentage does not change
                    // the total width. Show one plain panorama item instead
                    // of four identical choices.
                    var fixedSpan = (int)validChoices[0].SpanHz;
                    var fixedLabel = string.Format(CultureInfo.InvariantCulture,
                        "{0:0.##} МГц (мульти, {1} SDR)", fixedSpan / 1e6, pano.Count);
                    _spanChoices.Add(new SpanOption(fixedSpan, fixedLabel, _multiOverlapPercent));
                    ApplySpanSelection(0, fixedSpan);
                    return;
                }
                // Two or more panorama receivers with variable overlap: the menu selects the centre overlap
                // (0/10/25/50 %), labels show the resulting total width.
                foreach (var choice in validChoices)
                {
                    var label = string.Format(CultureInfo.InvariantCulture,
                        "{0:0.##} МГц (мульти, {1} SDR, {2:0.#}%)",
                        choice.SpanHz / 1e6, pano.Count, choice.Percent);
                    _spanChoices.Add(new SpanOption((int)choice.SpanHz, label, choice.Percent));
                }
                if (_spanChoices.Count == 0)
                {
                    var total = Math.Max(target, helloDevice?.SampleRate ?? target);
                    _spanChoices.Add(new SpanOption(total, string.Format(CultureInfo.InvariantCulture,
                        "{0:0.##} МГц (мульти, {1} SDR)", total / 1e6, pano.Count), _multiOverlapPercent));
                }
                var index = _spanChoices.FindIndex(c =>
                    c.OverlapPercent.HasValue &&
                    Math.Abs(c.OverlapPercent.Value - _multiOverlapPercent) < 0.01);
                if (index < 0) index = 0;
                ApplySpanSelection(index, _spanChoices[index].Hz);
                return;
            }

            if (pano.Count == 1)
            {
                // Only one receiver feeds the panorama (even though other
                // connected receivers may be scanning or decoding UVD):
                // show that receiver's own sample-rate choices, not multi overlap.
                var dev = pano[0];
                var devDriver = (dev.Driver ?? "").ToLowerInvariant();
                var maxRate = Math.Max(dev.MaxSampleRate, dev.SampleRate);
                _spanChoices.AddRange(BuildRateOptions(maxRate, devDriver));
                var wanted = currentHz ?? (dev.SampleRate >= 240_000 ? dev.SampleRate : target);
                var index = _spanChoices.FindIndex(c => c.Hz == wanted);
                if (index < 0)
                    index = _spanChoices.FindLastIndex(c => c.Hz <= wanted);
                if (index < 0) index = 0;
                ApplySpanSelection(index, _spanChoices[index].Hz);
                return;
            }

            var waitWidth = target;
            _spanChoices.Add(new SpanOption(waitWidth, string.Format(CultureInfo.InvariantCulture,
                "{0:0.##} МГц (очікування SDR)", waitWidth / 1e6)));
            ApplySpanSelection(0, waitWidth);
            return;
        }

        // Single explicit receiver (non-multi driver): old rate menu.
        var singleMax = helloDevice?.MaxSampleRate ?? 2_400_000;
        _spanChoices.AddRange(BuildRateOptions(singleMax, driver));
        var idx = _spanChoices.FindIndex(c => c.Hz == target);
        if (idx < 0)
            idx = _spanChoices.FindLastIndex(c => c.Hz <= target);
        if (idx < 0) idx = 0;
        ApplySpanSelection(idx, _spanChoices[idx].Hz);
    }

    private async void SpecSpan_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_spectrumReady || _syncingSpan || _applyingServerSettings) return;
        if (SpecSpanBox.SelectedIndex < 0 || SpecSpanBox.SelectedIndex >= _spanChoices.Count) return;
        var option = _spanChoices[SpecSpanBox.SelectedIndex];
        var hz = option.Hz;
        _spanHz = hz;
        _preferredSpanHz = hz;
        _spectrumSpan = hz; // optimistic: next spectrum frame carries the real sr
        UpdateBandwidthOverlay();
        SaveSettings();
        if (!_client.Connected) return;
        if (option.OverlapPercent.HasValue)
        {
            // Multi receiver: changing overlap recomputes the stitched width
            // on the server (the combined sample_rate is not a hardware rate).
            await SendSafe(new { type = "multi_overlap", percent = option.OverlapPercent.Value });
        }
        else if (hz >= 240_000)
        {
            await SendSafe(new { type = "sample_rate", hz });
        }
    }

    private int SelectedSpecFft()
    {
        if (SpecFftBox?.SelectedItem is string text && int.TryParse(text, out var size) && size >= 128)
            return size;
        return 1024;
    }

    private async Task SendBandwidthAsync()
    {
        if (!_client.Connected) return;
        var mode = SpecModeBox?.SelectedItem as string ?? TuneMode?.SelectedItem as string ?? "nfm";
        await SendSafe(new { type = "bandwidth", hz = _bandwidthHz, mode });
    }

    private void ThrottledSendBandwidth()
    {
        if (!_client.Connected) return;
        var now = Environment.TickCount64;
        if (now - _lastBwSendMs < 70) return;
        _lastBwSendMs = now;
        var mode = SpecModeBox?.SelectedItem as string ?? TuneMode?.SelectedItem as string ?? "nfm";
        _ = SendSafe(new { type = "bandwidth", hz = _bandwidthHz, mode });
    }

    private static string NormalizeSpectrumFps(string? raw)
    {
        var text = (raw ?? "").Trim().ToLowerInvariant();
        if (text is "" or "auto" or "0" or "none" or "off") return "auto";
        if (!double.TryParse(text.Replace(',', '.'), NumberStyles.Float, CultureInfo.InvariantCulture, out var value) ||
            value <= 0 || double.IsNaN(value) || double.IsInfinity(value))
            return "auto";
        var choice = Math.Round(value).ToString("0", CultureInfo.InvariantCulture);
        return choice is "5" or "10" or "12" or "15" or "20" or "30" ? choice : "auto";
    }

    private static double SpectrumFpsTimerMs(string fps)
    {
        if (double.TryParse(fps, NumberStyles.Float, CultureInfo.InvariantCulture, out var value) && value >= 1)
            return Math.Clamp(1000.0 / value + 1.0, 16.0, 500.0);
        return 66.0;
    }

    private void ApplySpectrumFps()
    {
        _spectrumFps = NormalizeSpectrumFps(_spectrumFps);
        if (_spectrumTickTimer != null)
            _spectrumTickTimer.Interval = TimeSpan.FromMilliseconds(SpectrumFpsTimerMs(_spectrumFps));
        if (SpecFpsBox == null) return;
        _syncingFps = true;
        try
        {
            var label = _spectrumFps == "auto" ? "Авто" : _spectrumFps;
            var index = Array.IndexOf(SpectrumFpsChoices, label);
            if (index < 0) index = 0;
            SpecFpsBox.SelectedIndex = index;
        }
        finally
        {
            _syncingFps = false;
        }
    }

    private void SpecFps_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_spectrumReady || _syncingFps || _applyingServerSettings) return;
        if (SpecFpsBox.SelectedItem is not string label) return;
        var fps = label == "Авто" ? "auto" : NormalizeSpectrumFps(label);
        if (fps == _spectrumFps) return;
        _spectrumFps = fps;
        ApplySpectrumFps();
        SaveSettings();
        _ = SendSpectrumConfigAsync();
    }

    private static string NormalizeFilterWindow(string? raw)
    {
        var text = (raw ?? "").Trim().ToLowerInvariant().Replace('_', '-').Replace(' ', '-');
        return text switch
        {
            "bh4" or "blackmanharris4" or "blackman-harris4" or "blackman-harris-4" => "blackman-harris-4",
            "bh7" or "blackmanharris7" or "blackman-harris7" or "blackman-harris-7" => "blackman-harris-7",
            "blackman" => "blackman",
            "hamming" => "hamming",
            "hann" or "hanning" or "hann-poisson" => "hann",
            "none" or "rectangular" => "none",
            _ => "blackman-harris-4",
        };
    }

    private static int NormalizeFilterOrder(int raw) =>
        raw == 0 || (raw >= 32 && raw <= 4096) ? raw : 0;

    private void ApplyChannelFilter()
    {
        _channelFilterWindow = NormalizeFilterWindow(_channelFilterWindow);
        _channelFilterOrder = NormalizeFilterOrder(_channelFilterOrder);
        if (SpecFilterBox == null || SpecOrderBox == null) return;
        _syncingFilter = true;
        try
        {
            var fi = Array.FindIndex(FilterWindowChoices, c => c.Key == _channelFilterWindow);
            if (fi < 0) fi = 0;
            SpecFilterBox.SelectedIndex = fi;
            var oi = Array.FindIndex(FilterOrderChoices, c => c.Value == _channelFilterOrder);
            if (oi < 0)
            {
                var items = FilterOrderChoices.Select(c => c.Label).ToList();
                var current = _channelFilterOrder.ToString(CultureInfo.InvariantCulture);
                if (!items.Contains(current)) items.Add(current);
                SpecOrderBox.ItemsSource = items;
                oi = items.IndexOf(current);
            }
            else
            {
                SpecOrderBox.ItemsSource = FilterOrderChoices.Select(c => c.Label).ToList();
            }
            SpecOrderBox.SelectedIndex = oi >= 0 ? oi : 0;
            if (SpecAudioFilterCheck != null)
                SpecAudioFilterCheck.IsChecked = _filterAudio;
        }
        finally
        {
            _syncingFilter = false;
        }
    }

    private void SpecFilter_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_spectrumReady || _syncingFilter || _applyingServerSettings) return;
        var index = SpecFilterBox.SelectedIndex;
        if (index < 0 || index >= FilterWindowChoices.Length) return;
        var value = FilterWindowChoices[index].Key;
        if (value == _channelFilterWindow) return;
        _channelFilterWindow = value;
        ApplyChannelFilter();
        SaveSettings();
        _ = SendSpectrumConfigAsync();
    }

    private void SpecOrder_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_spectrumReady || _syncingFilter || _applyingServerSettings) return;
        var label = SpecOrderBox.SelectedItem as string ?? "Авто";
        var order = 0;
        if (label != "Авто")
            int.TryParse(label, NumberStyles.Integer, CultureInfo.InvariantCulture, out order);
        order = NormalizeFilterOrder(order);
        if (order == _channelFilterOrder) return;
        _channelFilterOrder = order;
        ApplyChannelFilter();
        SaveSettings();
        _ = SendSpectrumConfigAsync();
    }

    private void SpecAudioFilter_Changed(object sender, RoutedEventArgs e)
    {
        if (!_spectrumReady || _syncingFilter || _applyingServerSettings) return;
        var enabled = SpecAudioFilterCheck?.IsChecked == true;
        if (enabled == _filterAudio) return;
        _filterAudio = enabled;
        ApplyChannelFilter();
        SaveSettings();
        _ = SendSpectrumConfigAsync();
    }

    private async Task SendSpectrumConfigAsync()
    {
        if (!_client.Connected) return;
        await SendSafe(new
        {
            type = "spectrum_config",
            fft = SelectedSpecFft(),
            avg = _waterfallAvg,
            flatten = _waterfallFlatten,
            fps = _spectrumFps,
            window = _channelFilterWindow,
            order = _channelFilterOrder,
            audio = _filterAudio,
        });
    }

    private async Task SendSpectrumSettingsAsync()
    {
        await SendSpectrumConfigAsync();
        await SendBandwidthAsync();
        var isMulti = string.Equals(_client.Hello?.Device.Driver, "multi", StringComparison.OrdinalIgnoreCase);
        if (_client.Connected && _spanHz >= 240_000 &&
            !(isMulti && ConnectedPanoramaDevices().Count >= 2))
            await SendSafe(new { type = "sample_rate", hz = _spanHz });
    }

    private double VfoFraction()
    {
        var visible = VisibleSpan;
        if (visible <= 1) return 0.5;
        return Math.Clamp(0.5 + _offsetHz / visible, 0.01, 0.99);
    }

    private void UpdateBandwidthOverlay()
    {
        if (!IsInitialized) return;
        UpdateScanOverlay();
        if (_spectrumSpan <= 1 || _bandwidthHz <= 0)
        {
            SpecBwLeft.Visibility = SpecBwRight.Visibility = Visibility.Collapsed;
            WfBwLeft.Visibility = WfBwRight.Visibility = Visibility.Collapsed;
            SpecVfoLine.Visibility = WfVfoLine.Visibility = Visibility.Collapsed;
            UpdateThresholdOverlay();
            return;
        }
        var vfo = VfoFraction();
        var half = Math.Min(0.5, (_bandwidthHz / 2.0) / VisibleSpan);
        var left = Math.Clamp(vfo - half, 0.0, 1.0);
        var right = Math.Clamp(vfo + half, 0.0, 1.0);
        PlaceOverlayLines(SpecBwLeft, SpecBwRight, SpectrumImage, left, right);
        PlaceOverlayLines(WfBwLeft, WfBwRight, WaterfallImage, left, right);
        PlaceOverlayLine(SpecVfoLine, SpectrumImage, vfo);
        PlaceOverlayLine(WfVfoLine, WaterfallImage, vfo);
        UpdateThresholdOverlay();
    }

    /* ---------------------------------------------------- scan threshold */
    // The spectrum is in dB above the mean noise density.  A modulated signal
    // that fills the demod channel with SNR = S dB raises its bins by about S
    // dB above the noise, so the yellow threshold line sits exactly at
    // squelch_db.  Because contrast/offset transform the plotted trace via
    // _displayLut, the line is positioned through the same LUT and dragging
    // converts the pointer position back through its inverse.
    private double ThresholdRelDb => _squelchDb;

    private double ThresholdRawFraction()
    {
        var range = _spectrumHi - _spectrumLo;
        if (range <= 0) return 0.0;
        return Math.Clamp((ThresholdRelDb - _spectrumLo) / range, 0.0, 1.0);
    }

    private double ThresholdYFraction()
    {
        var raw = ThresholdRawFraction();
        var idx = Math.Clamp((int)Math.Round(raw * 255.0), 0, 255);
        return _displayLut[idx] / 255.0;
    }

    private void UpdateThresholdOverlay()
    {
        if (SpecThresholdLine == null) return;
        if (_spectrumHi <= _spectrumLo || SpectrumImage == null)
        {
            SpecThresholdLine.Visibility = Visibility.Collapsed;
            if (SpecThresholdLabel != null) SpecThresholdLabel.Visibility = Visibility.Collapsed;
            return;
        }
        var w = SpectrumImage.ActualWidth;
        var h = SpectrumImage.ActualHeight;
        if (w <= 1 || h <= 1)
        {
            SpecThresholdLine.Visibility = Visibility.Collapsed;
            if (SpecThresholdLabel != null) SpecThresholdLabel.Visibility = Visibility.Collapsed;
            return;
        }
        var y = (1.0 - ThresholdYFraction()) * h;
        SpecThresholdLine.Visibility = Visibility.Visible;
        SpecThresholdLine.X1 = 0;
        SpecThresholdLine.X2 = w;
        SpecThresholdLine.Y1 = SpecThresholdLine.Y2 = y;
        if (SpecThresholdLabel != null)
        {
            SpecThresholdLabel.Visibility = Visibility.Visible;
            SpecThresholdLabel.Text = string.Format(CultureInfo.InvariantCulture,
                "поріг SNR {0:0.#} дБ", _squelchDb);
            Canvas.SetLeft(SpecThresholdLabel, double.NaN);
            Canvas.SetRight(SpecThresholdLabel, 8);
            Canvas.SetTop(SpecThresholdLabel, Math.Clamp(y - 15, 20, Math.Max(20, h - 18)));
        }
    }

    private bool IsNearThreshold(double y, double height)
    {
        if (height <= 1 || _spectrumHi <= _spectrumLo) return false;
        var ty = (1.0 - ThresholdYFraction()) * height;
        return Math.Abs(y - ty) <= 8.0;
    }

    private void SetSquelchFromY(double y, double height, bool commit)
    {
        if (height <= 1 || _spectrumHi <= _spectrumLo) return;
        var displayFrac = Math.Clamp(1.0 - y / height, 0.0, 1.0);
        // invert the display LUT: displayFrac = clamp((rawFrac - offset) * contrast, 0, 1)
        var rawFrac = _displayOffset + displayFrac / Math.Max(0.01, _displayContrast);
        rawFrac = Math.Clamp(rawFrac, 0.0, 1.0);
        var rel = _spectrumLo + rawFrac * (_spectrumHi - _spectrumLo);
        _squelchDb = Math.Round(Math.Clamp(rel, 0.0, 60.0) * 2.0) / 2.0;
        UpdateThresholdOverlay();
        if (commit) CommitThreshold();
    }

    private void CommitThreshold()
    {
        if (SquelchBox != null)
            SquelchBox.Text = _squelchDb.ToString("0.#", CultureInfo.InvariantCulture);
        SetStatus(string.Format(CultureInfo.InvariantCulture,
            "поріг SNR {0:0.#} дБ над шумом", _squelchDb));
        _ = SendProfileFromEditorAsync("збереження порогу…");
    }

    /// <summary>Mouse wheel over the spectrum changes the SNR threshold (0.5 dB steps).</summary>
    private void SpectrumImage_MouseWheel(object sender, MouseWheelEventArgs e)
    {
        if (!_spectrumReady) return;
        e.Handled = true;
        var step = e.Delta > 0 ? 0.5 : -0.5;
        var next = Math.Clamp(Math.Round((_squelchDb + step) * 2.0) / 2.0, 0.0, 60.0);
        if (Math.Abs(next - _squelchDb) < 1e-9) return;
        _squelchDb = next;
        if (SquelchBox != null)
            SquelchBox.Text = _squelchDb.ToString("0.#", CultureInfo.InvariantCulture);
        UpdateThresholdOverlay();
        SetStatus(string.Format(CultureInfo.InvariantCulture,
            "поріг SNR {0:0.#} дБ над шумом", _squelchDb));
        // Debounce profile saves while the wheel is spinning.
        if (_thresholdWheelTimer == null)
        {
            _thresholdWheelTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(250) };
            _thresholdWheelTimer.Tick += (_, _) =>
            {
                _thresholdWheelTimer?.Stop();
                CommitThreshold();
            };
        }
        _thresholdWheelTimer.Stop();
        _thresholdWheelTimer.Start();
    }

    private void ApplySquelchFromState(double squelch)
    {
        if (!double.IsFinite(squelch)) return;
        _squelchDb = Math.Clamp(squelch, 0.0, 60.0);
        if (SquelchBox != null && !SquelchBox.IsKeyboardFocusWithin)
            SquelchBox.Text = _squelchDb.ToString("0.#", CultureInfo.InvariantCulture);
        UpdateThresholdOverlay();
    }

    /// <summary>Applies the receiver/waterfall settings saved on the server.
    /// Returns false for old servers that do not send them (fallback path).</summary>
    private bool ApplyServerReceiverSettings(StateMsg state)
    {
        if (state.Fft is not int fft || fft <= 0)
        {
            if (state.SampleRate is not int savedSr || savedSr <= 0)
                return false;
        }
        _applyingServerSettings = true;
        try
        {
            if (state.BandwidthByMode != null && state.BandwidthByMode.Count > 0)
            {
                _bandwidthByMode.Clear();
                foreach (var pair in state.BandwidthByMode)
                    if (pair.Value > 0) _bandwidthByMode[pair.Key] = pair.Value / 1000.0;
            }
            if (state.BandwidthHz is int stateBw && stateBw > 0 && IsKnownMode(state.Mode))
                _bandwidthByMode[state.Mode] = stateBw / 1000.0;

            if (state.Fft is int stateFft && stateFft > 0 && SpecFftBox != null)
            {
                var fftText = stateFft.ToString(CultureInfo.InvariantCulture);
                if (SpecFftBox.Items.Contains(fftText)) SpecFftBox.SelectedItem = fftText;
            }
            if (state.SampleRate is int savedSampleRate && savedSampleRate >= 240_000)
            {
                _preferredSpanHz = savedSampleRate;
                UpdateSpanChoices(savedSampleRate);
                _spectrumSpan = _spanHz;
            }
            _syncingWaterfall = true;
            try
            {
                _waterfallAvg = Math.Clamp(state.SpectrumAvg is int avg && avg > 0 ? avg : 2, 1, 12);
                _waterfallFlatten = state.SpectrumFlatten ?? false;
                SetSpecAvgChoices(_waterfallAvg);
                if (SpecFlattenCheck != null)
                    SpecFlattenCheck.IsChecked = _waterfallFlatten;
            }
            finally
            {
                _syncingWaterfall = false;
            }
            if (!string.IsNullOrWhiteSpace(state.SpectrumFps))
            {
                _spectrumFps = NormalizeSpectrumFps(state.SpectrumFps);
                ApplySpectrumFps();
            }
            if (!string.IsNullOrWhiteSpace(state.ChannelFilterWindow))
                _channelFilterWindow = NormalizeFilterWindow(state.ChannelFilterWindow);
            if (state.ChannelFilterOrder is int stateOrder)
                _channelFilterOrder = NormalizeFilterOrder(stateOrder);
            if (state.FilterAudio is bool stateAudio)
                _filterAudio = stateAudio;
            ApplyChannelFilter();
            if (state.SquelchDb is double stateSquelch && stateSquelch > 0)
                _squelchDb = Math.Clamp(stateSquelch, 0.0, 60.0);
            ApplySquelchFromState(_squelchDb);
            var mode = IsKnownMode(state.Mode) ? state.Mode : "nfm";
            ApplyModeBandwidth(mode);
            SyncBandwidthFields();
            UpdateThresholdOverlay();
            SaveSettings();
            return true;
        }
        finally
        {
            _applyingServerSettings = false;
        }
    }

    private void SetSpecAvgChoices(int current)
    {
        if (SpecAvgBox == null) return;
        current = Math.Clamp(current, 1, 12);
        var values = new SortedSet<int> { 1, 2, 3, 4, 6, 8, 10, 12 };
        values.Add(current);
        SpecAvgBox.ItemsSource = values
            .Select(v => v.ToString(CultureInfo.InvariantCulture)).ToList();
        SpecAvgBox.SelectedItem = current.ToString(CultureInfo.InvariantCulture);
    }

    private void SpecAvg_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_spectrumReady || _syncingWaterfall || _applyingServerSettings) return;
        if (SpecAvgBox?.SelectedItem is not string text || !int.TryParse(text, out var avg)) return;
        _waterfallAvg = Math.Clamp(avg, 1, 12);
        SaveSettings();
        _ = SendSpectrumConfigAsync();
    }

    private void SpecFlatten_Changed(object sender, RoutedEventArgs e)
    {
        if (!_spectrumReady || _syncingWaterfall || _applyingServerSettings) return;
        _waterfallFlatten = SpecFlattenCheck?.IsChecked == true;
        SaveSettings();
        _ = SendSpectrumConfigAsync();
    }

    private void DisplayAuto_Click(object sender, RoutedEventArgs e)
    {
        if (_lastSpectrumBins == null || _lastSpectrumBins.Length == 0) return;
        var sorted = _lastSpectrumBins.Select(b => (int)b).OrderBy(v => v).ToArray();
        var noise = sorted[(int)(sorted.Length * 0.35)] / 255.0;
        var peak = sorted[Math.Min(sorted.Length - 1, (int)(sorted.Length * 0.995))] / 255.0;
        double contrast = 1.0, offset = 0.0;
        if (peak - noise > 0.02)
        {
            const double targetLow = 0.04, targetHigh = 0.92;
            contrast = Math.Clamp((targetHigh - targetLow) / (peak - noise), 0.5, 4.0);
            offset = Math.Clamp(noise - targetLow / contrast, -0.5, 0.9);
        }
        ApplyDisplayValues(_displayZoom, contrast, offset);
        SaveSettings();
    }

    private static void PlaceOverlayLine(Line line, FrameworkElement host, double fraction)
    {
        var w = host.ActualWidth;
        var h = host.ActualHeight;
        if (w <= 0 || h <= 0)
        {
            line.Visibility = Visibility.Collapsed;
            return;
        }
        line.Visibility = Visibility.Visible;
        line.X1 = line.X2 = fraction * w;
        line.Y1 = 0;
        line.Y2 = h;
    }

    private static void PlaceOverlayLines(Line left, Line right,
        FrameworkElement host, double f1, double f2)
    {
        var w = host.ActualWidth;
        var h = host.ActualHeight;
        if (w <= 0 || h <= 0)
        {
            left.Visibility = Visibility.Collapsed;
            right.Visibility = Visibility.Collapsed;
            return;
        }
        left.Visibility = Visibility.Visible;
        right.Visibility = Visibility.Visible;
        left.X1 = left.X2 = f1 * w;
        right.X1 = right.X2 = f2 * w;
        left.Y1 = right.Y1 = 0;
        left.Y2 = right.Y2 = h;
    }

    private void SpectrumImage_SizeChanged(object sender, SizeChangedEventArgs e)
    {
        UpdateBandwidthOverlay();
        UpdateFrequencyScale();
    }

    /* -------------------------------------------------------------- tuning */

    private async void SpecTune_Click(object sender, RoutedEventArgs e)
    {
        if (!TryParseDouble(SpecFreqBox.Text, out var mhz) || mhz <= 0)
        {
            SetStatus("Некоректна частота");
            return;
        }
        var mode = SpecModeBox.SelectedItem as string ?? TuneMode.SelectedItem as string ?? "nfm";
        await TuneManualAsync(mhz, mode);
    }

    private async void SpecTuneUp_Click(object sender, RoutedEventArgs e) =>
        await StepTuneBoxAsync(SpecFreqBox, +1);

    private async void SpecTuneDown_Click(object sender, RoutedEventArgs e) =>
        await StepTuneBoxAsync(SpecFreqBox, -1);

    /// <summary>Bring the frequency/mode controls in sync with the server
    /// (used after connect and when the server resumes listening after a
    /// restart or dongle reconnect).</summary>
    private void SyncTuningFromState(StateMsg state, bool force = false, bool sendBandwidth = true)
    {
        if (state.Freq <= 0) return;
        if (!force && (TuneFreq.IsKeyboardFocusWithin || SpecFreqBox.IsKeyboardFocusWithin)) return;
        var mode = IsKnownMode(state.Mode) ? state.Mode : "nfm";
        var text = (state.Freq / 1e6).ToString("0.0000", CultureInfo.InvariantCulture);
        _tunedFreq = state.Freq;
        _offsetHz = state.OffsetHz;
        var lo = state.LoFreq > 0 ? state.LoFreq : (long)Math.Round(state.Freq - state.OffsetHz);
        if (lo > 0) _spectrumFreq = lo;
        TuneFreq.Text = text;
        SpecFreqBox.Text = text;
        var modeChanged = !string.Equals(SpecModeBox.SelectedItem as string, mode,
            StringComparison.OrdinalIgnoreCase);
        if (modeChanged)
        {
            _syncingMode = true;
            try
            {
                TuneMode.SelectedItem = mode;
                SpecModeBox.SelectedItem = mode;
            }
            finally
            {
                _syncingMode = false;
            }
            ApplyModeBandwidth(mode);
            if (sendBandwidth && _client.Connected && _settingsLoaded)
                _ = SendBandwidthAsync();
        }
        UpdateBandwidthOverlay();
        UpdateFrequencyScale();
    }

    private async Task TuneManualAsync(double mhz, string mode)
    {
        if (mhz < 0.1) mhz = 0.1;
        if (mhz > 9000.0) mhz = 9000.0;
        var text = mhz.ToString("0.0000", CultureInfo.InvariantCulture);
        _syncingMode = true;
        try
        {
            TuneFreq.Text = text;
            SpecFreqBox.Text = text;
            TuneMode.SelectedItem = mode;
            SpecModeBox.SelectedItem = mode;
        }
        finally
        {
            _syncingMode = false;
        }
        ApplyModeBandwidth(mode);
        _offsetHz = 0;
        _tunedFreq = (long)Math.Round(mhz * 1e6);
        UpdateBandwidthOverlay();
        _manualRecording = false;
        ApplyRecordButton();
        await SendSafe(new { type = "tune", freq = (long)Math.Round(mhz * 1e6), mode });
        await SendBandwidthAsync();
        SaveSettings();
        SetStatus(string.Format(CultureInfo.InvariantCulture, "налаштовано {0:0.0000} МГц", mhz));
    }

    /// <summary>Click on the waterfall: move the software VFO (white line and
    /// pass-band) to the clicked frequency; the panorama itself does not move.</summary>
    private async Task TuneFromSpectrumAsync(double fraction)
    {
        if (ScannerActive) return;
        fraction = Math.Clamp(fraction, 0, 1);
        if (_spectrumFreq <= 0 || _spectrumSpan <= 0) return;
        var visible = VisibleSpan;
        var offset = (fraction - 0.5) * visible;
        var limit = visible * 0.47;
        offset = Math.Clamp(offset, -limit, limit);
        var target = (long)Math.Round((_spectrumFreq + offset) / 100.0) * 100;
        if (target < 100_000) target = 100_000;
        var off = target - _spectrumFreq;
        _offsetHz = off;
        _tunedFreq = target;
        UpdateBandwidthOverlay();
        var text = (target / 1e6).ToString("0.0000", CultureInfo.InvariantCulture);
        TuneFreq.Text = text;
        SpecFreqBox.Text = text;
        _manualRecording = false;
        ApplyRecordButton();
        await SendSafe(new { type = "offset", hz = off });
        SaveSettings();
        SetStatus(string.Format(CultureInfo.InvariantCulture, "налаштовано {0:0.0000} МГц", target / 1e6));
    }

    /* -------------------------------------------------- pointer / dragging */

    private void SpectrumPointerDown(object sender, MouseButtonEventArgs e)
    {
        if (sender is not FrameworkElement element || element.ActualWidth <= 0) return;
        if (_spectrumFreq <= 0 || _spectrumSpan <= 0) return;
        var x = e.GetPosition(element).X;
        var width = element.ActualWidth;
        var y = e.GetPosition(element).Y;
        var height = element.ActualHeight;
        var vfo = VfoFraction() * width;
        var half = Math.Min(0.5, (_bandwidthHz / 2.0) / VisibleSpan) * width;
        var leftX = vfo - half;
        var rightX = vfo + half;
        var grab = EdgeGrabPx(half);

        // grab the yellow squelch threshold line on the spectrum plot
        if (ReferenceEquals(sender, SpectrumImage) && IsNearThreshold(y, height))
        {
            _pointerMode = PointerThreshold;
            _dragEdge = 0;
            element.CaptureMouse();
            e.Handled = true;
            return;
        }

        // grab a pass-band edge -> drag the channel width
        var leftDist = Math.Abs(x - leftX);
        var rightDist = Math.Abs(x - rightX);
        if (leftDist <= grab || rightDist <= grab)
        {
            _pointerMode = PointerBandwidth;
            _dragEdge = leftDist <= rightDist ? -1 : +1;
            element.CaptureMouse();
            e.Handled = true;
            return;
        }

        // otherwise: a click tunes the VFO on release, a drag grabs and moves
        // the panorama with the mouse (the frequency under the cursor follows it)
        EndPanVisual();
        _pointerMode = PointerClickPending;
        _dragEdge = 0;
        _pointerStartX = x;
        _panStartLo = _spectrumFreq;
        _panTargetLo = _spectrumFreq;
        _panBaseOffset = _offsetHz;
        _panTargetOffset = _offsetHz;
        _lastPanSendMs = 0;
        _clickFraction = Math.Clamp(x / width, 0, 1);
        element.CaptureMouse();
    }

    private void SpectrumPointerMove(object sender, MouseEventArgs e)
    {
        if (sender is not FrameworkElement element || element.ActualWidth <= 0) return;
        var width = element.ActualWidth;
        var x = e.GetPosition(element).X;
        var fraction = Math.Clamp(x / width, 0, 1);

        if (_pointerMode == PointerThreshold)
        {
            SetSquelchFromY(e.GetPosition(element).Y, element.ActualHeight, commit: false);
            element.Cursor = Cursors.SizeNS;
            return;
        }

        if (_pointerMode == PointerBandwidth)
        {
            var visible = VisibleSpan;
            if (visible <= 0) return;
            var offsetHz = Math.Abs(fraction - VfoFraction()) * visible;
            var bandwidth = (int)Math.Round(offsetHz * 2.0 / 100.0) * 100;
            var mode = SpecModeBox?.SelectedItem as string ?? TuneMode?.SelectedItem as string ?? "nfm";
            var minBandwidth = 1000;
            var maxBandwidth = (int)Math.Min(250_000, visible * 0.98);
            if (BandwidthChoices.TryGetValue(mode, out var choices) && choices.Length > 0)
            {
                minBandwidth = Math.Max(minBandwidth, (int)Math.Round(choices.Min() * 1000.0));
                // Dragging the pass-band edge must stay within the mode's
                // selectable widths: otherwise an accidental drag in NFM
                // could persist e.g. 104 kHz and make the scanner listen to
                // eight times more noise than the channel actually occupies.
                maxBandwidth = Math.Min(
                    maxBandwidth,
                    Math.Max(minBandwidth, (int)Math.Round(choices.Max() * 1000.0)));
            }
            bandwidth = Math.Max(minBandwidth, Math.Min(maxBandwidth, bandwidth));
            if (bandwidth != _bandwidthHz)
            {
                _bandwidthHz = bandwidth;
                UpdateBandwidthOverlay();
                ThrottledSendBandwidth();
            }
            return;
        }

        if (_pointerMode == PointerClickPending || _pointerMode == PointerPan)
        {
            var dx = x - _pointerStartX;
            if (ScannerActive)
            {
                // While the scanner is running, dragging the waterfall must
                // not switch the receiver to manual listen or stop the scan.
                _pointerMode = PointerNone;
                EndPanVisual();
                if (element.IsMouseCaptured) element.ReleaseMouseCapture();
                element.Cursor = Cursors.Cross;
                return;
            }
            if (_pointerMode == PointerClickPending)
            {
                if (Math.Abs(dx) < 5.0) return;
                _pointerMode = PointerPan;
                BeginPanVisual();
            }
            element.Cursor = Cursors.SizeWE;
            // Move the panorama in the same direction as the mouse: the
            // frequency grabbed at the press point stays under the cursor.
            UpdatePanPreview(dx, width);
            var now = Environment.TickCount64;
            if (now - _lastPanSendMs >= 100)
            {
                _lastPanSendMs = now;
                SendPanTune(_panTargetLo, _panTargetOffset);
            }
            return;
        }

        var vfoPx = VfoFraction() * width;
        var halfPx = Math.Min(0.5, (_bandwidthHz / 2.0) / Math.Max(1.0, VisibleSpan)) * width;
        var edgeGrab = EdgeGrabPx(halfPx);
        var nearEdge = Math.Abs(x - (vfoPx - halfPx)) <= edgeGrab ||
                       Math.Abs(x - (vfoPx + halfPx)) <= edgeGrab;
        var py = e.GetPosition(element).Y;
        var nearThreshold = ReferenceEquals(sender, SpectrumImage) &&
                            IsNearThreshold(py, element.ActualHeight);
        element.Cursor = nearEdge ? Cursors.SizeWE : nearThreshold ? Cursors.SizeNS : Cursors.Cross;
        UpdateHover(fraction);
    }

    private async void SpectrumPointerUp(object sender, MouseButtonEventArgs e)
    {
        var mode = _pointerMode;
        _pointerMode = PointerNone;
        _dragEdge = 0;
        if (mode == PointerNone) return;
        if (sender is FrameworkElement element)
        {
            if (mode == PointerThreshold && element.ActualHeight > 0)
                SetSquelchFromY(e.GetPosition(element).Y, element.ActualHeight, commit: false);
            if (element.IsMouseCaptured) element.ReleaseMouseCapture();
            if (mode == PointerBandwidth || mode == PointerPan) element.Cursor = Cursors.Cross;
        }
        if (mode == PointerThreshold)
        {
            CommitThreshold();
        }
        else if (mode == PointerBandwidth)
        {
            CommitDraggedBandwidth();
        }
        else if (mode == PointerPan)
        {
            if (sender is FrameworkElement panElement && panElement.ActualWidth > 0)
                UpdatePanPreview(e.GetPosition(panElement).X - _pointerStartX, panElement.ActualWidth);
            _panReleased = true;
            _panReleaseMs = Environment.TickCount64;
            SendPanTune(_panTargetLo, _panTargetOffset);
            SaveSettings();
            SetStatus(string.Format(CultureInfo.InvariantCulture,
                "панорама: центр {0:0.0000} МГц", _panTargetLo / 1e6));
        }
        else if (mode == PointerClickPending)
        {
            if (!ScannerActive)
                await TuneFromSpectrumAsync(_clickFraction);
        }
    }

    private void SpectrumPointerLost(object sender, MouseEventArgs e)
    {
        var mode = _pointerMode;
        if (mode == PointerNone) return;
        _pointerMode = PointerNone;
        _dragEdge = 0;
        if (mode == PointerThreshold) CommitThreshold();
        else if (mode == PointerBandwidth) CommitDraggedBandwidth();
        else if (mode == PointerPan)
        {
            _panReleased = true;
            _panReleaseMs = Environment.TickCount64;
            SendPanTune(_panTargetLo, _panTargetOffset);
            SaveSettings();
        }
    }

    /* ------------------------------------------------- grab-pan preview */

    private void BeginPanVisual()
    {
        _panVisualActive = true;
        _panReleased = false;
        _panReleaseMs = 0;
        _panShiftPx = 0;
        _panBaseOffset = _offsetHz;
        _panTargetOffset = _panBaseOffset;
        _panTargetLo = _spectrumFreq;
        _panBaseWaterfall = _waterfallPixels != null ? (byte[])_waterfallPixels.Clone() : null;
    }

    private void EndPanVisual()
    {
        _panVisualActive = false;
        _panReleased = false;
        _panReleaseMs = 0;
        _panShiftPx = 0;
        _panBaseWaterfall = null;
    }

    private void UpdatePanPreview(double dxPx, double width)
    {
        if (!_panVisualActive || width <= 0) return;
        _panShiftPx = dxPx;
        // Dragging right moves the panorama right -> the hardware centre (LO)
        // moves to lower frequencies, so the grabbed frequency stays under
        // the cursor and remains there after release.
        var deltaHz = dxPx / width * VisibleSpan;
        var target = (long)Math.Round((_panStartLo - deltaHz) / 100.0) * 100;
        if (target < 100_000) target = 100_000;
        _panTargetLo = target;
        _panTargetOffset = _panBaseOffset;
        var tuned = (long)Math.Round(target + _panTargetOffset);
        _tunedFreq = tuned;
        _offsetHz = _panTargetOffset;
        var text = (tuned / 1e6).ToString("0.0000", CultureInfo.InvariantCulture);
        TuneFreq.Text = text;
        SpecFreqBox.Text = text;
        if (_lastSpectrumMsg != null)
        {
            RenderSpectrum(_lastSpectrumMsg, advanceWaterfall: false, shiftPx: dxPx,
                centerOverride: target, offsetOverride: _panTargetOffset);
            RenderShiftedWaterfall((int)Math.Round(dxPx));
        }
    }

    private void RenderShiftedWaterfall(int shiftPx)
    {
        if (_panBaseWaterfall == null || _waterfallPixels == null ||
            _waterfallBitmap == null) return;
        const int stride = SpectrumWidth * 4;
        var wf = _waterfallPixels;
        var src = _panBaseWaterfall;
        FillBackground(wf, SpectrumWidth, WaterfallHeight, 10, 15, 23);
        if (shiftPx >= 0)
        {
            if (shiftPx < SpectrumWidth)
            {
                var copyW = SpectrumWidth - shiftPx;
                for (var y = 0; y < WaterfallHeight; y++)
                    Buffer.BlockCopy(src, y * stride, wf, y * stride + shiftPx * 4, copyW * 4);
            }
        }
        else
        {
            var s = -shiftPx;
            if (s < SpectrumWidth)
            {
                var copyW = SpectrumWidth - s;
                for (var y = 0; y < WaterfallHeight; y++)
                    Buffer.BlockCopy(src, y * stride + s * 4, wf, y * stride, copyW * 4);
            }
        }
        PushBitmap(_waterfallBitmap, wf, SpectrumWidth, WaterfallHeight);
    }

    private void SendPanTune(long centerHz, double offsetHz)
    {
        if (ScannerActive) return;
        var mode = SpecModeBox.SelectedItem as string ?? TuneMode.SelectedItem as string ?? "nfm";
        var off = (long)Math.Round(offsetHz / 100.0) * 100;
        _offsetHz = off;
        _tunedFreq = centerHz + off;
        var text = (_tunedFreq / 1e6).ToString("0.0000", CultureInfo.InvariantCulture);
        TuneFreq.Text = text;
        SpecFreqBox.Text = text;
        _manualRecording = false;
        ApplyRecordButton();
        if (_client.Connected)
            _ = SendPanTuneAsync(centerHz, mode, off);
    }

    private async Task SendPanTuneAsync(long centerHz, string mode, long offsetHz)
    {
        await SendSafe(new { type = "tune", freq = centerHz, mode });
        if (offsetHz != 0)
            await SendSafe(new { type = "offset", hz = offsetHz });
    }

    private static double EdgeGrabPx(double halfPx) =>
        Math.Min(8.0, Math.Max(2.5, halfPx * 0.45));

    private void CommitDraggedBandwidth()
    {
        var mode = (SpecModeBox.SelectedItem as string) ?? "nfm";
        var minKhz = BandwidthChoices.TryGetValue(mode, out var choices) && choices.Length > 0
            ? choices.Min()
            : 1.0;
        var minHz = Math.Max(1000, (int)Math.Round(minKhz * 1000.0));
        if (_bandwidthHz < minHz) _bandwidthHz = minHz;
        _bandwidthByMode[mode] = _bandwidthHz / 1000.0;
        // rebuilds the combo list with the dragged value as a selectable entry
        ApplyModeBandwidth(mode);
        SaveSettings();
        if (_client.Connected)
            _ = SendSafe(new { type = "bandwidth", hz = _bandwidthHz, mode });
    }

    /* ------------------------------------------------------------ keyboard */

    private async void TuneFreq_PreviewKeyDown(object sender, KeyEventArgs e)
    {
        if ((e.Key is Key.Up or Key.Down) && e.KeyboardDevice.Modifiers == ModifierKeys.None)
        {
            e.Handled = true;
            await StepTuneBoxAsync(TuneFreq, e.Key == Key.Up ? +1 : -1);
            return;
        }
        if (e.Key != Key.Enter && e.Key != Key.Return) return;
        e.Handled = true;
        if (!TryParseDouble(TuneFreq.Text, out var mhz) || mhz <= 0)
        {
            SetStatus("Некоректна частота");
            return;
        }
        var mode = TuneMode.SelectedItem as string ?? "nfm";
        await TuneManualAsync(mhz, mode);
    }

    private async void SpecFreq_PreviewKeyDown(object sender, KeyEventArgs e)
    {
        if ((e.Key is Key.Up or Key.Down) && e.KeyboardDevice.Modifiers == ModifierKeys.None)
        {
            e.Handled = true;
            await StepTuneBoxAsync(SpecFreqBox, e.Key == Key.Up ? +1 : -1);
            return;
        }
        if (e.Key != Key.Enter && e.Key != Key.Return) return;
        e.Handled = true;
        if (!TryParseDouble(SpecFreqBox.Text, out var mhz) || mhz <= 0)
        {
            SetStatus("Некоректна частота");
            return;
        }
        var mode = SpecModeBox.SelectedItem as string ?? TuneMode.SelectedItem as string ?? "nfm";
        await TuneManualAsync(mhz, mode);
    }

    /* --------------------------------------------------------------- hover */

    private void Spectrum_MouseLeave(object sender, MouseEventArgs e)
    {
        if (SpecHover != null) SpecHover.Text = "";
    }

    private void UpdateHover(double fraction)
    {
        if (_spectrumFreq <= 0 || SpecHover == null) return;
        fraction = Math.Clamp(fraction, 0, 1);
        var freq = _spectrumFreq + (fraction - 0.5) * VisibleSpan;
        SpecHover.Text = string.Format(CultureInfo.InvariantCulture, "{0:0.0000} МГц", freq / 1e6);
    }
}
