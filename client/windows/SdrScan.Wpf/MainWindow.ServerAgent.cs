using System.Diagnostics;
using System.IO;
using System.Net.Http;
using System.Text;
using System.Text.Json;
using System.Windows;
using System.Windows.Threading;
using Microsoft.Win32;

namespace SdrScan.Wpf;

public partial class MainWindow
{
    private static readonly HttpClient AgentHttp = new() { Timeout = TimeSpan.FromSeconds(3) };
    private DispatcherTimer? _agentTimer;
    private bool _agentPolling;
    private DateTime _lastAgentLaunchUtc = DateTime.MinValue;

    private bool AgentIsLocal()
    {
        var (host, _) = AgentEndpoint();
        host = host.Trim().Trim('[', ']');
        return host.Length == 0
            || host.Equals("localhost", StringComparison.OrdinalIgnoreCase)
            || host == "127.0.0.1"
            || host == "::1";
    }

    private static string? FindLocalAgentExe()
    {
        var env = Environment.GetEnvironmentVariable("SDRSCAN_AGENT");
        if (!string.IsNullOrWhiteSpace(env) && File.Exists(env)) return env;
        foreach (var root in new[] { Registry.LocalMachine, Registry.CurrentUser })
        {
            try
            {
                using var unkey = root.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall");
                if (unkey == null) continue;
                foreach (var name in unkey.GetSubKeyNames())
                {
                    if (!name.StartsWith("{8F2A1C64-7B3E-4D2A-9E51-3C6B0A1D5E71}", StringComparison.OrdinalIgnoreCase))
                        continue;
                    using var key = unkey.OpenSubKey(name);
                    if (key?.GetValue("InstallLocation") is not string loc || string.IsNullOrWhiteSpace(loc))
                        continue;
                    var candidate = Path.Combine(loc, "sdrscan-agent.exe");
                    if (File.Exists(candidate)) return candidate;
                }
            }
            catch { /* registry unavailable */ }
        }
        var fallback = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),
            "SDR Scan Server", "sdrscan-agent.exe");
        return File.Exists(fallback) ? fallback : null;
    }

    /// <summary>Launches the local background agent (a user-session process)
    /// when the client runs on the server PC and the agent is not running.</summary>
    private bool TryLaunchLocalAgent()
    {
        if (!AgentIsLocal()) return false;
        var now = DateTime.UtcNow;
        if (now - _lastAgentLaunchUtc < TimeSpan.FromSeconds(5)) return false;
        _lastAgentLaunchUtc = now;
        try
        {
            if (Process.GetProcessesByName("sdrscan-agent").Length > 0) return false;
            var exe = FindLocalAgentExe();
            if (exe == null) return false;
            Process.Start(new ProcessStartInfo(exe)
            {
                WorkingDirectory = Path.GetDirectoryName(exe) ?? ".",
                UseShellExecute = false,
                CreateNoWindow = true,
            });
            return true;
        }
        catch { return false; }
    }

    private void InitServerAgent()
    {
        if (ServerTab == null) return;
        _agentTimer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(1.5) };
        _agentTimer.Tick += async (_, _) => await PollServerAgentAsync();
        _agentTimer.Start();
        Loaded += async (_, _) => await PollServerAgentAsync();
    }

    private (string Host, int Port) AgentEndpoint()
    {
        var host = (HostBox?.Text ?? "127.0.0.1").Trim();
        if (host.StartsWith("ws://", StringComparison.OrdinalIgnoreCase)) host = host[5..];
        else if (host.StartsWith("http://", StringComparison.OrdinalIgnoreCase)) host = host[7..];
        var slash = host.IndexOf('/');
        if (slash >= 0) host = host[..slash];
        if (host.Length == 0) host = "127.0.0.1";
        var corePort = TryParsePort() ?? 47391;
        return (host, corePort + 1);
    }

    private Uri AgentUri(string path)
    {
        var (host, port) = AgentEndpoint();
        return new Uri($"http://{host}:{port}{path}");
    }

    private async Task PollServerAgentAsync()
    {
        if (_agentPolling || ServerTab == null) return;
        _agentPolling = true;
        try
        {
            using var doc = JsonDocument.Parse(await AgentHttp.GetStringAsync(AgentUri("/agent/health")));
            var root = doc.RootElement;
            var running = root.TryGetProperty("core_running", out var r) && r.GetBoolean();
            var state = root.TryGetProperty("core_state", out var s) ? s.GetString() ?? "" : "";
            var pid = root.TryGetProperty("core_pid", out var p) && p.ValueKind == JsonValueKind.Number ? p.GetInt32() : (int?)null;
            var exit = root.TryGetProperty("exit_code", out var e) && e.ValueKind == JsonValueKind.Number ? e.GetInt32() : (int?)null;
            var engine = root.TryGetProperty("engine", out var en) ? en.GetString() ?? "python" : "python";
            var host = root.TryGetProperty("host", out var h) ? h.GetString() ?? "0.0.0.0" : "0.0.0.0";
            var port = root.TryGetProperty("port", out var po) && po.ValueKind == JsonValueKind.Number ? po.GetInt32() : 47391;
            var lan = root.TryGetProperty("lan_address", out var la) && la.ValueKind == JsonValueKind.String ? la.GetString() : null;
            var lastEvent = root.TryGetProperty("last_event", out var le) ? le.GetString() ?? "" : "";
            var agentVersion = root.TryGetProperty("agent_version", out var av) ? av.GetString() ?? "" : "";
            var configPath = root.TryGetProperty("config_path", out var cp) ? cp.GetString() ?? "" : "";
            var logPath = root.TryGetProperty("log_path", out var lp) ? lp.GetString() ?? "" : "";

            AgentStateText.Text = running
                ? $"працює · {engine}"
                : string.Equals(state, "failed", StringComparison.OrdinalIgnoreCase)
                    ? "ядро не запущене (помилка)"
                    : "зупинено";
            AgentStateText.Foreground = running
                ? System.Windows.Media.Brushes.MediumSpringGreen
                : string.Equals(state, "failed", StringComparison.OrdinalIgnoreCase)
                    ? System.Windows.Media.Brushes.IndianRed
                    : (System.Windows.Media.Brush)FindResource("Muted");
            var detail = new StringBuilder();
            detail.Append($"стан: {state} · ядро: {engine}");
            if (pid.HasValue) detail.Append($" · PID {pid.Value}");
            if (exit.HasValue) detail.Append($" · exit {exit.Value}");
            if (!string.IsNullOrWhiteSpace(lastEvent)) detail.Append($" · {lastEvent}");
            AgentDetailText.Text = detail.ToString();

            var address = new StringBuilder();
            address.AppendLine($"Клієнт: {host}:{port}");
            if (!string.IsNullOrWhiteSpace(lan)) address.AppendLine($"LAN: {lan}:{port}");
            if (!string.IsNullOrWhiteSpace(configPath)) address.AppendLine($"config: {configPath}");
            if (!string.IsNullOrWhiteSpace(logPath)) address.AppendLine($"log: {logPath}");
            address.Append($"агент: v{agentVersion} · {AgentEndpoint().Host}:{AgentEndpoint().Port}");
            AgentAddressesText.Text = address.ToString();
            AgentAddressesText.ToolTip = configPath;

            AgentStartBtn.IsEnabled = !running;
            AgentStopBtn.IsEnabled = running;
            AgentRestartBtn.IsEnabled = true;
            AgentSettingsBtn.IsEnabled = true;

            if (ReferenceEquals(MainTabs?.SelectedItem, ServerTab))
                await RefreshAgentLogsAsync();
        }
        catch (Exception ex)
        {
            var launching = TryLaunchLocalAgent();
            AgentStateText.Text = launching ? "агент запускається…" : "агент не підключений";
            AgentStateText.Foreground = (System.Windows.Media.Brush)FindResource("Muted");
            AgentDetailText.Text = $"{AgentEndpoint().Host}:{AgentEndpoint().Port} · {ex.Message}";
            AgentAddressesText.Text = launching
                ? "Локальний агент не відповідав — запускаю фоновий sdrscan-agent.exe…"
                : "Агент не відповідає. Це фоновий процес sdrscan-agent.exe (не служба Windows): на серверному ПК його запускає вхід у Windows або GUI сервера; вручну — \"C:\\Program Files\\SDR Scan Server\\sdrscan-agent.exe\".";
            AgentStartBtn.IsEnabled = launching;
            AgentStopBtn.IsEnabled = false;
            AgentRestartBtn.IsEnabled = false;
            AgentSettingsBtn.IsEnabled = false;
        }
        finally
        {
            _agentPolling = false;
        }
    }

    private async Task RefreshAgentLogsAsync()
    {
        try
        {
            using var doc = JsonDocument.Parse(await AgentHttp.GetStringAsync(AgentUri("/agent/logs?lines=500")));
            var lines = new List<string>();
            if (doc.RootElement.TryGetProperty("lines", out var arr) && arr.ValueKind == JsonValueKind.Array)
            {
                foreach (var item in arr.EnumerateArray())
                    if (item.ValueKind == JsonValueKind.String)
                        lines.Add(item.GetString() ?? "");
            }
            var text = string.Join(Environment.NewLine, lines);
            if (AgentLogBox.Text != text)
            {
                AgentLogBox.Text = text;
                AgentLogBox.ScrollToEnd();
            }
        }
        catch
        {
            // PollServerAgentAsync already reports the agent offline state.
        }
    }

    private static async Task PostAgentAsync(Uri uri, string? jsonBody = null)
    {
        using var content = jsonBody == null
            ? new StringContent("{}", Encoding.UTF8, "application/json")
            : new StringContent(jsonBody, Encoding.UTF8, "application/json");
        using var response = await AgentHttp.PostAsync(uri, content);
        response.EnsureSuccessStatusCode();
    }

    private async void AgentStart_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            await PostAgentAsync(AgentUri("/agent/start"));
            SetStatus("Агент: запуск ядра…");
            await Task.Delay(250);
            await PollServerAgentAsync();
        }
        catch (Exception ex)
        {
            // Offline agent: on the server PC start sdrscan-agent.exe and retry.
            if (TryLaunchLocalAgent())
            {
                SetStatus("Агент: запускаю локальний sdrscan-agent.exe…");
                await Task.Delay(1800);
                try
                {
                    await PostAgentAsync(AgentUri("/agent/start"));
                    await Task.Delay(250);
                    await PollServerAgentAsync();
                    return;
                }
                catch (Exception retry) { ex = retry; }
            }
            SetStatus("Агент: помилка запуску — " + ex.Message);
        }
    }

    private async void AgentStop_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            await PostAgentAsync(AgentUri("/agent/stop"));
            SetStatus("Агент: зупинка ядра…");
            await Task.Delay(250);
            await PollServerAgentAsync();
        }
        catch (Exception ex) { SetStatus("Агент: помилка зупинки — " + ex.Message); }
    }

    private async void AgentRestart_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            await PostAgentAsync(AgentUri("/agent/restart"));
            SetStatus("Агент: перезапуск ядра…");
            await Task.Delay(300);
            await PollServerAgentAsync();
        }
        catch (Exception ex) { SetStatus("Агент: помилка перезапуску — " + ex.Message); }
    }

    private async void AgentRefreshLog_Click(object sender, RoutedEventArgs e) =>
        await RefreshAgentLogsAsync();

    private async void AgentSettings_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            var text = await AgentHttp.GetStringAsync(AgentUri("/agent/config"));
            using var doc = JsonDocument.Parse(text);
            var dialog = new ServerSettingsDialog(this, doc.RootElement) { Owner = this };
            if (dialog.ShowDialog() != true || dialog.Result == null) return;
            await PostAgentAsync(AgentUri("/agent/config"), dialog.Result.ToJsonString());
            if (dialog.RestartRequested)
            {
                await PostAgentAsync(AgentUri("/agent/restart"));
                SetStatus("Налаштування сервера збережено; ядро перезапускається");
                await Task.Delay(400);
            }
            else
            {
                SetStatus("Налаштування сервера збережено (потрібен перезапуск ядра)");
            }
            if (!dialog.RestartRequested && _client.Connected) { /* runtime config applies after restart */ }
            await PollServerAgentAsync();
        }
        catch (Exception ex)
        {
            SetStatus("Агент: не вдалося змінити налаштування — " + ex.Message);
        }
    }
}
