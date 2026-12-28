using System.Globalization;
using System.IO;
using System.Net.Http;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace SdrScan.ServerGui;

/// <summary>Dark-themed live editor for the configurable mock SDR emulator.</summary>
public sealed class MockSettingsDialog : Window
{
    private static readonly Brush Bg = Freeze(Color.FromRgb(0x0B, 0x10, 0x16));
    private static readonly Brush Card2 = Freeze(Color.FromRgb(0x1B, 0x25, 0x32));
    private static readonly Brush Line = Freeze(Color.FromRgb(0x24, 0x31, 0x3F));
    private static readonly Brush Fg = Freeze(Color.FromRgb(0xE6, 0xED, 0xF3));
    private static readonly Brush Muted = Freeze(Color.FromRgb(0x8B, 0x98, 0xA5));
    private static readonly Brush PrimaryBg = Freeze(Color.FromRgb(0x2A, 0xA7, 0x6B));
    private static readonly Brush PrimaryFg = Freeze(Color.FromRgb(0x04, 0x11, 0x0A));

    private readonly TextBox _folder = new();
    private readonly TextBox _stations = new();
    private readonly ComboBox _modulation = new();
    private readonly TextBox _snr = new();
    private readonly TextBox _seed = new();
    private readonly CheckBox _subdirs = new() { Content = "Включати підтеки" };
    private readonly CheckBox _hop = new() { Content = "По черзі: програти файл → змінити частоту → наступний файл" };
    private readonly TextBlock _status = new();
    private readonly int _port;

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
        return new Button
        {
            Content = text,
            Padding = new Thickness(14, 6, 14, 6),
            Background = primary ? PrimaryBg : Card2,
            Foreground = primary ? PrimaryFg : Fg,
            BorderBrush = primary ? PrimaryBg : Line,
            FontWeight = primary ? FontWeights.SemiBold : FontWeights.Normal,
        };
    }

    private static string ApiUrl(int port, string path) => $"http://127.0.0.1:{port}{path}";

    public MockSettingsDialog(Window owner, int port)
    {
        _port = port;
        Owner = owner;
        Title = "Емулятор SDR (mock)";
        Width = 560;
        Height = 520;
        MinWidth = 500;
        MinHeight = 460;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        ResizeMode = ResizeMode.NoResize;
        Background = Bg;
        Foreground = Fg;
        FontFamily = new FontFamily("Segoe UI");
        FontSize = 13;

        foreach (var c in new Control[] { _folder, _stations, _modulation, _snr, _seed })
            StyleInput(c);
        foreach (var item in new[] { "random", "am", "nfm", "wfm", "usb", "lsb" })
            _modulation.Items.Add(item);
        _subdirs.Foreground = Fg;
        _hop.Foreground = Fg;
        _hop.Margin = new Thickness(0, 2, 0, 4);
        _status.Foreground = Muted;
        _status.FontSize = 11;
        _status.TextWrapping = TextWrapping.Wrap;

        LoadSettings();

        var root = new Grid { Margin = new Thickness(18) };
        root.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });
        root.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });

        var head = new StackPanel();
        head.Children.Add(new TextBlock
        {
            Text = "Емулятор SDR (mock)",
            Foreground = Fg,
            FontSize = 17,
            FontWeight = FontWeights.SemiBold,
        });
        head.Children.Add(new TextBlock
        {
            Text = "WAV-файли перетворюються на модульований IQ у поточній смузі. Зміни застосовуються одразу, без перезапуску ядра.",
            Foreground = Muted,
            FontSize = 11,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(0, 4, 0, 12),
        });
        root.Children.Add(head);

        var content = new StackPanel();
        Grid.SetRow(content, 1);
        root.Children.Add(content);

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

        var folderRow = new Grid();
        folderRow.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        folderRow.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        folderRow.Children.Add(_folder);
        var browse = MakeButton("Огляд…");
        browse.Margin = new Thickness(6, 0, 0, 0);
        browse.Click += (_, _) =>
        {
            var picker = new Microsoft.Win32.OpenFolderDialog { Title = "Тека з WAV-файлами для емулятора SDR" };
            if (Directory.Exists(_folder.Text.Trim())) picker.InitialDirectory = _folder.Text.Trim();
            if (picker.ShowDialog(this) == true) _folder.Text = picker.FolderName;
        };
        Grid.SetColumn(browse, 1);
        folderRow.Children.Add(browse);
        AddRow("Тека з WAV-файлами", folderRow, "Порожньо — використовуються тестові тони");

        AddRow("Кількість станцій (1…12)", _stations, "Станції випадково розміщуються в межах поточної смуги прийому");
        AddRow("Модуляція", _modulation, "random — різна для кожної станції; або фіксована am/nfm/wfm/usb/lsb");
        AddRow("SNR, дБ (5…50)", _snr);
        AddRow("Seed (0 = випадково)", _seed, "Фіксований seed повторює розташування станцій та вибір файлів");
        content.Children.Add(_subdirs);
        content.Children.Add(_hop);
        content.Children.Add(_status);

        var buttons = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            HorizontalAlignment = HorizontalAlignment.Right,
        };
        Grid.SetRow(buttons, 2);
        var shuffle = MakeButton("Перемішати");
        shuffle.Margin = new Thickness(0, 0, 8, 0);
        shuffle.Click += async (_, _) => await ShuffleAsync();
        var cancel = MakeButton("Закрити");
        cancel.Margin = new Thickness(0, 0, 8, 0);
        cancel.Click += (_, _) => Close();
        var save = MakeButton("Застосувати", primary: true);
        save.Click += async (_, _) => await SaveAsync();
        buttons.Children.Add(shuffle);
        buttons.Children.Add(cancel);
        buttons.Children.Add(save);
        root.Children.Add(buttons);

        Content = root;
    }

    private JsonObject? ReadConfigFile()
    {
        try
        {
            if (!File.Exists(AppPaths.ConfigPath)) return null;
            return JsonNode.Parse(File.ReadAllText(AppPaths.ConfigPath)) as JsonObject;
        }
        catch { return null; }
    }

    private void LoadSettings()
    {
        JsonObject? settings = null;
        string? statusText = null;
        try
        {
            using var http = new HttpClient { Timeout = TimeSpan.FromMilliseconds(900) };
            var text = http.GetStringAsync(ApiUrl(_port, "/api/mock/config")).GetAwaiter().GetResult();
            using var doc = JsonDocument.Parse(text);
            if (doc.RootElement.TryGetProperty("settings", out var s) && s.ValueKind == JsonValueKind.Object)
                settings = JsonNode.Parse(s.GetRawText()) as JsonObject;
            if (doc.RootElement.TryGetProperty("status", out var st) && st.ValueKind == JsonValueKind.Object)
                statusText = SummarizeStatus(st);
        }
        catch { /* core may be stopped: fall back to config.json */ }
        if (settings == null)
        {
            var root = ReadConfigFile();
            if (root != null)
            {
                settings = new JsonObject();
                foreach (var key in new[] { "folder", "stations", "modulation", "snr_db", "seed", "subdirs", "hop" })
                {
                    if (root["mock_" + key] is JsonNode value)
                        settings[key] = value.DeepClone();
                }
            }
        }
        if (settings == null) settings = new JsonObject();

        string Str(string name, string fallback = "")
            => settings[name] is JsonValue v && v.TryGetValue<string>(out var s) ? s : fallback;
        string Num(string name, string fallback)
        {
            if (settings[name] is not JsonValue v) return fallback;
            if (v.TryGetValue<double>(out var d)) return d.ToString(CultureInfo.InvariantCulture);
            return v.ToString();
        }
        bool Bool(string name, bool fallback)
            => settings[name] is JsonValue v && v.TryGetValue<bool>(out var b) ? b : fallback;

        _folder.Text = Str("folder");
        _stations.Text = Num("stations", "4");
        var mod = Str("modulation", "random").ToLowerInvariant();
        _modulation.SelectedItem = _modulation.Items.Contains(mod) ? mod : "random";
        _snr.Text = Num("snr_db", "22");
        _seed.Text = Num("seed", "0");
        _subdirs.IsChecked = Bool("subdirs", true);
        _hop.IsChecked = Bool("hop", true);
        _status.Text = statusText ?? "Ядро сервера зупинено — налаштування буде збережено у config.json.";
    }

    private static string SummarizeStatus(JsonElement status)
    {
        try
        {
            var files = status.TryGetProperty("files", out var f) ? f.GetInt32() : 0;
            var stations = 0;
            if (status.TryGetProperty("stations", out var st) && st.ValueKind == JsonValueKind.Array)
                stations = st.GetArrayLength();
            if (status.TryGetProperty("active", out var active) && active.ValueKind == JsonValueKind.False)
                return "Backend зараз не є mock — налаштування збережено для наступного запуску.";
            var hop = "";
            if (status.TryGetProperty("hop", out var h) && h.ValueKind == JsonValueKind.True) hop = " · по черзі";
            if (status.TryGetProperty("hop", out var hf) && hf.ValueKind == JsonValueKind.False) hop = " · одночасно";
            return $"Активно: файлів WAV — {files}, станцій — {stations}{hop}.";
        }
        catch { return ""; }
    }

    private JsonObject BuildPatch()
    {
        if (!int.TryParse(_stations.Text.Trim(), out var stations) || stations < 1 || stations > 12)
            throw new InvalidOperationException("Кількість станцій: ціле 1…12.");
        if (!double.TryParse(_snr.Text.Trim().Replace(',', '.'), NumberStyles.Float, CultureInfo.InvariantCulture, out var snr) ||
            !double.IsFinite(snr) || snr < 5 || snr > 50)
            throw new InvalidOperationException("SNR: число 5…50 дБ.");
        if (!int.TryParse(_seed.Text.Trim(), out var seed) || seed < 0 || seed > 999999)
            throw new InvalidOperationException("Seed: ціле 0…999999.");
        return new JsonObject
        {
            ["folder"] = _folder.Text.Trim(),
            ["stations"] = stations,
            ["modulation"] = _modulation.SelectedItem as string ?? "random",
            ["snr_db"] = Math.Round(snr, 1),
            ["seed"] = seed,
            ["subdirs"] = _subdirs.IsChecked == true,
            ["hop"] = _hop.IsChecked == true,
        };
    }

    private void SavePatchToFile(JsonObject patch)
    {
        try
        {
            Directory.CreateDirectory(AppPaths.Dir);
            var root = ReadConfigFile() ?? new JsonObject();
            foreach (var kv in patch)
                root["mock_" + kv.Key] = kv.Value?.DeepClone();
            File.WriteAllText(AppPaths.ConfigPath, root.ToJsonString(new JsonSerializerOptions { WriteIndented = true }));
        }
        catch { /* ignore */ }
    }

    private async Task SaveAsync()
    {
        try
        {
            var patch = BuildPatch();
            var json = patch.ToJsonString();
            try
            {
                using var http = new HttpClient { Timeout = TimeSpan.FromSeconds(2) };
                using var content = new StringContent(json, Encoding.UTF8, "application/json");
                using var resp = await http.PostAsync(ApiUrl(_port, "/api/mock/config"), content);
                if (!resp.IsSuccessStatusCode) throw new InvalidOperationException(await resp.Content.ReadAsStringAsync());
                var text = await resp.Content.ReadAsStringAsync();
                using var doc = JsonDocument.Parse(text);
                if (doc.RootElement.TryGetProperty("status", out var st))
                    _status.Text = SummarizeStatus(st);
                else
                    _status.Text = "Застосовано.";
                return;
            }
            catch
            {
                SavePatchToFile(patch);
                _status.Text = "Ядро недоступне — налаштування збережено у config.json (застосується після запуску).";
            }
        }
        catch (Exception ex)
        {
            MessageBox.Show(this, ex.Message, "Емулятор SDR", MessageBoxButton.OK, MessageBoxImage.Warning);
        }
    }

    private async Task ShuffleAsync()
    {
        try
        {
            using var http = new HttpClient { Timeout = TimeSpan.FromSeconds(2) };
            using var content = new StringContent("{}", Encoding.UTF8, "application/json");
            using var resp = await http.PostAsync(ApiUrl(_port, "/api/mock/reshuffle"), content);
            if (!resp.IsSuccessStatusCode) throw new InvalidOperationException(await resp.Content.ReadAsStringAsync());
            var text = await resp.Content.ReadAsStringAsync();
            using var doc = JsonDocument.Parse(text);
            if (doc.RootElement.TryGetProperty("status", out var st))
                _status.Text = SummarizeStatus(st);
        }
        catch (Exception ex)
        {
            _status.Text = "Не вдалося перемішати (ядро не запущене?): " + ex.Message;
        }
    }
}
