// SPDX-License-Identifier: GPL-3.0-or-later
using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Threading;
using Microsoft.Win32;
using SdrScan.Shared;

namespace SdrScan.ServerGui;

public partial class MainWindow : Window
{
    private static readonly Brush Green = new SolidColorBrush(Color.FromRgb(0x39, 0xD9, 0x8A));
    private static readonly Brush Red = new SolidColorBrush(Color.FromRgb(0xFF, 0x5D, 0x5D));
    private static readonly Brush Muted = new SolidColorBrush(Color.FromRgb(0x8B, 0x98, 0xA5));

    private readonly bool _autoStart;
    private Process? _process;
    private long _agentLogOffset;
    private bool _loadingSettings;
    private bool _restarting;
    private UpdateInfo? _updateInfo;
    private bool _checkingUpdate;
    private string? _closeAction;
    private const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
    private const string RunValue = "SdrScanServer";
    private readonly DispatcherTimer _stateTimer = new() { Interval = TimeSpan.FromSeconds(1) };
    private readonly DispatcherTimer _addressTimer = new() { Interval = TimeSpan.FromSeconds(5) };
    private string? _lastEngineState;
    private ServerConfig _loadedConfig = new();

    public MainWindow(bool autoStart)
    {
        InitializeComponent();
        UpdateMaximizeButton();
        _autoStart = autoStart;
        InitTray();

        LoadSettings();
        UpdateMode();
        UpdateAddress();
        UpdateControls();

        PortBox.TextChanged += (_, _) => UpdateAddress();

        _stateTimer.Tick += (_, _) => RefreshState();
        _stateTimer.Start();

        _addressTimer.Tick += (_, _) => UpdateAddress();
        _addressTimer.Start();

        Loaded += (_, _) =>
        {
            AppendLog($"config: {AppPaths.ConfigPath}");
            VersionText.Text = $"Версія {UpdateChecker.CurrentVersion}";
            _ = CheckUpdatesAsync(silent: true);
            StartLocalAgentIfNeeded();
            if (_autoStart || AutoStartCheck.IsChecked == true)
                StartServer();
        };

        // Closing the GUI only cleans up a core that this window spawned itself.
        // An agent-owned core keeps running in the background (the agent owns
        // its lifecycle and the client can still manage it).
        Closed += (_, _) =>
        {
            if (_process is not { HasExited: false }) return;
            try
            {
                _process.Kill(entireProcessTree: true);
                _process.WaitForExit(3000);
            }
            catch { /* already gone */ }
        };
    }

    /* ------------------------------------------------------------------ */
    /* updates                                                             */
    /* ------------------------------------------------------------------ */

    private void MockSettings_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new MockSettingsDialog(this, CorePort()) { Owner = this };
        dialog.ShowDialog();
    }

    private async void Update_Click(object sender, RoutedEventArgs e)
    {
        if (_updateInfo != null)
        {
            OpenUrl(_updateInfo.DownloadUrl);
            return;
        }
        await CheckUpdatesAsync(silent: false);
    }

    private static void OpenUrl(string url)
    {
        try
        {
            System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(url) { UseShellExecute = true });
        }
        catch
        {
            // no browser / blocked url: the user still has the release page link
        }
    }

    private async Task CheckUpdatesAsync(bool silent)
    {
        if (_checkingUpdate) return;
        _checkingUpdate = true;
        if (silent) UpdateBtn.IsEnabled = false;
        try
        {
            var info = await Task.Run(() => UpdateChecker.CheckAsync("SDRScan-Server-Setup.exe"));
            if (info != null)
            {
                _updateInfo = info;
                UpdateBtn.Content = $"⬇ Доступна версія {info.Version}";
                UpdateBtn.Foreground = Green;
                UpdateBtn.BorderBrush = Green;
                if (!silent)
                {
                    var text = $"Доступна нова версія SDR Scan Server {info.Version} " +
                               $"(у вас {UpdateChecker.CurrentVersion}).";
                    if (!string.IsNullOrWhiteSpace(info.Notes)) text += "\n\n" + info.Notes;
                    text += "\n\nВідкрити сторінку завантаження?";
                    var answer = MessageBox.Show(this, text, "Оновлення SDR Scan",
                        MessageBoxButton.YesNo, MessageBoxImage.Information);
                    if (answer == MessageBoxResult.Yes) OpenUrl(info.DownloadUrl);
                }
            }
            else if (!silent)
            {
                MessageBox.Show(this,
                    $"У вас остання версія ({UpdateChecker.CurrentVersion}) або не вдалося " +
                    $"зв'язатися з GitHub.\n\nСторінка релізів: https://github.com/{UpdateChecker.Repo}/releases",
                    "Оновлення SDR Scan", MessageBoxButton.OK, MessageBoxImage.Information);
            }
        }
        finally
        {
            _checkingUpdate = false;
            UpdateBtn.IsEnabled = true;
        }
    }

    /* ------------------------------------------------------------------ */
    /* settings                                                            */
    /* ------------------------------------------------------------------ */
    protected override void OnSourceInitialized(EventArgs e)
    {
        base.OnSourceInitialized(e);
        var handle = new System.Windows.Interop.WindowInteropHelper(this).Handle;
        System.Windows.Interop.HwndSource.FromHwnd(handle)?.AddHook(WindowChromeWndProc);
        FitToScreen();
    }

    private void FitToScreen()
    {
        if (WindowState == WindowState.Maximized) return;

        var area = SystemParameters.WorkArea;
        MaxWidth = area.Width;
        MaxHeight = area.Height;

        if (Width > area.Width - 40) Width = area.Width - 40;
        if (Height > area.Height - 40) Height = area.Height - 40;

        Left = area.Left + (area.Width - Width) / 2;
        Top = area.Top + (area.Height - Height) / 2;
    }

    private void LoadSettings()
    {
        _loadingSettings = true;
        ServerConfig config;
        try
        {
            config = File.Exists(AppPaths.ConfigPath)
                ? JsonSerializer.Deserialize<ServerConfig>(File.ReadAllText(AppPaths.ConfigPath), AppPaths.Json) ?? new ServerConfig()
                : new ServerConfig();
        }
        catch
        {
            config = new ServerConfig();
        }

        _loadedConfig = config;
        HostBox.Text = config.Host;
        PortBox.Text = config.Port.ToString();
        RtlPortBox.Text = config.RtlTcpPort.ToString();
        RtlGainBox.Text = string.IsNullOrWhiteSpace(config.RtlGain) ? "auto" : config.RtlGain;
        MultiOverlapBox.Text = config.MultiOverlapPercent.ToString(
            System.Globalization.CultureInfo.InvariantCulture);
        RetentionBox.Text = config.RetentionHours.ToString();
        MaxRecordBox.Text = config.MaxRecordSeconds.ToString();
        DataDirBox.Text = config.DataDir;
        IqRecordingsDirBox.Text = config.IqRecordingsDir;

        // Real SDR detection is always automatic now. The demo checkbox is
        // driven by the saved backend: only an explicit "mock" keeps it on.
        DemoCheck.IsChecked = string.Equals(config.Backend, "mock", StringComparison.OrdinalIgnoreCase);
        RustEngineCheck.IsChecked = string.Equals(config.ServerEngine, "rust", StringComparison.OrdinalIgnoreCase);

        try
        {
            if (File.Exists(AppPaths.GuiPath))
            {
                var gui = JsonSerializer.Deserialize<GuiSettings>(File.ReadAllText(AppPaths.GuiPath), AppPaths.Json);
                if (gui != null)
                {
                    AutoStartCheck.IsChecked = gui.AutoStart;
                    _closeAction = gui.CloseAction;
                }
            }
        }
        catch { /* defaults */ }

        StartWithWindowsCheck.IsChecked = IsStartWithWindowsEnabled();
        _loadingSettings = false;
        UpdateMode();
    }

    private static bool IsStartWithWindowsEnabled()
    {
        try
        {
            using var key = Microsoft.Win32.Registry.CurrentUser.OpenSubKey(RunKey);
            return key?.GetValue(RunValue) != null;
        }
        catch
        {
            return false;
        }
    }

    private void StartWithWindowsChanged(object sender, RoutedEventArgs e)
    {
        if (_loadingSettings) return;

        try
        {
            using var key = Microsoft.Win32.Registry.CurrentUser.CreateSubKey(RunKey, true);
            if (StartWithWindowsCheck.IsChecked == true)
            {
                var exe = Environment.ProcessPath;
                if (string.IsNullOrWhiteSpace(exe))
                    exe = Path.Combine(AppContext.BaseDirectory, "SdrScanServerGui.exe");
                key.SetValue(RunValue, $"\"{exe}\" --start");
                StatusText.Text = "Автозапуск при старті Windows увімкнено";
            }
            else
            {
                key.DeleteValue(RunValue, throwOnMissingValue: false);
                StatusText.Text = "Автозапуск при старті Windows вимкнено";
            }
        }
        catch (Exception ex)
        {
            MessageBox.Show(this, ex.Message, "Автозапуск", MessageBoxButton.OK, MessageBoxImage.Warning);
        }
    }

    private void SaveGuiSettings()
    {
        try
        {
            Directory.CreateDirectory(AppPaths.Dir);
            File.WriteAllText(AppPaths.GuiPath, JsonSerializer.Serialize(new GuiSettings
            {
                Mock = DemoCheck.IsChecked == true,
                Sdrplay = false,
                AutoStart = AutoStartCheck.IsChecked == true,
                AutoRtl = true,
                CloseAction = _closeAction,
            }, AppPaths.Json));
        }
        catch { /* ignore */ }
    }

    private bool TryBuildConfig(out ServerConfig config)
    {
        config = new ServerConfig();

        if (!int.TryParse(PortBox.Text.Trim(), out var port) || port is < 1 or > 65535)
        {
            MessageBox.Show(this, "Некоректний порт (1–65535).", "SDR Scan Server",
                MessageBoxButton.OK, MessageBoxImage.Warning);
            return false;
        }

        if (!int.TryParse(RtlPortBox.Text.Trim(), out var rtlPort) || rtlPort is < 1 or > 65535)
            rtlPort = 1234;
        if (!int.TryParse(RetentionBox.Text.Trim(), out var retention) || retention < 1)
            retention = 72;
        if (!int.TryParse(MaxRecordBox.Text.Trim(), out var maxRecord) || maxRecord < 1)
            maxRecord = 30;

        config.Host = string.IsNullOrWhiteSpace(HostBox.Text) ? "0.0.0.0" : HostBox.Text.Trim();
        config.Port = port;
        config.Backend = SelectedBackend();
        config.ServerEngine = RustEngineCheck.IsChecked == true ? "rust" : "python";
        config.RtlTcpHost = string.IsNullOrWhiteSpace(_loadedConfig.RtlTcpHost) ? "127.0.0.1" : _loadedConfig.RtlTcpHost;
        config.RtlTcpPort = rtlPort;
        config.RtlGain = string.IsNullOrWhiteSpace(RtlGainBox.Text) ? "auto" : RtlGainBox.Text.Trim();
        config.AutoRtlTcp = true;
        config.RtlTcpExe = _loadedConfig.RtlTcpExe;
        var overlap = 25.0;
        if (double.TryParse(
                MultiOverlapBox.Text.Trim().Replace(',', '.'),
                System.Globalization.NumberStyles.Float,
                System.Globalization.CultureInfo.InvariantCulture,
                out var parsedOverlap))
            overlap = parsedOverlap;
        config.MultiOverlapPercent = Math.Clamp(overlap, 0.0, 50.0);
        config.SdrplaySerial = _loadedConfig.SdrplaySerial;
        config.SdrplaySampleRate = _loadedConfig.SdrplaySampleRate;
        config.SdrplayPpm = _loadedConfig.SdrplayPpm;
        config.FobosSerial = _loadedConfig.FobosSerial;
        config.FobosSampleRate = _loadedConfig.FobosSampleRate;
        config.HackrfSerial = _loadedConfig.HackrfSerial;
        config.HackrfSampleRate = _loadedConfig.HackrfSampleRate;
        config.RetentionHours = retention;
        config.MaxRecordSeconds = maxRecord;
        config.DataDir = DataDirBox.Text.Trim();
        config.IqRecordingsDir = IqRecordingsDirBox.Text.Trim();
        config.RtlSampleRate = _loadedConfig.RtlSampleRate;
        config.SpectrumFft = _loadedConfig.SpectrumFft;
        config.SampleRate = _loadedConfig.SampleRate;
        config.BandwidthByMode = _loadedConfig.BandwidthByMode;
        config.SpectrumAvg = _loadedConfig.SpectrumAvg;
        config.SpectrumFlatten = _loadedConfig.SpectrumFlatten;
        config.SpectrumFps = _loadedConfig.SpectrumFps;
        config.ChannelFilterWindow = _loadedConfig.ChannelFilterWindow;
        config.ChannelFilterOrder = _loadedConfig.ChannelFilterOrder;
        config.FilterAudio = _loadedConfig.FilterAudio;
        config.DeviceRoles = _loadedConfig.DeviceRoles ?? new Dictionary<string, string>();
        config.DeviceRates = _loadedConfig.DeviceRates ?? new Dictionary<string, int>();
        config.DeviceGains = _loadedConfig.DeviceGains ?? new Dictionary<string, double?>();
        config.WidebandScanChannels = _loadedConfig.WidebandScanChannels;
        config.WidebandScanDwellMs = _loadedConfig.WidebandScanDwellMs;
        config.WidebandPeakScan = _loadedConfig.WidebandPeakScan;
        config.WidebandPeakObserveMs = _loadedConfig.WidebandPeakObserveMs;
        config.RtlTcpEndpoints = _loadedConfig.RtlTcpEndpoints ?? "";
        config.NoiseFlatness = _loadedConfig.NoiseFlatness;
        config.NoiseGate = _loadedConfig.NoiseGate;
        config.DsdTrunking = _loadedConfig.DsdTrunking;
        config.DsdChannelMap = _loadedConfig.DsdChannelMap;
        config.DsdGroupList = _loadedConfig.DsdGroupList;
        return true;
    }

    private void SaveConfig()
    {
        if (!TryBuildConfig(out var config)) return;
        Directory.CreateDirectory(AppPaths.Dir);
        try
        {
            // The server core and clients update config.json while the GUI is
            // open (per-device rates/gains, roles, bandwidths, wideband
            // options).  Only overwrite the fields this window actually owns,
            // otherwise the GUI's stale startup snapshot would erase them.
            var current = new Dictionary<string, JsonElement>();
            if (File.Exists(AppPaths.ConfigPath))
            {
                current = JsonSerializer.Deserialize<Dictionary<string, JsonElement>>(
                    File.ReadAllText(AppPaths.ConfigPath), AppPaths.Json)
                    ?? new Dictionary<string, JsonElement>();
            }
            var built = JsonSerializer.SerializeToElement(config, AppPaths.Json);
            var guiOwned = new HashSet<string>(StringComparer.OrdinalIgnoreCase)
            {
                "host", "port", "backend", "server_engine", "rtl_tcp_port", "rtl_gain",
                "multi_overlap_percent", "retention_hours", "max_record_seconds",
                "data_dir", "iq_recordings_dir",
            };
            foreach (var property in built.EnumerateObject())
            {
                if (guiOwned.Contains(property.Name) || !current.ContainsKey(property.Name))
                    current[property.Name] = property.Value.Clone();
            }
            File.WriteAllText(AppPaths.ConfigPath,
                JsonSerializer.Serialize(current, AppPaths.Json));
            _loadedConfig = config;
            return;
        }
        catch
        {
            // Fall back to the full snapshot if merging fails.
        }
        File.WriteAllText(AppPaths.ConfigPath, JsonSerializer.Serialize(config, AppPaths.Json));
        _loadedConfig = config;
    }

    /* ------------------------------------------------------------------ */
    /* ui                                                                  */
    /* ------------------------------------------------------------------ */
    private string SelectedBackend() => DemoCheck.IsChecked == true
        ? "mock"
        : (string.Equals(_loadedConfig.Backend, "b200", StringComparison.OrdinalIgnoreCase) ? "b200" : "auto");

    private void ModeChanged(object sender, RoutedEventArgs e)
    {
        if (_loadingSettings) return;
        UpdateMode();
    }

    private void UpdateMode()
    {
        var demo = DemoCheck.IsChecked == true;
        RtlPortBox.IsEnabled = !demo;
        RtlGainBox.IsEnabled = !demo;
        MultiOverlapBox.IsEnabled = !demo;
    }

    private void UpdateAddress()
    {
        var port = int.TryParse(PortBox.Text.Trim(), out var value) ? value : 47391;
        PortText.Text = $"порт: {port}";

        var addresses = LocalIpv4Addresses();
        var lines = new List<string> { "127.0.0.1" };
        lines.AddRange(addresses.Select(item => item.Address));
        AddressList.Text = string.Join(Environment.NewLine, lines);
    }

    private static List<(string Name, string Address)> LocalIpv4Addresses()
    {
        var result = new List<(string, string)>();

        try
        {
            foreach (var network in NetworkInterface.GetAllNetworkInterfaces())
            {
                if (network.OperationalStatus != OperationalStatus.Up)
                    continue;

                foreach (var unicast in network.GetIPProperties().UnicastAddresses)
                {
                    if (unicast.Address.AddressFamily != AddressFamily.InterNetwork)
                        continue;

                    var ip = unicast.Address.ToString();
                    if (System.Net.IPAddress.IsLoopback(unicast.Address))
                        continue;
                    if (ip.StartsWith("169.254.", StringComparison.Ordinal))
                        continue; // APIPA / link-local

                    result.Add((network.Name, ip));
                }
            }
        }
        catch { /* ignore */ }

        return result;
    }

    private void SetStatus(string text, bool running)
    {
        StatusText.Text = text;
        HeaderStatus.Text = running ? "працює" : "зупинено";
        StatusDot.Fill = running ? Green : Red;
        HeaderStatus.Foreground = running ? Green : Muted;
    }

    private int CorePort() => int.TryParse(PortBox.Text.Trim(), out var p) ? p : 47391;

    private bool IsCoreListening()
    {
        // Capture UI-thread values before entering Task.Run: reading PortBox.Text
        // from a worker thread throws (WPF thread affinity).
        var port = CorePort();
        return RunAgent(async () =>
        {
            using var probe = new TcpClient();
            using var cts = new System.Threading.CancellationTokenSource(300);
            try
            {
                await probe.ConnectAsync("127.0.0.1", port, cts.Token);
                return probe.Connected;
            }
            catch { return false; }
        }, false);
    }

    private static string ExecutableBaseDir() =>
        Path.GetDirectoryName(Environment.ProcessPath) ?? AppContext.BaseDirectory;

    private bool IsAgentInstalled() =>
        File.Exists(Path.Combine(ExecutableBaseDir(), "sdrscan-agent.exe"));

    private bool? AgentCoreRunning()
    {
        if (!IsAgentInstalled()) return null;
        var port = CorePort();
        return RunAgent<bool?>(async () =>
        {
            try
            {
                using var http = new HttpClient { Timeout = TimeSpan.FromMilliseconds(500) };
                var text = await http.GetStringAsync($"http://127.0.0.1:{port + 1}/agent/health");
                using var doc = JsonDocument.Parse(text);
                return doc.RootElement.TryGetProperty("core_running", out var r) && r.GetBoolean();
            }
            catch { return null; }
        }, null);
    }

    private bool IsCoreRunning()
    {
        if (_process is { HasExited: false }) return true;
        // With the agent installed it is the single source of truth: it reports
        // the core as running as soon as the process is spawned, before the
        // HTTP port starts listening.
        var agentState = AgentCoreRunning();
        if (agentState.HasValue) return agentState.Value;
        return IsCoreListening();
    }

    private static T RunAgent<T>(Func<Task<T>> action, T fallback)
    {
        try { return Task.Run(action).GetAwaiter().GetResult(); }
        catch { return fallback; }
    }

    private static bool AgentProcessRunning()
    {
        try { return Process.GetProcessesByName("sdrscan-agent").Length > 0; }
        catch { return false; }
    }

    /// <summary>Owner GUI starts the background agent when it is not running
    /// (e.g. after a reinstall, or when the GUI was opened manually without
    /// the login autostart).  The agent is a normal user-session process, not
    /// a Windows service.</summary>
    private bool StartLocalAgentIfNeeded()
    {
        if (!IsAgentInstalled() || AgentProcessRunning()) return false;
        try
        {
            var exe = Path.Combine(ExecutableBaseDir(), "sdrscan-agent.exe");
            Process.Start(new ProcessStartInfo(exe)
            {
                WorkingDirectory = ExecutableBaseDir(),
                UseShellExecute = false,
                CreateNoWindow = true,
            });
            AppendLog("agent: запускаю фоновий sdrscan-agent.exe");
            return true;
        }
        catch (Exception ex)
        {
            AppendLog($"agent: не вдалося запустити ({ex.Message})");
            return false;
        }
    }

    private bool TryAgentStart()
    {
        // The agent is installed next to the GUI. At login both start almost
        // simultaneously, so wait briefly for the agent HTTP port instead of
        // falling through and spawning a duplicate core on the same port.
        if (!IsAgentInstalled()) return false;
        StartLocalAgentIfNeeded();
        var port = CorePort();
        var lastError = "";
        var ok = RunAgent(async () =>
        {
            using var http = new HttpClient { Timeout = TimeSpan.FromMilliseconds(700) };
            var url = $"http://127.0.0.1:{port + 1}/agent";
            for (var attempt = 0; attempt < 25; attempt++)
            {
                try
                {
                    var text = await http.GetStringAsync(url + "/health");
                    using var doc = JsonDocument.Parse(text);
                    var running = doc.RootElement.TryGetProperty("core_running", out var r) && r.GetBoolean();
                    if (!running)
                    {
                        using var content = new StringContent("{}", Encoding.UTF8, "application/json");
                        var response = await http.PostAsync(url + "/start", content);
                        response.EnsureSuccessStatusCode();
                    }
                    return true;
                }
                catch (Exception ex)
                {
                    lastError = ex.Message;
                    await Task.Delay(200);
                }
            }
            return false;
        }, false);
        if (!ok && lastError.Length > 0)
            AppendLog($"agent: {CorePort() + 1} недоступний ({lastError})");
        return ok;
    }

    private bool TryAgentStop()
    {
        var port = CorePort();
        return RunAgent(async () =>
        {
            using var http = new HttpClient { Timeout = TimeSpan.FromSeconds(2) };
            var url = $"http://127.0.0.1:{port + 1}/agent";
            using var content = new StringContent("{}", Encoding.UTF8, "application/json");
            var response = await http.PostAsync(url + "/stop", content);
            response.EnsureSuccessStatusCode();
            // POST only queues the supervisor command; wait until the agent
            // reports the core stopped so the GUI does not flicker "running".
            for (var attempt = 0; attempt < 40; attempt++)
            {
                await Task.Delay(100);
                var text = await http.GetStringAsync(url + "/health");
                using var doc = JsonDocument.Parse(text);
                if (!(doc.RootElement.TryGetProperty("core_running", out var r) && r.GetBoolean()))
                    return true;
            }
            return false;
        }, false);
    }

    private void UpdateControls(bool? running = null)
    {
        var active = running ?? IsCoreRunning();
        StartBtn.IsEnabled = !active && !_restarting;
        StopBtn.IsEnabled = active && !_restarting;
        RestartBtn.IsEnabled = !_restarting;
        DemoCheck.IsEnabled = !active;
        RustEngineCheck.IsEnabled = !active;
        if (!active)
            ClientsText.Text = "сервер зупинено";
    }

    private void SetDevicesUnavailable(string summary)
    {
        if (DiscoverySummaryText != null) DiscoverySummaryText.Text = summary;
        if (DevicesList != null) DevicesList.ItemsSource = Array.Empty<DeviceRow>();
    }

    private static string FormatMhz(JsonElement value)
    {
        if (value.ValueKind != JsonValueKind.Number || !value.TryGetDouble(out var hz) || hz <= 0)
            return "—";
        return string.Format(System.Globalization.CultureInfo.InvariantCulture, "{0:0.0000} МГц", hz / 1e6);
    }

    private static string FormatSpanMhz(JsonElement value)
    {
        if (value.ValueKind != JsonValueKind.Number || !value.TryGetDouble(out var hz) || hz <= 0)
            return "—";
        return string.Format(System.Globalization.CultureInfo.InvariantCulture, "{0:0.##} МГц", hz / 1e6);
    }

    private static string ServerActivityText(string activity) => activity switch
    {
        "scanning" => "зараз: сканує частоти профілю",
        "recording" => "зараз: знайшов сигнал — записує",
        "listening" => "зараз: ручне прослуховування (VFO)",
        "spectrum" => "зараз: тримає панораму / спектр",
        "scan_ready" => "готовий сканувати частоти профілю",
        "uvd" => "приймає 740 МГц для UVD-декодера",
        "standby" => "у резерві",
        "waiting" => "очікування підключення",
        _ => "підключено",
    };

    private void RefreshDevicesPanel(JsonElement root)
    {
        var rows = new List<DeviceRow>();
        var backend = "";
        if (root.TryGetProperty("device", out var device)
            && device.ValueKind == JsonValueKind.Object
            && device.TryGetProperty("driver", out var drv))
        {
            backend = drv.GetString() ?? "";
        }

        if (root.TryGetProperty("devices", out var devices) && devices.ValueKind == JsonValueKind.Array)
        {
            foreach (var item in devices.EnumerateArray())
            {
                if (item.ValueKind != JsonValueKind.Object) continue;
                string Str(string key) =>
                    item.TryGetProperty(key, out var v) && v.ValueKind == JsonValueKind.String
                        ? (v.GetString() ?? "")
                        : "";
                var name = Str("name");
                var id = Str("id");
                var driver = Str("driver");
                var role = Str("role");
                var workRole = Str("work_role");
                var activity = Str("activity");
                var error = Str("error");
                var connected = !item.TryGetProperty("connected", out var cv)
                                || cv.ValueKind != JsonValueKind.False;
                var center = item.TryGetProperty("center_hz", out var cz) ? FormatMhz(cz) : "—";
                var span = item.TryGetProperty("span_hz", out var sz) ? FormatSpanMhz(sz) : "—";
                var multi = root.TryGetProperty("multi", out var mv)
                            && mv.ValueKind == JsonValueKind.True;
                double desiredHz = item.TryGetProperty("desired_rate", out var dr)
                                   && dr.ValueKind == JsonValueKind.Number
                                   && dr.TryGetDouble(out var dv)
                    ? dv : 0;

                string status;
                string usage;
                if (string.Equals(driver, "mock", StringComparison.OrdinalIgnoreCase))
                {
                    status = "демо";
                    usage = "демо-режим: синтетичний сигнал (реальні SDR не використовуються)";
                }
                else if (workRole is "spectrum" or "scan" or "both" or "uvd")
                {
                    status = workRole switch
                    {
                        "spectrum" => "Спектр",
                        "scan" => "Сканер",
                        "uvd" => "UVD-декодер",
                        _ => "Універсальний",
                    };
                    usage = connected
                        ? ServerActivityText(activity)
                        : "очікування підключення" + (string.IsNullOrWhiteSpace(error) ? "" : " (помилка)");
                    if (connected && desiredHz > 0)
                        usage += string.Format(
                            System.Globalization.CultureInfo.InvariantCulture,
                            " · Fs {0:0.###} MS/s", desiredHz / 1e6);
                }
                else if (!connected)
                {
                    status = string.IsNullOrWhiteSpace(error) ? "очікування" : "очікування / помилка";
                    usage = string.IsNullOrWhiteSpace(error)
                        ? "не використовується: очікує підключення"
                        : "не використовується (повторна спроба підключення)";
                }
                else if (role == "active")
                {
                    status = "працює";
                    usage = multi
                        ? "прийом (VFO), демодуляція, сканер, записи"
                        : "прийом, демодуляція, сканер, записи, спектр";
                }
                else
                {
                    status = "працює";
                    usage = "панорама: додає смугу у спектр і водоспад";
                }

                rows.Add(new DeviceRow
                {
                    Name = string.IsNullOrWhiteSpace(name) ? id : name,
                    Id = id,
                    Driver = driver,
                    Status = status,
                    Usage = usage,
                    Center = center,
                    Span = span,
                    Error = error,
                    Connected = connected,
                });
            }
        }

        DevicesList.ItemsSource = rows;

        if (string.Equals(backend, "mock", StringComparison.OrdinalIgnoreCase))
        {
            DiscoverySummaryText.Text = rows.Count == 0
                ? "Демо-режим (емулятор): реальні SDR не використовуються."
                : "Демо-режим (емулятор): реальні SDR не використовуються (увімкнено галочку «Демо-режим» або реальних пристроїв не знайдено).";
            return;
        }

        var connectedCount = rows.Count(r => r.Connected);
        var waiting = rows.Count(r => !r.Connected);
        DiscoverySummaryText.Text = rows.Count == 0
            ? "Пристрої ще не виявлено (сервер запускається або не повернув список)."
            : waiting > 0
                ? $"Автоматичне виявлення: знайдено {rows.Count}, підключено {connectedCount}, очікують {waiting}. Реальні пристрої не замінюються демо-режимом."
                : $"Автоматичне виявлення: знайдено {rows.Count}, підключено {connectedCount}. Демо-режим не використовується.";
    }

    private void RefreshAgentLog()
    {
        try
        {
            var logPath = Path.Combine(Path.GetDirectoryName(AppPaths.ConfigPath) ?? AppPaths.Dir, "agent-core.log");
            if (!File.Exists(logPath)) return;
            var info = new FileInfo(logPath);
            if (info.Length < _agentLogOffset) _agentLogOffset = 0;
            if (info.Length == _agentLogOffset) return;
            if (_agentLogOffset == 0 && info.Length > 128 * 1024)
                _agentLogOffset = info.Length - 128 * 1024;
            using var stream = new FileStream(logPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
            stream.Seek(_agentLogOffset, SeekOrigin.Begin);
            using var reader = new StreamReader(stream, Encoding.UTF8);
            var text = reader.ReadToEnd();
            _agentLogOffset = stream.Position;
            if (text.Length == 0) return;
            Dispatcher.BeginInvoke(() =>
            {
                LogBox.AppendText(text);
                if (!text.EndsWith("\n", StringComparison.Ordinal)) LogBox.AppendText(Environment.NewLine);
                LogBox.ScrollToEnd();
            });
        }
        catch { /* log file is diagnostic only */ }
    }

    private void RefreshState()
    {
        RefreshAgentLog();
        if (_restarting) return;
        var running = IsCoreRunning();
        UpdateControls(running);
        if (!running)
        {
            SetStatus("сервер зупинено", false);
            ClientsText.Text = "сервер зупинено";
            ScanStateText.Text = "сервер зупинено";
            ProfileText.Text = "";
            ServerSignalState.Text = "сервер зупинено";
            ServerSignalText.Text = "Сигнал: —";
            SetDevicesUnavailable("Сервер зупинено — запустіть сервер, щоб побачити виявлені SDR.");
            RefreshUvdStopped();
            return;
        }
        if (StatusText.Text == "сервер зупинено" || StatusText.Text == "зупинено" ||
            StatusText.Text == "агент не відповідає")
            SetStatus("сервер запускається…", true);

        try
        {
            if (!File.Exists(AppPaths.StatePath))
            {
                ClientsText.Text = "очікування…";
                ScanStateText.Text = "очікування…";
                ProfileText.Text = "";
                ServerSignalState.Text = "очікування…";
                ServerSignalText.Text = "Сигнал: —";
                SetDevicesUnavailable("Сервер запускається — очікування списку пристроїв…");
                RefreshUvdStopped("Сервер запускається — очікування стану UVD-декодера…");
                return;
            }

            using var doc = JsonDocument.Parse(ReadSharedText(AppPaths.StatePath));
            var root = doc.RootElement;

            var state = root.TryGetProperty("state", out var s) ? s.GetString() : "?";
            _lastEngineState = state;
            var freq = root.TryGetProperty("freq", out var f) ? f.GetInt64() : 0;
            var snr = root.TryGetProperty("snr", out var n) ? n.GetDouble() : 0;
            var rssi = root.TryGetProperty("rssi", out var rr) ? rr.GetDouble() : -100.0;
            var currentMode = root.TryGetProperty("mode", out var md) ? md.GetString()?.ToUpperInvariant() : "";
            ScanStateText.Text = freq > 0
                ? $"Стан: {state}   {freq / 1e6:0.0000} MHz   SNR {snr:0.0} dB"
                : $"Стан: {state}";
            ServerSignalState.Text = freq > 0
                ? $"{state} · {freq / 1e6:0.0000} MHz {currentMode}"
                : state ?? "-";
            ServerSignalText.Text = state is "idle" or "error"
                ? "Сигнал: —"
                : string.Format(
                    System.Globalization.CultureInfo.InvariantCulture,
                    "Сигнал: {0:0.0} dBFS · SNR {1:0.0} дБ", rssi, Math.Max(0.0, snr));

            RefreshDevicesPanel(root);
            RefreshUvdTab(root);

            var clients = root.TryGetProperty("clients", out var c) && c.ValueKind == JsonValueKind.Array
                ? c
                : default;
            var addresses = new List<string>();
            if (clients.ValueKind == JsonValueKind.Array)
            {
                foreach (var item in clients.EnumerateArray())
                {
                    if (item.TryGetProperty("address", out var a) && a.ValueKind == JsonValueKind.String)
                        addresses.Add(a.GetString() ?? "");
                }
            }
            ClientsText.Text = addresses.Count == 0
                ? "нікого"
                : string.Join(Environment.NewLine, addresses);

            var profile = root.TryGetProperty("profile_data", out var p) ? p : default;
            var name = profile.TryGetProperty("name", out var pn) ? pn.GetString() : "profile";
            var entries = profile.TryGetProperty("entries", out var pe) ? pe : default;
            var count = entries.ValueKind == JsonValueKind.Array ? entries.GetArrayLength() : 0;

            var lines = new List<string> { $"Профіль: {name}   точок: {count}", "" };
            if (entries.ValueKind == JsonValueKind.Array)
            {
                foreach (var entry in entries.EnumerateArray())
                {
                    var enabled = entry.TryGetProperty("enabled", out var en) && en.GetBoolean() ? "✓" : "✗";
                    var kind = entry.TryGetProperty("kind", out var k) ? k.GetString() : "freq";
                    var mode = entry.TryGetProperty("mode", out var m) ? m.GetString()?.ToUpperInvariant() : "NFM";
                    var label = entry.TryGetProperty("name", out var ln) && ln.ValueKind == JsonValueKind.String
                        ? ln.GetString()
                        : "";

                    string range;
                    if (kind == "range")
                    {
                        var start = entry.TryGetProperty("start", out var st) ? st.GetInt64() : 0;
                        var end = entry.TryGetProperty("end", out var ed) ? ed.GetInt64() : 0;
                        var step = entry.TryGetProperty("step", out var sp) ? sp.GetInt64() : 0;
                        range = $"{start / 1e6:0.0000}–{end / 1e6:0.0000} MHz, крок {step / 1000.0:0.0} кГц";
                    }
                    else
                    {
                        var freqEntry = entry.TryGetProperty("freq", out var fe) ? fe.GetInt64() : 0;
                        range = $"{freqEntry / 1e6:0.0000} MHz";
                        if (entry.TryGetProperty("band_search", out var bs) &&
                            bs.ValueKind == JsonValueKind.True)
                            range += " · пошук по смузі";
                    }

                    lines.Add($"{enabled}  {range}  {mode}  {label}");
                }
            }

            ProfileText.Text = string.Join(Environment.NewLine, lines);

            if (StatusText.Text.StartsWith("сервер запускається", StringComparison.Ordinal))
                SetStatus("сервер працює", true);
        }
        catch
        {
            ClientsText.Text = "—";
            ScanStateText.Text = "—";
            RefreshUvdStopped("UVD-декодер: не вдалося прочитати стан сервера.");
        }
    }

    private void StartServer()
    {
        if (_process is { HasExited: false }) return;

        _lastEngineState = null;
        SaveConfig();
        SaveGuiSettings();

        // The background agent owns the core when installed; delegate start to it
        // instead of spawning a duplicate listener on the same port.
        if (IsAgentInstalled())
        {
            if (TryAgentStart())
            {
                SetStatus("сервер запускається…", true);
                UpdateControls();
                return;
            }
            SetStatus("агент не відповідає", false);
            UpdateControls();
            return;
        }
        if (IsCoreListening())
        {
            SetStatus("сервер уже працює", true);
            UpdateControls();
            return;
        }

        var useRust = RustEngineCheck.IsChecked == true;
        var exeName = useRust ? "sdrscan-server-rust.exe" : "sdrscan-server.exe";
        AppendLog($"engine: {(useRust ? "rust" : "python")} ({exeName})");
        var exe = Path.Combine(AppContext.BaseDirectory, exeName);
        if (!File.Exists(exe))
        {
            SetStatus($"{exeName} не знайдено поруч із програмою", false);
            MessageBox.Show(this, $"Не знайдено {exeName}.\nВін має лежати в тій самій теці.",
                "SDR Scan Server", MessageBoxButton.OK, MessageBoxImage.Error);
            return;
        }

        var info = new ProcessStartInfo(exe)
        {
            WorkingDirectory = AppContext.BaseDirectory,
            UseShellExecute = false,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            CreateNoWindow = true,
        };
        info.Environment["SDRSCAN_CONFIG"] = AppPaths.ConfigPath;
        info.Environment["SDRSCAN_STATE"] = AppPaths.StatePath;

        var backend = SelectedBackend();
        var rtlBasePort = int.TryParse(RtlPortBox.Text.Trim(), out var parsedRtlPort) ? parsedRtlPort : 1234;
        info.Environment["SDRSCAN_BACKEND"] = backend;
        info.Environment["SDRSCAN_RTL_TCP_PORT"] = rtlBasePort.ToString();
        info.Environment["SDRSCAN_AUTO_RTL"] = "1";

        try
        {
            var process = new Process { StartInfo = info, EnableRaisingEvents = true };
            process.OutputDataReceived += (_, e) => AppendLog(e.Data);
            process.ErrorDataReceived += (_, e) => AppendLog(e.Data);
            process.Exited += (_, _) => Dispatcher.BeginInvoke(OnProcessExited);

            _process = process;
            process.Start();
            process.BeginOutputReadLine();
            process.BeginErrorReadLine();

            SetStatus("сервер запускається…", true);
            UpdateControls();
        }
        catch (Exception ex)
        {
            _process = null;
            SetStatus("помилка запуску", false);
            UpdateControls();
            MessageBox.Show(this, ex.Message, "SDR Scan Server",
                MessageBoxButton.OK, MessageBoxImage.Error);
        }
    }

    private void OnProcessExited()
    {
        _process = null;
        _lastEngineState = null;
        SetStatus("зупинено", false);
        UpdateControls();
    }

    private void CheckRtlWatchdog()
    {
        // rtl_tcp processes are owned and restarted by the server core in
        // automatic mode; the GUI no longer starts a competing copy.
    }

    private static bool TryAgentRestartCore(int port)
    {
        try
        {
            using var http = new HttpClient { Timeout = TimeSpan.FromMilliseconds(800) };
            var url = $"http://127.0.0.1:{port + 1}/agent";
            long? oldPid = null;
            var initial = http.GetStringAsync(url + "/health").GetAwaiter().GetResult();
            using (var doc = JsonDocument.Parse(initial))
            {
                if (doc.RootElement.TryGetProperty("core_pid", out var p) && p.ValueKind == JsonValueKind.Number)
                    oldPid = p.GetInt64();
            }
            using var content = new StringContent("{}", Encoding.UTF8, "application/json");
            using (var response = http.PostAsync(url + "/restart", content).GetAwaiter().GetResult())
                response.EnsureSuccessStatusCode();

            for (var attempt = 0; attempt < 75; attempt++)
            {
                Thread.Sleep(200);
                try
                {
                    var text = http.GetStringAsync(url + "/health").GetAwaiter().GetResult();
                    using var doc = JsonDocument.Parse(text);
                    var running = doc.RootElement.TryGetProperty("core_running", out var r) && r.GetBoolean();
                    if (!running) continue;
                    long? pid = doc.RootElement.TryGetProperty("core_pid", out var p) && p.ValueKind == JsonValueKind.Number
                        ? p.GetInt64()
                        : null;
                    if (oldPid == null || pid != oldPid) return true;
                }
                catch { /* transient while the core restarts */ }
            }
            return false;
        }
        catch { return false; }
    }

    private async void Restart_Click(object sender, RoutedEventArgs e) => await RestartServerAsync();

    private async Task RestartServerAsync()
    {
        if (_restarting) return;
        _restarting = true;
        UpdateControls();
        SetStatus("перезапуск…", true);
        try
        {
            if (IsAgentInstalled())
            {
                var port = CorePort();
                var ok = await Task.Run(() => TryAgentRestartCore(port));
                if (ok)
                    SetStatus("сервер працює", true);
                else
                    SetStatus("не вдалося перезапустити ядро", false);
                return;
            }
            StopServer();
            StartServer();
        }
        finally
        {
            _restarting = false;
            UpdateControls();
        }
    }

    private void StopServer()
    {
        var process = _process;
        _process = null;
        if (process != null)
        {
            try
            {
                if (!process.HasExited)
                {
                    process.Kill(entireProcessTree: true);
                    process.WaitForExit(3000);
                }
            }
            catch { /* already gone */ }
            SetStatus("зупинено", false);
            UpdateControls();
            return;
        }

        if (IsAgentInstalled())
        {
            if (TryAgentStop())
            {
                SetStatus("сервер зупинено", false);
                UpdateControls(false);
                return;
            }
            SetStatus("агент не відповідає", false);
            UpdateControls();
            return;
        }

        SetStatus(IsCoreListening() ? "сервер запущено поза GUI" : "сервер зупинено", false);
        UpdateControls();
    }

    /* ------------------------------------------------------------------ */
    /* ProScan import / export                                             */
    /* ------------------------------------------------------------------ */
    private async void ImportProScan_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFileDialog
        {
            Title = "Імпорт списку ProScan",
            Filter = ProScanList.ImportFilter,
        };
        if (dialog.ShowDialog(this) != true) return;

        try
        {
            var channels = ProScanList.Import(dialog.FileName);
            var current = TryReadProfileElement();

            var profile = new ScanProfileDto();
            if (current is { } existing)
            {
                profile.Name = GetString(existing, "name") ??
                               Path.GetFileNameWithoutExtension(dialog.FileName);
                profile.Entries = ReadProfileEntries(existing);
                ApplyCurrentSettings(profile, existing);
            }
            else
            {
                profile.Name = Path.GetFileNameWithoutExtension(dialog.FileName);
            }

            var added = 0;
            var duplicate = 0;
            foreach (var channel in channels)
            {
                if (CoversFrequency(profile.Entries, channel.FrequencyHz))
                {
                    duplicate++;
                    continue;
                }

                profile.Entries.Add(new ScanEntryDto
                {
                    Kind = "freq",
                    Freq = channel.FrequencyHz,
                    Step = 12_500,
                    Mode = ProScanList.GuessMode(channel.FrequencyHz),
                    Name = channel.Name,
                    Enabled = !channel.Avoid,
                });
                added++;
            }

            var applied = await ApplyProfileAsync(profile);
            ProScanStatus.Text = (duplicate > 0
                ? $"додано {added}, уже є {duplicate}"
                : $"додано {added}") + (applied ? " — застосовано" : " — при старті");
            AppendLog($"ProScan: додано {added} частот" +
                      (duplicate > 0 ? $", пропущено дублікатів: {duplicate}" : ""));

            RefreshState();
        }
        catch (Exception ex)
        {
            ProScanStatus.Text = "помилка імпорту";
            MessageBox.Show(this, ex.Message, "Імпорт ProScan",
                MessageBoxButton.OK, MessageBoxImage.Warning);
        }
    }

    private void ExportProScan_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new SaveFileDialog
        {
            Title = "Експорт списку ProScan",
            Filter = ProScanList.ExportFilter,
            FileName = "sdrscan-proscan.csv",
            DefaultExt = "csv",
            AddExtension = true,
        };
        if (dialog.ShowDialog(this) != true) return;

        try
        {
            var profile = TryReadProfileElement();
            if (profile is null)
            {
                MessageBox.Show(this, "Профіль ще не створено — запустіть сервер.",
                    "Експорт ProScan", MessageBoxButton.OK, MessageBoxImage.Information);
                return;
            }

            var root = profile.Value;
            var name = GetString(root, "name") ?? "sdrscan";
            var sources = ReadProfileEntries(root)
                .Select(entry => new ProScanSourceEntry
                {
                    Kind = entry.Kind,
                    Freq = entry.Freq,
                    Start = entry.Start,
                    End = entry.End,
                    Step = entry.Step,
                    Name = entry.Name,
                    Enabled = entry.Enabled,
                })
                .ToList();

            var channels = ProScanList.Expand(sources, out var skipped);
            ProScanList.Export(dialog.FileName, name, channels, DateTime.Now);
            ProScanStatus.Text = skipped > 0
                ? $"експортовано {channels.Count}, діапазонів пропущено: {skipped}"
                : $"експортовано {channels.Count}";
            AppendLog(
                $"ProScan: експортовано {channels.Count} частот у {Path.GetFileName(dialog.FileName)}");
        }
        catch (Exception ex)
        {
            ProScanStatus.Text = "помилка експорту";
            MessageBox.Show(this, ex.Message, "Експорт ProScan",
                MessageBoxButton.OK, MessageBoxImage.Warning);
        }
    }

    private async void ClearProfile_Click(object sender, RoutedEventArgs e)
    {
        var current = TryReadProfileElement();
        if (current is null)
        {
            ProScanStatus.Text = "профіль порожній";
            return;
        }

        var count = ReadProfileEntries(current.Value).Count;
        if (count == 0)
        {
            ProScanStatus.Text = "список уже порожній";
            return;
        }

        var answer = MessageBox.Show(
            this,
            $"Видалити всі точки профілю ({count})?",
            "Очистити список",
            MessageBoxButton.YesNo,
            MessageBoxImage.Warning);
        if (answer != MessageBoxResult.Yes) return;

        var profile = new ScanProfileDto
        {
            Name = GetString(current.Value, "name") ?? "default",
        };
        ApplyCurrentSettings(profile, current);

        try
        {
            var applied = await ApplyProfileAsync(profile);
            ProScanStatus.Text = applied ? "список очищено" : "список очищено — при старті";
            AppendLog("ProScan: список профілю очищено");
            RefreshState();
        }
        catch (Exception ex)
        {
            ProScanStatus.Text = "помилка очищення";
            MessageBox.Show(this, ex.Message, "Очистити список",
                MessageBoxButton.OK, MessageBoxImage.Warning);
        }
    }

    private async Task<bool> ApplyProfileAsync(ScanProfileDto profile)
    {
        var json = JsonSerializer.Serialize(profile, AppPaths.Json);

        if (_process is { HasExited: false })
        {
            var port = int.TryParse(PortBox.Text.Trim(), out var value) ? value : 47391;
            using var http = new HttpClient { Timeout = TimeSpan.FromSeconds(8) };
            using var content = new StringContent(json, Encoding.UTF8, "application/json");
            var response = await http.PostAsync($"http://127.0.0.1:{port}/api/profile", content);
            response.EnsureSuccessStatusCode();
            return true;
        }

        File.WriteAllText(Path.Combine(AppPaths.Dir, "profile.json"), json,
            new UTF8Encoding(false));
        return false;
    }

    private static List<ScanEntryDto> ReadProfileEntries(JsonElement root)
    {
        var result = new List<ScanEntryDto>();
        if (!root.TryGetProperty("entries", out var entries) ||
            entries.ValueKind != JsonValueKind.Array)
            return result;

        foreach (var entry in entries.EnumerateArray())
        {
            result.Add(new ScanEntryDto
            {
                Kind = GetString(entry, "kind") ?? "freq",
                Freq = GetLong(entry, "freq"),
                Start = GetLong(entry, "start"),
                End = GetLong(entry, "end"),
                Step = GetLong(entry, "step") ?? 12_500,
                Mode = GetString(entry, "mode") ?? "nfm",
                Name = GetString(entry, "name"),
                Enabled = !(entry.TryGetProperty("enabled", out var enabled) &&
                            enabled.ValueKind == JsonValueKind.False),
                BandSearch = entry.TryGetProperty("band_search", out var bandSearch) &&
                             bandSearch.ValueKind == JsonValueKind.True,
            });
        }

        return result;
    }

    private static bool CoversFrequency(List<ScanEntryDto> entries, long hz) =>
        ProScanList.Covers(entries.Select(entry => new ProScanSourceEntry
        {
            Kind = entry.Kind,
            Freq = entry.Freq,
            Start = entry.Start,
            End = entry.End,
            Step = entry.Step,
            Name = entry.Name,
            Enabled = entry.Enabled,
        }), hz);

    private static void ApplyCurrentSettings(ScanProfileDto profile, JsonElement? current)
    {
        if (current is not { } root) return;
        if (GetDouble(root, "squelch_db") is { } squelch) profile.SquelchDb = squelch;
        if (GetInt(root, "min_signal_ms") is { } minimum) profile.MinSignalMs = minimum;
        if (GetInt(root, "hang_ms") is { } hang) profile.HangMs = hang;
        if (GetInt(root, "settle_ms") is { } settle) profile.SettleMs = settle;
        if (GetInt(root, "measure_ms") is { } measure) profile.MeasureMs = measure;
        if (GetInt(root, "max_record_seconds") is { } maxRecord)
            profile.MaxRecordSeconds = maxRecord;
        if (root.TryGetProperty("ignored_freqs", out var ignored) &&
            ignored.ValueKind == JsonValueKind.Array)
        {
            profile.IgnoredFreqs = ignored.EnumerateArray()
                .Where(item => item.ValueKind == JsonValueKind.Number)
                .Select(item => item.GetInt64())
                .ToList();
        }
    }

    /// <summary>
    /// Reads a file that another process may replace at the same time.  The
    /// default File.ReadAllText holds a share mode that blocks os.replace().
    /// </summary>
    private static string ReadSharedText(string path)
    {
        using var stream = new FileStream(path, FileMode.Open, FileAccess.Read,
            FileShare.ReadWrite | FileShare.Delete);
        using var reader = new StreamReader(stream);
        return reader.ReadToEnd();
    }

    private static JsonElement? TryReadProfileElement()
    {
        if (File.Exists(AppPaths.StatePath))
        {
            try
            {
                using var doc = JsonDocument.Parse(ReadSharedText(AppPaths.StatePath));
                if (doc.RootElement.TryGetProperty("profile_data", out var profile) &&
                    profile.ValueKind == JsonValueKind.Object)
                    return profile.Clone();
            }
            catch { /* ignore */ }
        }

        var path = Path.Combine(AppPaths.Dir, "profile.json");
        if (File.Exists(path))
        {
            try
            {
                using var doc = JsonDocument.Parse(File.ReadAllText(path));
                return doc.RootElement.Clone();
            }
            catch { /* ignore */ }
        }

        return null;
    }

    private static string? GetString(JsonElement element, string name) =>
        element.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.String
            ? value.GetString()
            : null;

    private static long? GetLong(JsonElement element, string name) =>
        element.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.Number &&
        value.TryGetInt64(out var number)
            ? number
            : null;

    private static int? GetInt(JsonElement element, string name) =>
        element.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.Number &&
        value.TryGetInt32(out var number)
            ? number
            : null;

    private static double? GetDouble(JsonElement element, string name) =>
        element.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.Number &&
        value.TryGetDouble(out var number)
            ? number
            : null;

    private static readonly object LogFileLock = new();

    private void AppendLog(string? line)
    {
        if (string.IsNullOrEmpty(line)) return;

        // Python logs already carry their own "2026-12-13 15:12:07,411" prefix;
        // drop it so the window shows a single timestamp per line.
        var text = Regex.Replace(
            line,
            @"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}\s+",
            string.Empty);

        var stamp = DateTime.Now.ToString("dd.MM.yyyy HH:mm:ss");
        var entry = $"{stamp}  {text}{Environment.NewLine}";
        try
        {
            lock (LogFileLock)
            {
                var info = new FileInfo(AppPaths.LogPath);
                if (info.Exists && info.Length > 2 * 1024 * 1024)
                {
                    var old = AppPaths.LogPath + ".old";
                    try
                    {
                        if (File.Exists(old)) File.Delete(old);
                        File.Move(AppPaths.LogPath, old);
                    }
                    catch { /* keep appending to the current file */ }
                }
                Directory.CreateDirectory(AppPaths.Dir);
                File.AppendAllText(AppPaths.LogPath, entry, System.Text.Encoding.UTF8);
            }
        }
        catch { /* log file is diagnostic only */ }
        Dispatcher.BeginInvoke(() =>
        {
            LogBox.AppendText(entry);
            LogBox.ScrollToEnd();
        });
    }

    /* ------------------------------------------------------------------ */
    /* buttons                                                             */
    /* ------------------------------------------------------------------ */
    private void SaveConfig_Click(object sender, RoutedEventArgs e)
    {
        SaveConfig();
        SaveGuiSettings();
        StatusText.Text = "Налаштування збережено";
    }

    private void Start_Click(object sender, RoutedEventArgs e) => StartServer();

    private void Stop_Click(object sender, RoutedEventArgs e) => StopServer();

    private void ClearLog_Click(object sender, RoutedEventArgs e) => LogBox.Clear();

    private void OpenConfigFolder_Click(object sender, RoutedEventArgs e)
    {
        Directory.CreateDirectory(AppPaths.Dir);
        Process.Start(new ProcessStartInfo { FileName = AppPaths.Dir, UseShellExecute = true });
    }

    private void BrowseDataDir_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFolderDialog
        {
            Title = "Тека даних сервера",
            InitialDirectory = Directory.Exists(DataDirBox.Text) ? DataDirBox.Text : AppPaths.Dir,
        };
        if (dialog.ShowDialog(this) == true)
            DataDirBox.Text = dialog.FolderName;
    }

    private void BrowseIqRecordingsDir_Click(object sender, RoutedEventArgs e)
    {
        var current = IqRecordingsDirBox.Text.Trim();
        var dialog = new OpenFolderDialog
        {
            Title = "Тека IQ-записів спектру",
            InitialDirectory = Directory.Exists(current) ? current : AppPaths.Dir,
        };
        if (dialog.ShowDialog(this) == true)
            IqRecordingsDirBox.Text = dialog.FolderName;
    }
}
