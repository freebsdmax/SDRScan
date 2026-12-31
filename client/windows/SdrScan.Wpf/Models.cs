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

/// <summary>Server CPU/RAM/network/disk snapshot from GET /api/system.</summary>
public sealed class SystemSnapshot
{
    public long Ts { get; set; }
    public string Hostname { get; set; } = "";
    public string Os { get; set; } = "";
    public int CpuCount { get; set; }
    public double CpuPercent { get; set; }
    public long MemTotal { get; set; }
    public long MemUsed { get; set; }
    public double MemPercent { get; set; }
    public double NetRxMbps { get; set; }
    public double NetTxMbps { get; set; }
    public double DiskReadMbps { get; set; }
    public double DiskWriteMbps { get; set; }
    public List<SystemProcessInfo> Processes { get; set; } = new();
}

/// <summary>One process row from GET /api/system (speeds in Mbps / MB/s).</summary>
public sealed class SystemProcessInfo
{
    public int Pid { get; set; }
    public string Name { get; set; } = "";
    public double CpuPercent { get; set; }
    public long MemBytes { get; set; }
    public double MemPercent { get; set; }
    public double DiskReadMbps { get; set; }
    public double DiskWriteMbps { get; set; }
    public double? NetRxMbps { get; set; }
    public double? NetTxMbps { get; set; }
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
    public double GainMaxDb { get; set; } = 50;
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
    // Separate LNA / VGA / RF-AMP stages (HackRF, Fobos SDR).
    public double? LnaDb { get; set; }
    public double? VgaDb { get; set; }
    public bool? Amp { get; set; }
    public List<double>? LnaChoices { get; set; }
    public double? VgaMin { get; set; }
    public double? VgaMax { get; set; }
    public double? VgaStep { get; set; }
    public bool? VgaSupported { get; set; }
    public bool AmpSupported { get; set; }
    public bool AntennaSupported { get; set; }
    public string? Antenna { get; set; }
    public List<string>? AntennaOptions { get; set; }
    public bool BiasTeeSupported { get; set; }
    public bool? BiasTee { get; set; }
    public bool BasebandFilterSupported { get; set; }
    public double? BasebandFilterHz { get; set; }
    public List<double>? BasebandFilterChoices { get; set; }
    public bool PpmSupported { get; set; }
    public double? Ppm { get; set; }
    public bool OffsetTuningSupported { get; set; }
    public bool? OffsetTuning { get; set; }
    public bool DirectSamplingSupported { get; set; }
    public int? DirectSampling { get; set; }
    public bool DigitalAgcSupported { get; set; }
    public bool? DigitalAgc { get; set; }
    public bool WireFormatSupported { get; set; }
    public string? WireFormat { get; set; }
    public List<string>? WireFormatOptions { get; set; }
    public bool NumRecvFramesSupported { get; set; }
    public int? NumRecvFrames { get; set; }
    public List<int>? NumRecvFramesOptions { get; set; }
    public bool RecvFrameSizeSupported { get; set; }
    public int? RecvFrameSize { get; set; }
    public List<int>? RecvFrameSizeOptions { get; set; }
    public bool MasterClockRateSupported { get; set; }
    public int? MasterClockRate { get; set; }
    public int? MasterClockRateMin { get; set; }
    public int? MasterClockRateMax { get; set; }
    public List<int>? MasterClockRateChoices { get; set; }
    public bool ClockSourceSupported { get; set; }
    public string? ClockSource { get; set; }
    public List<string>? ClockSourceOptions { get; set; }
    public bool TimeSourceSupported { get; set; }
    public string? TimeSource { get; set; }
    public List<string>? TimeSourceOptions { get; set; }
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

/// <summary>Tile/range currently being scanned (server "scan_tile", optional: old servers omit it).</summary>
public sealed class ScanTile
{
    /// <summary>Receiver LO (the spectrum/waterfall centre).</summary>
    public double CenterHz { get; set; }
    /// <summary>Receiver sample-rate span shown on the waterfall x-axis.</summary>
    public double SpanHz { get; set; }
    /// <summary>Actual frequency window being searched/observed in this tile.</summary>
    public double LowHz { get; set; }
    public double HighHz { get; set; }
    /// <summary>True for a per-frequency band search (full receiver span around the entry).</summary>
    public bool BandSearch { get; set; }
    public double? EntryFreq { get; set; }
    public string? Name { get; set; }
    public string Mode { get; set; } = "";
}

/// <summary>Wideband virtual channel being verified ("candidate") or recorded ("recording").</summary>
public sealed class ActiveChannel
{
    public double Freq { get; set; }
    public string Mode { get; set; } = "";
    public string? Name { get; set; }
    /// <summary>"candidate" or "recording".</summary>
    public string State { get; set; } = "";
    /// <summary>Demodulated-block SNR updated every block (may be 0/low right after creation).</summary>
    public double? Snr { get; set; }
    /// <summary>Spectral selection SNR that picked this candidate (null for legacy non-peak batches).</summary>
    public double? SpectralSnr { get; set; }
    public bool BandSearch { get; set; }
    /// <summary>"profile" or "peak".</summary>
    public string Kind { get; set; } = "";
    /// <summary>Last voice/noise-gate verdict for this candidate.</summary>
    public string? GateKind { get; set; }
    public int SignalMs { get; set; }
    public int EvalMs { get; set; }
    public double? SharePct { get; set; }
    public string? RejectReason { get; set; }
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
    /// <summary>For kind "freq": also scan the whole current receiver span around
    /// <see cref="Freq"/> and record any nearby signal (server default false).</summary>
    public bool BandSearch { get; set; }
}

public sealed class ScanProfile
{
    public string Name { get; set; } = "default";
    public List<ScanEntry> Entries { get; set; } = new();
    public List<long> IgnoredFreqs { get; set; } = new();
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
    public double? GainMaxDb { get; set; }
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
    public int? WidebandScanChannels { get; set; }
    public int? WidebandScanDwellMs { get; set; }
    /// <summary>0 = legacy auto (84 % of span, capped at 16.8 MHz); 5..100 = % of the current receiver span.</summary>
    public double? WidebandTilePercent { get; set; }
    /// <summary>Pick the profile frequency nearest to the visible peak centre.</summary>
    public bool? WidebandNearestPeak { get; set; }
    /// <summary>Effective tile width in Hz reported by the server.</summary>
    public double? WidebandTileHz { get; set; }
    public bool? NoiseGate { get; set; }
    public bool? Multi { get; set; }
    public int? ConnectedDevices { get; set; }
    public double? MultiOverlapPercent { get; set; }
    public List<SpanChoice>? SpanChoices { get; set; }
    public List<PanoramaSlice>? PanoramaSlices { get; set; }
    public List<SdrDevice>? Devices { get; set; }
    public UvdState? Uvd { get; set; }
    /// <summary>Tile/range currently being scanned; null when not scanning.</summary>
    public ScanTile? ScanTile { get; set; }
    /// <summary>Wideband channels currently being verified or recorded (may be empty).</summary>
    public List<ActiveChannel>? ActiveChannels { get; set; }
}

public sealed class RecordFilter
{
    public bool VoiceEnabled { get; set; } = true;
    public double VoiceStdDb { get; set; } = 3.2;
    public double VoiceJitterDb { get; set; } = 1.8;
    public double VoiceWindowMs { get; set; } = 320;
    public bool WeakEnabled { get; set; } = true;
    public double WeakMinCorr { get; set; } = 0.10;
    public double WeakMinShare { get; set; } = 0.50;
    public double WeakWindowMs { get; set; } = 760;
    public double WeakMaxPeak { get; set; } = 0.30;
    public double WeakMinStdDb { get; set; } = 1.2;
    public double WeakWaitMs { get; set; } = 1300;
    public double WeakMinLevelDbfs { get; set; }
    public bool ToneEnabled { get; set; } = true;
    public double TonePurity { get; set; } = 0.94;
    public double ToneFlatness { get; set; } = 0.025;
    public int ConfirmPercent { get; set; } = 33;
    public bool TrimLead { get; set; } = true;
    public bool AutoWeak { get; set; } = true;

    public RecordFilter Clone() => (RecordFilter)MemberwiseClone();
}

public sealed class HelloMsg
{
    public string Server { get; set; } = "";
    public string Version { get; set; } = "";
    public SdrDevice Device { get; set; } = new();
    public ScanProfile Profile { get; set; } = new();
    public StateMsg State { get; set; } = new();
    public int RecordingsTotal { get; set; }
    public RecordFilter RecordFilter { get; set; } = new();
    public Dictionary<string, RecordFilter> RecordFilterBuiltins { get; set; } = new();
    public Dictionary<string, RecordFilter> RecordFilterPresets { get; set; } = new();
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
    public string? IqDir { get; set; }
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
    public int AnalysisFps { get; set; } = 30;
    public int? AnalysisIqAvg { get; set; }
    public bool? AnalysisIqFlatten { get; set; }
    public int WaterfallAvg { get; set; } = 8;
    public bool WaterfallFlatten { get; set; } = false;
    public string SpectrumFps { get; set; } = "30";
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
