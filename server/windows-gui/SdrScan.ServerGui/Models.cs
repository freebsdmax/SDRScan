// SPDX-License-Identifier: GPL-3.0-or-later
using System.IO;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace SdrScan.ServerGui;

public sealed class ServerConfig
{
    public string Host { get; set; } = "0.0.0.0";
    public int Port { get; set; } = 47391;
    public string Backend { get; set; } = "auto";
    // Server core binary: "python" (sdrscan-server.exe, default) or "rust"
    // (sdrscan-server-rust.exe). Both are installed next to the GUI.
    public string ServerEngine { get; set; } = "python";
    public string RtlTcpHost { get; set; } = "127.0.0.1";
    public int RtlTcpPort { get; set; } = 1234;
    public int RtlSampleRate { get; set; } = 240000;
    public string RtlGain { get; set; } = "auto";
    public bool AutoRtlTcp { get; set; } = true;
    public string RtlTcpExe { get; set; } = "";
    public double MultiOverlapPercent { get; set; } = 25;
    public string SdrplaySerial { get; set; } = "";
    public int SdrplaySampleRate { get; set; } = 2400000;
    public double SdrplayPpm { get; set; }
    public string FobosSerial { get; set; } = "";
    public int FobosSampleRate { get; set; } = 8000000;
    public string HackrfSerial { get; set; } = "";
    public int HackrfSampleRate { get; set; } = 8000000;
    public string DataDir { get; set; } = "";
    public string IqRecordingsDir { get; set; } = "";
    public int RetentionHours { get; set; } = 72;
    public int MaxRecordSeconds { get; set; } = 300;
    // Receiver/waterfall settings owned by the server core; the GUI only
    // round-trips them so saving its own fields never wipes them.
    public int SpectrumFft { get; set; } = 1024;
    public int SampleRate { get; set; } = 2400000;
    public Dictionary<string, int> BandwidthByMode { get; set; } = new()
    {
        ["wfm"] = 200000,
        ["dmr"] = 12500,
        ["nxdn"] = 8000,
        ["nxdn96"] = 12500,
        ["nfm"] = 12500,
        ["am"] = 9000,
        ["usb"] = 3000,
        ["lsb"] = 3000,
        ["p25"] = 12500,
    };
    public int SpectrumAvg { get; set; } = 8;
    public bool SpectrumFlatten { get; set; } = true;
    public string SpectrumFps { get; set; } = "auto";
    public string ChannelFilterWindow { get; set; } = "blackman-harris-4";
    public int ChannelFilterOrder { get; set; }
    public bool FilterAudio { get; set; } = true;
    // Per-receiver work roles and IQ rates assigned from clients in multi-SDR.
    public Dictionary<string, string> DeviceRoles { get; set; } = new();
    public Dictionary<string, int> DeviceRates { get; set; } = new();
    public Dictionary<string, double?> DeviceGains { get; set; } = new();
    // Wideband scanner options owned by the server/client; round-tripped so
    // the GUI never erases them from config.json.
    public int WidebandScanChannels { get; set; } = 3;
    public int WidebandScanDwellMs { get; set; } = 120;
    public bool WidebandPeakScan { get; set; } = true;
    public int WidebandPeakObserveMs { get; set; } = 500;
    public string RtlTcpEndpoints { get; set; } = "";
    public double NoiseFlatness { get; set; } = 0.5;
    public bool NoiseGate { get; set; } = true;
    public bool DsdTrunking { get; set; } = true;
    public string DsdChannelMap { get; set; } = "";
    public string DsdGroupList { get; set; } = "";
}

public sealed class GuiSettings
{
    public bool Mock { get; set; }
    public bool Sdrplay { get; set; }
    public bool AutoStart { get; set; } = true;
    public bool AutoRtl { get; set; } = true;
    /// <summary>"tray" / "exit" / null (ask on every close).</summary>
    public string? CloseAction { get; set; }
}

public sealed class DeviceRow
{
    public string Name { get; set; } = "";
    public string Id { get; set; } = "";
    public string Driver { get; set; } = "";
    public string Status { get; set; } = "";
    public string Usage { get; set; } = "";
    public string Center { get; set; } = "—";
    public string Span { get; set; } = "—";
    public string Error { get; set; } = "";
    public bool Connected { get; set; }
}

public sealed class UvdRow
{
    public string Time { get; set; } = "";
    public string Type { get; set; } = "";
    public string Details { get; set; } = "";
    public string Raw { get; set; } = "";
}

public sealed class ClientInfo
{
    public string Address { get; set; } = "";
    public DateTime ConnectedAt { get; set; }
}

public sealed class ScanEntryDto
{
    public string Kind { get; set; } = "freq";
    public long? Freq { get; set; }
    public long? Start { get; set; }
    public long? End { get; set; }
    public long Step { get; set; } = 12_500;
    public string Mode { get; set; } = "nfm";
    public string? Name { get; set; }
    public bool Enabled { get; set; } = true;
    // Full-span band search for a single-frequency entry; must be preserved
    // when the GUI rewrites profile entries (ProScan import/export etc.).
    public bool BandSearch { get; set; }
}

public sealed class ScanProfileDto
{
    public string Name { get; set; } = "default";
    public List<ScanEntryDto> Entries { get; set; } = new();
    public List<long> IgnoredFreqs { get; set; } = new();
    public double SquelchDb { get; set; } = 6;
    public int MinSignalMs { get; set; } = 400;
    public int HangMs { get; set; } = 1200;
    public int SettleMs { get; set; } = 60;
    public int MeasureMs { get; set; } = 80;
    public int MaxRecordSeconds { get; set; }
}

public static class AppPaths
{
    public static readonly string Dir = ResolveDir();

    private static string ResolveDir()
    {
        // Optional override for portable/isolated runs (tests, USB copies).
        var custom = Environment.GetEnvironmentVariable("SDRSCAN_GUI_HOME");
        if (!string.IsNullOrWhiteSpace(custom)) return custom.Trim();
        return Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "SdrScan");
    }

    public static readonly string ConfigPath = Path.Combine(Dir, "config.json");
    public static readonly string GuiPath = Path.Combine(Dir, "server-gui.json");
    public static readonly string StatePath = Path.Combine(Dir, "state.json");
    public static readonly string LogPath = Path.Combine(Dir, "server-gui.log");

    public static readonly JsonSerializerOptions Json = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower,
        PropertyNameCaseInsensitive = true,
        WriteIndented = true,
        DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
    };
}
