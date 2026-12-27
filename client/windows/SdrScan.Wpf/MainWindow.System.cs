// SPDX-License-Identifier: GPL-3.0-or-later
using System.Globalization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace SdrScan.Wpf;

public partial class MainWindow
{
    /* ------------------------------------------------------------------ */
    /* server CPU/RAM indicator in the title bar                           */
    /* ------------------------------------------------------------------ */

    private const string SystemTaskManagerTip = "Диспетчер задач сервера — натисніть, щоб відкрити";
    // Below this client width the top bar hides the "Сервер"/"Порт" labels and
    // narrows the host/port boxes so the connection cluster never overlaps
    // the tabs or the SysMonitorBtn/UpdateBtn columns.
    private const double TopBarCompactBelow = 1420;
    private bool _topBarCompact;
    private CancellationTokenSource? _systemPollCts;
    private SystemSnapshot? _systemSnapshot;
    private Brush? _systemTextBrush;
    private TaskManagerWindow? _taskManagerWindow;

    private void Window_SizeChanged(object sender, SizeChangedEventArgs e) => UpdateTopBarDensity();

    private void UpdateTopBarDensity()
    {
        if (ServerLabel == null || PortLabel == null || HostBox == null || PortBox == null) return;
        var compact = ActualWidth < TopBarCompactBelow;
        if (compact == _topBarCompact) return;
        _topBarCompact = compact;
        ServerLabel.Visibility = compact ? Visibility.Collapsed : Visibility.Visible;
        PortLabel.Visibility = compact ? Visibility.Collapsed : Visibility.Visible;
        HostBox.Width = compact ? 102 : 110;
        HostBox.Margin = compact ? new Thickness(0, 0, 5, 0) : new Thickness(0);
        PortBox.Width = compact ? 50 : 54;
    }

    private void OnSystemConnectionChanged(bool online)
    {
        if (online)
        {
            StartSystemPolling();
        }
        else
        {
            StopSystemPolling();
            ApplySystemSnapshot(null);
        }
    }

    private void StartSystemPolling()
    {
        StopSystemPolling();
        ApplySystemSnapshot(null);
        var cts = new CancellationTokenSource();
        _systemPollCts = cts;
        _ = PollSystemLoopAsync(cts);
    }

    private void StopSystemPolling()
    {
        var cts = _systemPollCts;
        _systemPollCts = null;
        if (cts == null) return;
        try { cts.Cancel(); } catch { /* loop already finished */ }
    }

    private async Task PollSystemLoopAsync(CancellationTokenSource cts)
    {
        var ct = cts.Token;
        try
        {
            while (!ct.IsCancellationRequested)
            {
                SystemSnapshot? snapshot = null;
                try
                {
                    using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
                    timeout.CancelAfter(TimeSpan.FromSeconds(4));
                    snapshot = await _client.GetSystemAsync(timeout.Token);
                }
                catch (OperationCanceledException) when (ct.IsCancellationRequested)
                {
                    break;
                }
                catch
                {
                    snapshot = null;
                }

                if (ct.IsCancellationRequested || !ReferenceEquals(_systemPollCts, cts)) break;
                ApplySystemSnapshot(snapshot);

                try
                {
                    await Task.Delay(TimeSpan.FromSeconds(2), ct);
                }
                catch (OperationCanceledException)
                {
                    break;
                }
            }
        }
        finally
        {
            cts.Dispose();
        }
    }

    private void ApplySystemSnapshot(SystemSnapshot? snapshot)
    {
        if (!Dispatcher.CheckAccess())
        {
            Dispatcher.BeginInvoke(new Action(() => ApplySystemSnapshot(snapshot)));
            return;
        }
        if (SysMonitorBtn == null) return;

        _systemSnapshot = snapshot;
        if (snapshot == null)
        {
            SysMonitorBtn.Content = "CPU — · RAM — · ↓— ↑—";
            SysMonitorBtn.ToolTip = SystemTaskManagerTip;
            SysMonitorBtn.IsEnabled = false;
            SysMonitorBtn.Foreground = Muted;
            return;
        }

        // The server reports per-process network only for its own pid, so the
        // non-null entries are the SDR Scan Server process traffic.
        double trafficRx = 0, trafficTx = 0;
        var hasTraffic = false;
        foreach (var process in snapshot.Processes ?? new List<SystemProcessInfo>())
        {
            if (!process.NetRxMbps.HasValue || !process.NetTxMbps.HasValue) continue;
            trafficRx += Math.Max(0, process.NetRxMbps.Value);
            trafficTx += Math.Max(0, process.NetTxMbps.Value);
            hasTraffic = true;
        }

        _systemTextBrush ??= (Brush)FindResource("Text");
        SysMonitorBtn.IsEnabled = true;
        SysMonitorBtn.Foreground = _systemTextBrush;
        SysMonitorBtn.Content = hasTraffic
            ? string.Format(
                CultureInfo.InvariantCulture, "CPU {0:0}% · RAM {1:0}% · ↓{2:0.00} ↑{3:0.00}",
                snapshot.CpuPercent, snapshot.MemPercent, trafficRx, trafficTx)
            : string.Format(
                CultureInfo.InvariantCulture, "CPU {0:0}% · RAM {1:0}% · ↓— ↑—",
                snapshot.CpuPercent, snapshot.MemPercent);
        var host = string.IsNullOrWhiteSpace(snapshot.Hostname) ? "сервер" : snapshot.Hostname.Trim();
        var trafficTip = hasTraffic
            ? string.Format(
                CultureInfo.InvariantCulture,
                "Трафік SDR Scan Server: ↓ {0:0.00} · ↑ {1:0.00} Мбіт/с", trafficRx, trafficTx)
            : "Трафік SDR Scan Server: —";
        SysMonitorBtn.ToolTip =
            $"{SystemTaskManagerTip}\n{host}: CPU {snapshot.CpuPercent.ToString("0.0", CultureInfo.InvariantCulture)}% · " +
            $"RAM {snapshot.MemPercent.ToString("0.0", CultureInfo.InvariantCulture)}%\n{trafficTip}";
    }

    private void SysMonitor_Click(object sender, RoutedEventArgs e)
    {
        if (_taskManagerWindow != null)
        {
            if (_taskManagerWindow.WindowState == WindowState.Minimized)
                _taskManagerWindow.WindowState = WindowState.Normal;
            _taskManagerWindow.Activate();
            return;
        }

        var baseUrl = _client.BaseUrl;
        if (string.IsNullOrWhiteSpace(baseUrl))
        {
            var host = HostBox.Text.Trim();
            var port = TryParsePort();
            if (host.Length == 0 || port == null) return;
            baseUrl = $"http://{host}:{port}";
        }

        var window = new TaskManagerWindow(baseUrl) { Owner = this };
        window.Closed += (_, _) =>
        {
            if (ReferenceEquals(_taskManagerWindow, window)) _taskManagerWindow = null;
        };
        _taskManagerWindow = window;
        window.Show();
    }

    private void CloseTaskManagerWindow()
    {
        var window = _taskManagerWindow;
        _taskManagerWindow = null;
        if (window == null) return;
        try { window.Close(); } catch { /* already closed */ }
    }
}
