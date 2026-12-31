// SPDX-License-Identifier: GPL-3.0-or-later
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;
using Microsoft.Win32;
using NAudio.Wave;

namespace SdrScan.Wpf;

public sealed class IqRecordingInfo
{
    public string Id { get; set; } = "";
    public string Name { get; set; } = "";
    public string File { get; set; } = "";
    public string Format { get; set; } = "cu8";
    public double SampleRate { get; set; }
    public double CenterFreq { get; set; }
    public string Mode { get; set; } = "";
    public double OffsetHz { get; set; }
    public double BandwidthHz { get; set; }
    public int Fft { get; set; }
    public int Avg { get; set; }
    public bool Flatten { get; set; } = false;
    public long Samples { get; set; }
    public double DurationS { get; set; }
    public long SizeBytes { get; set; }
    public string CreatedAt { get; set; } = "";
    public string DeviceId { get; set; } = "";
    public string DeviceName { get; set; } = "";
}

public sealed class IqRecordDevice
{
    public string Id { get; set; } = "";
    public string Name { get; set; } = "";
    public string Driver { get; set; } = "";
    public double SampleRate { get; set; }
    public double CenterHz { get; set; }
    public bool Active { get; set; }
}

public sealed class IqRecordDevicesResponse
{
    public List<IqRecordDevice> Devices { get; set; } = new();
}

public sealed class IqRecordingRow
{
    public IqRecordingInfo Rec { get; init; } = new();
    public override string ToString() => MainWindow.IqFormatRecording(Rec);
}

public sealed class IqRecordStatusResponse
{
    public bool Active { get; set; }
    public IqRecordingInfo? Recording { get; set; }
    public List<IqRecordingInfo> Recordings { get; set; } = new();
}

public sealed class IqRecordStopResponse
{
    public bool Stopped { get; set; }
    public IqRecordingInfo? Recording { get; set; }
    public List<IqRecordingInfo> Recordings { get; set; } = new();
}

public sealed class IqSessionInfo
{
    public string IqId { get; set; } = "";
    public string Name { get; set; } = "";
    public string Format { get; set; } = "";
    public double SampleRate { get; set; }
    public double CenterFreq { get; set; }
    public string Mode { get; set; } = "";
    public double OffsetHz { get; set; }
    public double BandwidthHz { get; set; }
    public int Fft { get; set; }
    public int Avg { get; set; }
    public bool? Flatten { get; set; }
    public long Samples { get; set; }
    public double DurationS { get; set; }
    public long SizeBytes { get; set; }
}

public sealed class IqSpectrumResponse
{
    public int Fft { get; set; }
    public double Time { get; set; }
    public double SampleRate { get; set; }
    public double CenterFreq { get; set; }
    public double PeakDb { get; set; }
    public double PeakOffsetHz { get; set; }
    public string Data { get; set; } = "";
}

public sealed class IqWaterfallResponse
{
    public int Rows { get; set; }
    public int Fft { get; set; }
    public double SampleRate { get; set; }
    public double CenterFreq { get; set; }
    public string Data { get; set; } = "";
}

public sealed class IqScanSignal
{
    public double OffsetHz { get; set; }
    public double? FreqHz { get; set; }
    public double Db { get; set; }
    public double BandwidthHz { get; set; }
}

public sealed class IqScanResponse
{
    public List<IqScanSignal> Signals { get; set; } = new();
    public double ThresholdDb { get; set; }
}

public sealed class IqScanItem
{
    public IqScanSignal Signal { get; init; } = new();
    public string Text { get; init; } = "";
    public override string ToString() => Text;
}

public partial class MainWindow
{
    private const int IqWfDisplayWidth = AnalysisSpecWidth;   // 1024
    private const int IqWfDisplayHeight = AnalysisSpecHeight; // 256
    private const int IqWfFullWidth = 2048;                   // full-span raw columns
    private const double IqDefaultContrast = 2.3428571428571434;
    private const double IqDefaultOffset = 0.2857142857142859;
    private const double IqDefaultBandwidthKhz = 12.5;
    private const int IQAUDIO_SR = 16000;

    private static readonly HttpClient IqHttp = new() { Timeout = TimeSpan.FromMinutes(10) };

    private IqSessionInfo? _iqInfo;
    private double _iqVfoOffsetHz;
    private double _iqViewCenterHz;
    private string _iqMode = "nfm";
    private double _iqBwKhz = IqDefaultBandwidthKhz;
    private byte[]? _iqSpecRaw;
    private int _iqSpecFft;
    private double? _iqPeakDb;
    private byte[] _iqWfRaw = new byte[IqWfFullWidth * IqWfDisplayHeight];
    private byte[]? _iqWfPixels;
    private byte[]? _iqPanoramaPixels;
    private int _iqWfValidRows;
    private int _iqWfAvg = 8;
    private bool _iqWfFlatten = false;
    private bool _syncingIqWf;
    private string? _iqSourceRecordingId;
    private bool _iqSpectrumBusy;
    private bool _iqSpectrumPending;
    private double _iqPendingSpectrumTime;
    private bool _iqPendingAppendRow;
    private int _iqGeneration;
    private DateTime _iqLastPollUtc = DateTime.MinValue;
    private DispatcherTimer? _iqSpectrumDebounce;
    private bool _iqSyncingMode;
    private bool _iqSyncingSeek;
    private bool _iqPlaying;
    private bool _iqResumeAfterSeek;
    private WaveOutEvent? _iqOut;
    private BufferedWaveProvider? _iqBuffer;
    private CancellationTokenSource? _iqAudioCts;
    private double _iqPlayStartPos;
    private DateTime _iqPlayWallStart;
    private double _iqNextFeedSeconds;
    private bool _iqComboBusy;
    private bool _iqRecordingActive;
    private LocalIqFile? _iqLocalFile;
    private bool _iqIsLocal;

    /* ------------------------------------------------------------------ */
    /* local offline IQ file                                               */
    /* ------------------------------------------------------------------ */
    private async Task IqOpenLocalAsync(string path, string fmt, double rateHz, double centerHz)
    {
        if (IqOpenBtn != null) IqOpenBtn.IsEnabled = false;
        if (IqScanBtn != null) IqScanBtn.IsEnabled = false;
        LocalIqFile? local = null;
        try
        {
            AnalysisInfo.Text = "Читання IQ-файлу локально…";
            SetStatus("Читання IQ: " + Path.GetFileName(path));
            local = await Task.Run(() => LocalIqFile.Open(path, fmt, rateHz, centerHz));
            var info = new IqSessionInfo
            {
                IqId = "local-" + Guid.NewGuid().ToString("N"),
                Name = local.Name,
                Format = local.Format,
                SampleRate = local.SampleRate,
                CenterFreq = local.CenterFreq,
                Samples = local.TotalSamples,
                DurationS = local.DurationS,
                SizeBytes = local.SizeBytes,
            };
            IqCloseActive();
            StopAnalysisPlayback(resetCursor: true);
            ApplyOpenedIq(info, path, local);
            await Task.WhenAll(
                RequestIqWaterfallAsync(),
                RequestIqSpectrumAsync(0.0, appendRow: false));
            SetStatus("IQ-файл відкрито локально: " + local.Name);
        }
        catch (Exception ex)
        {
            local?.Dispose();
            AnalysisInfo.Text = "Не вдалося відкрити IQ: " + ex.Message;
            SetStatus("IQ: " + ex.Message);
        }
        finally
        {
            if (IqOpenBtn != null) IqOpenBtn.IsEnabled = true;
            if (IqScanBtn != null) IqScanBtn.IsEnabled = _iqInfo != null;
        }
    }

    /* ------------------------------------------------------------------ */
    /* saved IQ recordings: list / open / record from live receiver        */
    /* ------------------------------------------------------------------ */
    internal static string IqFormatRecording(IqRecordingInfo rec)
    {
        var when = rec.Name;
        if (DateTimeOffset.TryParse(rec.CreatedAt, CultureInfo.InvariantCulture,
                DateTimeStyles.AssumeUniversal, out var dt))
            when = dt.ToLocalTime().ToString("dd.MM HH:mm");
        var freq = IqDeviceDialog.FormatRange(rec.CenterFreq, rec.SampleRate);
        var rate = rec.SampleRate >= 1e6
            ? (rec.SampleRate / 1e6).ToString("0.##", CultureInfo.InvariantCulture) + " МС/с"
            : (rec.SampleRate / 1000.0).ToString("0.#", CultureInfo.InvariantCulture) + " кС/с";
        var dur = FormatTime(rec.DurationS);
        var size = (rec.SizeBytes / 1e6).ToString("0.0", CultureInfo.InvariantCulture) + " МБ";
        return $"{when} · {freq} · {rate} · {dur} · {size}";
    }

    private void OnIqConnectionChanged(bool online)
    {
        if (IqRecordBtn != null) IqRecordBtn.IsEnabled = online;
        if (ManageIqBtn != null) ManageIqBtn.IsEnabled = online;
        if (IqDirBtn != null) IqDirBtn.IsEnabled = online;
        if (!online)
        {
            _iqRecordingActive = false;
            if (IqRecordBtn != null) IqRecordBtn.Content = "⏺  IQ";
            if (IqCombo != null && !_iqComboBusy)
            {
                _iqComboBusy = true;
                try { IqCombo.ItemsSource = null; }
                finally { _iqComboBusy = false; }
            }
            return;
        }
        _ = SyncIqRecordStatusAsync();
        _ = RefreshIqRecordingsAsync();
    }

    /* ------------------------------------------------------------------ */
    /* IQ waterfall side-panel controls                                    */
    /* ------------------------------------------------------------------ */
    private void SyncIqWfControls()
    {
        _syncingIqWf = true;
        try
        {
            _iqWfAvg = Math.Clamp(_iqWfAvg, 1, 12);
            if (AnalysisAvgBox != null)
            {
                var values = new SortedSet<int> { 1, 2, 3, 4, 6, 8, 10, 12 };
                values.Add(_iqWfAvg);
                AnalysisAvgBox.ItemsSource = values
                    .Select(v => v.ToString(CultureInfo.InvariantCulture)).ToList();
                AnalysisAvgBox.SelectedItem = _iqWfAvg.ToString(CultureInfo.InvariantCulture);
            }
            if (AnalysisFlattenCheck != null)
                AnalysisFlattenCheck.IsChecked = _iqWfFlatten;
        }
        finally
        {
            _syncingIqWf = false;
        }
    }

    private async void AnalysisAvg_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (!_analysisReady || _syncingIqWf) return;
        if (AnalysisAvgBox?.SelectedItem is not string text ||
            !int.TryParse(text, out var avg)) return;
        _iqWfAvg = Math.Clamp(avg, 1, 12);
        SaveSettings();
        await ReloadIqWaterfallAsync();
    }

    private async void AnalysisFlatten_Changed(object sender, RoutedEventArgs e)
    {
        if (!_analysisReady || _syncingIqWf) return;
        _iqWfFlatten = AnalysisFlattenCheck?.IsChecked == true;
        SaveSettings();
        await ReloadIqWaterfallAsync();
    }

    private async Task ReloadIqWaterfallAsync()
    {
        if (_iqInfo == null) return;
        await Task.WhenAll(
            RequestIqWaterfallAsync(),
            RequestIqSpectrumAsync(_analysisPosSeconds, appendRow: false));
    }

    private void AnalysisAuto_Click(object sender, RoutedEventArgs e)
    {
        if (_iqInfo == null || _iqSpecRaw == null || _iqSpecRaw.Length < 2) return;
        var sorted = _iqSpecRaw.Select(b => (int)b).OrderBy(v => v).ToArray();
        var noise = sorted[(int)(sorted.Length * 0.35)] / 255.0;
        var peak = sorted[Math.Min(sorted.Length - 1, (int)(sorted.Length * 0.995))] / 255.0;
        double contrast = 1.0, offset = 0.0;
        if (peak - noise > 0.02)
        {
            const double targetLow = 0.04, targetHigh = 0.92;
            contrast = Math.Clamp((targetHigh - targetLow) / (peak - noise), 0.5, 4.0);
            offset = Math.Clamp(noise - targetLow / contrast, -0.5, 0.9);
        }
        ApplyAnalysisSettings(_analysisZoom, contrast, offset, _analysisVolume, null);
        OnIqDisplayChanged(AnalysisContrastSlider);
        SaveSettings();
    }

    /* ------------------------------------------------------------------ */
    /* saved IQ recordings manager                                         */
    /* ------------------------------------------------------------------ */
    private async void ManageIq_Click(object sender, RoutedEventArgs e)
    {
        if (!_client.Connected || string.IsNullOrWhiteSpace(_client.BaseUrl))
        {
            SetStatus("Спочатку підключіться до сервера");
            return;
        }
        var list = await FetchIqRecordingsAsync(reportErrors: true);
        if (list == null) return;
        var dialog = new IqManageDialog(list) { Owner = this };
        dialog.Resources[typeof(Button)] = FindResource(typeof(Button));
        if (dialog.ShowDialog() != true) return;
        var ids = dialog.Action == IqManageAction.DeleteAll
            ? list.Select(r => r.Id).ToList()
            : dialog.SelectedIds.ToList();
        if (ids.Count == 0) return;
        if (dialog.Action == IqManageAction.SyncSelected)
        {
            await SyncIqRecordingsAsync(list, ids);
            return;
        }
        if (_iqSourceRecordingId != null && ids.Contains(_iqSourceRecordingId))
            IqCloseActive();
        var baseUrl = _client.BaseUrl.TrimEnd('/');
        var removed = 0;
        var failed = 0;
        foreach (var id in ids)
        {
            try
            {
                using var resp = await IqHttp.DeleteAsync(
                    $"{baseUrl}/api/iq/recordings/{Uri.EscapeDataString(id)}");
                if (resp.IsSuccessStatusCode) removed++;
                else failed++;
            }
            catch
            {
                failed++;
            }
        }
        await RefreshIqRecordingsAsync();
        SetStatus(failed > 0
            ? $"Видалено IQ-записів: {removed}; не вдалося: {failed}"
            : $"Видалено IQ-записів: {removed}");
    }

    private static string LocalIqDirectory()
    {
        var appData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        var dir = Path.Combine(appData, "SdrScan", "iq");
        Directory.CreateDirectory(dir);
        return dir;
    }

    private static string SafeIqFileName(string? name, string fallback)
    {
        var file = Path.GetFileName((name ?? "").Trim());
        if (string.IsNullOrWhiteSpace(file)) file = fallback;
        foreach (var ch in Path.GetInvalidFileNameChars()) file = file.Replace(ch, '_');
        return string.IsNullOrWhiteSpace(file) ? "recording.cu8" : file;
    }

    private async Task SyncIqRecordingsAsync(
        IReadOnlyList<IqRecordingInfo> all, IReadOnlyList<string> ids)
    {
        if (!_client.Connected || string.IsNullOrWhiteSpace(_client.BaseUrl))
        {
            SetStatus("Спочатку підключіться до сервера");
            return;
        }
        var baseUrl = _client.BaseUrl.TrimEnd('/');
        var byId = all.GroupBy(r => r.Id).ToDictionary(g => g.Key, g => g.First());
        var dir = LocalIqDirectory();
        var saved = 0;
        var skipped = 0;
        var failed = 0;
        string? lastError = null;
        try
        {
            for (var i = 0; i < ids.Count; i++)
            {
                var id = ids[i];
                if (!byId.TryGetValue(id, out var rec)) continue;
                var fileName = SafeIqFileName(rec.Name, rec.Id);
                var dest = Path.Combine(dir, fileName);
                try
                {
                    if (rec.SizeBytes > 0 && File.Exists(dest) &&
                        new FileInfo(dest).Length == rec.SizeBytes)
                    {
                        skipped++;
                        continue;
                    }
                    SetStatus($"Синхронізація IQ {i + 1}/{ids.Count}: {fileName}");
                    var tmp = dest + ".part";
                    using (var resp = await IqHttp.GetAsync(
                               $"{baseUrl}/api/iq/recordings/{Uri.EscapeDataString(id)}/file",
                               HttpCompletionOption.ResponseHeadersRead))
                    {
                        if (!resp.IsSuccessStatusCode)
                        {
                            var body = await resp.Content.ReadAsStringAsync();
                            throw new InvalidOperationException(
                                ParseHttpError(body, (int)resp.StatusCode));
                        }
                        await using (var fs = new FileStream(
                                         tmp, FileMode.Create, FileAccess.Write, FileShare.None,
                                         256 * 1024, useAsync: true))
                        using (var net = await resp.Content.ReadAsStreamAsync())
                        {
                            await net.CopyToAsync(fs, 256 * 1024);
                            await fs.FlushAsync();
                        }
                    }
                    File.Move(tmp, dest, overwrite: true);
                    saved++;
                }
                catch (Exception ex)
                {
                    failed++;
                    lastError = ex.Message;
                    var tmp = dest + ".part";
                    try { if (File.Exists(tmp)) File.Delete(tmp); } catch { /* ignore */ }
                }
            }
        }
        finally
        {
            SetStatus(failed > 0
                ? $"IQ синхронізовано: {saved}, пропущено: {skipped}, помилок: {failed}" +
                  (lastError != null ? $" ({lastError})" : "") + $" → {dir}"
                : $"IQ синхронізовано: {saved}, пропущено: {skipped} → {dir}");
        }
    }

    private async void IqDir_Click(object sender, RoutedEventArgs e)
    {
        if (!_client.Connected || string.IsNullOrWhiteSpace(_client.BaseUrl))
        {
            SetStatus("Спочатку підключіться до сервера");
            return;
        }
        var baseUrl = _client.BaseUrl.TrimEnd('/');
        var current = "";
        try
        {
            using var doc = JsonDocument.Parse(
                await IqHttp.GetStringAsync($"{baseUrl}/api/iq/recordings_dir"));
            if (doc.RootElement.TryGetProperty("path", out var pathElement))
                current = pathElement.GetString() ?? "";
        }
        catch (Exception ex)
        {
            SetStatus("Тека IQ: " + ex.Message);
            return;
        }
        var dialog = new OpenFolderDialog { Title = "Тека для IQ-записів спектру" };
        // The server may return a Win32 verbatim path (\\?\C:\...).  Passing
        // that to IFileDialog.InitialDirectory makes ShellUtil throw
        // "Value does not fall within the expected range" and kills the app.
        var initial = StripVerbatimPrefix(current);
        if (initial.Length > 0 && Directory.Exists(initial)) dialog.InitialDirectory = initial;
        try
        {
            if (dialog.ShowDialog(this) != true) return;
        }
        catch (Exception ex)
        {
            SetStatus("Тека IQ: " + ex.Message);
            return;
        }
        var path = dialog.FolderName;
        try
        {
            using var resp = await IqHttp.PostAsync(
                $"{baseUrl}/api/iq/recordings_dir?path={Uri.EscapeDataString(path)}",
                new ByteArrayContent(Array.Empty<byte>()));
            var body = await resp.Content.ReadAsStringAsync();
            if (!resp.IsSuccessStatusCode)
                throw new InvalidOperationException(ParseHttpError(body, (int)resp.StatusCode));
            await RefreshIqRecordingsAsync();
            SetStatus("Теку IQ-записів змінено: " + path);
        }
        catch (Exception ex)
        {
            SetStatus("Тека IQ: " + ex.Message);
        }
    }

    private static string StripVerbatimPrefix(string? path)
    {
        var p = (path ?? "").Trim();
        if (p.StartsWith(@"\\?\UNC\", StringComparison.OrdinalIgnoreCase))
            return @"\\" + p.Substring(8);
        if (p.StartsWith(@"\\?\", StringComparison.Ordinal))
            return p.Substring(4);
        return p;
    }

    private async Task SyncIqRecordStatusAsync()
    {
        if (!_client.Connected || string.IsNullOrWhiteSpace(_client.BaseUrl)) return;
        try
        {
            var baseUrl = _client.BaseUrl.TrimEnd('/');
            var json = await IqHttp.GetStringAsync($"{baseUrl}/api/iq/record/status");
            var resp = JsonSerializer.Deserialize<IqRecordStatusResponse>(json, Json.Options);
            if (resp == null) return;
            _iqRecordingActive = resp.Active;
            if (IqRecordBtn != null)
                IqRecordBtn.Content = resp.Active ? "■  IQ" : "⏺  IQ";
        }
        catch { /* older server without IQ recording API */ }
    }

    private async Task<List<IqRecordingInfo>?> FetchIqRecordingsAsync(bool reportErrors)
    {
        if (!_client.Connected || string.IsNullOrWhiteSpace(_client.BaseUrl)) return null;
        try
        {
            var baseUrl = _client.BaseUrl.TrimEnd('/');
            var json = await IqHttp.GetStringAsync($"{baseUrl}/api/iq/recordings");
            return JsonSerializer.Deserialize<List<IqRecordingInfo>>(json, Json.Options)
                   ?? new List<IqRecordingInfo>();
        }
        catch (Exception ex)
        {
            if (reportErrors) SetStatus("IQ записи: " + ex.Message);
            return null;
        }
    }

    private async Task RefreshIqRecordingsAsync(string? selectId = null)
    {
        if (IqCombo == null) return;
        var list = await FetchIqRecordingsAsync(reportErrors: false);
        if (list == null) return;
        var rows = list.Select(r => new IqRecordingRow { Rec = r }).ToList();
        var keepId = selectId ?? (IqCombo.SelectedItem as IqRecordingRow)?.Rec.Id;
        _iqComboBusy = true;
        try
        {
            IqCombo.ItemsSource = rows;
            if (!string.IsNullOrEmpty(keepId))
                IqCombo.SelectedItem = rows.FirstOrDefault(r => r.Rec.Id == keepId);
        }
        finally { _iqComboBusy = false; }
    }

    private void SetIqComboSelection(string recId)
    {
        if (IqCombo == null || IqCombo.ItemsSource is not IEnumerable<IqRecordingRow> rows) return;
        var match = rows.FirstOrDefault(r => r.Rec.Id == recId);
        if (match == null) return;
        _iqComboBusy = true;
        try { IqCombo.SelectedItem = match; }
        finally { _iqComboBusy = false; }
    }

    private async void IqCombo_DropDownOpened(object? sender, EventArgs e)
    {
        await RefreshIqRecordingsAsync();
    }

    private async void IqCombo_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (_iqComboBusy) return;
        if (IqCombo.SelectedItem is not IqRecordingRow row) return;
        await OpenIqRecordingAsync(row.Rec.Id);
    }

    private static string ParseHttpError(string body, int status)
    {
        var detail = body;
        try
        {
            using var doc = JsonDocument.Parse(body);
            if (doc.RootElement.TryGetProperty("detail", out var d))
                detail = d.GetString() ?? body;
        }
        catch { /* keep raw body */ }
        return $"сервер {status}: {detail}";
    }

    private async Task OpenIqRecordingAsync(string recId)
    {
        if (!_client.Connected || string.IsNullOrWhiteSpace(_client.BaseUrl))
        {
            SetStatus("Спочатку підключіться до сервера");
            return;
        }
        var baseUrl = _client.BaseUrl.TrimEnd('/');
        try
        {
            SetStatus("Відкриття IQ-запису…");
            using var response = await IqHttp.PostAsync(
                $"{baseUrl}/api/iq/recordings/{Uri.EscapeDataString(recId)}/open",
                new ByteArrayContent(Array.Empty<byte>()));
            var body = await response.Content.ReadAsStringAsync();
            if (!response.IsSuccessStatusCode)
                throw new InvalidOperationException(ParseHttpError(body, (int)response.StatusCode));
            var info = JsonSerializer.Deserialize<IqSessionInfo>(body, Json.Options);
            if (info == null || string.IsNullOrWhiteSpace(info.IqId))
                throw new InvalidOperationException("сервер не повернув iq_id");
            IqCloseActive();
            StopAnalysisPlayback(resetCursor: true);
            ApplyOpenedIq(info, info.Name, local: null);
            _iqSourceRecordingId = recId;
            SetIqComboSelection(recId);
            await Task.WhenAll(
                RequestIqWaterfallAsync(),
                RequestIqSpectrumAsync(0.0, appendRow: false));
            SetStatus("IQ-запис відкрито: " + info.Name);
        }
        catch (Exception ex)
        {
            SetStatus("IQ-запис: " + ex.Message);
        }
    }

    private async Task<List<IqRecordDevice>?> FetchIqRecordDevicesAsync()
    {
        if (!_client.Connected || string.IsNullOrWhiteSpace(_client.BaseUrl)) return null;
        try
        {
            var baseUrl = _client.BaseUrl.TrimEnd('/');
            var json = await IqHttp.GetStringAsync($"{baseUrl}/api/iq/record/devices");
            var resp = JsonSerializer.Deserialize<IqRecordDevicesResponse>(json, Json.Options);
            return resp?.Devices ?? new List<IqRecordDevice>();
        }
        catch
        {
            // Older server without /api/iq/record/devices: use plain start.
            return null;
        }
    }

    private static string FormatIqDevice(IqRecordDevice d)
    {
        var rate = d.SampleRate >= 1_000_000
            ? $"{d.SampleRate / 1_000_000:0.###} MS/s"
            : d.SampleRate > 0 ? $"{d.SampleRate / 1000.0:0.#} кГц" : "?";
        var range = IqDeviceDialog.FormatRange(d.CenterHz, d.SampleRate);
        var parts = new List<string> { string.IsNullOrWhiteSpace(d.Name) ? d.Id : d.Name };
        if (!string.IsNullOrWhiteSpace(d.Driver)) parts.Add(d.Driver);
        parts.Add(rate);
        parts.Add(range);
        return string.Join(" · ", parts);
    }

    private async void IqRecord_Click(object sender, RoutedEventArgs e)
    {
        if (!_client.Connected || string.IsNullOrWhiteSpace(_client.BaseUrl))
        {
            SetStatus("Спочатку підключіться до сервера");
            return;
        }
        var baseUrl = _client.BaseUrl.TrimEnd('/');
        if (IqRecordBtn != null) IqRecordBtn.IsEnabled = false;
        try
        {
            if (!_iqRecordingActive)
            {
                var selectedDevices = new List<IqRecordDevice>();
                var devices = await FetchIqRecordDevicesAsync();
                if (devices is { Count: > 1 })
                {
                    var dlg = new IqDeviceDialog(devices) { Owner = this };
                    if (dlg.ShowDialog() != true)
                    {
                        SetStatus("Запис IQ скасовано");
                        return;
                    }
                    selectedDevices.AddRange(dlg.SelectedDevices);
                }
                else if (devices is { Count: 1 })
                {
                    selectedDevices.Add(devices[0]);
                }
                var deviceLabel = selectedDevices.Count switch
                {
                    0 => null,
                    1 => FormatIqDevice(selectedDevices[0]),
                    _ => $"{selectedDevices.Count} приймачі: " +
                         string.Join(", ", selectedDevices.Select(d => string.IsNullOrWhiteSpace(d.Name) ? d.Id : d.Name)),
                };
                var startUrl = $"{baseUrl}/api/iq/record/start";
                if (selectedDevices.Count == 1)
                    startUrl += "?device_id=" + Uri.EscapeDataString(selectedDevices[0].Id);
                else if (selectedDevices.Count > 1)
                    startUrl += "?device_ids=" + Uri.EscapeDataString(
                        string.Join(",", selectedDevices.Select(d => d.Id)));
                using var response = await IqHttp.PostAsync(
                    startUrl,
                    new ByteArrayContent(Array.Empty<byte>()));
                var body = await response.Content.ReadAsStringAsync();
                if (!response.IsSuccessStatusCode)
                    throw new InvalidOperationException(ParseHttpError(body, (int)response.StatusCode));
                using var doc = JsonDocument.Parse(body);
                var active = doc.RootElement.TryGetProperty("active", out var a) &&
                             a.ValueKind == JsonValueKind.True;
                if (!active) throw new InvalidOperationException("сервер не почав запис IQ");
                _iqRecordingActive = true;
                if (IqRecordBtn != null) IqRecordBtn.Content = "■  IQ";
                SetStatus("Запис IQ розпочато" + (string.IsNullOrWhiteSpace(deviceLabel) ? " (сирий потік приймача)…" : $" ({deviceLabel})…"));
            }
            else
            {
                using var response = await IqHttp.PostAsync(
                    $"{baseUrl}/api/iq/record/stop",
                    new ByteArrayContent(Array.Empty<byte>()));
                var body = await response.Content.ReadAsStringAsync();
                if (!response.IsSuccessStatusCode)
                    throw new InvalidOperationException(ParseHttpError(body, (int)response.StatusCode));
                var stop = JsonSerializer.Deserialize<IqRecordStopResponse>(body, Json.Options);
                _iqRecordingActive = false;
                if (IqRecordBtn != null) IqRecordBtn.Content = "⏺  IQ";
                var saved = stop?.Recordings is { Count: > 0 } many
                    ? many
                    : stop?.Recording is { } one ? new List<IqRecordingInfo> { one } : new List<IqRecordingInfo>();
                if (saved.Count > 0)
                {
                    var first = saved[0];
                    SetStatus(saved.Count == 1
                        ? "IQ-запис збережено: " + first.Name
                        : $"IQ-записів збережено: {saved.Count} · " + string.Join("; ", saved.Select(r => r.Name)));
                    await RefreshIqRecordingsAsync(first.Id);
                    await OpenIqRecordingAsync(first.Id);
                }
                else
                {
                    SetStatus("Запис IQ зупинено (файл порожній)");
                    await RefreshIqRecordingsAsync();
                }
            }
        }
        catch (Exception ex)
        {
            SetStatus("IQ запис: " + ex.Message);
            await SyncIqRecordStatusAsync();
        }
        finally
        {
            if (IqRecordBtn != null) IqRecordBtn.IsEnabled = _client.Connected;
        }
    }

    /* ------------------------------------------------------------------ */
    /* UI events                                                           */
    /* ------------------------------------------------------------------ */
    private async void IqOpen_Click(object sender, RoutedEventArgs e)
    {
        var rate = ParseIqRateHz();
        if (rate == null)
        {
            SetStatus("Вкажіть частоту дискретизації IQ у МГц (0.008…100)");
            return;
        }
        var center = ParseIqCenterHz();
        if (center == null)
        {
            SetStatus("Некоректна центральна частота IQ");
            return;
        }
        var fmt = IqFormatBox.SelectedItem as string ?? "auto";
        var dlg = new OpenFileDialog
        {
            Title = "Відкрити IQ-файл",
            Filter = "IQ-файли (*.wav;*.cu8;*.cs16;*.cf32;*.raw;*.iq;*.bin)|*.wav;*.cu8;*.cs16;*.cf32;*.raw;*.iq;*.bin|Усі файли (*.*)|*.*",
        };
        if (dlg.ShowDialog(this) != true) return;
        // A picked file already exists locally: analyse it locally with zero
        // transfer. Server-side recordings are opened from the IQ-recordings
        // list instead (the server does the analysis in place).
        await IqOpenLocalAsync(dlg.FileName, fmt, rate.Value, center.Value);
    }

    private async Task IqUploadAndOpenAsync(string path, string fmt, double rateHz, double centerHz)
    {
        IqCloseActive();
        StopAnalysisPlayback(resetCursor: true);
        var iqOpenBtn = IqOpenBtn;
        if (iqOpenBtn != null) iqOpenBtn.IsEnabled = false;
        if (IqScanBtn != null) IqScanBtn.IsEnabled = false;
        var baseUrl = _client.BaseUrl.TrimEnd('/');
        try
        {
            AnalysisInfo.Text = "Завантаження IQ на сервер…";
            SetStatus("Завантаження IQ: " + Path.GetFileName(path));
            var name = Path.GetFileName(path);
            var url = $"{baseUrl}/api/iq/open?name={Uri.EscapeDataString(name)}" +
                      $"&format={Uri.EscapeDataString(fmt)}" +
                      $"&sample_rate={Math.Round(rateHz).ToString("0", CultureInfo.InvariantCulture)}" +
                      $"&center_freq={centerHz.ToString("0.###", CultureInfo.InvariantCulture)}";
            using var request = new HttpRequestMessage(HttpMethod.Post, url);
            using (var fs = File.OpenRead(path))
            {
                var content = new StreamContent(fs);
                content.Headers.ContentType = new MediaTypeHeaderValue("application/octet-stream");
                content.Headers.ContentLength = fs.Length;
                request.Content = content;
                using var response = await IqHttp.SendAsync(
                    request, HttpCompletionOption.ResponseHeadersRead);
                var body = await response.Content.ReadAsStringAsync();
                if (!response.IsSuccessStatusCode)
                {
                    var detail = body;
                    try
                    {
                        using var doc = JsonDocument.Parse(body);
                        if (doc.RootElement.TryGetProperty("detail", out var d))
                            detail = d.GetString() ?? body;
                    }
                    catch { /* keep raw body */ }
                    throw new InvalidOperationException(
                        $"сервер {((int)response.StatusCode)}: {detail}");
                }
                var info = JsonSerializer.Deserialize<IqSessionInfo>(body, Json.Options);
                if (info == null || string.IsNullOrWhiteSpace(info.IqId))
                    throw new InvalidOperationException("сервер не повернув iq_id");
                ApplyOpenedIq(info, path, local: null);
            }
            await Task.WhenAll(
                RequestIqWaterfallAsync(),
                RequestIqSpectrumAsync(0.0, appendRow: false));
            SetStatus("IQ-файл відкрито: " + Path.GetFileName(path));
        }
        catch (Exception ex)
        {
            AnalysisInfo.Text = "Не вдалося відкрити IQ: " + ex.Message;
            SetStatus("IQ: " + ex.Message);
        }
        finally
        {
            if (iqOpenBtn != null) iqOpenBtn.IsEnabled = true;
            if (IqScanBtn != null) IqScanBtn.IsEnabled = _iqInfo != null;
        }
    }

    private void ApplyOpenedIq(IqSessionInfo info, string path, LocalIqFile? local)
    {
        _iqGeneration++;
        _iqLocalFile = local;
        _iqIsLocal = local != null;
        _iqSourceRecordingId = null;
        _iqInfo = info;
        var mode = (info.Mode ?? "").Trim().ToLowerInvariant();
        if (mode is not ("am" or "nfm" or "wfm" or "usb" or "lsb"
                or "p25" or "dmr" or "nxdn" or "nxdn96")) mode = "nfm";
        var offsetLimit = Math.Max(0.0, info.SampleRate * 0.48);
        var offset = Math.Clamp(double.IsFinite(info.OffsetHz) ? info.OffsetHz : 0.0,
            -offsetLimit, offsetLimit);
        var bwKhz = info.BandwidthHz > 0
            ? info.BandwidthHz / 1000.0
            : (DefaultBandwidth.TryGetValue(mode, out var fallbackBw)
                ? fallbackBw
                : IqDefaultBandwidthKhz);
        if (!(bwKhz > 0)) bwKhz = IqDefaultBandwidthKhz;
        _iqVfoOffsetHz = offset;
        _iqViewCenterHz = 0.0;
        _iqMode = mode;
        _iqBwKhz = bwKhz;
        if (info.Avg is >= 1 and <= 16) _iqWfAvg = Math.Clamp(info.Avg, 1, 12);
        if (info.Flatten.HasValue) _iqWfFlatten = info.Flatten.Value;
        SyncIqWfControls();
        _iqSpecRaw = null;
        _iqSpecFft = 0;
        _iqPeakDb = null;
        _analysisPosSeconds = 0.0;
        _analysisDuration = info.DurationS;
        _analysisSampleRate = (int)Math.Round(info.SampleRate);
        _analysisChannels = 2;
        _analysisPath = path;
        ClearIqWaterfall();
        _iqSyncingMode = true;
        try
        {
            if (IqModeBox != null) IqModeBox.SelectedItem = _iqMode;
        }
        finally { _iqSyncingMode = false; }
        if (IqBwBox != null)
            IqBwBox.Text = _iqBwKhz.ToString("0.###", CultureInfo.InvariantCulture);
        if (IqSeekSlider != null)
        {
            _iqSyncingSeek = true;
            IqSeekSlider.Minimum = 0;
            IqSeekSlider.Maximum = Math.Max(0.05, info.DurationS);
            IqSeekSlider.Value = 0;
            _iqSyncingSeek = false;
        }
        if (IqScanCombo != null)
        {
            IqScanCombo.ItemsSource = null;
            IqScanCombo.Visibility = Visibility.Collapsed;
        }
        SetIqUiVisible(true);
        UpdateIqUnitAndVfoBox();
        // Match the live panorama/waterfall look: same FFT size (recording
        // metadata when available) and same colour contrast/offset as the
        // Spectrum tab.
        var iqFft = info.Fft > 0 ? info.Fft : SelectedSpecFft();
        ApplyAnalysisSettings(1.0, _displayContrast, _displayOffset, _analysisVolume, iqFft);
        UpdateIqInfoText();
        UpdateIqOverlays();
        RenderIqPanorama();
        RenderIqWaterfall();
    }

    private void SetIqUiVisible(bool on)
    {
        if (IqDemodBar != null)
            IqDemodBar.Visibility = on ? Visibility.Visible : Visibility.Collapsed;
        if (IqSeekSlider != null)
            IqSeekSlider.Visibility = on ? Visibility.Visible : Visibility.Collapsed;
        if (IqWaveRange != null)
            IqWaveRange.Visibility = on ? Visibility.Visible : Visibility.Collapsed;
        if (IqWaveVfoText != null)
            IqWaveVfoText.Visibility = on ? Visibility.Visible : Visibility.Collapsed;
        if (IqScanBtn != null)
            IqScanBtn.IsEnabled = on;
        if (IqScanCombo != null && !on)
            IqScanCombo.Visibility = Visibility.Collapsed;
        if (AnalysisIqOpts != null) AnalysisIqOpts.IsEnabled = on;
        if (AnalysisAutoBtn != null) AnalysisAutoBtn.IsEnabled = on;
        if (AnalysisScaleCanvas != null)
        {
            AnalysisScaleCanvas.Visibility = on ? Visibility.Visible : Visibility.Collapsed;
            if (on)
            {
                UpdateAnalysisFrequencyScale();
            }
            else
            {
                AnalysisScaleCanvas.Children.Clear();
                _analysisScaleKey = null;
            }
        }
        if (WaveModeText != null) WaveModeText.Text = on ? "панорама IQ" : "осцилограма";
        if (SpecModeText != null) SpecModeText.Text = on ? "водоспад IQ" : "спектрограма";
        if (AnalysisPeak != null) AnalysisPeak.Text = "";
        if (on)
        {
            if (WaveCursor != null) WaveCursor.Visibility = Visibility.Collapsed;
            if (SpecCursor != null) SpecCursor.Visibility = Visibility.Collapsed;
        }
        else
        {
            HideIqLine(IqWaveVfo);
            HideIqLine(IqWaveBwL);
            HideIqLine(IqWaveBwR);
            HideIqLine(IqWfVfo);
            HideIqLine(IqWfBwL);
            HideIqLine(IqWfBwR);
            HideIqLine(IqWfTime);
        }
    }

    private static void HideIqLine(System.Windows.Shapes.Line? line)
    {
        if (line != null) line.Visibility = Visibility.Collapsed;
    }

    private void IqCloseActive(bool deleteRemote = true)
    {
        var info = _iqInfo;
        if (info == null)
        {
            SetIqUiVisible(false);
            return;
        }
        StopIqPlayback(keepPosition: false);
        _iqGeneration++;
        _iqSourceRecordingId = null;
        var wasLocal = _iqIsLocal;
        var local = _iqLocalFile;
        _iqLocalFile = null;
        _iqIsLocal = false;
        try { local?.Dispose(); } catch { /* ignore */ }
        _iqInfo = null;
        _iqSpecRaw = null;
        _iqSpecFft = 0;
        _iqPeakDb = null;
        ClearIqWaterfall();
        SetIqUiVisible(false);
        if (IqScanCombo != null)
        {
            IqScanCombo.ItemsSource = null;
            IqScanCombo.Visibility = Visibility.Collapsed;
        }
        if (deleteRemote && !wasLocal && _client.Connected && !string.IsNullOrWhiteSpace(_client.BaseUrl))
        {
            var baseUrl = _client.BaseUrl.TrimEnd('/');
            _ = Task.Run(async () =>
            {
                try
                {
                    using var resp = await IqHttp.DeleteAsync(
                        $"{baseUrl}/api/iq/{Uri.EscapeDataString(info.IqId)}");
                }
                catch { /* server may already be gone */ }
            });
        }
        if (WaveModeText != null) WaveModeText.Text = "осцилограма";
        if (SpecModeText != null) SpecModeText.Text = "спектрограма";
    }

    private void IqCleanup()
    {
        _iqGeneration++;
        _iqSpectrumDebounce?.Stop();
        StopIqPlayback(keepPosition: false);
        var local = _iqLocalFile;
        var wasLocal = _iqIsLocal;
        _iqLocalFile = null;
        _iqIsLocal = false;
        try { local?.Dispose(); } catch { /* ignore */ }
        if (!wasLocal && _iqInfo != null && _client.Connected && !string.IsNullOrWhiteSpace(_client.BaseUrl))
        {
            var baseUrl = _client.BaseUrl.TrimEnd('/');
            var id = _iqInfo.IqId;
            _ = Task.Run(async () =>
            {
                try { using var r = await IqHttp.DeleteAsync($"{baseUrl}/api/iq/{Uri.EscapeDataString(id)}"); }
                catch { /* ignore */ }
            });
        }
    }

    private double? ParseIqRateHz()
    {
        if (!TryParseDouble(IqRateBox.Text, out var mhz) || mhz < 0.008 || mhz > 100.0)
            return null;
        return mhz * 1_000_000.0;
    }

    private double? ParseIqCenterHz()
    {
        var text = (IqCenterBox.Text ?? "").Trim();
        if (text.Length == 0) return 0.0;
        if (!TryParseDouble(text, out var mhz) || mhz < 0.0 || mhz > 100_000.0)
            return null;
        return mhz * 1_000_000.0;
    }

    private void IqMode_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (_iqSyncingMode || _iqInfo == null) return;
        var mode = (IqModeBox.SelectedItem as string ?? "nfm").Trim().ToLowerInvariant();
        if (mode == _iqMode) return;
        _iqMode = mode;
        _iqBwKhz = mode switch
        {
            "am" => 9.0,
            "wfm" => 200.0,
            "usb" => 3.0,
            "lsb" => 3.0,
            "nxdn" => 8.0,
            "p25" or "dmr" or "nxdn96" => 12.5,
            _ => 12.5,
        };
        if (IqBwBox != null)
            IqBwBox.Text = _iqBwKhz.ToString("0.###", CultureInfo.InvariantCulture);
        UpdateIqInfoText();
        UpdateIqOverlays();
        if (_iqPlaying) RestartIqAudioAtCurrentPosition();
    }

    private void IqParam_KeyDown(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Enter || e.Key == Key.Return)
        {
            ApplyIqParamsFromBoxes();
            e.Handled = true;
        }
    }

    private void IqParam_LostFocus(object sender, RoutedEventArgs e) => ApplyIqParamsFromBoxes();

    private void ApplyIqParamsFromBoxes()
    {
        if (_iqInfo == null) return;
        var changed = false;
        if (TryParseDouble(IqBwBox.Text, out var bwKhz) && bwKhz >= 0.1 && bwKhz <= 250.0)
        {
            if (Math.Abs(bwKhz - _iqBwKhz) > 1e-6)
            {
                _iqBwKhz = bwKhz;
                changed = true;
            }
        }
        else
        {
            IqBwBox.Text = _iqBwKhz.ToString("0.###", CultureInfo.InvariantCulture);
        }

        var parsedVfo = false;
        var newOffset = _iqVfoOffsetHz;
        if (_iqInfo.CenterFreq > 0.0)
        {
            if (TryParseDouble(IqVfoBox.Text, out var mhz) && mhz > 0.0)
            {
                newOffset = mhz * 1_000_000.0 - _iqInfo.CenterFreq;
                parsedVfo = true;
            }
        }
        else if (TryParseDouble(IqVfoBox.Text, out var khz))
        {
            newOffset = khz * 1000.0;
            parsedVfo = true;
        }
        if (parsedVfo)
        {
            var limit = _iqInfo.SampleRate * 0.48;
            newOffset = Math.Clamp(newOffset, -limit, limit);
            if (Math.Abs(newOffset - _iqVfoOffsetHz) > 1e-6)
            {
                _iqVfoOffsetHz = newOffset;
                _iqViewCenterHz = newOffset;
                changed = true;
            }
        }
        UpdateIqUnitAndVfoBox();
        if (!changed) return;
        UpdateIqInfoText();
        UpdateIqOverlays();
        RenderIqPanorama();
        RenderIqWaterfall();
        if (_iqPlaying) RestartIqAudioAtCurrentPosition();
    }

    private void UpdateIqUnitAndVfoBox()
    {
        if (_iqInfo == null || IqVfoBox == null || IqVfoUnit == null) return;
        if (_iqInfo.CenterFreq > 0.0)
        {
            IqVfoUnit.Text = "МГц";
            IqVfoBox.Text = ((_iqInfo.CenterFreq + _iqVfoOffsetHz) / 1e6)
                .ToString("0.0000", CultureInfo.InvariantCulture);
        }
        else
        {
            IqVfoUnit.Text = "кГц від центру";
            IqVfoBox.Text = (_iqVfoOffsetHz / 1000.0)
                .ToString("+0.0;-0.0;0.0", CultureInfo.InvariantCulture);
        }
    }

    private void IqSeekTo(double seconds)
    {
        if (_iqInfo == null) return;
        var target = Math.Clamp(seconds, 0.0, _iqInfo.DurationS);
        var wasPlaying = _iqPlaying;
        _analysisPosSeconds = target;
        UpdateAnalysisCursors();
        if (wasPlaying)
        {
            StopIqPlayback(keepPosition: true);
            _analysisPosSeconds = target;
            StartIqPlayback();
        }
        else
        {
            ScheduleIqSpectrumDebounce();
        }
    }

    private void IqSeek_Changed(object sender, RoutedPropertyChangedEventArgs<double> e)
    {
        if (_iqSyncingSeek || _iqInfo == null) return;
        _analysisPosSeconds = Math.Clamp(e.NewValue, 0.0, _iqInfo.DurationS);
        if (_iqPlaying)
        {
            StopIqPlayback(keepPosition: true);
            _iqResumeAfterSeek = true;
        }
        UpdateAnalysisCursors();
        ScheduleIqSpectrumDebounce();
    }

    private void IqSeek_MouseUp(object sender, MouseButtonEventArgs e)
    {
        if (_iqInfo == null) return;
        if (_iqResumeAfterSeek)
        {
            _iqResumeAfterSeek = false;
            StartIqPlayback();
        }
    }

    private void ScheduleIqSpectrumDebounce()
    {
        if (_iqSpectrumDebounce == null)
        {
            _iqSpectrumDebounce = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(90) };
            _iqSpectrumDebounce.Tick += async (_, _) =>
            {
                _iqSpectrumDebounce?.Stop();
                if (_iqInfo != null)
                    await RequestIqSpectrumAsync(_analysisPosSeconds, appendRow: true);
            };
        }
        _iqSpectrumDebounce.Stop();
        _iqSpectrumDebounce.Start();
    }

    private void AnalysisImage_MouseMove(object sender, MouseEventArgs e)
    {
        if (_iqInfo == null)
        {
            if (!_analysisSelectionDragging || _analysisSamples == null
                || e.LeftButton != MouseButtonState.Pressed
                || sender is not FrameworkElement host || host.ActualWidth <= 0
                || double.IsNaN(_analysisSelectionAnchor))
                return;
            var frac = Math.Clamp(e.GetPosition(host).X / host.ActualWidth, 0.0, 1.0);
            var time = Math.Clamp(_analysisViewStart + frac * AnalysisViewDuration, 0.0, _analysisDuration);
            if (Math.Abs(time - _analysisSelectionAnchor) < 0.05) return;
            _analysisSelectionStart = Math.Min(_analysisSelectionAnchor, time);
            _analysisSelectionEnd = Math.Max(_analysisSelectionAnchor, time);
            UpdateAnalysisSelectionText();
            UpdateAnalysisSelectionOverlay();
            return;
        }
        if (e.LeftButton != MouseButtonState.Pressed) return;
        if (sender is FrameworkElement element)
            IqPointerAt(element, e.GetPosition(element).X);
    }

    private void AnalysisImage_MouseUp(object sender, MouseButtonEventArgs e)
    {
        if (_iqInfo == null)
        {
            _analysisSelectionDragging = false;
            return;
        }
        /* IQ pointer drag is stateless: each move applies the VFO directly. */
    }

    private void IqPointerAt(FrameworkElement element, double x)
    {
        if (_iqInfo == null || element.ActualWidth <= 0) return;
        ComputeIqView(out var left, out var span);
        if (span <= 0) return;
        var frac = Math.Clamp(x / element.ActualWidth, 0.0, 1.0);
        var offset = left + frac * span;
        var limit = _iqInfo.SampleRate * 0.48;
        offset = Math.Clamp(offset, -limit, limit);
        if (Math.Abs(offset - _iqVfoOffsetHz) < 1.0) return;
        _iqVfoOffsetHz = offset;
        UpdateIqUnitAndVfoBox();
        UpdateIqOverlays();
        RenderIqPanorama();
        RenderIqWaterfall();
        UpdateIqInfoText();
        if (_iqPlaying) RestartIqAudioAtCurrentPosition();
    }

    private void OnIqDisplayChanged(object? sender)
    {
        if (_iqInfo == null) return;
        if (ReferenceEquals(sender, AnalysisZoomSlider))
            _iqViewCenterHz = _iqVfoOffsetHz;
        RenderIqPanorama();
        RenderIqWaterfall();
        UpdateIqOverlays();
        UpdateIqInfoText();
    }

    /* ------------------------------------------------------------------ */
    /* spectrum frames                                                     */
    /* ------------------------------------------------------------------ */
    private async Task RequestIqSpectrumAsync(double time, bool appendRow)
    {
        if (_iqInfo == null) return;
        if (_iqSpectrumBusy)
        {
            _iqSpectrumPending = true;
            _iqPendingSpectrumTime = time;
            _iqPendingAppendRow = appendRow;
            return;
        }
        var info = _iqInfo;
        var generation = _iqGeneration;
        var isLocal = _iqIsLocal;
        var local = _iqLocalFile;
        if (!isLocal && (!_client.Connected || string.IsNullOrWhiteSpace(_client.BaseUrl)))
        {
            SetStatus("Сервер відключено");
            return;
        }
        _iqSpectrumBusy = true;
        try
        {
            var fft = SelectedFftSize();
            var avg = Math.Clamp(_iqWfAvg, 1, 12);
            var flatten = _iqWfFlatten;
            var flattenText = flatten ? "true" : "false";
            byte[] raw;
            double peakDb;
            if (isLocal)
            {
                if (local == null) return;
                var result = await Task.Run(() => local.SpectrumFrame(time, fft, avg, flatten));
                if (_iqInfo?.IqId != info.IqId || generation != _iqGeneration) return;
                raw = result.Raw;
                peakDb = result.PeakDb;
            }
            else
            {
                var baseUrl = _client.BaseUrl.TrimEnd('/');
                var url = $"{baseUrl}/api/iq/{Uri.EscapeDataString(info.IqId)}/spectrum" +
                          $"?time={time.ToString("0.###", CultureInfo.InvariantCulture)}&fft={fft}" +
                          $"&avg={avg}&flatten={flattenText}";
                var json = await IqHttp.GetStringAsync(url);
                if (_iqInfo?.IqId != info.IqId || generation != _iqGeneration) return;
                var resp = JsonSerializer.Deserialize<IqSpectrumResponse>(json, Json.Options);
                if (resp == null || string.IsNullOrEmpty(resp.Data)) return;
                raw = Convert.FromBase64String(resp.Data);
                peakDb = resp.PeakDb;
            }
            if (raw.Length < 2) return;
            _iqSpecRaw = raw;
            _iqSpecFft = raw.Length;
            _iqPeakDb = peakDb;
            RenderIqPanorama();
            RenderIqWaterfall();
            UpdateIqOverlays();
            UpdateIqInfoText();
        }
        catch (Exception ex)
        {
            if (_iqInfo?.IqId == info.IqId)
                SetStatus("IQ спектр: " + ex.Message);
        }
        finally
        {
            _iqSpectrumBusy = false;
            if (_iqSpectrumPending && _iqInfo != null)
            {
                _iqSpectrumPending = false;
                var t = _iqPendingSpectrumTime;
                var a = _iqPendingAppendRow;
                _ = RequestIqSpectrumAsync(t, a);
            }
        }
    }

    private async Task RequestIqWaterfallAsync()
    {
        if (_iqInfo == null) return;
        var info = _iqInfo;
        var generation = _iqGeneration;
        var isLocal = _iqIsLocal;
        var local = _iqLocalFile;
        if (!isLocal && (!_client.Connected || string.IsNullOrWhiteSpace(_client.BaseUrl))) return;
        try
        {
            var fft = SelectedFftSize();
            var avg = Math.Clamp(_iqWfAvg, 1, 12);
            var flatten = _iqWfFlatten;
            var flattenText = flatten ? "true" : "false";
            byte[] data;
            int rows;
            int cols;
            if (isLocal)
            {
                if (local == null) return;
                rows = IqWfDisplayHeight;
                data = await Task.Run(() => local.WaterfallRows(rows, fft, avg, flatten));
                cols = rows > 0 ? data.Length / rows : 0;
                if (cols <= 0 || data.Length < rows * cols) return;
                if (_iqInfo?.IqId != info.IqId || generation != _iqGeneration) return;
            }
            else
            {
                var baseUrl = _client.BaseUrl.TrimEnd('/');
                var url = $"{baseUrl}/api/iq/{Uri.EscapeDataString(info.IqId)}/waterfall" +
                          $"?rows={IqWfDisplayHeight}&fft={fft}&avg={avg}&flatten={flattenText}";
                var json = await IqHttp.GetStringAsync(url);
                if (_iqInfo?.IqId != info.IqId || generation != _iqGeneration) return;
                var resp = JsonSerializer.Deserialize<IqWaterfallResponse>(json, Json.Options);
                if (resp == null || resp.Rows <= 0 || resp.Fft <= 0) return;
                data = Convert.FromBase64String(resp.Data);
                rows = resp.Rows;
                cols = resp.Fft;
                if (data.Length < rows * cols) return;
            }
            // Keep the whole-file overview in the full-span raw buffer (top = t0).
            var rowBuf = new byte[cols];
            var outRow = new byte[IqWfFullWidth];
            for (var y = 0; y < IqWfDisplayHeight; y++)
            {
                var srcRow = (int)((long)y * rows / IqWfDisplayHeight);
                if (srcRow >= rows) srcRow = rows - 1;
                Buffer.BlockCopy(data, srcRow * cols, rowBuf, 0, cols);
                ResampleRow(rowBuf, outRow);
                Buffer.BlockCopy(outRow, 0, _iqWfRaw, y * IqWfFullWidth, IqWfFullWidth);
            }
            _iqWfValidRows = IqWfDisplayHeight;
            RenderIqWaterfall();
            UpdateIqOverlays();
            UpdateIqInfoText();
        }
        catch (Exception ex)
        {
            if (_iqInfo?.IqId == info.IqId)
                SetStatus("IQ водоспад: " + ex.Message);
        }
    }

    private void ClearIqWaterfall()
    {
        Array.Clear(_iqWfRaw, 0, _iqWfRaw.Length);
        _iqWfValidRows = 0;
        if (_iqWfPixels != null)
            Array.Clear(_iqWfPixels, 0, _iqWfPixels.Length);
        if (_analysisSpecBitmap != null && _iqWfPixels != null)
        {
            FillBg(_iqWfPixels, IqWfDisplayWidth, IqWfDisplayHeight, 10, 15, 23);
            _analysisSpecBitmap.WritePixels(
                new Int32Rect(0, 0, IqWfDisplayWidth, IqWfDisplayHeight),
                _iqWfPixels, IqWfDisplayWidth * 4, 0);
        }
    }

    private void AppendIqWaterfallRow(byte[] raw)
    {
        if (raw.Length < 2) return;
        var row = new byte[IqWfFullWidth];
        ResampleRow(raw, row);
        var stride = IqWfFullWidth;
        Array.Copy(_iqWfRaw, 0, _iqWfRaw, stride,
            (IqWfDisplayHeight - 1) * stride);
        Buffer.BlockCopy(row, 0, _iqWfRaw, 0, stride);
        if (_iqWfValidRows < IqWfDisplayHeight) _iqWfValidRows++;
    }

    private static void ResampleRow(byte[] src, byte[] dst)
    {
        var n = src.Length;
        var m = dst.Length;
        for (var x = 0; x < m; x++)
        {
            var pos = (x + 0.5) / m * n - 0.5;
            var i0 = (int)Math.Floor(pos);
            var f = pos - i0;
            var a = src[Math.Clamp(i0, 0, n - 1)];
            var b = src[Math.Clamp(i0 + 1, 0, n - 1)];
            dst[x] = (byte)Math.Round(a * (1.0 - f) + b * f);
        }
    }

    private void ComputeIqView(out double left, out double span)
    {
        if (_iqInfo == null)
        {
            left = 0;
            span = 1;
            return;
        }
        var sr = _iqInfo.SampleRate;
        var zoom = Math.Clamp(_analysisZoom, 1.0, 8.0);
        span = sr / zoom;
        var half = sr / 2.0;
        if (span >= sr - 1.0)
        {
            span = sr;
            left = -half;
            return;
        }
        var center = Math.Clamp(_iqViewCenterHz, -half + span / 2.0, half - span / 2.0);
        left = center - span / 2.0;
    }

    private string FormatIqFreq(double offsetHz)
    {
        if (_iqInfo == null) return "—";
        if (_iqInfo.CenterFreq > 0.0)
        {
            return ((_iqInfo.CenterFreq + offsetHz) / 1e6)
                .ToString("0.0000", CultureInfo.InvariantCulture) + " МГц";
        }
        return (offsetHz / 1000.0)
            .ToString("+0.0;-0.0;0.0", CultureInfo.InvariantCulture) + " кГц";
    }

    private void UpdateIqInfoText()
    {
        if (_iqInfo == null) return;
        if (AnalysisInfo != null)
        {
            var mode = _iqMode.ToUpperInvariant();
            AnalysisInfo.Text = (_iqIsLocal ? "локально · " : "") +
                string.Format(CultureInfo.InvariantCulture,
                "{0} · {1} · {2:0.###} МС/с · {3} · центр {4} · FFT {5} · {6} {7:0.###} кГц",
                _iqInfo.Name,
                _iqInfo.Format.ToUpperInvariant(),
                _iqInfo.SampleRate / 1e6,
                FormatTime(_iqInfo.DurationS),
                _iqInfo.CenterFreq > 0
                    ? (_iqInfo.CenterFreq / 1e6).ToString("0.0000", CultureInfo.InvariantCulture) + " МГц"
                    : "0 (відносна шкала)",
                _iqSpecFft > 0 ? _iqSpecFft : SelectedFftSize(),
                mode, _iqBwKhz);
        }
        if (AnalysisPeak != null)
        {
            AnalysisPeak.Text = _iqPeakDb.HasValue
                ? string.Format(CultureInfo.InvariantCulture, "пік +{0:0.0} дБ над шумом", _iqPeakDb.Value)
                : "";
        }
    }

    private void UpdateIqOverlays()
    {
        if (_iqInfo == null) return;
        AnalysisTime.Text = $"{FormatTime(_analysisPosSeconds)} / {FormatTime(_iqInfo.DurationS)}";
        if (IqSeekSlider != null && !_iqSyncingSeek)
        {
            _iqSyncingSeek = true;
            try
            {
                IqSeekSlider.Maximum = Math.Max(0.05, _iqInfo.DurationS);
                var target = Math.Clamp(_analysisPosSeconds, 0.0, IqSeekSlider.Maximum);
                if (Math.Abs(IqSeekSlider.Value - target) > 0.002)
                    IqSeekSlider.Value = target;
            }
            finally { _iqSyncingSeek = false; }
        }
        if (IqWaveRange != null)
        {
            ComputeIqView(out var left0, out var span0);
            IqWaveRange.Text = $"{FormatIqFreq(left0)} … {FormatIqFreq(left0 + span0)}";
        }
        if (IqWaveVfoText != null)
        {
            IqWaveVfoText.Text = string.Format(CultureInfo.InvariantCulture,
                "VFO {0} · {1} · {2:0.###} кГц",
                FormatIqFreq(_iqVfoOffsetHz), _iqMode.ToUpperInvariant(), _iqBwKhz);
        }
        ComputeIqView(out var left, out var span);
        var vfoFrac = span > 0 ? (_iqVfoOffsetHz - left) / span : -1;
        var halfBw = _iqBwKhz * 1000.0 / 2.0;
        var leftFrac = span > 0 ? (_iqVfoOffsetHz - halfBw - left) / span : -1;
        var rightFrac = span > 0 ? (_iqVfoOffsetHz + halfBw - left) / span : -1;

        PlaceIqVertical(IqWaveVfo, IqWaveBwL, IqWaveBwR, AnalysisWaveHost, vfoFrac, leftFrac, rightFrac);
        PlaceIqVertical(IqWfVfo, IqWfBwL, IqWfBwR, AnalysisSpectrogramHost, vfoFrac, leftFrac, rightFrac);
        if (IqWfTime != null && AnalysisSpectrogramHost != null)
        {
            var timeFrac = _iqInfo.DurationS > 0
                ? Math.Clamp(_analysisPosSeconds / _iqInfo.DurationS, 0.0, 1.0)
                : 0.0;
            var w = AnalysisSpectrogramHost.ActualWidth;
            var h = AnalysisSpectrogramHost.ActualHeight;
            if (w > 0 && h > 0)
            {
                var y = timeFrac * h;
                IqWfTime.X1 = 0;
                IqWfTime.X2 = w;
                IqWfTime.Y1 = y;
                IqWfTime.Y2 = y;
                IqWfTime.Visibility = Visibility.Visible;
            }
            else
            {
                IqWfTime.Visibility = Visibility.Collapsed;
            }
        }
    }

    private static void PlaceIqVertical(
        System.Windows.Shapes.Line vfo,
        System.Windows.Shapes.Line bwL,
        System.Windows.Shapes.Line bwR,
        FrameworkElement? host,
        double vfoFrac,
        double leftFrac,
        double rightFrac)
    {
        if (host == null || vfo == null || bwL == null || bwR == null) return;
        var w = host.ActualWidth;
        var h = host.ActualHeight;
        if (w <= 0 || h <= 0)
        {
            vfo.Visibility = bwL.Visibility = bwR.Visibility = Visibility.Collapsed;
            return;
        }
        SetVertical(vfo, vfoFrac, w, h);
        SetVertical(bwL, leftFrac, w, h);
        SetVertical(bwR, rightFrac, w, h);
    }

    private static void SetVertical(System.Windows.Shapes.Line line, double frac, double w, double h)
    {
        if (frac < 0 || frac > 1)
        {
            line.Visibility = Visibility.Collapsed;
            return;
        }
        var x = frac * w;
        line.X1 = x;
        line.X2 = x;
        line.Y1 = 0;
        line.Y2 = h;
        line.Visibility = Visibility.Visible;
    }

    /* ------------------------------------------------------------------ */
    /* IQ bitmap rendering                                                 */
    /* ------------------------------------------------------------------ */
    private void RenderIqPanorama()
    {
        if (_iqInfo == null || _iqSpecRaw == null || _waveBitmap == null) return;
        var raw = _iqSpecRaw;
        var n = raw.Length;
        if (n < 2) return;
        const int w = WaveWidth;
        const int h = WaveHeight;
        _iqPanoramaPixels ??= new byte[w * h * 4];
        var buf = _iqPanoramaPixels;
        FillBg(buf, w, h, 14, 21, 29);

        // subtle grid
        var grid = new byte[] { 58, 42, 30, 255 }; // B,G,R,A
        for (var gx = 1; gx < 4; gx++)
        {
            var x = w * gx / 4;
            for (var y = 0; y < h; y++)
                Buffer.BlockCopy(grid, 0, buf, (y * w + x) * 4, 4);
        }
        for (var gy = 1; gy < 4; gy++)
        {
            var y = h * gy / 4;
            for (var x = 0; x < w; x++)
                Buffer.BlockCopy(grid, 0, buf, (y * w + x) * 4, 4);
        }

        ComputeIqView(out var left, out var span);
        var sr = _iqInfo.SampleRate;
        var fill = new byte[] { 46, 74, 22, 255 };   // dark green
        var bright = new byte[] { 138, 217, 57, 255 }; // accent line
        var prevY = h - 2;
        for (var x = 0; x < w; x++)
        {
            var freq = left + (x + 0.5) / w * span;
            var pos = Math.Clamp((freq + sr / 2.0) / sr * (n - 1), 0.0, n - 1.0);
            var i0 = (int)Math.Floor(pos);
            var i1 = Math.Min(n - 1, i0 + 1);
            var f = pos - i0;
            var rv = (byte)Math.Round(raw[i0] * (1.0 - f) + raw[i1] * f);
            var mapped = _analysisDisplayLut[rv] / 255.0;
            var y = (int)Math.Round((h - 1) - 2 - mapped * (h - 5));
            y = Math.Clamp(y, 1, h - 2);
            for (var yy = y + 1; yy < h - 1; yy++)
                Buffer.BlockCopy(fill, 0, buf, (yy * w + x) * 4, 4);
            var lo = Math.Min(prevY, y);
            var hi = Math.Max(prevY, y);
            for (var yy = lo; yy <= hi; yy++)
                Buffer.BlockCopy(bright, 0, buf, (yy * w + x) * 4, 4);
            prevY = y;
        }
        _waveBitmap.WritePixels(new Int32Rect(0, 0, w, h), buf, w * 4, 0);
    }

    private void RenderIqWaterfall()
    {
        if (_iqInfo == null || _analysisSpecBitmap == null) return;
        const int w = IqWfDisplayWidth;
        const int h = IqWfDisplayHeight;
        _iqWfPixels ??= new byte[w * h * 4];
        var pixels = _iqWfPixels;
        FillBg(pixels, w, h, 10, 15, 23);
        if (_iqWfValidRows > 0)
        {
            ComputeIqView(out var left, out var span);
            var sr = _iqInfo.SampleRate;
            var rows = Math.Min(h, _iqWfValidRows);
            for (var y = 0; y < rows; y++)
            {
                var rowBase = y * IqWfFullWidth;
                var outBase = y * w * 4;
                for (var x = 0; x < w; x++)
                {
                    var freq = left + (x + 0.5) / w * span;
                    var colPos = Math.Clamp((freq + sr / 2.0) / sr * (IqWfFullWidth - 1),
                        0.0, IqWfFullWidth - 1.0);
                    var c0 = (int)Math.Floor(colPos);
                    var c1 = Math.Min(IqWfFullWidth - 1, c0 + 1);
                    var cf = colPos - c0;
                    var rv = (byte)Math.Round(
                        _iqWfRaw[rowBase + c0] * (1.0 - cf) + _iqWfRaw[rowBase + c1] * cf);
                    var paletteIndex = _analysisDisplayLut[rv];
                    var o = outBase + x * 4;
                    pixels[o] = SpectrumPalette.B[paletteIndex];
                    pixels[o + 1] = SpectrumPalette.G[paletteIndex];
                    pixels[o + 2] = SpectrumPalette.R[paletteIndex];
                    pixels[o + 3] = 255;
                }
            }
        }
        _analysisSpecBitmap.WritePixels(new Int32Rect(0, 0, w, h), pixels, w * 4, 0);
        UpdateAnalysisFrequencyScale();
    }

    private void UpdateAnalysisFrequencyScale()
    {
        if (AnalysisScaleCanvas == null) return;
        if (_iqInfo == null)
        {
            AnalysisScaleCanvas.Visibility = Visibility.Collapsed;
            if (AnalysisScaleCanvas.Children.Count > 0) AnalysisScaleCanvas.Children.Clear();
            _analysisScaleKey = null;
            return;
        }
        AnalysisScaleCanvas.Visibility = Visibility.Visible;
        var width = AnalysisScaleCanvas.ActualWidth;
        if (width <= 40 || _iqInfo.SampleRate <= 0) return;
        ComputeIqView(out var left, out var span);
        if (span <= 0) return;
        var center = _iqInfo.CenterFreq;
        var key = string.Create(CultureInfo.InvariantCulture,
            $"{left:R}|{span:R}|{center:R}|{width:R}");
        if (key == _analysisScaleKey && AnalysisScaleCanvas.Children.Count > 0) return;
        _analysisScaleKey = key;
        AnalysisScaleCanvas.Children.Clear();
        const int ticks = 8;
        var tickBrush = new SolidColorBrush(Color.FromRgb(0x5B, 0x6B, 0x7C));
        var textBrush = new SolidColorBrush(Color.FromRgb(0xA9, 0xB8, 0xC8));
        var decimals = span >= 1_000_000 ? 3 : (span >= 100_000 ? 4 : 5);
        var format = "F" + decimals;
        for (var i = 0; i <= ticks; i++)
        {
            var fraction = i / (double)ticks;
            var x = fraction * width;
            AnalysisScaleCanvas.Children.Add(new System.Windows.Shapes.Line
            {
                X1 = x, X2 = x, Y1 = 0, Y2 = 5,
                Stroke = tickBrush, StrokeThickness = 1,
            });
            var offsetHz = left + fraction * span;
            var text = center > 0
                ? ((center + offsetHz) / 1e6).ToString(format, CultureInfo.InvariantCulture)
                : (offsetHz / 1e6).ToString("+0.000;-0.000;0.000", CultureInfo.InvariantCulture) + " МГц";
            var label = new TextBlock
            {
                Text = text,
                FontSize = 9,
                Foreground = textBrush,
            };
            label.Measure(new Size(double.PositiveInfinity, double.PositiveInfinity));
            var labelWidth = label.DesiredSize.Width;
            var labelLeft = x - labelWidth / 2;
            if (i == 0) labelLeft = 4;
            if (i == ticks) labelLeft = width - labelWidth - 4;
            Canvas.SetLeft(label, labelLeft);
            Canvas.SetTop(label, 4);
            AnalysisScaleCanvas.Children.Add(label);
        }
    }

    private static void FillBg(byte[] buf, int w, int h, byte r, byte g, byte b)
    {
        for (var i = 0; i < w * h; i++)
        {
            var o = i * 4;
            buf[o] = b;
            buf[o + 1] = g;
            buf[o + 2] = r;
            buf[o + 3] = 255;
        }
    }

    /* ------------------------------------------------------------------ */
    /* audio playback                                                      */
    /* ------------------------------------------------------------------ */
    private void IqPlayToggle()
    {
        if (_iqInfo == null) return;
        if (_iqPlaying)
        {
            StopIqPlayback(keepPosition: true);
            return;
        }
        StartIqPlayback();
    }

    private void StartIqPlayback()
    {
        if (_iqInfo == null) return;
        if (!_iqIsLocal && (!_client.Connected || string.IsNullOrWhiteSpace(_client.BaseUrl)))
        {
            SetStatus("Спочатку підключіться до сервера");
            return;
        }
        if (_analysisPosSeconds >= _iqInfo.DurationS - 0.02)
            _analysisPosSeconds = 0;
        StopIqPlayback(keepPosition: true);
        try
        {
            _iqBuffer = new BufferedWaveProvider(new WaveFormat(IQAUDIO_SR, 16, 1))
            {
                BufferDuration = TimeSpan.FromSeconds(3),
                DiscardOnBufferOverflow = true,
                ReadFully = true,
            };
            _iqOut = new WaveOutEvent
            {
                Volume = (float)Math.Clamp(_analysisVolume, 0.0, 1.0),
            };
            _iqOut.Init(_iqBuffer);
            _iqOut.Play();
            _iqPlaying = true;
            _iqPlayStartPos = _analysisPosSeconds;
            _iqPlayWallStart = DateTime.UtcNow;
            _iqNextFeedSeconds = _analysisPosSeconds;
            _iqLastPollUtc = DateTime.MinValue;
            _iqAudioCts = new CancellationTokenSource();
            _ = IqAudioFeedLoopAsync(_iqAudioCts.Token);
            AnalysisPlayBtn.Content = "⏸  Пауза";
            _analysisTimer.Start();
            _ = RequestIqSpectrumAsync(_analysisPosSeconds, appendRow: true);
        }
        catch (Exception ex)
        {
            StopIqPlayback(keepPosition: true);
            SetStatus("IQ відтворення: " + ex.Message);
        }
    }

    private void StopIqPlayback(bool keepPosition)
    {
        _iqPlaying = false;
        try { _iqLocalFile?.StopDigital(); } catch { /* ignore */ }
        var cts = _iqAudioCts;
        _iqAudioCts = null;
        if (cts != null)
        {
            try { cts.Cancel(); } catch { /* ignore */ }
            try { cts.Dispose(); } catch { /* ignore */ }
        }
        var output = _iqOut;
        _iqOut = null;
        _iqBuffer = null;
        if (output != null)
        {
            try { output.Stop(); } catch { /* ignore */ }
            try { output.Dispose(); } catch { /* ignore */ }
        }
        if (!keepPosition) _analysisPosSeconds = 0.0;
        if (AnalysisPlayBtn != null) AnalysisPlayBtn.Content = "▶  Відтворити";
        if (_analysisOut == null || _analysisOut.PlaybackState != PlaybackState.Playing)
            _analysisTimer.Stop();
        UpdateAnalysisCursors();
    }

    private void RestartIqAudioAtCurrentPosition()
    {
        if (!_iqPlaying || _iqInfo == null) return;
        var pos = _analysisPosSeconds;
        StopIqPlayback(keepPosition: true);
        _analysisPosSeconds = pos;
        StartIqPlayback();
    }

    private async Task IqAudioFeedLoopAsync(CancellationToken ct)
    {
        try
        {
            while (!ct.IsCancellationRequested && _iqPlaying && _iqInfo != null)
            {
                var info = _iqInfo;
                var isLocal = _iqIsLocal;
                var local = _iqLocalFile;
                try
                {
                    while (!ct.IsCancellationRequested && _iqPlaying &&
                           _iqBuffer != null &&
                           _iqBuffer.BufferedDuration.TotalSeconds < 1.0 &&
                           _iqNextFeedSeconds < info.DurationS - 0.002)
                    {
                        var dur = Math.Min(1.0, info.DurationS - _iqNextFeedSeconds);
                        if (dur <= 0.002) break;
                        byte[] bytes;
                        if (isLocal)
                        {
                            if (local == null) break;
                            var st = _iqNextFeedSeconds;
                            var offset = _iqVfoOffsetHz;
                            var mode = _iqMode;
                            var bw = _iqBwKhz * 1000.0;
                            bytes = await Task.Run(
                                () => local.DemodChunk(st, dur, offset, mode, bw), ct);
                        }
                        else
                        {
                            var baseUrl = _client.BaseUrl.TrimEnd('/');
                            var url = $"{baseUrl}/api/iq/{Uri.EscapeDataString(info.IqId)}/audio" +
                                      $"?start={_iqNextFeedSeconds.ToString("0.####", CultureInfo.InvariantCulture)}" +
                                      $"&duration={dur.ToString("0.####", CultureInfo.InvariantCulture)}" +
                                      $"&offset={_iqVfoOffsetHz.ToString("0.##", CultureInfo.InvariantCulture)}" +
                                      $"&mode={Uri.EscapeDataString(_iqMode)}" +
                                      $"&bw={(_iqBwKhz * 1000.0).ToString("0.##", CultureInfo.InvariantCulture)}";
                            using var resp = await IqHttp.GetAsync(
                                url, HttpCompletionOption.ResponseHeadersRead, ct);
                            resp.EnsureSuccessStatusCode();
                            bytes = await resp.Content.ReadAsByteArrayAsync(ct);
                        }
                        if (ct.IsCancellationRequested || !_iqPlaying) break;
                        var buffer = _iqBuffer;
                        if (buffer != null && bytes.Length > 0)
                            buffer.AddSamples(bytes, 0, bytes.Length);
                        _iqNextFeedSeconds += dur;
                    }
                }
                catch (OperationCanceledException) { break; }
                catch (Exception ex)
                {
                    if (!ct.IsCancellationRequested)
                    {
                        _ = Dispatcher.BeginInvoke(new Action(() =>
                        {
                            SetStatus("IQ аудіо: " + ex.Message);
                            StopIqPlayback(keepPosition: true);
                        }));
                    }
                    break;
                }
                await Task.Delay(90, ct);
            }
        }
        catch (OperationCanceledException) { /* stopped */ }
        catch { /* ignore */ }
    }

    private void OnIqTimer()
    {
        if (_iqInfo == null || !_iqPlaying)
        {
            _analysisTimer.Stop();
            return;
        }
        var elapsed = (DateTime.UtcNow - _iqPlayWallStart).TotalSeconds;
        var pos = _iqPlayStartPos + elapsed;
        var buffered = _iqBuffer?.BufferedDuration.TotalSeconds ?? 0.0;
        if (pos >= _iqInfo.DurationS)
        {
            pos = _iqInfo.DurationS;
            _analysisPosSeconds = pos;
            UpdateAnalysisCursors();
            if (buffered <= 0.08)
                StopIqPlayback(keepPosition: true);
            return;
        }
        _analysisPosSeconds = Math.Clamp(pos, 0.0, _iqInfo.DurationS);
        UpdateAnalysisCursors();
        var now = DateTime.UtcNow;
        var pollMs = Math.Max(10.0, 1000.0 / Math.Max(1, _analysisFps));
        if ((now - _iqLastPollUtc).TotalMilliseconds >= pollMs - 4.0)
        {
            _iqLastPollUtc = now;
            _ = RequestIqSpectrumAsync(_analysisPosSeconds, appendRow: true);
        }
    }

    /* ------------------------------------------------------------------ */
    /* offline scan                                                        */
    /* ------------------------------------------------------------------ */
    private async void IqScan_Click(object sender, RoutedEventArgs e)
    {
        if (_iqInfo == null) return;
        var info = _iqInfo;
        var generation = _iqGeneration;
        var isLocal = _iqIsLocal;
        var local = _iqLocalFile;
        if (!isLocal && (!_client.Connected || string.IsNullOrWhiteSpace(_client.BaseUrl)))
        {
            SetStatus("Спочатку підключіться до сервера");
            return;
        }
        IqScanBtn.IsEnabled = false;
        SetStatus("Сканування IQ-файлу…");
        try
        {
            List<IqScanSignal> signals;
            if (isLocal)
            {
                if (local == null) return;
                signals = await Task.Run(() => local.ScanSignals(4096, 10.0));
                if (_iqInfo?.IqId != info.IqId || generation != _iqGeneration) return;
            }
            else
            {
                var baseUrl = _client.BaseUrl.TrimEnd('/');
                var url = $"{baseUrl}/api/iq/{Uri.EscapeDataString(info.IqId)}/scan?fft=4096&threshold_db=10";
                var json = await IqHttp.GetStringAsync(url);
                if (_iqInfo?.IqId != info.IqId || generation != _iqGeneration) return;
                var resp = JsonSerializer.Deserialize<IqScanResponse>(json, Json.Options);
                signals = resp?.Signals ?? new List<IqScanSignal>();
            }
            PopulateIqScanResults(signals, info);
        }
        catch (Exception ex)
        {
            SetStatus("IQ сканування: " + ex.Message);
        }
        finally
        {
            if (IqScanBtn != null) IqScanBtn.IsEnabled = _iqInfo != null;
        }
    }

    private void PopulateIqScanResults(IEnumerable<IqScanSignal> signals, IqSessionInfo info)
    {
        var items = new List<IqScanItem>();
        foreach (var sig in signals)
        {
            string freqText;
            if (info.CenterFreq > 0 && sig.FreqHz.HasValue)
                freqText = (sig.FreqHz.Value / 1e6)
                    .ToString("0.0000", CultureInfo.InvariantCulture) + " МГц";
            else
                freqText = (sig.OffsetHz / 1000.0)
                    .ToString("+0.0;-0.0;0.0", CultureInfo.InvariantCulture) + " кГц";
            var bwText = (sig.BandwidthHz / 1000.0)
                .ToString("0.#", CultureInfo.InvariantCulture);
            items.Add(new IqScanItem
            {
                Signal = sig,
                Text = string.Format(CultureInfo.InvariantCulture,
                    "{0}  +{1:0.0} дБ  ~{2} кГц", freqText, sig.Db, bwText),
            });
        }
        IqScanCombo.ItemsSource = items;
        IqScanCombo.Visibility = items.Count > 0 ? Visibility.Visible : Visibility.Collapsed;
        IqScanCombo.SelectedIndex = -1;
        SetStatus($"IQ: знайдено сигналів {items.Count}");
    }

    private void IqScanCombo_Changed(object sender, SelectionChangedEventArgs e)
    {
        if (_iqInfo == null) return;
        if (IqScanCombo.SelectedItem is not IqScanItem item) return;
        var limit = _iqInfo.SampleRate * 0.48;
        _iqVfoOffsetHz = Math.Clamp(item.Signal.OffsetHz, -limit, limit);
        _iqViewCenterHz = _iqVfoOffsetHz;
        UpdateIqUnitAndVfoBox();
        UpdateIqInfoText();
        UpdateIqOverlays();
        RenderIqPanorama();
        RenderIqWaterfall();
        if (_iqPlaying) RestartIqAudioAtCurrentPosition();
    }
}
