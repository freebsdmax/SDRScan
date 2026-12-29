// SPDX-License-Identifier: GPL-3.0-or-later
using System.Globalization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Shell;

namespace SdrScan.Wpf;

/// <summary>
/// Dark, app-themed editor for the scanner's recording filter ("Фільтр запису"):
/// which signal types are recorded (clear voice/music, faint voice in noise,
/// pure tone/carrier), how strict each detector is, plus built-in and
/// user-defined presets stored on the server.
/// </summary>
public sealed class RecordFilterDialog : Window
{
    private sealed class PresetItem
    {
        public string Kind { get; init; } = "builtin"; // builtin | custom
        public string Key { get; init; } = "";
        public string Label { get; init; } = "";
        public RecordFilter Filter { get; init; } = new();
    }

    private sealed class Field
    {
        public string Label { get; init; } = "";
        public TextBox Box { get; init; } = null!;
        public double Min { get; init; }
        public double Max { get; init; }
        public bool IsInt { get; init; }
    }

    // Same palette as App.xaml / IgnoredFreqsDialog.
    private static readonly Brush Bg = Freeze(Color.FromRgb(0x0B, 0x10, 0x16));
    private static readonly Brush Card = Freeze(Color.FromRgb(0x14, 0x1C, 0x26));
    private static readonly Brush Card2 = Freeze(Color.FromRgb(0x1B, 0x25, 0x32));
    private static readonly Brush Line = Freeze(Color.FromRgb(0x24, 0x31, 0x3F));
    private static readonly Brush Fg = Freeze(Color.FromRgb(0xE6, 0xED, 0xF3));
    private static readonly Brush Muted = Freeze(Color.FromRgb(0x8B, 0x98, 0xA5));
    private static readonly Brush Accent = Freeze(Color.FromRgb(0x39, 0xD9, 0x8A));
    private static readonly Brush PrimaryBg = Freeze(Color.FromRgb(0x2A, 0xA7, 0x6B));
    private static readonly Brush PrimaryFg = Freeze(Color.FromRgb(0x04, 0x11, 0x0A));
    private static readonly Brush SelectedBg = Freeze(Color.FromRgb(0x1F, 0x3A, 0x2C));
    private static readonly Brush SelectedLine = Freeze(Color.FromRgb(0x2F, 0x6F, 0x4E));
    private static readonly Brush HoverBg = Freeze(Color.FromRgb(0x24, 0x31, 0x3F));
    private static readonly Brush PressedBg = Freeze(Color.FromRgb(0x2B, 0x3B, 0x4E));
    private static readonly Brush Danger = Freeze(Color.FromRgb(0xFF, 0x5D, 0x5D));
    private static readonly Brush DangerBg = Freeze(Color.FromRgb(0x2A, 0x14, 0x14));
    private static readonly Brush DangerLine = Freeze(Color.FromRgb(0x7A, 0x2E, 0x38));

    private const double LabelWidth = 162;
    private const double BoxColumnWidth = 72;
    private const double BoxWidth = 64;

    private enum ButtonKind
    {
        Neutral,
        Primary,
        Danger,
        Caption,
    }

    private readonly Func<object, Task> _send;
    private readonly RecordFilter _initial;
    private readonly Dictionary<string, RecordFilter> _builtins;
    private readonly Dictionary<string, RecordFilter> _presets;
    private readonly Dictionary<string, Field> _fields = new();
    private readonly WrapPanel _presetPanel = new() { Margin = new Thickness(0, 4, 0, 4) };
    private readonly List<PresetItem> _presetItems = new();
    private readonly TextBlock _stateLabel = new();
    private readonly TextBlock _status = new();
    private readonly TextBox _nameBox = new();
    private readonly CheckBox _voiceEnabled = new();
    private readonly CheckBox _weakEnabled = new();
    private readonly CheckBox _toneEnabled = new();
    private readonly CheckBox _trimLead = new();
    private readonly CheckBox _autoWeak = new();
    private Button _deleteButton = null!;
    private PresetItem? _selectedPreset;
    private bool _modified;
    private bool _loading;

    public RecordFilter? AppliedFilter { get; private set; }

    public Dictionary<string, RecordFilter> LatestPresets => _presets;

    public RecordFilterDialog(
        RecordFilter filter,
        Dictionary<string, RecordFilter> builtins,
        Dictionary<string, RecordFilter> presets,
        Func<object, Task> send,
        Window owner)
    {
        _send = send;
        _initial = filter.Clone();
        _builtins = builtins;
        _presets = new Dictionary<string, RecordFilter>(presets);

        Owner = owner;
        Title = "Фільтр запису";
        Width = 1080;
        Height = 628;
        MinWidth = 960;
        MinHeight = 560;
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

        WindowChrome.SetWindowChrome(this, new WindowChrome
        {
            CaptionHeight = 40,
            ResizeBorderThickness = new Thickness(6),
            GlassFrameThickness = new Thickness(0),
            CornerRadius = new CornerRadius(0),
            UseAeroCaptionButtons = false,
        });

        _stateLabel.Foreground = Muted;
        _stateLabel.FontSize = 11;
        _stateLabel.VerticalAlignment = VerticalAlignment.Center;
        _stateLabel.Margin = new Thickness(8, 0, 0, 0);

        var root = new Grid();
        root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(40) });
        root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });
        root.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        root.Children.Add(MakeTitleBar());

        // ---- body (everything in one window; dark scrollbar only as fallback) ----
        var body = new StackPanel { Margin = new Thickness(14, 10, 14, 6) };
        body.Children.Add(new TextBlock
        {
            Text = "Що вважати сигналом і записувати. Більші пороги — суворіше: менше хибних записів, але можна пропустити слабкий сигнал. "
                 + "Зміни діють одразу після «Застосувати» (для нових перевірок каналів).",
            Foreground = Muted,
            FontSize = 11,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(0, 0, 0, 8),
        });
        body.Children.Add(BuildPresetsCard());

        var columns = new Grid();
        columns.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(53, GridUnitType.Star) });
        columns.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(47, GridUnitType.Star) });
        var left = new StackPanel { Margin = new Thickness(0, 0, 7, 0) };
        var right = new StackPanel { Margin = new Thickness(7, 0, 0, 0) };
        left.Children.Add(BuildVoiceCard());
        left.Children.Add(BuildToneCard());
        left.Children.Add(BuildGeneralCard());
        right.Children.Add(BuildWeakCard());
        Grid.SetColumn(left, 0);
        Grid.SetColumn(right, 1);
        columns.Children.Add(left);
        columns.Children.Add(right);
        body.Children.Add(columns);

        var scroll = new ScrollViewer
        {
            Content = body,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled,
            Focusable = false,
            Padding = new Thickness(0),
        };
        var scrollBarStyle = MakeScrollBarStyle();
        Resources[typeof(ScrollBar)] = scrollBarStyle;
        scroll.Resources[typeof(ScrollBar)] = scrollBarStyle;
        Grid.SetRow(scroll, 1);
        root.Children.Add(scroll);

        // ---- bottom bar: status on the left, buttons on the right ----
        var bottom = new Grid { Margin = new Thickness(14, 4, 14, 12) };
        bottom.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        bottom.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        _status.Foreground = Muted;
        _status.FontSize = 11;
        _status.TextWrapping = TextWrapping.Wrap;
        _status.VerticalAlignment = VerticalAlignment.Center;
        _status.Margin = new Thickness(0, 0, 12, 0);
        Grid.SetColumn(_status, 0);
        bottom.Children.Add(_status);

        var buttons = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        var reset = MakeButton("Скинути зміни", ButtonKind.Neutral);
        reset.Margin = new Thickness(0, 0, 10, 0);
        reset.Click += (_, _) =>
        {
            _loading = true;
            LoadFilter(_initial);
            _loading = false;
            _modified = false;
            SelectMatchingPreset();
            ClearStatus();
        };
        buttons.Children.Add(reset);
        var apply = MakeButton("Застосувати", ButtonKind.Primary);
        apply.MinWidth = 130;
        apply.Click += Apply_Click;
        buttons.Children.Add(apply);
        var close = MakeButton("Закрити", ButtonKind.Neutral);
        close.Margin = new Thickness(10, 0, 0, 0);
        close.Click += (_, _) => Close();
        buttons.Children.Add(close);
        Grid.SetColumn(buttons, 1);
        bottom.Children.Add(buttons);
        Grid.SetRow(bottom, 2);
        root.Children.Add(bottom);

        Content = root;

        KeyDown += (_, e) =>
        {
            if (e.Key == System.Windows.Input.Key.Escape)
                Close();
        };

        _voiceEnabled.Click += (_, _) => OnAnyEdited();
        _weakEnabled.Click += (_, _) => OnAnyEdited();
        _toneEnabled.Click += (_, _) => OnAnyEdited();
        _trimLead.Click += (_, _) => OnAnyEdited();
        _autoWeak.Click += (_, _) => OnAnyEdited();

        _loading = true;
        LoadFilter(_initial);
        _loading = false;
        RebuildPresets();
        SelectMatchingPreset();
    }

    // ------------------------------------------------------------------ layout
    private Border MakeTitleBar()
    {
        var titleGrid = new Grid();
        titleGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        titleGrid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(46) });
        titleGrid.Children.Add(new TextBlock
        {
            Text = "Фільтр запису",
            FontSize = 12,
            FontWeight = FontWeights.SemiBold,
            Foreground = Fg,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(14, 0, 0, 0),
        });
        var titleClose = MakeButton("\uE8BB", ButtonKind.Caption);
        titleClose.Width = 46;
        titleClose.Height = 40;
        titleClose.HorizontalAlignment = HorizontalAlignment.Right;
        titleClose.VerticalAlignment = VerticalAlignment.Top;
        titleClose.Focusable = false;
        titleClose.ToolTip = "Закрити";
        WindowChrome.SetIsHitTestVisibleInChrome(titleClose, true);
        titleClose.Click += (_, _) => Close();
        Grid.SetColumn(titleClose, 1);
        titleGrid.Children.Add(titleClose);

        var titleBar = new Border
        {
            Background = Card,
            BorderBrush = Line,
            BorderThickness = new Thickness(0, 0, 0, 1),
            Child = titleGrid,
        };
        Grid.SetRow(titleBar, 0);
        return titleBar;
    }

    private Border BuildPresetsCard()
    {
        var stack = new StackPanel();
        stack.Children.Add(new TextBlock
        {
            Text = "Набори (пресети)",
            Foreground = Fg,
            FontSize = 13,
            FontWeight = FontWeights.SemiBold,
        });
        stack.Children.Add(_presetPanel);

        var nameRow = new WrapPanel();
        nameRow.Children.Add(new TextBlock
        {
            Text = "Своя назва:",
            Foreground = Muted,
            FontSize = 11,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(0, 0, 8, 0),
        });
        StyleTextBox(_nameBox, 230, "Назва власного набору (до 40 символів)");
        _nameBox.Margin = new Thickness(0, 0, 8, 0);
        _nameBox.KeyDown += async (_, e) =>
        {
            if (e.Key == System.Windows.Input.Key.Enter)
            {
                e.Handled = true;
                await SavePresetAsync();
            }
        };
        nameRow.Children.Add(_nameBox);
        var savePreset = MakeButton("Зберегти як свій", ButtonKind.Neutral);
        savePreset.Margin = new Thickness(0, 0, 8, 0);
        savePreset.Click += async (_, _) => await SavePresetAsync();
        nameRow.Children.Add(savePreset);
        _deleteButton = MakeButton("Видалити", ButtonKind.Danger);
        _deleteButton.Click += async (_, _) => await DeletePresetAsync();
        nameRow.Children.Add(_deleteButton);
        stack.Children.Add(nameRow);
        return MakeCard(stack);
    }

    private static Grid MakeParamGrid()
    {
        var grid = new Grid { Margin = new Thickness(0, 5, 0, 0) };
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(LabelWidth) });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(BoxColumnWidth) });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(1, GridUnitType.Star) });
        return grid;
    }

    private void AddParamRow(
        Grid grid, int row, string key, string label, string help,
        double min, double max, bool isInt = false)
    {
        while (grid.RowDefinitions.Count <= row)
            grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });

        var tip = $"{label}: від {Fmt(min)} до {Fmt(max)}. {help}";
        var lbl = new TextBlock
        {
            Text = label,
            Foreground = Fg,
            FontSize = 12,
            VerticalAlignment = VerticalAlignment.Center,
            TextWrapping = TextWrapping.NoWrap,
            Margin = new Thickness(0, 0, 8, 4),
            ToolTip = tip,
        };
        Grid.SetRow(lbl, row);
        Grid.SetColumn(lbl, 0);
        grid.Children.Add(lbl);

        var box = new TextBox
        {
            Height = 26,
            Margin = new Thickness(0, 0, 8, 4),
            HorizontalAlignment = HorizontalAlignment.Stretch,
            TextAlignment = TextAlignment.Right,
        };
        StyleTextBox(box, 0, tip);
        box.Padding = new Thickness(6, 0, 4, 0);
        Grid.SetRow(box, row);
        Grid.SetColumn(box, 1);
        grid.Children.Add(box);

        var hp = new TextBlock
        {
            Text = help,
            Foreground = Muted,
            FontSize = 11,
            TextWrapping = TextWrapping.Wrap,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(2, 0, 0, 4),
            ToolTip = tip,
        };
        Grid.SetRow(hp, row);
        Grid.SetColumn(hp, 2);
        grid.Children.Add(hp);

        _fields[key] = new Field { Label = label, Box = box, Min = min, Max = max, IsInt = isInt };
        box.TextChanged += (_, _) => OnAnyEdited();
    }

    private Border MakeSection(CheckBox toggle, string title, string hint, Panel fields)
    {
        toggle.Content = title;
        toggle.Foreground = Fg;
        toggle.FontSize = 13;
        toggle.FontWeight = FontWeights.SemiBold;
        toggle.VerticalContentAlignment = VerticalAlignment.Center;

        var stack = new StackPanel();
        stack.Children.Add(toggle);
        stack.Children.Add(new TextBlock
        {
            Text = hint,
            Foreground = Muted,
            FontSize = 11,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(22, 2, 0, 0),
        });
        stack.Children.Add(fields);
        return MakeCard(stack);
    }

    private Border BuildVoiceCard()
    {
        var grid = MakeParamGrid();
        AddParamRow(grid, 0, "voice_std_db", "Глибина модуляції, дБ",
            "наскільки має «гуляти» гучність; більше — суворіше", 0.5, 12);
        AddParamRow(grid, 1, "voice_jitter_db", "Дрижання гучності, дБ",
            "швидкі стрибки гучності між 20‑мс кадрами; більше — суворіше", 0.2, 10);
        AddParamRow(grid, 2, "voice_window_ms", "Вікно аналізу, мс",
            "скільки мс історії гучності враховувати (100–1500)", 100, 1500);
        return MakeSection(_voiceEnabled, "Записувати голос / музику (чіткий сигнал)",
            "Модуляція гучності в такт складам — сильні та середні станції.", grid);
    }

    private Border BuildToneCard()
    {
        var grid = MakeParamGrid();
        AddParamRow(grid, 0, "tone_purity", "Частка енергії в піку",
            "мінімум енергії в одній лінії (0.5–0.999); ближче до 1 — суворіше", 0.5, 0.999);
        AddParamRow(grid, 1, "tone_flatness", "Спектральна плоскість",
            "максимум «розмазаності» спектру (0.001–0.3); менше — суворіше", 0.001, 0.3);
        return MakeSection(_toneEnabled, "Записувати тон / несучу (CW, бекон, тест-тон)",
            "Майже чиста синусоїда: несуча, морзянка, тестовий тон.", grid);
    }

    private Border BuildGeneralCard()
    {
        var grid = MakeParamGrid();
        AddParamRow(grid, 0, "confirm_percent", "Частка блоків, %",
            "скільки блоків мають бути сигналом (33 % ≈ 1/3); більше — суворіше", 10, 90, isInt: true);
        var stack = new StackPanel();
        stack.Children.Add(grid);
        StyleOptionCheckBox(
            _trimLead, _autoWeak,
            "Обрізати провідну тишу (pre-roll)",
            "Прибирає тишу/шум на початку підтвердженого запису до першого голосового блоку. Вимкни, щоб зберігати запис від моменту появи кандидата.",
            "Автоматично пом’якшувати пороги для слабких AM/NFM/SSB (<14 дБ)",
            "Якщо увімкнено «слабкий голос», gate сам знижує пороги для вузькосмугових сигналів до 14 дБ. Вимкни, щоб завжди діяли лише введені нижче значення.");
        stack.Children.Add(_trimLead);
        stack.Children.Add(_autoWeak);
        return MakeTitledSection("Загальне",
            "Спільне для всіх типів: коли починати запис, обрізати тишу та чи адаптувати пороги.", stack);
    }

    private void StyleOptionCheckBox(
        CheckBox first, CheckBox second,
        string firstText, string firstTip, string secondText, string secondTip)
    {
        foreach (var (box, text, tip) in new[]
                 {
                     (first, firstText, firstTip),
                     (second, secondText, secondTip),
                 })
        {
            box.Content = text;
            box.ToolTip = tip;
            box.Foreground = Fg;
            box.FontSize = 12;
            box.Margin = new Thickness(0, 8, 0, 0);
            box.VerticalContentAlignment = VerticalAlignment.Center;
        }
    }

    private Border MakeTitledSection(string title, string hint, Panel fields)
    {
        var stack = new StackPanel();
        stack.Children.Add(new TextBlock
        {
            Text = title,
            Foreground = Fg,
            FontSize = 13,
            FontWeight = FontWeights.SemiBold,
        });
        stack.Children.Add(new TextBlock
        {
            Text = hint,
            Foreground = Muted,
            FontSize = 11,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(0, 2, 0, 0),
        });
        stack.Children.Add(fields);
        return MakeCard(stack);
    }

    private Border BuildWeakCard()
    {
        var grid = MakeParamGrid();
        AddParamRow(grid, 0, "weak_min_corr", "Поріг кореляції",
            "середня синхронність обвідних підсмуг 300–3600 Гц; більше — суворіше", 0.0, 0.95);
        AddParamRow(grid, 1, "weak_min_share", "Частка пар",
            "яка частка пар підсмуг має кореляцію ≥ 0.15; більше — суворіше", 0.0, 1.0);
        AddParamRow(grid, 2, "weak_window_ms", "Вікно аналізу, мс",
            "довжина вікна спостереження (300–2000)", 300, 2000);
        AddParamRow(grid, 3, "weak_max_peak", "Макс. домінування лінії",
            "якщо одна вузька лінія займає більшу частку — не рахувати голосом", 0.02, 1.0);
        AddParamRow(grid, 4, "weak_min_std_db", "Залишкова модуляція, дБ",
            "мінімальна глибина модуляції підсмуг; більше — суворіше", 0.0, 8.0);
        AddParamRow(grid, 5, "weak_wait_ms", "Макс. очікування, мс",
            "скільки чекати підтвердження (більше — чутливіше, але повільніше сканування)", 300, 5000);
        AddParamRow(grid, 6, "weak_min_level_dbfs", "Мін. рівень звуку, dBFS",
            "0 — без ліміту; напр. −30 не записує тихі канали зі слабким сигналом", -80, 0);
        return MakeSection(_weakEnabled, "Записувати слабкий голос у шумі",
            "Голос тоне в статиці, але підсмуги 300–3600 Гц модулюються разом (як на 91.5 МГц). "
            + "Найчутливіший детектор — і головне джерело хибних записів на порожніх каналах.", grid);
    }

    private static Border MakeCard(UIElement content) => new()
    {
        Background = Card,
        BorderBrush = Line,
        BorderThickness = new Thickness(1),
        CornerRadius = new CornerRadius(10),
        Padding = new Thickness(12, 8, 10, 6),
        Margin = new Thickness(0, 0, 0, 8),
        Child = content,
    };

    private static Brush Freeze(Color color)
    {
        var brush = new SolidColorBrush(color);
        brush.Freeze();
        return brush;
    }

    // ------------------------------------------------------------- state / logic
    private void UpdateStateLabel()
    {
        var name = _selectedPreset?.Label ?? "Свій набір";
        _stateLabel.Text = _modified ? $"{name} — змінено (ще не збережено)" : name;
        _deleteButton.IsEnabled = _selectedPreset?.Kind == "custom";
    }

    private static string BuiltinLabel(string key) => key switch
    {
        "weak_am" => "Слабкий AM (8 дБ)",
        "sensitive" => "Чутливий",
        "balanced" => "Збалансований",
        "strict" => "Суворий",
        _ => key,
    };

    private void RebuildPresets()
    {
        _presetItems.Clear();
        foreach (var key in new[] { "weak_am", "sensitive", "balanced", "strict" })
        {
            if (_builtins.TryGetValue(key, out var filter))
                _presetItems.Add(new PresetItem { Kind = "builtin", Key = key, Label = BuiltinLabel(key), Filter = filter.Clone() });
        }
        foreach (var pair in _presets.OrderBy(p => p.Key, StringComparer.CurrentCultureIgnoreCase))
            _presetItems.Add(new PresetItem { Kind = "custom", Key = pair.Key, Label = pair.Key, Filter = pair.Value.Clone() });

        _presetPanel.Children.Clear();
        foreach (var item in _presetItems)
        {
            var btn = MakeButton(item.Label, ButtonKind.Neutral);
            btn.Height = 28;
            btn.Margin = new Thickness(0, 0, 6, 4);
            btn.Padding = new Thickness(11, 0, 11, 0);
            btn.Tag = item;
            btn.Click += (_, _) => SelectPreset(item, loadValues: true);
            _presetPanel.Children.Add(btn);
        }
        _presetPanel.Children.Add(_stateLabel);
        UpdatePresetButtons();
    }

    private void UpdatePresetButtons()
    {
        foreach (var child in _presetPanel.Children)
        {
            if (child is not Button btn || btn.Tag is not PresetItem item) continue;
            var selected = ReferenceEquals(item, _selectedPreset);
            btn.Background = selected ? SelectedBg : Card2;
            btn.BorderBrush = selected ? SelectedLine : Line;
            btn.Foreground = selected ? Accent : Fg;
        }
    }

    private void SelectPreset(PresetItem item, bool loadValues)
    {
        _selectedPreset = item;
        if (loadValues)
        {
            _loading = true;
            LoadFilter(item.Filter);
            _loading = false;
            _modified = false;
        }
        UpdatePresetButtons();
        UpdateStateLabel();
    }

    private void SelectMatchingPreset()
    {
        _selectedPreset = _presetItems.FirstOrDefault(item => FiltersEqual(item.Filter, _initial));
        _modified = _selectedPreset == null;
        UpdatePresetButtons();
        UpdateStateLabel();
    }

    private static bool FiltersEqual(RecordFilter a, RecordFilter b) =>
        a.VoiceEnabled == b.VoiceEnabled
        && a.WeakEnabled == b.WeakEnabled
        && a.ToneEnabled == b.ToneEnabled
        && Near(a.VoiceStdDb, b.VoiceStdDb) && Near(a.VoiceJitterDb, b.VoiceJitterDb)
        && Near(a.VoiceWindowMs, b.VoiceWindowMs)
        && Near(a.WeakMinCorr, b.WeakMinCorr) && Near(a.WeakMinShare, b.WeakMinShare)
        && Near(a.WeakWindowMs, b.WeakWindowMs) && Near(a.WeakMaxPeak, b.WeakMaxPeak)
        && Near(a.WeakMinStdDb, b.WeakMinStdDb) && Near(a.WeakWaitMs, b.WeakWaitMs)
        && Near(a.WeakMinLevelDbfs, b.WeakMinLevelDbfs)
        && Near(a.TonePurity, b.TonePurity) && Near(a.ToneFlatness, b.ToneFlatness)
        && a.ConfirmPercent == b.ConfirmPercent
        && a.TrimLead == b.TrimLead && a.AutoWeak == b.AutoWeak;

    private static bool Near(double a, double b) => Math.Abs(a - b) < 1e-4;

    private static string Fmt(double value) => value.ToString("0.####", CultureInfo.InvariantCulture);

    private void LoadFilter(RecordFilter filter)
    {
        _voiceEnabled.IsChecked = filter.VoiceEnabled;
        _weakEnabled.IsChecked = filter.WeakEnabled;
        _toneEnabled.IsChecked = filter.ToneEnabled;
        _trimLead.IsChecked = filter.TrimLead;
        _autoWeak.IsChecked = filter.AutoWeak;
        _fields["voice_std_db"].Box.Text = Fmt(filter.VoiceStdDb);
        _fields["voice_jitter_db"].Box.Text = Fmt(filter.VoiceJitterDb);
        _fields["voice_window_ms"].Box.Text = Fmt(filter.VoiceWindowMs);
        _fields["weak_min_corr"].Box.Text = Fmt(filter.WeakMinCorr);
        _fields["weak_min_share"].Box.Text = Fmt(filter.WeakMinShare);
        _fields["weak_window_ms"].Box.Text = Fmt(filter.WeakWindowMs);
        _fields["weak_max_peak"].Box.Text = Fmt(filter.WeakMaxPeak);
        _fields["weak_min_std_db"].Box.Text = Fmt(filter.WeakMinStdDb);
        _fields["weak_wait_ms"].Box.Text = Fmt(filter.WeakWaitMs);
        _fields["weak_min_level_dbfs"].Box.Text = Fmt(filter.WeakMinLevelDbfs);
        _fields["tone_purity"].Box.Text = Fmt(filter.TonePurity);
        _fields["tone_flatness"].Box.Text = Fmt(filter.ToneFlatness);
        _fields["confirm_percent"].Box.Text = filter.ConfirmPercent.ToString(CultureInfo.InvariantCulture);
    }

    private bool TryField(string key, out double value)
    {
        var field = _fields[key];
        var text = (field.Box.Text ?? "").Trim().Replace(',', '.');
        if (!double.TryParse(text, NumberStyles.Float, CultureInfo.InvariantCulture, out value)
            || double.IsNaN(value) || double.IsInfinity(value))
        {
            ShowError($"«{field.Label}»: введи число");
            field.Box.Focus();
            return false;
        }
        if (value < field.Min - 1e-9 || value > field.Max + 1e-9)
        {
            ShowError($"«{field.Label}»: допустимо від {Fmt(field.Min)} до {Fmt(field.Max)}");
            field.Box.Focus();
            return false;
        }
        return true;
    }

    private RecordFilter? ReadFilter()
    {
        if (!TryField("voice_std_db", out var voiceStd)
            || !TryField("voice_jitter_db", out var voiceJitter)
            || !TryField("voice_window_ms", out var voiceWindow)
            || !TryField("weak_min_corr", out var weakCorr)
            || !TryField("weak_min_share", out var weakShare)
            || !TryField("weak_window_ms", out var weakWindow)
            || !TryField("weak_max_peak", out var weakPeak)
            || !TryField("weak_min_std_db", out var weakStd)
            || !TryField("weak_wait_ms", out var weakWait)
            || !TryField("weak_min_level_dbfs", out var weakLevel)
            || !TryField("tone_purity", out var tonePurity)
            || !TryField("tone_flatness", out var toneFlatness)
            || !TryField("confirm_percent", out var confirm))
        {
            return null;
        }
        return new RecordFilter
        {
            VoiceEnabled = _voiceEnabled.IsChecked == true,
            VoiceStdDb = voiceStd,
            VoiceJitterDb = voiceJitter,
            VoiceWindowMs = voiceWindow,
            WeakEnabled = _weakEnabled.IsChecked == true,
            WeakMinCorr = weakCorr,
            WeakMinShare = weakShare,
            WeakWindowMs = weakWindow,
            WeakMaxPeak = weakPeak,
            WeakMinStdDb = weakStd,
            WeakWaitMs = weakWait,
            WeakMinLevelDbfs = weakLevel,
            ToneEnabled = _toneEnabled.IsChecked == true,
            TonePurity = tonePurity,
            ToneFlatness = toneFlatness,
            ConfirmPercent = (int)Math.Round(confirm),
            TrimLead = _trimLead.IsChecked == true,
            AutoWeak = _autoWeak.IsChecked == true,
        };
    }

    private void OnAnyEdited()
    {
        if (_loading) return;
        _modified = true;
        UpdateStateLabel();
    }

    private void ShowError(string message)
    {
        _status.Foreground = Danger;
        _status.Text = message;
    }

    private void ShowOk(string message)
    {
        _status.Foreground = Accent;
        _status.Text = message;
    }

    private void ClearStatus()
    {
        _status.Foreground = Muted;
        _status.Text = "";
    }

    private async Task<string?> SendAsync(object payload)
    {
        try
        {
            await _send(payload);
            return null;
        }
        catch (Exception ex)
        {
            return "Немає зв'язку з сервером: " + ex.Message;
        }
    }

    private async void Apply_Click(object sender, RoutedEventArgs e)
    {
        var filter = ReadFilter();
        if (filter == null) return;
        var error = await SendAsync(new { type = "record_filter", filter });
        if (error != null)
        {
            ShowError(error);
            return;
        }
        AppliedFilter = filter;
        DialogResult = true;
        Close();
    }

    private async Task SavePresetAsync()
    {
        var name = (_nameBox.Text ?? "").Trim();
        if (name.Length == 0)
        {
            ShowError("Вкажи назву свого набору");
            _nameBox.Focus();
            return;
        }
        if (name.Length > 40) name = name[..40];
        if (name is "Чутливий" or "Збалансований" or "Суворий")
        {
            ShowError("Ця назва зарезервована для вбудованого набору — вибери іншу");
            _nameBox.Focus();
            return;
        }
        var filter = ReadFilter();
        if (filter == null) return;
        var error = await SendAsync(new { type = "record_filter_preset", name, filter });
        if (error != null)
        {
            ShowError(error);
            return;
        }
        _presets[name] = filter;
        _selectedPreset = null;
        _modified = false;
        RebuildPresets();
        var item = _presetItems.FirstOrDefault(p => p.Kind == "custom" && p.Key == name);
        if (item != null) SelectPreset(item, loadValues: false);
        UpdateStateLabel();
        _nameBox.Text = "";
        ShowOk($"Набір «{name}» збережено. Щоб він діяв, натисни «Застосувати».");
    }

    private async Task DeletePresetAsync()
    {
        if (_selectedPreset?.Kind != "custom") return;
        var name = _selectedPreset.Key;
        var error = await SendAsync(new { type = "record_filter_preset_delete", name });
        if (error != null)
        {
            ShowError(error);
            return;
        }
        _presets.Remove(name);
        _selectedPreset = null;
        RebuildPresets();
        var fallback = _presetItems.FirstOrDefault(p => p.Kind == "builtin" && p.Key == "balanced")
            ?? _presetItems.FirstOrDefault();
        if (fallback != null) SelectPreset(fallback, loadValues: true);
        ShowOk($"Набір «{name}» видалено");
    }

    // ------------------------------------------------------------------ visuals
    private static void StyleTextBox(TextBox box, double width, string tip)
    {
        if (width > 0) box.Width = width;
        box.Height = 26;
        box.Background = Card2;
        box.Foreground = Fg;
        box.BorderBrush = Line;
        box.BorderThickness = new Thickness(1);
        box.CaretBrush = Fg;
        box.Padding = new Thickness(6, 0, 4, 0);
        box.FontSize = 12;
        box.VerticalContentAlignment = VerticalAlignment.Center;
        box.ToolTip = tip;
        box.Template = MakeInputTemplate();
    }

    private static Button MakeButton(string text, ButtonKind kind)
    {
        Brush hoverBg = HoverBg;
        Brush pressedBg = PressedBg;
        var hoverBorder = Freeze(Color.FromRgb(0x3A, 0x50, 0x68));

        var button = new Button
        {
            Content = text,
            FontFamily = new FontFamily("Segoe UI"),
            FontSize = 12,
            Height = 32,
            Padding = new Thickness(12, 0, 12, 0),
            BorderThickness = new Thickness(1),
            FocusVisualStyle = null,
            VerticalContentAlignment = VerticalAlignment.Center,
            HorizontalContentAlignment = HorizontalAlignment.Center,
        };

        switch (kind)
        {
            case ButtonKind.Primary:
                button.Background = PrimaryBg;
                button.BorderBrush = PrimaryBg;
                button.Foreground = PrimaryFg;
                button.FontWeight = FontWeights.SemiBold;
                hoverBg = Freeze(Color.FromRgb(0x34, 0xB8, 0x7A));
                pressedBg = Freeze(Color.FromRgb(0x23, 0x8A, 0x59));
                hoverBorder = Freeze(Color.FromRgb(0x34, 0xB8, 0x7A));
                break;
            case ButtonKind.Danger:
                button.Background = DangerBg;
                button.BorderBrush = DangerLine;
                button.Foreground = Danger;
                hoverBg = Freeze(Color.FromRgb(0x34, 0x19, 0x1A));
                pressedBg = Freeze(Color.FromRgb(0x3F, 0x1D, 0x1F));
                hoverBorder = Danger;
                break;
            case ButtonKind.Caption:
                button.Background = Brushes.Transparent;
                button.BorderBrush = Brushes.Transparent;
                button.Foreground = Muted;
                button.FontFamily = new FontFamily("Segoe MDL2 Assets");
                button.FontSize = 10;
                button.Padding = new Thickness(0);
                button.BorderThickness = new Thickness(0);
                hoverBg = Freeze(Color.FromRgb(0xE8, 0x11, 0x23));
                pressedBg = Freeze(Color.FromRgb(0xB1, 0x0F, 0x1E));
                hoverBorder = Brushes.Transparent;
                break;
            default:
                button.Background = Card2;
                button.BorderBrush = Line;
                button.Foreground = Fg;
                break;
        }

        var border = new FrameworkElementFactory(typeof(Border), "Bd");
        border.SetValue(Border.BackgroundProperty, new TemplateBindingExtension(Control.BackgroundProperty));
        border.SetValue(Border.BorderBrushProperty, new TemplateBindingExtension(Control.BorderBrushProperty));
        border.SetValue(Border.BorderThicknessProperty, new TemplateBindingExtension(Control.BorderThicknessProperty));
        border.SetValue(Border.CornerRadiusProperty, new CornerRadius(kind == ButtonKind.Caption ? 0 : 8));
        border.SetValue(Border.PaddingProperty, new TemplateBindingExtension(Control.PaddingProperty));
        border.SetValue(Border.SnapsToDevicePixelsProperty, true);

        var presenter = new FrameworkElementFactory(typeof(ContentPresenter));
        presenter.SetValue(ContentPresenter.HorizontalAlignmentProperty, HorizontalAlignment.Center);
        presenter.SetValue(ContentPresenter.VerticalAlignmentProperty, VerticalAlignment.Center);
        presenter.SetValue(ContentPresenter.RecognizesAccessKeyProperty, false);
        border.AppendChild(presenter);

        var template = new ControlTemplate(typeof(Button)) { VisualTree = border };
        var hover = new Trigger { Property = UIElement.IsMouseOverProperty, Value = true };
        hover.Setters.Add(new Setter(Border.BackgroundProperty, hoverBg, "Bd"));
        hover.Setters.Add(new Setter(Border.BorderBrushProperty, hoverBorder, "Bd"));
        if (kind == ButtonKind.Caption)
            hover.Setters.Add(new Setter(Control.ForegroundProperty, Brushes.White));
        template.Triggers.Add(hover);

        var pressed = new Trigger { Property = ButtonBase.IsPressedProperty, Value = true };
        pressed.Setters.Add(new Setter(Border.BackgroundProperty, pressedBg, "Bd"));
        template.Triggers.Add(pressed);

        var disabled = new Trigger { Property = UIElement.IsEnabledProperty, Value = false };
        disabled.Setters.Add(new Setter(UIElement.OpacityProperty, 0.45, "Bd"));
        template.Triggers.Add(disabled);

        button.Template = template;
        return button;
    }

    private static ControlTemplate MakeInputTemplate()
    {
        var border = new FrameworkElementFactory(typeof(Border), "Bd");
        border.SetValue(Border.BackgroundProperty, new TemplateBindingExtension(Control.BackgroundProperty));
        border.SetValue(Border.BorderBrushProperty, new TemplateBindingExtension(Control.BorderBrushProperty));
        border.SetValue(Border.BorderThicknessProperty, new TemplateBindingExtension(Control.BorderThicknessProperty));
        border.SetValue(Border.CornerRadiusProperty, new CornerRadius(8));
        border.SetValue(Border.SnapsToDevicePixelsProperty, true);

        var scroll = new FrameworkElementFactory(typeof(ScrollViewer), "PART_ContentHost");
        scroll.SetValue(FrameworkElement.MarginProperty, new Thickness(2, 0, 2, 0));
        scroll.SetValue(FrameworkElement.VerticalAlignmentProperty, VerticalAlignment.Center);
        scroll.SetValue(ScrollViewer.HorizontalScrollBarVisibilityProperty, ScrollBarVisibility.Hidden);
        scroll.SetValue(ScrollViewer.VerticalScrollBarVisibilityProperty, ScrollBarVisibility.Hidden);
        border.AppendChild(scroll);

        var template = new ControlTemplate(typeof(TextBox)) { VisualTree = border };
        var focus = new Trigger { Property = UIElement.IsFocusedProperty, Value = true };
        focus.Setters.Add(new Setter(Border.BorderBrushProperty, SelectedLine, "Bd"));
        template.Triggers.Add(focus);
        return template;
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
