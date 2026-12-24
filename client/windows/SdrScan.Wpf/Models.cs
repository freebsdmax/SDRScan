// SPDX-License-Identifier: GPL-3.0-or-later
using System.ComponentModel;
using System.IO;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace SdrScan.Wpf;

public static class Names
{
    public static string FileLabel(DateTime startedAt, long freq, string? name)
    {
        var stamp = startedAt.ToLocalTime().ToString("yyyy-MM-dd_HH-mm-ss");
        var freqLabel = $"{freq / 1e6:0.0000}MHz";
        if (string.IsNullOrWhiteSpace(name)) return $"{stamp}_{freqLabel}";
        return $"{stamp}_{Sanitize(name)}_{freqLabel}";
    }

    public static string Sanitize(string value)
    {
        var invalid = Path.GetInvalidFileNameChars();
        var builder = new System.Text.StringBuilder(value.Length);
        foreach (var ch in value.Trim())
        {
            builder.Append(Array.IndexOf(invalid, ch) >= 0 || ch == ' ' ? '_' : ch);
        }

        var result = builder.ToString().Trim('_', '.', '-');
        if (result.Length > 40) result = result[..40].TrimEnd('_');
        return string.IsNullOrWhiteSpace(result) ? "recording" : result;
    }

    public static string Display(DateTime startedAt, long freq, string? name, string mode,
        int durationMs, bool active = false)
    {
        var when = startedAt.ToLocalTime().ToString("dd.MM.yyyy HH:mm:ss");
        var label = freq > 0
            ? (string.IsNullOrWhiteSpace(name)
                ? $"{freq / 1e6:0.0000} MHz"
                : $"{name} ({freq / 1e6:0.0000} MHz)")
            : (string.IsNullOrWhiteSpace(name) ? "—" : name);
        var duration = active
            ? $"● запис {durationMs / 1000.0:0.0}s"
            : (durationMs > 0 ? $"{durationMs / 1000.0:0.0}s" : "запис…");
        return $"{when}   {label}   {mode.ToUpperInvariant()}   {duration}";
    }
}

public static class Json
{
    public static readonly JsonSerializerOptions Options = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
        PropertyNameCaseInsensitive = true,
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
    };
}

public sealed class SdrDevice
{
    public string Id { get; set; } = "";
    public string Name { get; set; } = "";
    public string Driver { get; set; } = "";
    public long MinFreq { get; set; }
    public long MaxFreq { get; set; }
    public int SampleRate { get; set; }
    public string Tuner { get; set; } = "";
    public int MaxSampleRate { get; set; } = 2_400_000;
    public double? GainDb { get; set; }
    public bool Connected { get; set; } = true;
    public string Error { get; set; } = "";
    public string? Role { get; set; }
    public string WorkRole { get; set; } = "both";
    public bool Active { get; set; }
    public bool ScanActive { get; set; }
    public bool InPanorama { get; set; } = true;
    public string Activity { get; set; } = "";
    public int DesiredRate { get; set; }
    public List<int>? RateChoices { get; set; }
    public double? CenterHz { get; set; }
    public double? SpanHz { get; set; }
}

public sealed class PanoramaSlice
{
    public string Id { get; set; } = "";
    public string Name { get; set; } = "";
    public string Driver { get; set; } = "";
    public double CenterHz { get; set; }
    public double SpanHz { get; set; }
    public double LoHz { get; set; }
    public double HiHz { get; set; }
}

public sealed class SpanChoice
{
    public double Percent { get; set; }
    public long SpanHz { get; set; }
}

public sealed class ScanEntry
{
    public string Kind { get; set; } = "freq";
    public long? Freq { get; set; }
    public long? Start { get; set; }
    public long? End { get; set; }
    public long Step { get; set; } = 12_500;
    public string Mode { get; set; } = "nfm";
    public string? Name { get; set; }
    public bool Enabled { get; set; } = true;
}

public sealed class ScanProfile
{
    public string Name { get; set; } = "default";
    public List<ScanEntry> Entries { get; set; } = new();
    public double SquelchDb { get; set; } = 8.5;
    public int MinSignalMs { get; set; } = 400;
    public int HangMs { get; set; } = 1200;
    public int SettleMs { get; set; } = 60;
    public int MeasureMs { get; set; } = 80;
    public int MaxRecordSeconds { get; set; }
}

public sealed class RecordingInfo
{
    public string Id { get; set; } = "";
    public string Sdr { get; set; } = "";
    public long Freq { get; set; }
    public string Mode { get; set; } = "nfm";
    public string? Name { get; set; }
    public DateTime StartedAt { get; set; }
    public DateTime? EndedAt { get; set; }
    public int DurationMs { get; set; }
    public double? PeakSnr { get; set; }
    public double? Rssi { get; set; }
    public string Codec { get; set; } = "pcm_s16le";
    public int SampleRate { get; set; } = 16000;
    public int Channels { get; set; } = 1;
    public long SizeBytes { get; set; }
    public bool Wideband { get; set; }

    public string Display =>
        Names.Display(StartedAt, Freq, Name, Mode, DurationMs, active: EndedAt == null);
}

public sealed class DecoderInfo
{
    public bool Available { get; set; }
    public bool Running { get; set; }
    public string Mode { get; set; } = "";
    public bool Trunking { get; set; }
    public bool Sync { get; set; }
    public int? Tg { get; set; }
    public int? Src { get; set; }
    public string? Nac { get; set; }
    public int? Ran { get; set; }
    public int? Cc { get; set; }
    public int? Slot { get; set; }
}

public sealed class UvdMessage
{
    public long Id { get; set; }
    public double Ts { get; set; }
    public string Time { get; set; } = "";
    public string Type { get; set; } = "";
    public string Raw { get; set; } = "";
    public string Details { get; set; } = "";
    public string? Code { get; set; }
    public int? FuelPercent { get; set; }
    public string? AltitudeType { get; set; }
    public int? AltitudeM { get; set; }
    public int? SpeedKmh { get; set; }
    public int? AngleDeg { get; set; }
}

public sealed class UvdState
{
    public bool Selected { get; set; }
    public bool Running { get; set; }
    public string Status { get; set; } = "";
    public string? ScannerId { get; set; }
    public string? ScannerName { get; set; }
    public long FreqHz { get; set; } = 740_000_000;
    public int SampleRate { get; set; }
    public long MessagesTotal { get; set; }
    public double? LastMessageTs { get; set; }
    public List<UvdMessage>? Messages { get; set; }
}

public sealed class StateMsg
{
    public string Sdr { get; set; } = "";
    public string State { get; set; } = "idle";
    public long Freq { get; set; }
    public string Mode { get; set; } = "nfm";
    public double Rssi { get; set; } = -100;
    public double Snr { get; set; }
    public double NoiseFloor { get; set; } = -80;
    public string Profile { get; set; } = "default";
    public SdrDevice? Device { get; set; }
    public bool ManualRecord { get; set; }
    public long LoFreq { get; set; }
    public double OffsetHz { get; set; }
    public DecoderInfo? Decoder { get; set; }
    public int? Fft { get; set; }
    public int? BandwidthHz { get; set; }
    public Dictionary<string, double>? BandwidthByMode { get; set; }
    public int? SampleRate { get; set; }
    public int? SpectrumAvg { get; set; }
    public bool? SpectrumFlatten { get; set; }
    public string? SpectrumFps { get; set; }
    public string? ChannelFilterWindow { get; set; }
    public int? ChannelFilterOrder { get; set; }
    public bool? FilterAudio { get; set; }
    public double? SquelchDb { get; set; }
    public bool? NoiseGate { get; set; }
    public bool? Multi { get; set; }
    public int? ConnectedDevices { get; set; }
    public double? MultiOverlapPercent { get; set; }
    public List<SpanChoice>? SpanChoices { get; set; }
    public List<PanoramaSlice>? PanoramaSlices { get; set; }
    public List<SdrDevice>? Devices { get; set; }
    public UvdState? Uvd { get; set; }
}

public sealed class HelloMsg
{
    public string Server { get; set; } = "";
    public string Version { get; set; } = "";
    public SdrDevice Device { get; set; } = new();
    public ScanProfile Profile { get; set; } = new();
    public StateMsg State { get; set; } = new();
    public int RecordingsTotal { get; set; }
}

public sealed class AudioMeta
{
    public string RecId { get; set; } = "";
}

public sealed class SpectrumMsg
{
    public long Freq { get; set; }
    public long Tuned { get; set; }
    public double Offset { get; set; }
    public string Mode { get; set; } = "nfm";
    public double Sr { get; set; }
    public int Bins { get; set; }
    public double Lo { get; set; } = -120;
    public double Hi { get; set; }
    public string Data { get; set; } = "";
}

public sealed class Settings
{
    public const int DefaultPort = 47391;

    public string Host { get; set; } = "127.0.0.1";
    public int Port { get; set; } = DefaultPort;
    public string? RecordingsDir { get; set; }
    public string? ServerUrl { get; set; }
    public double SpectrumHeight { get; set; } = 175;
    public double DisplayZoom { get; set; } = 1.0;
    public double DisplayContrast { get; set; } = 2.3428571428571434;
    public double DisplayOffset { get; set; } = 0.2857142857142859;
    public int SpectrumSpanHz { get; set; } = 2_400_000;
    public int SpectrumFft { get; set; } = 1024;
    public string SpectrumMode { get; set; } = "wfm";
    public double SpectrumBandwidthKhz { get; set; } = 200;
    public Dictionary<string, double>? BandwidthByMode { get; set; } = new()
    {
        ["wfm"] = 200,
        ["dmr"] = 12.5,
        ["nxdn"] = 8,
        ["nxdn96"] = 12.5,
    };
    public double StepKhz { get; set; } = 5.0;
    public double LastFreqMhz { get; set; } = 103.8856;
    public double AnalysisZoom { get; set; } = 1.0;
    public double AnalysisWaveHeight { get; set; } = 120;
    public double AnalysisContrast { get; set; } = 3.218840579710143;
    public double AnalysisOffset { get; set; } = 0.4707246376811602;
    public double AnalysisVolume { get; set; } = 1.0;
    public int AnalysisFft { get; set; } = 512;
    public int? AnalysisIqAvg { get; set; }
    public bool? AnalysisIqFlatten { get; set; }
    public int WaterfallAvg { get; set; } = 8;
    public bool WaterfallFlatten { get; set; } = true;
    public string SpectrumFps { get; set; } = "auto";
    public string ChannelFilterWindow { get; set; } = "blackman-harris-4";
    public int ChannelFilterOrder { get; set; }
    public bool FilterAudio { get; set; } = true;
    public bool AnalysisLoop { get; set; }
    public string LiveFilter { get; set; } = "off";
    public AudioFilterSettings LiveFilterCustom { get; set; } = new();
    public AudioFilterSettings AudioFilter { get; set; } = new();
}

public sealed class SignalRow : INotifyPropertyChanged
{
    private RecordingInfo _rec = new();

    public RecordingInfo Rec
    {
        get => _rec;
        set
        {
            _rec = value;
            PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(Rec)));
            PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(Display)));
        }
    }

    public string Display => Rec.Display;

    public event PropertyChangedEventHandler? PropertyChanged;

    public void RefreshDisplay() =>
        PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(nameof(Display)));

    public override string ToString() => Display;
}

public sealed class LocalRecording
{
    public string Id { get; set; } = "";
    public long Freq { get; set; }
    public string Mode { get; set; } = "nfm";
    public string? Name { get; set; }
    public DateTime StartedAt { get; set; }
    public int DurationMs { get; set; }
    public string Path { get; set; } = "";
    public string Source { get; set; } = "local";

    public string Display =>
        Names.Display(StartedAt, Freq, Name, Mode, DurationMs) +
        $"   {(Source == "server" ? "з сервера" : Source == "local-partial" ? "обрив" : "локально")}";
}

public sealed class LocalRow
{
    public LocalRecording Rec { get; init; } = new();
    public override string ToString() => Rec.Display;
}
