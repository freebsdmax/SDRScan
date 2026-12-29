// SPDX-License-Identifier: GPL-3.0-or-later
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Shapes;

namespace SdrScan.Wpf;

/// <summary>
/// Spectrum/waterfall overlays that show what the scanner is doing right now:
///  - the tile / frequency range currently being scanned ("scan_tile" in state),
///    drawn as a translucent cyan band + bracket along the top of the plot and
///    thin edges on the waterfall, with a label like «Скан: 76.0–118.0 МГц» or
///    «Пошук: 98.0 МГц ±10 МГц»;
///  - wideband virtual channels ("active_channels" in state): candidates that
///    are still being verified (amber dashed line, «Кандидат …») and channels
///    that are already being recorded (solid red line + dot, «● ЗАПИС …»);
///  - one compact info strip below the waterfall with the same data as text.
/// Everything is mapped to X with the displayed spectrum centre / visible span
/// (the same mapping used by the VFO line and the frequency scale), so zoom and
/// pan previews are respected. Overlays are never hit-testable.
/// </summary>
public partial class MainWindow
{
    private const double ScanLabelRowTop = 6;
    private const double ScanLabelRowStep = 18;

    private static readonly FontFamily ScanOverlayFont = new("Segoe UI");

    private static readonly Brush ScanTileFill = FrozenBrush(0x24, 0x4F, 0xC3, 0xF7);
    private static readonly Brush ScanTileFullFill = FrozenBrush(0x14, 0x4F, 0xC3, 0xF7);
    private static readonly Brush ScanTileTopBar = FrozenBrush(0xE6, 0x4F, 0xC3, 0xF7);
    private static readonly Brush ScanTileEdge = FrozenBrush(0xA6, 0x4F, 0xC3, 0xF7);
    private static readonly Brush WfScanTileFill = FrozenBrush(0x16, 0x4F, 0xC3, 0xF7);
    private static readonly Brush WfScanTileEdge = FrozenBrush(0x99, 0x4F, 0xC3, 0xF7);
    private static readonly Brush ScanLabelBg = FrozenBrush(0xEB, 0x0B, 0x10, 0x16);
    private static readonly Brush ScanLabelText = FrozenBrush(0xFF, 0xC6, 0xEC, 0xFF);

    private static readonly Brush CandidateLine = FrozenBrush(0xF0, 0xFF, 0xC8, 0x57);
    private static readonly Brush CandidateLabelBg = FrozenBrush(0xE8, 0x16, 0x12, 0x0A);
    private static readonly Brush CandidateLabelText = FrozenBrush(0xFF, 0xFF, 0xDC, 0x8F);

    private static readonly Brush RecordingFill = FrozenBrush(0x1A, 0xFF, 0x5D, 0x5D);
    private static readonly Brush RecordingGlow = FrozenBrush(0x38, 0xFF, 0x5D, 0x5D);
    private static readonly Brush RecordingLine = FrozenBrush(0xFF, 0xFF, 0x5D, 0x5D);
    private static readonly Brush RecordingLabelBg = FrozenBrush(0xEE, 0x22, 0x0C, 0x0E);
    private static readonly Brush RecordingLabelText = FrozenBrush(0xFF, 0xFF, 0xD2, 0xD2);
    private static readonly Brush RecordingDotStroke = FrozenBrush(0xFF, 0xFF, 0xF2, 0xF2);

    private ScanTile? _scanTile;
    private List<ActiveChannel> _activeChannels = new();
    private string _scanOverlayKey = "";
    private string _scanInfoKey = "";
    private bool _scanInfoShown;
    // Label controls are reused so their UI Automation peers stay stable while
    // candidate lists change; only geometry shapes are rebuilt on each change.
    private readonly List<Border> _scanLabelPool = new();

    private readonly record struct ScanLabelSpec(string Text, Brush Border, Brush Foreground, Brush Background,
        bool SemiBold, double PreferredX, double? AtMarkerX);

    private static SolidColorBrush FrozenBrush(byte a, byte r, byte g, byte b)
    {
        var brush = new SolidColorBrush(Color.FromArgb(a, r, g, b));
        brush.Freeze();
        return brush;
    }

    private static bool IsRecordingChannel(ActiveChannel channel) =>
        string.Equals(channel.State, "recording", StringComparison.OrdinalIgnoreCase);

    private static bool IsCandidateChannel(ActiveChannel channel) =>
        string.Equals(channel.State, "candidate", StringComparison.OrdinalIgnoreCase);

    private static string SnrKey(double? snr) =>
        snr is double value && double.IsFinite(value)
            ? Math.Round(value, 1).ToString("0.0", CultureInfo.InvariantCulture)
            : "";

    /* ------------------------------------------------------ number formats */

    private static string TrimNumber(double value, int minDecimals, int maxDecimals)
    {
        if (!double.IsFinite(value)) return "—";
        var rounded = Math.Round(value, maxDecimals);
        var text = rounded.ToString("F" + maxDecimals.ToString(CultureInfo.InvariantCulture),
            CultureInfo.InvariantCulture);
        if (maxDecimals > minDecimals && text.Contains('.'))
        {
            text = text.TrimEnd('0');
            var dot = text.IndexOf('.');
            var keep = dot >= 0 ? text.Length - dot - 1 : 0;
            if (keep < minDecimals)
            {
                if (dot < 0) text += ".";
                for (; keep < minDecimals; keep++) text += "0";
            }
            if (dot >= 0 && text.EndsWith(".", StringComparison.Ordinal)) text = text[..^1];
        }
        return text;
    }

    private static string FormatMhzTrim(double hz, int minDecimals, int maxDecimals = 3) =>
        TrimNumber(hz / 1e6, minDecimals, maxDecimals);

    private static int RangeDecimals(double spanHz)
    {
        if (spanHz >= 2e6) return 1;
        if (spanHz >= 0.2e6) return 2;
        return 3;
    }

    private static string FormatMhzRange(double loHz, double hiHz)
    {
        var decimals = RangeDecimals(Math.Abs(hiHz - loHz));
        var format = "F" + decimals.ToString(CultureInfo.InvariantCulture);
        return (loHz / 1e6).ToString(format, CultureInfo.InvariantCulture) + "–" +
               (hiHz / 1e6).ToString(format, CultureInfo.InvariantCulture) + " МГц";
    }

    private static string FormatSpan(double hz)
    {
        hz = Math.Abs(hz);
        return hz >= 1e6
            ? TrimNumber(hz / 1e6, 0, 2) + " МГц"
            : TrimNumber(hz / 1e3, 0, 2) + " кГц";
    }

    /// <summary>Normalises tile bounds; falls back to centre ± span/2 for malformed tiles.</summary>
    private static bool TryGetScanTileBounds(ScanTile tile, out double lo, out double hi,
        out double center, out double span)
    {
        lo = Math.Min(tile.LowHz, tile.HighHz);
        hi = Math.Max(tile.LowHz, tile.HighHz);
        center = tile.CenterHz > 0 ? tile.CenterHz : (tile.EntryFreq ?? 0);
        span = tile.SpanHz > 0 ? tile.SpanHz : 0;
        if (!(hi > lo) || !double.IsFinite(lo) || !double.IsFinite(hi))
        {
            if (!(span > 0) || !(center > 0)) return false;
            lo = center - span / 2.0;
            hi = center + span / 2.0;
        }
        if (!(center > 0)) center = (lo + hi) / 2.0;
        if (!(span > 0)) span = hi - lo;
        if (!(hi > lo)) return false;
        lo = Math.Max(0.0, lo);
        return hi > lo;
    }

    /// <summary>One-line description of the tile for the info strip.</summary>
    private static string? FormatScanTileInfo(ScanTile tile)
    {
        if (!TryGetScanTileBounds(tile, out var lo, out var hi, out var center, out _)) return null;
        var width = hi - lo;
        if (tile.BandSearch)
        {
            var entry = tile.EntryFreq is double e && e > 0 ? e : center;
            return string.Format(CultureInfo.InvariantCulture,
                "Пошук по смузі: {0} МГц ±{1} ({2})",
                FormatMhzTrim(entry, 1), FormatSpan(width / 2.0), FormatMhzRange(lo, hi));
        }
        var decimals = RangeDecimals(width);
        return string.Format(CultureInfo.InvariantCulture,
            "Смуга сканування: {0} (центр {1} МГц, {2})",
            FormatMhzRange(lo, hi), FormatMhzTrim(center, decimals), FormatSpan(width));
    }

    /// <summary>Label painted on the spectrum plot over the scanned range.</summary>
    private static string? FormatScanTileLabel(ScanTile tile, bool clippedLeft, bool clippedRight)
    {
        if (!TryGetScanTileBounds(tile, out var lo, out var hi, out var center, out _)) return null;
        string text;
        if (tile.BandSearch)
        {
            var entry = tile.EntryFreq is double e && e > 0 ? e : center;
            text = string.Format(CultureInfo.InvariantCulture,
                "Пошук: {0} МГц ±{1}", FormatMhzTrim(entry, 1), FormatSpan((hi - lo) / 2.0));
        }
        else
        {
            text = "Скан: " + FormatMhzRange(lo, hi);
        }
        if (clippedLeft) text = "◀ " + text;
        if (clippedRight) text += " ▶";
        return text;
    }

    private static string FormatScanTileDetail(ScanTile tile)
    {
        if (!TryGetScanTileBounds(tile, out var lo, out var hi, out var center, out _))
            return "Скан: немає даних";
        var sb = new StringBuilder();
        sb.Append(tile.BandSearch ? "Пошук по смузі" : "Смуга сканування");
        sb.Append(": ").Append(FormatMhzRange(lo, hi));
        sb.Append(" (центр ").Append(FormatMhzTrim(center, 1)).Append(" МГц, ").Append(FormatSpan(hi - lo)).Append(')');
        if (tile.EntryFreq is double entry && entry > 0 && tile.BandSearch)
            sb.Append(" · вхід ").Append(FormatMhzTrim(entry, 1)).Append(" МГц");
        if (!string.IsNullOrWhiteSpace(tile.Mode))
            sb.Append(" · ").Append(tile.Mode.ToUpperInvariant());
        if (!string.IsNullOrWhiteSpace(tile.Name))
            sb.Append(" · «").Append(tile.Name!.Trim()).Append('»');
        return sb.ToString();
    }

    private static string FormatChannelDetail(ActiveChannel channel)
    {
        var sb = new StringBuilder();
        sb.Append(FormatMhzTrim(channel.Freq, 1)).Append(" МГц");
        if (!string.IsNullOrWhiteSpace(channel.Mode))
            sb.Append(' ').Append(channel.Mode.ToUpperInvariant());
        if (!string.IsNullOrWhiteSpace(channel.GateKind))
        {
            sb.Append(" · gate ").Append(channel.GateKind);
            if (channel.SharePct is double sharePct && double.IsFinite(sharePct))
                sb.Append(string.Format(
                    CultureInfo.InvariantCulture,
                    " {0:0}% ({1:0.00}/{2:0.00} с)",
                    sharePct, channel.SignalMs / 1000.0, channel.EvalMs / 1000.0));
        }
        var demod = channel.Snr is double snr && double.IsFinite(snr) ? snr : (double?)null;
        var spectral = channel.SpectralSnr is double spec && double.IsFinite(spec) ? spec : (double?)null;
        if (IsCandidateChannel(channel) && spectral is double spectralSnr)
        {
            // Candidate: selection SNR first (what the label shows), then demod SNR.
            sb.Append(string.Format(CultureInfo.InvariantCulture, " · спектр SNR {0:0.0} дБ", spectralSnr));
            if (demod is double demodSnr)
                sb.Append(string.Format(CultureInfo.InvariantCulture, ", демод {0:0.0} дБ", demodSnr));
        }
        else
        {
            if (demod is double demodSnr)
                sb.Append(string.Format(CultureInfo.InvariantCulture, " · SNR {0:0.0} дБ", demodSnr));
            if (spectral is double spectralOnly)
                sb.Append(string.Format(CultureInfo.InvariantCulture, " · спектр SNR {0:0.0} дБ", spectralOnly));
        }
        if (!string.IsNullOrWhiteSpace(channel.Name))
            sb.Append(" · «").Append(channel.Name!.Trim()).Append('»');
        if (channel.BandSearch) sb.Append(" · пошук по смузі");
        return sb.ToString();
    }

    private static string JoinChannelFreqs(List<ActiveChannel> channels, int max)
    {
        var shown = channels.Take(max).Select(c => FormatMhzTrim(c.Freq, 1));
        var text = string.Join(", ", shown);
        if (channels.Count > max) text += $" … (+{channels.Count - max})";
        return text + " МГц";
    }

    private static string FormatChannelSnr(double? snr)
    {
        return snr is double value && double.IsFinite(value) && value > 0.05
            ? string.Format(CultureInfo.InvariantCulture, " · SNR {0:0.0} дБ", value)
            : "";
    }

    /// <summary>SNR shown on a candidate label: spectral selection SNR, falling back to demod SNR.</summary>
    private static double? CandidateDisplaySnr(ActiveChannel channel) =>
        channel.SpectralSnr is double spectral && double.IsFinite(spectral)
            ? spectral
            : channel.Snr;

    private static string FormatChannelLabel(ActiveChannel channel, bool recording) =>
        recording
            ? $"● ЗАПИС {FormatMhzTrim(channel.Freq, 1)}{FormatChannelSnr(channel.Snr)}"
            : $"Кандидат {FormatMhzTrim(channel.Freq, 1)}{FormatChannelSnr(CandidateDisplaySnr(channel))}";

    /* ------------------------------------------------------- info text strip */

    private void UpdateScanInfoBar()
    {
        if (ScanInfoBar == null || ScanInfoScan == null || ScanInfoCandidates == null ||
            ScanInfoRecordings == null) return;
        var tile = _scanTile;
        var active = _activeChannels
            .Where(c => c != null && c.Freq > 0 && double.IsFinite(c.Freq) &&
                        (IsRecordingChannel(c) || IsCandidateChannel(c)))
            .ToList();
        var candidates = active.Where(IsCandidateChannel).OrderBy(c => c.Freq).ToList();
        var recordings = active.Where(IsRecordingChannel).OrderBy(c => c.Freq).ToList();
        var key = BuildScanInfoKey(tile, candidates, recordings);
        var shown = tile != null || candidates.Count + recordings.Count > 0;
        if (key == _scanInfoKey && shown == _scanInfoShown) return;
        _scanInfoKey = key;
        _scanInfoShown = shown;

        var scanText = tile != null ? FormatScanTileInfo(tile) : null;
        var candidateText = candidates.Count > 0 ? "Кандидати: " + JoinChannelFreqs(candidates, 6) : null;
        var recordingText = recordings.Count > 0 ? "● Запис: " + JoinChannelFreqs(recordings, 4) : null;
        if (scanText == null && candidateText == null && recordingText == null)
        {
            ScanInfoBar.Visibility = Visibility.Collapsed;
            ScanInfoBar.ToolTip = null;
            return;
        }

        var tooltip = new List<string>();
        if (scanText != null)
        {
            tooltip.Add(FormatScanTileDetail(tile!));
            ScanInfoScan.Text = scanText;
        }
        if (candidateText != null)
        {
            tooltip.Add("Кандидати (перевіряються): " + string.Join("; ", candidates.Select(FormatChannelDetail)));
            ScanInfoCandidates.Text = candidateText;
        }
        if (recordingText != null)
        {
            tooltip.Add("Запис: " + string.Join("; ", recordings.Select(FormatChannelDetail)));
            ScanInfoRecordings.Text = recordingText;
        }
        ScanInfoScan.Visibility = scanText != null ? Visibility.Visible : Visibility.Collapsed;
        ScanInfoCandidates.Visibility = candidateText != null ? Visibility.Visible : Visibility.Collapsed;
        ScanInfoRecordings.Visibility = recordingText != null ? Visibility.Visible : Visibility.Collapsed;
        if (ScanInfoSep1 != null)
            ScanInfoSep1.Visibility = scanText != null && (candidateText != null || recordingText != null)
                ? Visibility.Visible : Visibility.Collapsed;
        if (ScanInfoSep2 != null)
            ScanInfoSep2.Visibility = candidateText != null && recordingText != null
                ? Visibility.Visible : Visibility.Collapsed;
        ScanInfoBar.ToolTip = string.Join("\n", tooltip);
        ScanInfoBar.Visibility = Visibility.Visible;
    }

    private static string BuildScanInfoKey(ScanTile? tile, List<ActiveChannel> candidates, List<ActiveChannel> recordings)
    {
        var inv = CultureInfo.InvariantCulture;
        var sb = new StringBuilder(96);
        if (tile == null) sb.Append('-');
        else
        {
            sb.Append(tile.LowHz.ToString("R", inv)).Append(',')
                .Append(tile.HighHz.ToString("R", inv)).Append(',')
                .Append(tile.CenterHz.ToString("R", inv)).Append(',')
                .Append(tile.SpanHz.ToString("R", inv)).Append(',')
                .Append(tile.BandSearch ? '1' : '0').Append(',')
                .Append(tile.EntryFreq?.ToString("R", inv) ?? "").Append(',')
                .Append(tile.Name ?? "").Append(',').Append(tile.Mode ?? "");
        }
        foreach (var c in candidates)
            sb.Append('|').Append(c.Freq.ToString("R", inv)).Append(':')
                .Append(SnrKey(CandidateDisplaySnr(c))).Append(':')
                .Append(c.Name ?? "");
        foreach (var c in recordings)
            sb.Append('#').Append(c.Freq.ToString("R", inv)).Append(':')
                .Append(SnrKey(c.Snr)).Append(':')
                .Append(c.Name ?? "");
        return sb.ToString();
    }

    /* ------------------------------------------------------- graph overlays */

    private string BuildScanOverlayKey(double w, double h, double wfW, double wfH)
    {
        var inv = CultureInfo.InvariantCulture;
        var sb = new StringBuilder(160);
        sb.Append(w.ToString("0.#", inv)).Append(',').Append(h.ToString("0.#", inv)).Append(',')
            .Append(wfW.ToString("0.#", inv)).Append(',').Append(wfH.ToString("0.#", inv)).Append(',')
            .Append(_spectrumFreq.ToString("R", inv)).Append(',')
            .Append(_spectrumSpan.ToString("R", inv)).Append(',')
            .Append(_displayZoom.ToString("R", inv)).Append(';');
        var tile = _scanTile;
        if (tile == null) sb.Append('-');
        else
        {
            sb.Append(tile.LowHz.ToString("R", inv)).Append(',')
                .Append(tile.HighHz.ToString("R", inv)).Append(',')
                .Append(tile.CenterHz.ToString("R", inv)).Append(',')
                .Append(tile.SpanHz.ToString("R", inv)).Append(',')
                .Append(tile.BandSearch ? '1' : '0').Append(',')
                .Append(tile.EntryFreq?.ToString("R", inv) ?? "");
        }
        foreach (var c in _activeChannels)
        {
            if (c == null) continue;
            sb.Append('|').Append(c.Freq.ToString("R", inv)).Append(':')
                .Append(IsRecordingChannel(c) ? 'R' : IsCandidateChannel(c) ? 'C' : '-').Append(':')
                .Append(SnrKey(IsCandidateChannel(c) ? CandidateDisplaySnr(c) : c.Snr));
        }
        return sb.ToString();
    }

    private void ClearScanOverlay()
    {
        if (SpecScanOverlay != null && SpecScanOverlay.Children.Count > 0) SpecScanOverlay.Children.Clear();
        if (WfScanOverlay != null && WfScanOverlay.Children.Count > 0) WfScanOverlay.Children.Clear();
        HideUnusedScanLabels(0);
    }

    private void HideUnusedScanLabels(int used)
    {
        for (var i = used; i < _scanLabelPool.Count; i++)
        {
            var label = _scanLabelPool[i];
            if (label.Visibility != Visibility.Collapsed) label.Visibility = Visibility.Collapsed;
            if (label.Child is TextBlock text && text.Text.Length > 0) text.Text = "";
        }
    }

    /// <summary>Rebuilds the scan-tile and active-channel overlays. Cheap when nothing changed:
    /// geometry is only rebuilt when the state, zoom, centre or sizes differ, and the
    /// label controls are pooled (reused) so they never churn in the UI Automation tree.</summary>
    private void UpdateScanOverlay()
    {
        if (!IsInitialized) return;
        UpdateScanInfoBar();
        if (SpecScanOverlay == null || SpectrumImage == null) return;

        var w = SpectrumImage.ActualWidth;
        var h = SpectrumImage.ActualHeight;
        var wf = WfScanOverlay;
        var wfW = WaterfallImage?.ActualWidth ?? 0;
        var wfH = WaterfallImage?.ActualHeight ?? 0;
        var visible = VisibleSpan;
        if (w <= 1 || h <= 1 || _spectrumFreq <= 0 || _spectrumSpan <= 1 || visible <= 1)
        {
            if (SpecScanOverlay.Children.Count > 0 || _scanOverlayKey.Length > 0)
            {
                ClearScanOverlay();
                _scanOverlayKey = "";
            }
            return;
        }

        var key = BuildScanOverlayKey(w, h, wfW, wfH);
        if (key == _scanOverlayKey) return;
        _scanOverlayKey = key;

        var spec = SpecScanOverlay;
        spec.Children.Clear();
        wf?.Children.Clear();

        var center = _spectrumFreq;
        var viewLo = center - visible / 2.0;
        var viewHi = center + visible / 2.0;

        // Top-area captions already drawn by the window (dB scale, signal block, LO caption).
        var placed = new List<Rect>();
        var reserved = new List<Rect>
        {
            new(0, 0, Math.Min(150, w), 38),
            new(Math.Max(0, w - 196), 0, Math.Min(196, w), 48),
        };
        if (h > 64)
            reserved.Add(new Rect(Math.Max(0, w / 2.0 - 80), h - 42, Math.Min(160, w), 18));

        var labelSpecs = new List<ScanLabelSpec>();

        // ---------------------------------------------------------- scan tile
        if (_scanTile != null && TryGetScanTileBounds(_scanTile, out var tileLo, out var tileHi,
                out _, out _) && tileHi > viewLo && tileLo < viewHi)
        {
            var clippedLeft = tileLo < viewLo;
            var clippedRight = tileHi > viewHi;
            var x1 = Math.Clamp((Math.Max(tileLo, viewLo) - viewLo) / visible * w, 0, w);
            var x2 = Math.Clamp((Math.Min(tileHi, viewHi) - viewLo) / visible * w, 0, w);
            if (x2 - x1 < 2.0)
            {
                x1 = Math.Clamp(x1, 0, Math.Max(0, w - 2.0));
                x2 = Math.Min(w, x1 + 2.0);
            }
            var bandW = Math.Max(1.0, x2 - x1);
            var full = !clippedLeft && !clippedRight && x1 <= 0.75 && x2 >= w - 0.75;

            if (full)
            {
                // The whole visible span is the scanned tile: subtle full-width indicator.
                AddCanvasRect(spec, ScanTileFullFill, 0, 0, w, h);
                AddCanvasRect(spec, ScanTileTopBar, 0, 0, w, 2, 0.7);
            }
            else
            {
                AddCanvasRect(spec, ScanTileFill, x1, 0, bandW, h);
                AddCanvasRect(spec, ScanTileTopBar, x1, 0, bandW, 3);
                if (!clippedLeft) AddCanvasLine(spec, ScanTileEdge, x1, 0, x1, h, 1.0, dashed: true, opacity: 0.75);
                if (!clippedRight) AddCanvasLine(spec, ScanTileEdge, x2, 0, x2, h, 1.0, dashed: true, opacity: 0.75);
                // small "continues off-screen" corner flags on clipped sides
                if (clippedLeft) spec.Children.Add(MakeClipFlag(w, leftSide: true));
                if (clippedRight) spec.Children.Add(MakeClipFlag(w, leftSide: false));
            }

            var tileText = FormatScanTileLabel(_scanTile, clippedLeft, clippedRight);
            if (tileText != null)
            {
                var preferredX = full ? 6.0 : Math.Clamp(x1 + 4.0, 4.0, Math.Max(4.0, w - 120.0));
                labelSpecs.Add(new ScanLabelSpec(tileText, ScanTileEdge, ScanLabelText, ScanLabelBg,
                    SemiBold: true, preferredX, AtMarkerX: null));
            }

            // waterfall: faint tint between the tile edges + thin edge lines
            if (wf != null && wfW > 1 && wfH > 1 && !full)
            {
                var wx1 = Math.Clamp((Math.Max(tileLo, viewLo) - viewLo) / visible * wfW, 0, wfW);
                var wx2 = Math.Clamp((Math.Min(tileHi, viewHi) - viewLo) / visible * wfW, 0, wfW);
                if (wx2 - wx1 >= 1.0)
                {
                    AddCanvasRect(wf, WfScanTileFill, wx1, 0, wx2 - wx1, wfH);
                    if (!clippedLeft) AddCanvasLine(wf, WfScanTileEdge, wx1, 0, wx1, wfH, 1.2, false, 1.0);
                    if (!clippedRight) AddCanvasLine(wf, WfScanTileEdge, wx2, 0, wx2, wfH, 1.2, false, 1.0);
                }
            }
        }

        // ------------------------------------------------------ active channels
        var inView = new List<(ActiveChannel Channel, bool Recording, double Fraction)>();
        foreach (var channel in _activeChannels)
        {
            if (channel == null || !(channel.Freq > 0) || !double.IsFinite(channel.Freq)) continue;
            var recording = IsRecordingChannel(channel);
            if (!recording && !IsCandidateChannel(channel)) continue;
            var fraction = 0.5 + (channel.Freq - center) / visible;
            if (fraction < 0 || fraction > 1) continue;
            inView.Add((channel, recording, fraction));
        }
        var candidatesInView = inView.Where(v => !v.Recording).OrderBy(v => v.Fraction).ToList();
        var recordingsInView = inView.Where(v => v.Recording).OrderBy(v => v.Fraction).ToList();

        // candidates: amber dashed vertical line (spectrum) / dashed thin line (waterfall)
        foreach (var item in candidatesInView)
        {
            var x = Math.Clamp(item.Fraction * w, 0.5, w - 0.5);
            AddCanvasLine(spec, CandidateLine, x, 0, x, h, 1.3, dashed: true, opacity: 0.95);
            if (wf != null && wfW > 1 && wfH > 1)
            {
                var wx = Math.Clamp(item.Fraction * wfW, 0.5, wfW - 0.5);
                AddCanvasLine(wf, CandidateLine, wx, 0, wx, wfH, 1.2, dashed: true, opacity: 0.85);
            }
        }
        // recording: soft red column + strong solid red line + dot (spectrum) / solid red line (waterfall)
        foreach (var item in recordingsInView)
        {
            var x = Math.Clamp(item.Fraction * w, 1.0, w - 1.0);
            AddCanvasRect(spec, RecordingFill, x - 2.5, 0, 5.0, h);
            AddCanvasLine(spec, RecordingGlow, x, 0, x, h, 6.0, false, 1.0);
            AddCanvasLine(spec, RecordingLine, x, 0, x, h, 2.0, false, 1.0);
            var dot = new Ellipse
            {
                Width = 8, Height = 8,
                Fill = RecordingLine, Stroke = RecordingDotStroke, StrokeThickness = 1.2,
                IsHitTestVisible = false,
            };
            Canvas.SetLeft(dot, Math.Clamp(x - 4.0, 0, Math.Max(0, w - 8.0)));
            Canvas.SetTop(dot, 4.0);
            spec.Children.Add(dot);
            if (wf != null && wfW > 1 && wfH > 1)
            {
                var wx = Math.Clamp(item.Fraction * wfW, 1.0, wfW - 1.0);
                AddCanvasLine(wf, RecordingGlow, wx, 0, wx, wfH, 5.0, false, 0.6);
                AddCanvasLine(wf, RecordingLine, wx, 0, wx, wfH, 2.0, false, 1.0);
            }
        }

        // Label specs in priority order: scan tile, then recording channels, then candidates.
        // Row placement below guarantees labels never overlap each other.
        foreach (var item in recordingsInView)
        {
            labelSpecs.Add(new ScanLabelSpec(FormatChannelLabel(item.Channel, true), RecordingLine,
                RecordingLabelText, RecordingLabelBg, SemiBold: true, PreferredX: 0,
                AtMarkerX: item.Fraction * w));
        }
        foreach (var item in candidatesInView)
        {
            labelSpecs.Add(new ScanLabelSpec(FormatChannelLabel(item.Channel, false), CandidateLine,
                CandidateLabelText, CandidateLabelBg, SemiBold: false, PreferredX: 0,
                AtMarkerX: item.Fraction * w));
        }

        ApplyScanLabels(labelSpecs, placed, reserved, w, h);
    }

    private void ApplyScanLabels(List<ScanLabelSpec> specs, List<Rect> placed, List<Rect> reserved,
        double w, double h)
    {
        var layer = SpecScanLabelCanvas;
        if (layer == null) return;
        var used = 0;
        foreach (var spec in specs)
        {
            Border label;
            TextBlock text;
            if (used < _scanLabelPool.Count)
            {
                label = _scanLabelPool[used];
                text = (TextBlock)label.Child;
            }
            else
            {
                text = new TextBlock
                {
                    FontFamily = ScanOverlayFont,
                    FontSize = 10,
                    TextWrapping = TextWrapping.NoWrap,
                    IsHitTestVisible = false,
                };
                label = new Border
                {
                    BorderThickness = new Thickness(1),
                    CornerRadius = new CornerRadius(4),
                    Padding = new Thickness(6, 1, 6, 2),
                    IsHitTestVisible = false,
                    Child = text,
                };
                _scanLabelPool.Add(label);
                layer.Children.Add(label);
            }
            text.Text = spec.Text;
            text.Foreground = spec.Foreground;
            text.FontWeight = spec.SemiBold ? FontWeights.SemiBold : FontWeights.Normal;
            label.Background = spec.Background;
            label.BorderBrush = spec.Border;
            label.Visibility = Visibility.Visible;
            label.Width = double.NaN;

            label.Measure(new Size(double.PositiveInfinity, double.PositiveInfinity));
            var lw = Math.Min(Math.Max(4.0, w - 8.0), Math.Ceiling(label.DesiredSize.Width));
            var lh = Math.Max(16.0, Math.Ceiling(label.DesiredSize.Height));
            double desiredX;
            if (spec.AtMarkerX is double markerX)
            {
                // channel label: right of its marker when it fits, otherwise flipped to the left
                desiredX = markerX + 5.0 + lw <= w - 4.0 ? markerX + 5.0 : markerX - 5.0 - lw;
            }
            else
            {
                desiredX = spec.PreferredX;
            }
            if (lw <= 0 || lh <= 0 || !TryPlaceOverlayLabel(placed, reserved, w, h, desiredX, lw, lh,
                    out var lx, out var ly))
            {
                label.Visibility = Visibility.Collapsed;
                text.Text = "";
                continue;
            }
            label.Width = lw;
            Canvas.SetLeft(label, lx);
            Canvas.SetTop(label, ly);
            used++;
        }
        HideUnusedScanLabels(used);
    }

    private static bool TryPlaceOverlayLabel(List<Rect> placed, List<Rect> reserved,
        double w, double h, double desiredX, double labelWidth, double labelHeight,
        out double x, out double y)
    {
        const double margin = 4.0;
        const double bottomPad = 24.0; // frequency scale strip at the bottom of the plot
        x = y = 0;
        var maxX = Math.Max(margin, w - margin - labelWidth);
        var cx = Math.Clamp(desiredX, margin, maxX);
        var bottom = h - bottomPad;
        for (var row = 0; row < 32; row++)
        {
            var cy = ScanLabelRowTop + row * ScanLabelRowStep;
            if (cy + labelHeight > bottom) break;
            var rect = new Rect(cx, cy, labelWidth, labelHeight);
            if (IntersectsAny(rect, placed) || IntersectsAny(rect, reserved)) continue;
            x = cx;
            y = cy;
            placed.Add(rect);
            return true;
        }
        return false;
    }

    private static bool IntersectsAny(Rect rect, List<Rect> list)
    {
        var padded = new Rect(rect.X - 2.0, rect.Y - 1.0, rect.Width + 4.0, rect.Height + 2.0);
        foreach (var other in list)
            if (other.IntersectsWith(padded)) return true;
        return false;
    }

    private static void AddCanvasRect(Canvas canvas, Brush fill, double x, double y,
        double width, double height, double opacity = 1.0)
    {
        if (width <= 0 || height <= 0) return;
        var rect = new Rectangle
        {
            Width = width,
            Height = height,
            Fill = fill,
            Opacity = opacity,
            IsHitTestVisible = false,
        };
        Canvas.SetLeft(rect, x);
        Canvas.SetTop(rect, y);
        canvas.Children.Add(rect);
    }

    private static void AddCanvasLine(Canvas canvas, Brush stroke, double x1, double y1,
        double x2, double y2, double thickness, bool dashed, double opacity)
    {
        var line = new Line
        {
            X1 = x1, Y1 = y1, X2 = x2, Y2 = y2,
            Stroke = stroke,
            StrokeThickness = thickness,
            Opacity = opacity,
            IsHitTestVisible = false,
        };
        if (dashed) line.StrokeDashArray = new DoubleCollection { 4, 3 };
        canvas.Children.Add(line);
    }

    private static Polygon MakeClipFlag(double plotWidth, bool leftSide)
    {
        var points = leftSide
            ? new PointCollection { new Point(0, 3), new Point(10, 3), new Point(0, 15) }
            : new PointCollection { new Point(plotWidth, 3), new Point(plotWidth - 10, 3), new Point(plotWidth, 15) };
        return new Polygon
        {
            Points = points,
            Fill = ScanTileTopBar,
            IsHitTestVisible = false,
        };
    }
}
