// SPDX-License-Identifier: GPL-3.0-or-later
using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Globalization;
using System.Net.Http;
using System.Net.Http.Json;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Data;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Shell;
using System.Windows.Threading;

namespace SdrScan.Wpf;

/// <summary>Dark, app-themed server Task Manager polling GET /api/system.</summary>
public sealed class TaskManagerWindow : Window
{
    private sealed class ProcessRow : INotifyPropertyChanged
    {
        private int _pid;
        private string _name = "";
        private double _cpuPercent;
        private long _memBytes;
        private double _memPercent;
        private double _diskReadMbps;
        private double _diskWriteMbps;
        private double? _netRxMbps;
        private double? _netTxMbps;

        public int Pid => _pid;
        public string Name => _name;
        public double CpuPercent => _cpuPercent;
        public long MemBytes => _memBytes;
        public double DiskReadMbps => _diskReadMbps;
        public double DiskWriteMbps => _diskWriteMbps;
        public double? NetTotal =>
            _netRxMbps.HasValue || _netTxMbps.HasValue ? (_netRxMbps ?? 0) + (_netTxMbps ?? 0) : null;

        public string PidText => _pid.ToString(CultureInfo.InvariantCulture);
        public string CpuText => _cpuPercent.ToString("0.0", CultureInfo.InvariantCulture);
        public string MemoryText => string.Format(
            CultureInfo.InvariantCulture, "{0:0.0} МБ · {1:0.0}%", _memBytes / 1048576.0, _memPercent);
        public string DiskText => string.Format(
            CultureInfo.InvariantCulture, "R {0:0.00} · W {1:0.00} МБ/с", _diskReadMbps, _diskWriteMbps);

        public string NetText
        {
            get
            {
                if (!_netRxMbps.HasValue && !_netTxMbps.HasValue) return "—";
                var rx = _netRxMbps.HasValue
                    ? _netRxMbps.Value.ToString("0.00", CultureInfo.InvariantCulture)
                    : "—";
                var tx = _netTxMbps.HasValue
                    ? _netTxMbps.Value.ToString("0.00", CultureInfo.InvariantCulture)
                    : "—";
                return $"↓ {rx} · ↑ {tx} Мбіт/с";
            }
        }

        public event PropertyChangedEventHandler? PropertyChanged;

        public void Update(SystemProcessInfo info)
        {
            _pid = info.Pid;
            _name = string.IsNullOrWhiteSpace(info.Name) ? "—" : info.Name.Trim();
            _cpuPercent = info.CpuPercent;
            _memBytes = info.MemBytes;
            _memPercent = info.MemPercent;
            _diskReadMbps = info.DiskReadMbps;
            _diskWriteMbps = info.DiskWriteMbps;
            _netRxMbps = info.NetRxMbps;
            _netTxMbps = info.NetTxMbps;
            PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(string.Empty));
        }
    }

    // Same palette as App.xaml / MainWindow.xaml / IgnoredFreqsDialog.cs.
    private static readonly Brush Bg = Freeze(Color.FromRgb(0x0B, 0x10, 0x16));
    private static readonly Brush Card = Freeze(Color.FromRgb(0x14, 0x1C, 0x26));
    private static readonly Brush Card2 = Freeze(Color.FromRgb(0x1B, 0x25, 0x32));
    private static readonly Brush Line = Freeze(Color.FromRgb(0x24, 0x31, 0x3F));
    private static readonly Brush Fg = Freeze(Color.FromRgb(0xE6, 0xED, 0xF3));
    private static readonly Brush Muted = Freeze(Color.FromRgb(0x8B, 0x98, 0xA5));
    private static readonly Brush Accent = Freeze(Color.FromRgb(0x39, 0xD9, 0x8A));
    private static readonly Brush Blue = Freeze(Color.FromRgb(0x7C, 0xC4, 0xFF));
    private static readonly Brush Orange = Freeze(Color.FromRgb(0xFF, 0xB0, 0x20));
    private static readonly Brush HoverBg = Freeze(Color.FromRgb(0x24, 0x31, 0x3F));
    private static readonly Brush PressedBg = Freeze(Color.FromRgb(0x2B, 0x3B, 0x4E));
    private static readonly Brush Danger = Freeze(Color.FromRgb(0xFF, 0x5D, 0x5D));

    private const double PidWidth = 70;
    private const double CpuWidth = 62;
    private const double MemWidth = 150;
    private const double DiskWidth = 168;
    private const double NetWidth = 174;
    private const double NameMinWidth = 96;
    private const string NetHint =
        "Мережа процесу вимірюється лише для SDR Scan Server; для інших процесів — «—»";

    private static readonly HttpClient Http = new() { Timeout = TimeSpan.FromSeconds(30) };

    private readonly string _baseUrl;
    private readonly ObservableCollection<ProcessRow> _rows = new();
    private readonly Dictionary<int, ProcessRow> _rowsByPid = new();
    private readonly ListView _list = new();
    private readonly List<GridViewColumn> _columns = new();
    private readonly string[] _columnTitles = { "PID", "Процес", "ЦП %", "Пам'ять", "Диск", "Мережа" };
    private GridViewColumn? _nameColumn;
    private ScrollViewer? _scrollViewer;
    private CancellationTokenSource? _pollCts;
    private bool _hasSnapshot;
    private DateTime? _lastSuccessLocal;
    private int _sortColumn = 2;
    private bool _sortDesc = true;

    private readonly TextBlock _hostText = new();
    private readonly TextBlock _metaText = new();
    private readonly TextBlock _statusText = new();
    private readonly TextBlock _cpuValue = new();
    private readonly TextBlock _ramValue = new();
    private readonly TextBlock _netValue = new();
    private readonly TextBlock _diskValue = new();
    private readonly ProgressBar _cpuBar = new();
    private readonly ProgressBar _ramBar = new();
    private readonly TextBlock _emptyText = new();

    public TaskManagerWindow(string baseUrl)
    {
        _baseUrl = NormalizeBaseUrl(baseUrl);

        Title = "Диспетчер задач сервера";
        Width = 980;
        Height = 600;
        MinWidth = 760;
        MinHeight = 480;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        WindowStyle = WindowStyle.None;
        ResizeMode = ResizeMode.CanResize;
        ShowInTaskbar = false;
        Background = Bg;
        Foreground = Fg;
        BorderBrush = Line;
        BorderThickness = new Thickness(1);
        FontFamily = new FontFamily("Segoe UI");
        FontSize = 13;
        UseLayoutRounding = true;
        SnapsToDevicePixels = true;

        WindowChrome.SetWindowChrome(this, new WindowChrome
        {
            CaptionHeight = 40,
            ResizeBorderThickness = new Thickness(6),
            GlassFrameThickness = new Thickness(0),
            CornerRadius = new CornerRadius(0),
            UseAeroCaptionButtons = false,
        });

        AutomationProperties.SetAutomationId(this, "TaskManagerWindow");
        Resources[typeof(ScrollBar)] = MakeScrollBarStyle();

        var root = new Grid();
        root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(40) });
        root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });

        root.Children.Add(BuildTitleBar());

        var content = new Grid { Margin = new Thickness(14) };
        content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        content.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });
        content.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });

        content.Children.Add(BuildSummaryCard());
        content.Children.Add(BuildProcessTable());
        content.Children.Add(BuildFooter());

        Grid.SetRow(content, 1);
        root.Children.Add(content);
        Content = root;

        Loaded += (_, _) => StartPolling();
        Closed += (_, _) => StopPolling();
        PreviewKeyDown += (_, e) =>
        {
            if (e.Key == Key.Escape)
            {
                Close();
                e.Handled = true;
            }
        };
    }

    /* ------------------------------------------------------------------ */
    /* layout                                                              */
    /* ------------------------------------------------------------------ */

    private Border BuildTitleBar()
    {
        var titleBar = new Border
        {
            Background = Card,
            BorderBrush = Line,
            BorderThickness = new Thickness(0, 0, 0, 1),
        };
        var titleGrid = new Grid();
        titleGrid.Children.Add(new TextBlock
        {
            Text = "Диспетчер задач сервера",
            FontSize = 12,
            FontWeight = FontWeights.SemiBold,
            Foreground = Fg,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(14, 0, 50, 0),
        });
        var titleClose = MakeCaptionButton("\uE8BB", new Thickness(0));
        titleClose.Width = 46;
        titleClose.Height = 40;
        titleClose.HorizontalAlignment = HorizontalAlignment.Right;
        titleClose.VerticalAlignment = VerticalAlignment.Top;
        titleClose.Focusable = false;
        titleClose.ToolTip = "Закрити";
        AutomationProperties.SetAutomationId(titleClose, "TaskManagerClose");
        WindowChrome.SetIsHitTestVisibleInChrome(titleClose, true);
        titleClose.Click += (_, _) => Close();
        titleGrid.Children.Add(titleClose);
        titleBar.Child = titleGrid;
        Grid.SetRow(titleBar, 0);
        return titleBar;
    }

    private Border BuildSummaryCard()
    {
        var barStyle = MakeBarStyle();
        _cpuValue.Text = "—";
        _ramValue.Text = "—";
        _netValue.Text = "↓ — · ↑ —";
        _diskValue.Text = "Чит. — · Зап. —";
        AutomationProperties.SetAutomationId(_cpuValue, "TaskManagerCpu");
        AutomationProperties.SetAutomationId(_ramValue, "TaskManagerRam");

        var summary = new Border
        {
            Background = Card,
            BorderBrush = Line,
            BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(10),
            Padding = new Thickness(12),
        };
        var summaryGrid = new Grid();
        summaryGrid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        summaryGrid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });

        var head = new Grid();
        head.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        head.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });

        var hostStack = new StackPanel();
        _hostText.Text = "Сервер";
        _hostText.FontSize = 15;
        _hostText.FontWeight = FontWeights.SemiBold;
        _hostText.Foreground = Fg;
        _hostText.TextTrimming = TextTrimming.CharacterEllipsis;
        AutomationProperties.SetAutomationId(_hostText, "TaskManagerHost");
        hostStack.Children.Add(_hostText);

        _metaText.Text = "ОС: — · Ядра: — · Процесів: —";
        _metaText.FontSize = 11;
        _metaText.Foreground = Muted;
        _metaText.Margin = new Thickness(0, 2, 0, 0);
        hostStack.Children.Add(_metaText);
        head.Children.Add(hostStack);

        _statusText.Text = "завантаження…";
        _statusText.FontSize = 11;
        _statusText.Foreground = Muted;
        _statusText.VerticalAlignment = VerticalAlignment.Center;
        _statusText.HorizontalAlignment = HorizontalAlignment.Right;
        _statusText.Margin = new Thickness(12, 0, 0, 0);
        AutomationProperties.SetAutomationId(_statusText, "TaskManagerStatus");
        Grid.SetColumn(_statusText, 1);
        head.Children.Add(_statusText);
        summaryGrid.Children.Add(head);

        var tiles = new Grid { Margin = new Thickness(0, 10, 0, 0) };
        for (var i = 0; i < 4; i++)
            tiles.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });

        var cpuTile = MakeTile("ЦП", _cpuValue, _cpuBar, barStyle, new Thickness(0, 0, 8, 0));
        var ramTile = MakeTile("Пам'ять", _ramValue, _ramBar, barStyle, new Thickness(0, 0, 8, 0));
        var netTile = MakeTile("Мережа сервера, Мбіт/с", _netValue, null, barStyle, new Thickness(0, 0, 8, 0));
        var diskTile = MakeTile("Диск сервера, МБ/с", _diskValue, null, barStyle, new Thickness(0));
        Grid.SetColumn(cpuTile, 0);
        Grid.SetColumn(ramTile, 1);
        Grid.SetColumn(netTile, 2);
        Grid.SetColumn(diskTile, 3);
        tiles.Children.Add(cpuTile);
        tiles.Children.Add(ramTile);
        tiles.Children.Add(netTile);
        tiles.Children.Add(diskTile);

        Grid.SetRow(tiles, 1);
        summaryGrid.Children.Add(tiles);
        summary.Child = summaryGrid;
        Grid.SetRow(summary, 0);
        return summary;
    }

    private static Border MakeTile(string label, TextBlock value, ProgressBar? bar, Style barStyle, Thickness margin)
    {
        var panel = new StackPanel();
        panel.Children.Add(new TextBlock
        {
            Text = label,
            Foreground = Muted,
            FontSize = 10.5,
            FontWeight = FontWeights.SemiBold,
            Margin = new Thickness(0, 0, 0, 3),
        });
        value.FontSize = 12.5;
        value.FontWeight = FontWeights.SemiBold;
        value.Foreground = Fg;
        value.TextTrimming = TextTrimming.CharacterEllipsis;
        panel.Children.Add(value);
        if (bar != null)
        {
            bar.Style = barStyle;
            bar.Minimum = 0;
            bar.Maximum = 100;
            bar.Value = 0;
            bar.Margin = new Thickness(0, 7, 0, 0);
            panel.Children.Add(bar);
        }
        return new Border
        {
            Background = Card2,
            BorderBrush = Line,
            BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(8),
            Padding = new Thickness(10, 8, 10, 8),
            Margin = margin,
            VerticalAlignment = VerticalAlignment.Stretch,
            Child = panel,
        };
    }

    private Border BuildProcessTable()
    {
        var gridView = new GridView { AllowsColumnReorder = false };
        _columns.Add(MakeColumn("PID", PidWidth, nameof(ProcessRow.PidText)));
        _nameColumn = MakeColumn("Процес", 200, nameof(ProcessRow.Name), bindToolTip: true);
        _columns.Add(_nameColumn);
        _columns.Add(MakeColumn("ЦП %", CpuWidth, nameof(ProcessRow.CpuText)));
        _columns.Add(MakeColumn("Пам'ять", MemWidth, nameof(ProcessRow.MemoryText)));
        _columns.Add(MakeColumn("Диск", DiskWidth, nameof(ProcessRow.DiskText)));
        _columns.Add(MakeColumn("Мережа", NetWidth, nameof(ProcessRow.NetText), staticToolTip: NetHint));
        foreach (var column in _columns) gridView.Columns.Add(column);
        UpdateHeaderLabels();

        _list.View = gridView;
        _list.ItemsSource = _rows;
        _list.Background = Brushes.Transparent;
        _list.Foreground = Fg;
        _list.BorderThickness = new Thickness(0);
        _list.Padding = new Thickness(0);
        _list.Margin = new Thickness(0);
        _list.SelectionMode = SelectionMode.Single;
        _list.ItemContainerStyle = MakeRowStyle();
        _list.Resources[typeof(ScrollBar)] = MakeScrollBarStyle();
        _list.Resources[typeof(GridViewColumnHeader)] = MakeHeaderStyle();
        ScrollViewer.SetHorizontalScrollBarVisibility(_list, ScrollBarVisibility.Disabled);
        ScrollViewer.SetVerticalScrollBarVisibility(_list, ScrollBarVisibility.Auto);
        VirtualizingPanel.SetIsVirtualizing(_list, true);
        VirtualizingPanel.SetVirtualizationMode(_list, VirtualizationMode.Recycling);
        _list.AddHandler(GridViewColumnHeader.ClickEvent, new RoutedEventHandler(Header_Click));
        _list.SizeChanged += (_, _) => UpdateNameColumnWidth();
        _list.Loaded += (_, _) =>
        {
            _scrollViewer = FindDescendant<ScrollViewer>(_list);
            UpdateNameColumnWidth();
        };
        AutomationProperties.SetAutomationId(_list, "TaskManagerProcessList");

        _emptyText.Text = "Завантаження даних сервера…";
        _emptyText.Foreground = Muted;
        _emptyText.FontSize = 12;
        _emptyText.TextAlignment = TextAlignment.Center;
        _emptyText.TextWrapping = TextWrapping.Wrap;
        _emptyText.HorizontalAlignment = HorizontalAlignment.Center;
        _emptyText.VerticalAlignment = VerticalAlignment.Center;
        _emptyText.Margin = new Thickness(24);
        _emptyText.IsHitTestVisible = false;
        AutomationProperties.SetAutomationId(_emptyText, "TaskManagerEmpty");

        var tableGrid = new Grid();
        tableGrid.Children.Add(_list);
        tableGrid.Children.Add(_emptyText);

        var tableCard = new Border
        {
            Background = Card,
            BorderBrush = Line,
            BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(10),
            Padding = new Thickness(4),
            Child = tableGrid,
        };
        Grid.SetRow(tableCard, 1);
        return tableCard;
    }

    private static TextBlock BuildFooter()
    {
        var hint = new TextBlock
        {
            Text = NetHint + ". Натисніть на заголовок стовпця, щоб змінити сортування.",
            Foreground = Muted,
            FontSize = 11,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(2, 8, 2, 0),
        };
        Grid.SetRow(hint, 2);
        return hint;
    }

    private static GridViewColumn MakeColumn(
        string title, double width, string path, bool bindToolTip = false, string? staticToolTip = null)
    {
        return new GridViewColumn
        {
            Header = title,
            Width = width,
            CellTemplate = MakeCellTemplate(path, bindToolTip, staticToolTip),
        };
    }

    private static DataTemplate MakeCellTemplate(string path, bool bindToolTip, string? staticToolTip)
    {
        var text = new FrameworkElementFactory(typeof(TextBlock));
        text.SetBinding(TextBlock.TextProperty, new Binding(path));
        text.SetValue(FrameworkElement.MarginProperty, new Thickness(8, 5, 6, 5));
        text.SetValue(TextBlock.FontSizeProperty, 12.0);
        text.SetValue(TextBlock.TextTrimmingProperty, TextTrimming.CharacterEllipsis);
        text.SetValue(TextBlock.TextWrappingProperty, TextWrapping.NoWrap);
        text.SetValue(FrameworkElement.VerticalAlignmentProperty, VerticalAlignment.Center);
        if (bindToolTip)
            text.SetBinding(FrameworkElement.ToolTipProperty, new Binding(path));
        else if (staticToolTip != null)
            text.SetValue(FrameworkElement.ToolTipProperty, staticToolTip);
        var template = new DataTemplate { VisualTree = text };
        template.Seal();
        return template;
    }

    private void UpdateNameColumnWidth()
    {
        if (_nameColumn == null) return;
        const double fixedSum = PidWidth + CpuWidth + MemWidth + DiskWidth + NetWidth;
        var available = _list.ActualWidth - fixedSum - 24;
        _nameColumn.Width = Math.Max(NameMinWidth, available);
    }

    /* ------------------------------------------------------------------ */
    /* polling + state                                                     */
    /* ------------------------------------------------------------------ */

    private static string NormalizeBaseUrl(string? baseUrl)
    {
        var url = (baseUrl ?? "").Trim().TrimEnd('/');
        if (url.Length == 0) return "";
        if (!url.StartsWith("http", StringComparison.OrdinalIgnoreCase)) url = "http://" + url;
        return url;
    }

    private void StartPolling()
    {
        StopPolling();
        var cts = new CancellationTokenSource();
        _pollCts = cts;
        if (!_hasSnapshot)
        {
            _emptyText.Text = "Завантаження даних сервера…";
            _emptyText.Visibility = Visibility.Visible;
        }
        _ = PollLoopAsync(cts);
    }

    private void StopPolling()
    {
        var cts = _pollCts;
        _pollCts = null;
        if (cts == null) return;
        try { cts.Cancel(); } catch { /* loop already finished */ }
    }

    private async Task PollLoopAsync(CancellationTokenSource cts)
    {
        var ct = cts.Token;
        try
        {
            while (!ct.IsCancellationRequested)
            {
                SystemSnapshot? snapshot = null;
                var failed = false;
                if (_baseUrl.Length == 0)
                {
                    failed = true;
                }
                else
                {
                    try
                    {
                        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct);
                        timeout.CancelAfter(TimeSpan.FromSeconds(4));
                        snapshot = await Http.GetFromJsonAsync<SystemSnapshot>(
                            $"{_baseUrl}/api/system", Json.Options, timeout.Token);
                    }
                    catch (OperationCanceledException) when (ct.IsCancellationRequested)
                    {
                        break;
                    }
                    catch
                    {
                        failed = true;
                    }
                }

                if (ct.IsCancellationRequested || !ReferenceEquals(_pollCts, cts)) break;
                if (!failed && snapshot != null) ApplySnapshot(snapshot);
                else ApplyError();

                try
                {
                    await Task.Delay(TimeSpan.FromSeconds(1.5), ct);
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

    private void ApplySnapshot(SystemSnapshot snapshot)
    {
        _hasSnapshot = true;
        _lastSuccessLocal = DateTime.Now;
        var processes = snapshot.Processes ?? new List<SystemProcessInfo>();

        _hostText.Text = string.IsNullOrWhiteSpace(snapshot.Hostname) ? "—" : snapshot.Hostname.Trim();
        _hostText.ToolTip = _hostText.Text;
        var androidHidden = string.Equals(snapshot.Os, "android", StringComparison.OrdinalIgnoreCase)
            ? " · Android показує лише процеси застосунку"
            : "";
        _metaText.Text = string.Format(
            CultureInfo.InvariantCulture, "ОС: {0} · Ядра: {1} · Процесів: {2}{3}",
            FormatOs(snapshot.Os), snapshot.CpuCount, processes.Count, androidHidden);

        _cpuValue.Text = snapshot.CpuPercent.ToString("0.0", CultureInfo.InvariantCulture) + "%";
        _cpuBar.Value = Math.Clamp(snapshot.CpuPercent, 0, 100);
        _cpuBar.Foreground = snapshot.CpuPercent >= 90 ? Danger
            : snapshot.CpuPercent >= 75 ? Orange : Accent;

        var memUsed = Math.Max(0L, snapshot.MemUsed);
        var memUsedText = snapshot.MemTotal >= 1073741824L
            ? (memUsed / 1073741824.0).ToString("0.00", CultureInfo.InvariantCulture)
            : (memUsed / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture);
        _ramValue.Text = string.Format(
            CultureInfo.InvariantCulture, "{0} / {1} · {2:0.0}%",
            memUsedText, FormatBytes(snapshot.MemTotal), snapshot.MemPercent);
        _ramBar.Value = Math.Clamp(snapshot.MemPercent, 0, 100);
        _ramBar.Foreground = snapshot.MemPercent >= 90 ? Danger
            : snapshot.MemPercent >= 80 ? Orange : Blue;

        _netValue.Text = string.Format(
            CultureInfo.InvariantCulture, "↓ {0:0.00} · ↑ {1:0.00}",
            snapshot.NetRxMbps, snapshot.NetTxMbps);
        _diskValue.Text = string.Format(
            CultureInfo.InvariantCulture, "Чит. {0:0.00} · Зап. {1:0.00}",
            snapshot.DiskReadMbps, snapshot.DiskWriteMbps);

        _statusText.Text = "оновлено " + _lastSuccessLocal.Value.ToString("HH:mm:ss", CultureInfo.InvariantCulture);
        _statusText.Foreground = Muted;
        _statusText.ToolTip = "GET /api/system · опитування кожні 1.5 с";
        _list.Opacity = 1.0;

        UpdateRows(processes);
    }

    private void ApplyError()
    {
        var stale = _hasSnapshot && _lastSuccessLocal.HasValue;
        _statusText.Text = stale
            ? "Немає звʼязку з сервером · останні дані " +
              _lastSuccessLocal!.Value.ToString("HH:mm:ss", CultureInfo.InvariantCulture)
            : "Немає звʼязку з сервером…";
        _statusText.Foreground = Danger;
        _statusText.ToolTip = "GET /api/system · повторна спроба кожні 1.5 с";

        if (!stale)
        {
            _list.Opacity = 1.0;
            _emptyText.Text = _baseUrl.Length == 0
                ? "Немає звʼязку з сервером…\nАдресу сервера не вказано."
                : "Немає звʼязку з сервером…\nНе вдається отримати GET /api/system. Повторна спроба…";
            _emptyText.Visibility = Visibility.Visible;
        }
        else
        {
            _list.Opacity = 0.55;
        }
    }

    private static string FormatOs(string? os)
    {
        var value = (os ?? "").Trim();
        if (value.Length == 0) return "—";
        return value.ToLowerInvariant() switch
        {
            "windows" => "Windows",
            "linux" => "Linux",
            "android" => "Android",
            _ => value,
        };
    }

    private static string FormatBytes(long bytes)
    {
        if (bytes <= 0) return "0 МБ";
        var gb = bytes / 1073741824.0;
        return gb >= 1.0
            ? string.Format(CultureInfo.InvariantCulture, "{0:0.00} ГБ", gb)
            : string.Format(CultureInfo.InvariantCulture, "{0:0.0} МБ", bytes / 1048576.0);
    }

    /* ------------------------------------------------------------------ */
    /* process rows, sorting and in-place refresh                          */
    /* ------------------------------------------------------------------ */

    private void UpdateRows(List<SystemProcessInfo> processes)
    {
        var seen = new HashSet<int>();
        var target = new List<ProcessRow>(processes.Count);
        foreach (var info in processes)
        {
            if (info == null || !seen.Add(info.Pid)) continue;
            if (!_rowsByPid.TryGetValue(info.Pid, out var row))
            {
                row = new ProcessRow();
                _rowsByPid[info.Pid] = row;
            }
            row.Update(info);
            target.Add(row);
        }
        if (_rowsByPid.Count != seen.Count)
        {
            foreach (var pid in _rowsByPid.Keys.Where(pid => !seen.Contains(pid)).ToList())
                _rowsByPid.Remove(pid);
        }

        SortRows(target);

        var scroll = _scrollViewer;
        var offset = scroll?.VerticalOffset ?? 0;
        Reconcile(target);
        if (scroll != null && offset > 0)
        {
            Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(() =>
            {
                try
                {
                    scroll.ScrollToVerticalOffset(Math.Min(offset, scroll.ScrollableHeight));
                }
                catch { /* list closed */ }
            }));
        }

        if (target.Count == 0)
        {
            _emptyText.Text = "Сервер не повернув жодного процесу.";
            _emptyText.Visibility = Visibility.Visible;
        }
        else
        {
            _emptyText.Visibility = Visibility.Collapsed;
        }
    }

    private void Reconcile(List<ProcessRow> target)
    {
        for (var i = 0; i < target.Count; i++)
        {
            var desired = target[i];
            if (i < _rows.Count && ReferenceEquals(_rows[i], desired)) continue;
            var existing = -1;
            for (var j = i + 1; j < _rows.Count; j++)
            {
                if (!ReferenceEquals(_rows[j], desired)) continue;
                existing = j;
                break;
            }
            if (existing >= 0) _rows.Move(existing, i);
            else _rows.Insert(i, desired);
        }
        while (_rows.Count > target.Count) _rows.RemoveAt(_rows.Count - 1);
    }

    private void SortRows(List<ProcessRow> rows)
    {
        rows.Sort(CompareRows);
    }

    private int CompareRows(ProcessRow a, ProcessRow b)
    {
        int c;
        if (_sortColumn == 5)
        {
            var an = a.NetTotal;
            var bn = b.NetTotal;
            if (!an.HasValue && !bn.HasValue) c = 0;
            else if (!an.HasValue) return 1;   // null network always last
            else if (!bn.HasValue) return -1;
            else c = _sortDesc ? bn.Value.CompareTo(an.Value) : an.Value.CompareTo(bn.Value);
        }
        else
        {
            c = _sortColumn switch
            {
                0 => a.Pid.CompareTo(b.Pid),
                1 => StringComparer.CurrentCultureIgnoreCase.Compare(a.Name, b.Name),
                2 => a.CpuPercent.CompareTo(b.CpuPercent),
                3 => a.MemBytes.CompareTo(b.MemBytes),
                4 => (a.DiskReadMbps + a.DiskWriteMbps).CompareTo(b.DiskReadMbps + b.DiskWriteMbps),
                _ => a.CpuPercent.CompareTo(b.CpuPercent),
            };
            if (_sortDesc) c = -c;
        }
        if (c != 0) return c;

        // Deterministic tie-breakers keep rows from jumping between polls.
        c = b.CpuPercent.CompareTo(a.CpuPercent);
        if (c != 0) return c;
        c = b.MemBytes.CompareTo(a.MemBytes);
        if (c != 0) return c;
        c = StringComparer.CurrentCultureIgnoreCase.Compare(a.Name, b.Name);
        if (c != 0) return c;
        return a.Pid.CompareTo(b.Pid);
    }

    private void Header_Click(object sender, RoutedEventArgs e)
    {
        var header = e.OriginalSource is DependencyObject source
            ? FindAncestor<GridViewColumnHeader>(source)
            : null;
        if (header?.Column == null) return;
        var column = _columns.IndexOf(header.Column);
        if (column < 0) return;

        if (_sortColumn == column)
        {
            _sortDesc = !_sortDesc;
        }
        else
        {
            _sortColumn = column;
            _sortDesc = column != 1; // text ascending, numeric descending
        }
        UpdateHeaderLabels();

        var target = _rowsByPid.Values.ToList();
        SortRows(target);
        var scroll = _scrollViewer;
        var offset = scroll?.VerticalOffset ?? 0;
        Reconcile(target);
        if (scroll != null && offset > 0)
        {
            Dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(() =>
            {
                try
                {
                    scroll.ScrollToVerticalOffset(Math.Min(offset, scroll.ScrollableHeight));
                }
                catch { /* list closed */ }
            }));
        }
        e.Handled = true;
    }

    private void UpdateHeaderLabels()
    {
        for (var i = 0; i < _columns.Count && i < _columnTitles.Length; i++)
        {
            var suffix = i == _sortColumn ? (_sortDesc ? " ▼" : " ▲") : "";
            _columns[i].Header = _columnTitles[i] + suffix;
        }
    }

    /* ------------------------------------------------------------------ */
    /* visual tree + style helpers                                         */
    /* ------------------------------------------------------------------ */

    private static T? FindAncestor<T>(DependencyObject? current) where T : DependencyObject
    {
        while (current != null)
        {
            if (current is T match) return match;
            current = current is Visual ? VisualTreeHelper.GetParent(current) : LogicalTreeHelper.GetParent(current);
        }
        return null;
    }

    private static T? FindDescendant<T>(DependencyObject root) where T : DependencyObject
    {
        var count = VisualTreeHelper.GetChildrenCount(root);
        for (var i = 0; i < count; i++)
        {
            var child = VisualTreeHelper.GetChild(root, i);
            if (child is T match) return match;
            var nested = FindDescendant<T>(child);
            if (nested != null) return nested;
        }
        return null;
    }

    private static Brush Freeze(Color color)
    {
        var brush = new SolidColorBrush(color);
        brush.Freeze();
        return brush;
    }

    private static Button MakeCaptionButton(string glyph, Thickness margin)
    {
        var button = new Button
        {
            Content = glyph,
            FontFamily = new FontFamily("Segoe MDL2 Assets"),
            FontSize = 10,
            Padding = new Thickness(0),
            Margin = margin,
            BorderThickness = new Thickness(0),
            Background = Brushes.Transparent,
            BorderBrush = Brushes.Transparent,
            Foreground = Muted,
            FocusVisualStyle = null,
        };

        var border = new FrameworkElementFactory(typeof(Border), "Bd");
        border.SetValue(Border.BackgroundProperty, new TemplateBindingExtension(Control.BackgroundProperty));
        border.SetValue(Border.BorderBrushProperty, new TemplateBindingExtension(Control.BorderBrushProperty));
        border.SetValue(Border.BorderThicknessProperty, new TemplateBindingExtension(Control.BorderThicknessProperty));
        border.SetValue(Border.SnapsToDevicePixelsProperty, true);
        var presenter = new FrameworkElementFactory(typeof(ContentPresenter));
        presenter.SetValue(ContentPresenter.HorizontalAlignmentProperty, HorizontalAlignment.Center);
        presenter.SetValue(ContentPresenter.VerticalAlignmentProperty, VerticalAlignment.Center);
        presenter.SetValue(ContentPresenter.RecognizesAccessKeyProperty, false);
        border.AppendChild(presenter);

        var template = new ControlTemplate(typeof(Button)) { VisualTree = border };
        var hover = new Trigger { Property = UIElement.IsMouseOverProperty, Value = true };
        hover.Setters.Add(new Setter(Border.BackgroundProperty, Freeze(Color.FromRgb(0xE8, 0x11, 0x23)), "Bd"));
        hover.Setters.Add(new Setter(Control.ForegroundProperty, Brushes.White));
        template.Triggers.Add(hover);
        var pressed = new Trigger { Property = ButtonBase.IsPressedProperty, Value = true };
        pressed.Setters.Add(new Setter(Border.BackgroundProperty, Freeze(Color.FromRgb(0xB1, 0x0F, 0x1E)), "Bd"));
        template.Triggers.Add(pressed);
        button.Template = template;
        return button;
    }

    private static Style MakeBarStyle()
    {
        const string xaml = """
        <Style xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
               xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
               TargetType="{x:Type ProgressBar}">
            <Setter Property="Height" Value="6"/>
            <Setter Property="Minimum" Value="0"/>
            <Setter Property="Maximum" Value="100"/>
            <Setter Property="Background" Value="#101821"/>
            <Setter Property="BorderThickness" Value="0"/>
            <Setter Property="Template">
                <Setter.Value>
                    <ControlTemplate TargetType="{x:Type ProgressBar}">
                        <Grid x:Name="TemplateRoot" ClipToBounds="True">
                            <Border x:Name="PART_Track" Background="{TemplateBinding Background}" CornerRadius="3"/>
                            <Border x:Name="PART_Indicator" HorizontalAlignment="Left"
                                    Background="{TemplateBinding Foreground}" CornerRadius="3"/>
                        </Grid>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>
        """;
        return (Style)XamlReader.Parse(xaml);
    }

    private static Style MakeHeaderStyle()
    {
        const string xaml = """
        <Style xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
               xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
               TargetType="{x:Type GridViewColumnHeader}">
            <Setter Property="Background" Value="#1B2532"/>
            <Setter Property="Foreground" Value="#8B98A5"/>
            <Setter Property="FontFamily" Value="Segoe UI"/>
            <Setter Property="FontSize" Value="11"/>
            <Setter Property="FontWeight" Value="SemiBold"/>
            <Setter Property="Height" Value="30"/>
            <Setter Property="Cursor" Value="Hand"/>
            <Setter Property="Template">
                <Setter.Value>
                    <ControlTemplate TargetType="{x:Type GridViewColumnHeader}">
                        <Border x:Name="Bd" Background="{TemplateBinding Background}"
                                BorderBrush="#24313F" BorderThickness="0,0,0,1"
                                Padding="8,0,6,0" SnapsToDevicePixels="True">
                            <ContentPresenter Content="{TemplateBinding Content}"
                                              VerticalAlignment="Center" HorizontalAlignment="Left"
                                              RecognizesAccessKey="False"
                                              TextElement.Foreground="{TemplateBinding Foreground}"/>
                        </Border>
                        <ControlTemplate.Triggers>
                            <Trigger Property="IsMouseOver" Value="True">
                                <Setter TargetName="Bd" Property="Background" Value="#24313F"/>
                                <Setter Property="Foreground" Value="#E6EDF3"/>
                            </Trigger>
                        </ControlTemplate.Triggers>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>
        """;
        return (Style)XamlReader.Parse(xaml);
    }

    private static Style MakeRowStyle()
    {
        const string xaml = """
        <Style xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
               xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
               TargetType="{x:Type ListViewItem}">
            <Setter Property="Foreground" Value="#E6EDF3"/>
            <Setter Property="FontFamily" Value="Segoe UI"/>
            <Setter Property="FontSize" Value="12"/>
            <Setter Property="Background" Value="Transparent"/>
            <Setter Property="BorderBrush" Value="Transparent"/>
            <Setter Property="BorderThickness" Value="0"/>
            <Setter Property="Padding" Value="0"/>
            <Setter Property="Margin" Value="0"/>
            <Setter Property="FocusVisualStyle" Value="{x:Null}"/>
            <Setter Property="HorizontalContentAlignment" Value="Stretch"/>
            <Setter Property="Template">
                <Setter.Value>
                    <ControlTemplate TargetType="{x:Type ListViewItem}">
                        <Border x:Name="Bd" Background="Transparent" BorderBrush="Transparent"
                                BorderThickness="1" SnapsToDevicePixels="True">
                            <GridViewRowPresenter Content="{TemplateBinding Content}"
                                Columns="{Binding Path=View.Columns, RelativeSource={RelativeSource AncestorType={x:Type ListView}}}"
                                VerticalAlignment="Stretch"/>
                        </Border>
                        <ControlTemplate.Triggers>
                            <Trigger Property="IsMouseOver" Value="True">
                                <Setter TargetName="Bd" Property="Background" Value="#1B2532"/>
                            </Trigger>
                            <Trigger Property="IsSelected" Value="True">
                                <Setter TargetName="Bd" Property="Background" Value="#1F3A2C"/>
                                <Setter TargetName="Bd" Property="BorderBrush" Value="#2F6F4E"/>
                            </Trigger>
                        </ControlTemplate.Triggers>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>
        """;
        return (Style)XamlReader.Parse(xaml);
    }

    private static Style MakeScrollBarStyle()
    {
        const string xaml = """
        <Style xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
               xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
               TargetType="{x:Type ScrollBar}">
            <Setter Property="Width" Value="11"/>
            <Setter Property="MinWidth" Value="11"/>
            <Setter Property="Background" Value="Transparent"/>
            <Setter Property="BorderThickness" Value="0"/>
            <Setter Property="Template">
                <Setter.Value>
                    <ControlTemplate TargetType="{x:Type ScrollBar}">
                        <Grid Background="Transparent" Margin="2,0,0,0">
                            <Border Background="#1B2532" CornerRadius="3" Margin="3,0"/>
                            <Track x:Name="PART_Track" IsDirectionReversed="True" Margin="0,2">
                                <Track.DecreaseRepeatButton>
                                    <RepeatButton Command="{x:Static ScrollBar.PageUpCommand}"
                                                  Opacity="0" Focusable="False"/>
                                </Track.DecreaseRepeatButton>
                                <Track.Thumb>
                                    <Thumb>
                                        <Thumb.Template>
                                            <ControlTemplate TargetType="{x:Type Thumb}">
                                                <Border x:Name="ThumbBd" Background="#3A5068"
                                                        CornerRadius="3" Margin="1,0"/>
                                                <ControlTemplate.Triggers>
                                                    <Trigger Property="IsMouseOver" Value="True">
                                                        <Setter TargetName="ThumbBd" Property="Background" Value="#5B6B7C"/>
                                                    </Trigger>
                                                    <Trigger Property="IsDragging" Value="True">
                                                        <Setter TargetName="ThumbBd" Property="Background" Value="#7A97B5"/>
                                                    </Trigger>
                                                </ControlTemplate.Triggers>
                                            </ControlTemplate>
                                        </Thumb.Template>
                                    </Thumb>
                                </Track.Thumb>
                                <Track.IncreaseRepeatButton>
                                    <RepeatButton Command="{x:Static ScrollBar.PageDownCommand}"
                                                  Opacity="0" Focusable="False"/>
                                </Track.IncreaseRepeatButton>
                            </Track>
                        </Grid>
                    </ControlTemplate>
                </Setter.Value>
            </Setter>
        </Style>
        """;
        return (Style)XamlReader.Parse(xaml);
    }
}
