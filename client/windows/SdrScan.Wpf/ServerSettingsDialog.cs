using System.Globalization;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Shell;

namespace SdrScan.Wpf;

/// <summary>Dark-themed remote editor for server-owned config.json fields.</summary>
public sealed class ServerSettingsDialog : Window
{
    private static readonly Brush Bg = Freeze(Color.FromRgb(0x0B, 0x10, 0x16));
    private static readonly Brush Card = Freeze(Color.FromRgb(0x14, 0x1C, 0x26));
    private static readonly Brush Card2 = Freeze(Color.FromRgb(0x1B, 0x25, 0x32));
    private static readonly Brush Line = Freeze(Color.FromRgb(0x24, 0x31, 0x3F));
    private static readonly Brush Fg = Freeze(Color.FromRgb(0xE6, 0xED, 0xF3));
    private static readonly Brush Muted = Freeze(Color.FromRgb(0x8B, 0x98, 0xA5));
    private static readonly Brush PrimaryBg = Freeze(Color.FromRgb(0x2A, 0xA7, 0x6B));
    private static readonly Brush PrimaryFg = Freeze(Color.FromRgb(0x04, 0x11, 0x0A));
    private static readonly Brush HoverBg = Freeze(Color.FromRgb(0x24, 0x31, 0x3F));

    private readonly TextBox _host = new();
    private readonly TextBox _port = new();
    private readonly ComboBox _backend = new();
    private readonly ComboBox _engine = new();
    private readonly TextBox _rtlPort = new();
    private readonly TextBox _rtlGain = new();
    private readonly TextBox _overlap = new();
    private readonly TextBox _retention = new();
    private readonly TextBox _maxRecord = new();
    private readonly TextBox _dataDir = new();
    private readonly TextBox _iqDir = new();
    private readonly TextBox _mockFolder = new();
    private readonly TextBox _mockStations = new();
    private readonly ComboBox _mockModulation = new();
    private readonly TextBox _mockSnr = new();
    private readonly TextBox _mockSeed = new();
    private readonly CheckBox _mockSubdirs = new() { Content = "Включати підтеки", IsChecked = true };
    private readonly CheckBox _mockHop = new() { Content = "По черзі: програти файл → змінити частоту → наступний файл", IsChecked = true };
    private readonly CheckBox _restart = new() { Content = "Перезапустити ядро після збереження", IsChecked = true };

    public JsonObject? Result { get; private set; }
    public bool RestartRequested { get; private set; }

    private static Brush Freeze(Color c)
    {
        var b = new SolidColorBrush(c);
        b.Freeze();
        return b;
    }

    private static void StyleInput(Control control)
    {
        control.Background = Card2;
        control.Foreground = Fg;
        control.BorderBrush = Line;
        control.FontSize = 12;
        control.MinHeight = 28;
    }

    private static Button MakeButton(string text, bool primary = false)
    {
        var button = new Button
        {
            Content = text,
            Padding = new Thickness(14, 6, 14, 6),
            Background = primary ? PrimaryBg : Card2,
            Foreground = primary ? PrimaryFg : Fg,
            BorderBrush = primary ? PrimaryBg : Line,
            FontWeight = primary ? FontWeights.SemiBold : FontWeights.Normal,
        };
        button.MouseEnter += (_, _) => { if (!primary) button.Background = HoverBg; };
        button.MouseLeave += (_, _) => { if (!primary) button.Background = Card2; };
        return button;
    }

    public ServerSettingsDialog(Window owner, JsonElement config)
    {
        Owner = owner;
        Title = "Налаштування сервера";
        Width = 620;
        Height = 780;
        MinWidth = 520;
        MinHeight = 560;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        WindowStyle = WindowStyle.None;
        ResizeMode = ResizeMode.CanResize;
        ShowInTaskbar = false;
        Background = Bg;
        Foreground = Fg;
        FontFamily = new FontFamily("Segoe UI");
        FontSize = 13;
        WindowChrome.SetWindowChrome(this, new WindowChrome
        {
            CaptionHeight = 40,
            ResizeBorderThickness = new Thickness(6),
            GlassFrameThickness = new Thickness(0),
            CornerRadius = new CornerRadius(0),
            UseAeroCaptionButtons = false,
        });

        string Str(string name, string fallback = "")
            => config.ValueKind == JsonValueKind.Object &&
               config.TryGetProperty(name, out var v) &&
               v.ValueKind == JsonValueKind.String ? v.GetString() ?? fallback : fallback;
        string Num(string name, string fallback)
            => config.ValueKind == JsonValueKind.Object &&
               config.TryGetProperty(name, out var v) &&
               v.ValueKind == JsonValueKind.Number ? v.GetRawText() : fallback;

        foreach (var box in new[] { _host, _port, _rtlPort, _rtlGain, _overlap, _retention, _maxRecord, _dataDir, _iqDir, _mockFolder, _mockStations, _mockSnr, _mockSeed })
            StyleInput(box);
        foreach (var combo in new[] { _backend, _engine, _mockModulation })
            StyleInput(combo);
        _mockSubdirs.Foreground = Fg;
        _mockSubdirs.Margin = new Thickness(0, 2, 0, 4);
        _mockHop.Foreground = Fg;
        _mockHop.Margin = new Thickness(0, 0, 0, 8);

        _host.Text = Str("host", "0.0.0.0");
        _port.Text = Num("port", "47391");
        _rtlPort.Text = Num("rtl_tcp_port", "1234");
        _rtlGain.Text = Str("rtl_gain", "auto");
        _overlap.Text = Num("multi_overlap_percent", "25");
        _retention.Text = Num("retention_hours", "72");
        _maxRecord.Text = Num("max_record_seconds", "300");
        _dataDir.Text = Str("data_dir");
        _iqDir.Text = Str("iq_recordings_dir");
        _mockFolder.Text = Str("mock_folder");
        _mockStations.Text = Num("mock_stations", "4");
        _mockSnr.Text = Num("mock_snr_db", "22");
        _mockSeed.Text = Num("mock_seed", "0");
        foreach (var item in new[] { "random", "am", "nfm", "wfm", "usb", "lsb" })
            _mockModulation.Items.Add(item);
        var mockMode = Str("mock_modulation", "random").ToLowerInvariant();
        _mockModulation.SelectedItem = _mockModulation.Items.Contains(mockMode) ? mockMode : "random";
        _mockSubdirs.IsChecked = !(config.ValueKind == JsonValueKind.Object &&
            config.TryGetProperty("mock_subdirs", out var subdirs) &&
            subdirs.ValueKind == JsonValueKind.False);
        _mockHop.IsChecked = !(config.ValueKind == JsonValueKind.Object &&
            config.TryGetProperty("mock_hop", out var hop) &&
            hop.ValueKind == JsonValueKind.False);
        _backend.Items.Add("auto");
        _backend.Items.Add("mock");
        _backend.Items.Add("b200");
        var backendName = Str("backend", "auto").ToLowerInvariant();
        _backend.SelectedItem = _backend.Items.Contains(backendName) ? backendName : "auto";
        _engine.Items.Add("python");
        _engine.Items.Add("rust");
        _engine.SelectedItem = Str("server_engine", "python").Equals("rust", StringComparison.OrdinalIgnoreCase)
            ? "rust" : "python";

        var root = new Grid { Background = Bg };
        root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(40) });
        root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });

        var titleBar = new Border
        {
            Background = Card,
            BorderBrush = Line,
            BorderThickness = new Thickness(0, 0, 0, 1),
        };
        var titleGrid = new Grid();
        titleGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        titleGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(42) });
        titleGrid.Children.Add(new TextBlock
        {
            Text = "Налаштування сервера",
            Foreground = Fg,
            FontSize = 13,
            FontWeight = FontWeights.SemiBold,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(14, 0, 0, 0),
        });
        var close = new Button
        {
            Content = "✕",
            Background = Brushes.Transparent,
            Foreground = Muted,
            BorderThickness = new Thickness(0),
            FontSize = 12,
            Padding = new Thickness(0),
            Focusable = false,
        };
        close.Click += (_, _) => { DialogResult = false; Close(); };
        WindowChrome.SetIsHitTestVisibleInChrome(close, true);
        close.Cursor = Cursors.Hand;
        close.ToolTip = "Закрити";
        Grid.SetColumn(close, 1);
        titleGrid.Children.Add(close);
        titleBar.Child = titleGrid;
        root.Children.Add(titleBar);

        var content = new StackPanel { Margin = new Thickness(18, 14, 18, 14) };
        content.Children.Add(new TextBlock
        {
            Text = "Зміни записуються в config.json на сервері через агента. Для застосування потрібен перезапуск ядра.",
            Foreground = Muted,
            FontSize = 11,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(0, 0, 0, 14),
        });

        void AddRow(string label, FrameworkElement control, string? hint = null)
        {
            content.Children.Add(new TextBlock
            {
                Text = label,
                Foreground = Muted,
                FontSize = 11,
                Margin = new Thickness(0, 0, 0, 3),
            });
            content.Children.Add(control);
            if (!string.IsNullOrEmpty(hint))
            {
                content.Children.Add(new TextBlock
                {
                    Text = hint,
                    Foreground = Muted,
                    FontSize = 10,
                    TextWrapping = TextWrapping.Wrap,
                    Margin = new Thickness(0, 2, 0, 8),
                });
            }
            else
            {
                content.Children.Add(new Border { Height = 8 });
            }
        }

        AddRow("Адреса сервера (host)", _host, "0.0.0.0 — слухати всі інтерфейси");
        AddRow("Порт сервера", _port, "типово 47391");
        AddRow("Режим приймачів (backend)", _backend, "auto — розпізнати SDR; b200 — лише USRP B200mini (UHD); mock — емулятор");
        AddRow("Ядро сервера", _engine, "python — sdrscan-server.exe; rust — sdrscan-server-rust.exe");
        AddRow("Базовий порт RTL-TCP", _rtlPort, "типово 1234");
        AddRow("Підсилення RTL-SDR, дБ (auto або число)", _rtlGain, "типово auto");
        AddRow("Перекриття панорами мульти-SDR, %", _overlap, "0…50, типово 25");
        AddRow("Зберігати записи, год", _retention, "типово 72");
        AddRow("Макс. запис, с", _maxRecord, "типово 300");
        AddRow("Тека даних сервера (порожньо = типово)", _dataDir);
        AddRow("Тека IQ-записів (порожньо = типово)", _iqDir);

        var mockFolderRow = new Grid();
        mockFolderRow.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        mockFolderRow.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        mockFolderRow.Children.Add(_mockFolder);
        var browseMock = MakeButton("Огляд…");
        browseMock.Margin = new Thickness(6, 0, 0, 0);
        browseMock.Click += (_, _) =>
        {
            var picker = new Microsoft.Win32.OpenFolderDialog { Title = "Тека з WAV-файлами для емулятора SDR" };
            if (System.IO.Directory.Exists(_mockFolder.Text.Trim()))
                picker.InitialDirectory = _mockFolder.Text.Trim();
            if (picker.ShowDialog(this) == true)
                _mockFolder.Text = picker.FolderName;
        };
        Grid.SetColumn(browseMock, 1);
        mockFolderRow.Children.Add(browseMock);
        AddRow("Емулятор SDR (mock): тека з WAV-файлами", mockFolderRow, "WAV-файли перетворюються на справжній IQ із модуляцією; порожньо — тестові тони");
        AddRow("Емулятор SDR: кількість станцій (1…12)", _mockStations, "Станції випадково розміщуються в поточній смузі");
        AddRow("Емулятор SDR: модуляція", _mockModulation, "random — різна для кожної станції; або am/nfm/wfm/usb/lsb");
        AddRow("Емулятор SDR: SNR, дБ (5…50)", _mockSnr, "Рівень сигналу відносно шуму");
        AddRow("Емулятор SDR: seed (0 = випадково)", _mockSeed, "Фіксований seed для повторюваних тестів");
        content.Children.Add(_mockSubdirs);
        content.Children.Add(_mockHop);

        _restart.Foreground = Fg;
        _restart.Margin = new Thickness(0, 4, 0, 12);
        content.Children.Add(_restart);

        var buttons = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            HorizontalAlignment = HorizontalAlignment.Right,
        };
        var cancel = MakeButton("Скасувати");
        cancel.Margin = new Thickness(0, 0, 8, 0);
        cancel.Click += (_, _) => { DialogResult = false; Close(); };
        var save = MakeButton("Зберегти", primary: true);
        save.Click += (_, _) => Save();
        buttons.Children.Add(cancel);
        buttons.Children.Add(save);
        content.Children.Add(buttons);

        var scroll = new ScrollViewer
        {
            Background = Bg,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled,
            Content = content,
        };
        Grid.SetRow(scroll, 1);
        root.Children.Add(scroll);
        Content = root;
    }

    private void Save()
    {
        if (string.IsNullOrWhiteSpace(_host.Text) ||
            !int.TryParse(_port.Text.Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out var port) ||
            port is <= 0 or >= 65536)
        {
            MessageBox.Show(this, "Перевірте адресу та порт сервера.", "Налаштування сервера",
                MessageBoxButton.OK, MessageBoxImage.Warning);
            return;
        }
        if (!int.TryParse(_rtlPort.Text.Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out var rtlPort) ||
            rtlPort is <= 0 or >= 65536)
        {
            MessageBox.Show(this, "Некоректний базовий порт RTL-TCP.", "Налаштування сервера",
                MessageBoxButton.OK, MessageBoxImage.Warning);
            return;
        }
        if (!double.TryParse(_overlap.Text.Trim().Replace(',', '.'), NumberStyles.Float, CultureInfo.InvariantCulture, out var overlap) ||
            !double.IsFinite(overlap) || overlap < 0 || overlap > 50)
        {
            MessageBox.Show(this, "Перекриття панорами має бути 0…50 %.", "Налаштування сервера",
                MessageBoxButton.OK, MessageBoxImage.Warning);
            return;
        }
        if (!int.TryParse(_retention.Text.Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out var retention) || retention < 1 ||
            !int.TryParse(_maxRecord.Text.Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out var maxRecord) || maxRecord < 0)
        {
            MessageBox.Show(this, "Перевірте значення зберігання та максимального запису.", "Налаштування сервера",
                MessageBoxButton.OK, MessageBoxImage.Warning);
            return;
        }
        var gainText = _rtlGain.Text.Trim();
        object gainValue;
        if (gainText.Length == 0 || gainText.Equals("auto", StringComparison.OrdinalIgnoreCase))
        {
            gainValue = "auto";
        }
        else if (double.TryParse(gainText.Replace(',', '.'), NumberStyles.Float, CultureInfo.InvariantCulture, out var gain) &&
                 double.IsFinite(gain) && gain >= 0 && gain <= 50)
        {
            gainValue = gain;
        }
        else
        {
            MessageBox.Show(this, "Підсилення RTL-SDR: auto або число 0…50.", "Налаштування сервера",
                MessageBoxButton.OK, MessageBoxImage.Warning);
            return;
        }

        if (!int.TryParse(_mockStations.Text.Trim(), out var mockStations) || mockStations < 1 || mockStations > 12)
        {
            MessageBox.Show(this, "Емулятор SDR: кількість станцій 1…12.", "Налаштування сервера",
                MessageBoxButton.OK, MessageBoxImage.Warning);
            return;
        }
        if (!double.TryParse(_mockSnr.Text.Trim().Replace(',', '.'), NumberStyles.Float, CultureInfo.InvariantCulture, out var mockSnr) ||
            !double.IsFinite(mockSnr) || mockSnr < 5 || mockSnr > 50)
        {
            MessageBox.Show(this, "Емулятор SDR: SNR 5…50 дБ.", "Налаштування сервера",
                MessageBoxButton.OK, MessageBoxImage.Warning);
            return;
        }
        if (!int.TryParse(_mockSeed.Text.Trim(), out var mockSeed) || mockSeed < 0 || mockSeed > 999999)
        {
            MessageBox.Show(this, "Емулятор SDR: seed 0…999999.", "Налаштування сервера",
                MessageBoxButton.OK, MessageBoxImage.Warning);
            return;
        }
        Result = new JsonObject
        {
            ["host"] = _host.Text.Trim(),
            ["port"] = port,
            ["backend"] = _backend.SelectedItem as string ?? "auto",
            ["server_engine"] = _engine.SelectedItem as string ?? "python",
            ["rtl_tcp_port"] = rtlPort,
            ["rtl_gain"] = JsonValue.Create(gainValue),
            ["multi_overlap_percent"] = overlap,
            ["retention_hours"] = retention,
            ["max_record_seconds"] = maxRecord,
            ["data_dir"] = _dataDir.Text.Trim(),
            ["iq_recordings_dir"] = _iqDir.Text.Trim(),
            ["mock_folder"] = _mockFolder.Text.Trim(),
            ["mock_stations"] = mockStations,
            ["mock_modulation"] = _mockModulation.SelectedItem as string ?? "random",
            ["mock_snr_db"] = Math.Round(mockSnr, 1),
            ["mock_seed"] = mockSeed,
            ["mock_subdirs"] = _mockSubdirs.IsChecked == true,
            ["mock_hop"] = _mockHop.IsChecked == true,
        };
        RestartRequested = _restart.IsChecked == true;
        DialogResult = true;
        Close();
    }
}
