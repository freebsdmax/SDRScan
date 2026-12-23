// SPDX-License-Identifier: GPL-3.0-or-later
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;

namespace SdrScan.Wpf;

/// <summary>User-defined live Spectrum filter settings (same chain as the analysis filters).</summary>
public sealed class LiveFilterDialog : Window
{
    private readonly Action<AudioFilterSettings>? _onChanged;
    private static readonly Brush Bg = new SolidColorBrush(Color.FromRgb(11, 16, 22));
    private static readonly Brush Card = new SolidColorBrush(Color.FromRgb(20, 28, 38));
    private static readonly Brush Line = new SolidColorBrush(Color.FromRgb(27, 37, 50));
    private static readonly Brush TextBrush = new SolidColorBrush(Color.FromRgb(230, 237, 243));
    private static readonly Brush Muted = new SolidColorBrush(Color.FromRgb(139, 152, 165));
    private static readonly Brush Accent = new SolidColorBrush(Color.FromRgb(57, 217, 138));

    private readonly AudioFilterSettings _base;
    private readonly ComboBox _presetBox = new();
    private readonly TextBox _hpBox = new() { Width = 58 };
    private readonly TextBox _lpBox = new() { Width = 58 };
    private readonly CheckBox _notch50 = new() { Content = "Notch 50 Гц + гармоніки (100/150/200)" };
    private readonly CheckBox _notch60 = new() { Content = "Notch 60 Гц + гармоніки (120/180/240)" };
    private readonly CheckBox _declick = new() { Content = "Видалення тріскоту (de-click)" };
    private readonly CheckBox _toneNotch = new() { Content = "Вузький notch" };
    private readonly TextBox _toneHzBox = new() { Width = 58 };
    private readonly TextBox _toneQBox = new() { Width = 44 };
    private readonly CheckBox _denoise = new() { Content = "Шумозаглушення (STFT-гейт)" };
    private readonly Slider _denoiseSlider = new() { Minimum = 0, Maximum = 1, SmallChange = 0.05, LargeChange = 0.2 };
    private readonly TextBlock _denoiseText = new() { Foreground = Accent, FontSize = 11 };
    private readonly CheckBox _agc = new() { Content = "AGC / нормалізатор гучності" };
    private readonly TextBox _agcTargetBox = new() { Width = 52 };
    private readonly Slider[] _eqSliders = new Slider[AudioFilterSettings.EqBands];
    private readonly TextBlock[] _eqValues = new TextBlock[AudioFilterSettings.EqBands];
    private bool _syncing;

    public AudioFilterSettings Result { get; private set; }

    public LiveFilterDialog(AudioFilterSettings current, Action<AudioFilterSettings>? onChanged = null)
    {
        _onChanged = onChanged;
        _base = LiveAudioFilter.NormalizeCustomSettings(current);
        Result = _base.Clone();
        Title = "Користувацький фільтр звуку (Live)";
        Width = 470;
        Height = 720;
        ResizeMode = ResizeMode.NoResize;
        WindowStyle = WindowStyle.None;
        Background = Bg;
        Foreground = TextBrush;
        BorderBrush = Line;
        BorderThickness = new Thickness(1);
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        ShowInTaskbar = false;

        var root = new Grid { Margin = new Thickness(12) };
        root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(34) });
        root.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        root.RowDefinitions.Add(new RowDefinition { Height = new GridLength(1, GridUnitType.Star) });
        root.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });

        // custom dark title bar (matches the main window instead of the white Windows caption)
        var titleBar = new Grid
        {
            Background = Bg,
            Margin = new Thickness(0, 0, 0, 4),
        };
        titleBar.MouseLeftButtonDown += (_, e) =>
        {
            if (e.ButtonState == MouseButtonState.Pressed)
            {
                try { DragMove(); } catch { /* ignore */ }
            }
        };
        var titleText = new TextBlock
        {
            Text = "Користувацький фільтр звуку (Live)",
            Foreground = TextBrush,
            FontWeight = FontWeights.SemiBold,
            FontSize = 12,
            VerticalAlignment = VerticalAlignment.Center,
        };
        titleBar.Children.Add(titleText);
        var closeBtn = new Button
        {
            Content = "✕",
            Width = 28,
            Height = 24,
            Padding = new Thickness(0),
            HorizontalAlignment = HorizontalAlignment.Right,
            VerticalAlignment = VerticalAlignment.Center,
            ToolTip = "Закрити",
        };
        closeBtn.Click += (_, _) => Close();
        titleBar.Children.Add(closeBtn);
        Grid.SetRow(titleBar, 0);
        root.Children.Add(titleBar);

        var header = new StackPanel();
        header.Children.Add(new TextBlock
        {
            Text = "ФІЛЬТР ЗВУКУ ДЛЯ ЖИВОГО ПРОСЛУХОВУВАННЯ",
            Foreground = Accent,
            FontWeight = FontWeights.Bold,
            FontSize = 11,
        });
        header.Children.Add(new TextBlock
        {
            Text = "Зміни застосовуються одразу до живого звуку Live у вкладці «Спектр». Записи на сервері та сканер не змінюються.",
            Foreground = Muted,
            FontSize = 10,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(0, 3, 0, 8),
        });
        Grid.SetRow(header, 1);
        root.Children.Add(header);

        var panel = new StackPanel { Margin = new Thickness(0, 0, 6, 0) };
        panel.Children.Add(Row("Пресет", _presetBox));
        _presetBox.ItemsSource = Array.ConvertAll(AudioFilter.Presets, p => p.Label);
        _presetBox.SelectionChanged += Preset_Changed;
        panel.Children.Add(Row("HP, Гц", _hpBox, "LP, Гц", _lpBox));
        AddCheck(panel, _notch50);
        AddCheck(panel, _notch60);
        AddCheck(panel, _declick);
        panel.Children.Add(Row(_toneNotch, _toneHzBox, "Гц  Q", _toneQBox));
        panel.Children.Add(Separator());
        AddCheck(panel, _denoise);
        panel.Children.Add(_denoiseText);
        _denoiseSlider.ValueChanged += (_, _) => UpdateDenoiseText();
        panel.Children.Add(_denoiseSlider);
        var scaleCaps = new Grid { Margin = new Thickness(0, -2, 0, 2) };
        scaleCaps.Children.Add(new TextBlock { Text = "м’яко", Foreground = Muted, FontSize = 9, HorizontalAlignment = HorizontalAlignment.Left });
        scaleCaps.Children.Add(new TextBlock { Text = "середньо", Foreground = Muted, FontSize = 9, HorizontalAlignment = HorizontalAlignment.Center });
        scaleCaps.Children.Add(new TextBlock { Text = "сильно", Foreground = Muted, FontSize = 9, HorizontalAlignment = HorizontalAlignment.Right });
        panel.Children.Add(scaleCaps);
        panel.Children.Add(Separator());
        AddCheck(panel, _agc);
        panel.Children.Add(Row("Ціль, dBFS", _agcTargetBox));
        panel.Children.Add(Separator());
        panel.Children.Add(new TextBlock
        {
            Text = "Еквалайзер, ±12 дБ",
            Foreground = Muted,
            FontSize = 10,
            Margin = new Thickness(0, 0, 0, 2),
        });
        for (var i = 0; i < AudioFilterSettings.EqBands; i++)
        {
            var idx = i;
            var eqRow = new StackPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 1, 0, 1) };
            eqRow.Children.Add(new TextBlock
            {
                Text = AudioFilter.EqLabels[i], Width = 32, Foreground = Muted, FontSize = 10,
                VerticalAlignment = VerticalAlignment.Center,
            });
            var slider = new Slider
            {
                Width = 230, Minimum = -12, Maximum = 12, Value = 0, SmallChange = 1, LargeChange = 3,
                VerticalAlignment = VerticalAlignment.Center,
            };
            slider.ValueChanged += (_, _) => UpdateEqValue(idx);
            var value = new TextBlock
            {
                Width = 38, Foreground = Accent, FontSize = 10, TextAlignment = TextAlignment.Right,
                VerticalAlignment = VerticalAlignment.Center,
            };
            eqRow.Children.Add(slider);
            eqRow.Children.Add(value);
            _eqSliders[i] = slider;
            _eqValues[i] = value;
            panel.Children.Add(eqRow);
        }
        panel.Children.Add(new TextBlock
        {
            Text = "Нормалізація піку для живого звуку не застосовується; гучність вирівнює AGC, піки обмежує лімітер.",
            Foreground = Muted,
            FontSize = 9,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(0, 3, 0, 0),
        });

        var scroll = new ScrollViewer
        {
            Content = panel,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            Margin = new Thickness(0, 0, 0, 8),
        };
        Grid.SetRow(scroll, 2);
        root.Children.Add(scroll);

        var buttons = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            HorizontalAlignment = HorizontalAlignment.Right,
        };
        var resetBtn = new Button { Content = "Скинути", MinWidth = 86, Margin = new Thickness(0, 0, 6, 0) };
        resetBtn.Click += (_, _) =>
        {
            SetControls(LiveAudioFilter.DefaultCustomSettings());
            EmitChanged();
        };
        var doneBtn = new Button { Content = "Готово", MinWidth = 100 };
        doneBtn.Click += (_, _) => Close();
        buttons.Children.Add(resetBtn);
        buttons.Children.Add(doneBtn);
        Grid.SetRow(buttons, 3);
        root.Children.Add(buttons);
        Content = root;

        _presetBox.SelectionChanged += (_, _) => EmitChanged();
        _hpBox.TextChanged += (_, _) => EmitChanged();
        _lpBox.TextChanged += (_, _) => EmitChanged();
        _toneHzBox.TextChanged += (_, _) => EmitChanged();
        _toneQBox.TextChanged += (_, _) => EmitChanged();
        _agcTargetBox.TextChanged += (_, _) => EmitChanged();
        foreach (var check in new[] { _notch50, _notch60, _declick, _toneNotch, _denoise, _agc })
        {
            check.Checked += (_, _) => EmitChanged();
            check.Unchecked += (_, _) => EmitChanged();
        }
        _denoiseSlider.ValueChanged += (_, _) => EmitChanged();
        for (var i = 0; i < _eqSliders.Length; i++)
        {
            _eqSliders[i].ValueChanged += (_, _) => EmitChanged();
        }
        SetControls(_base);
    }

    private void EmitChanged()
    {
        if (_syncing) return;
        ReadControls();
        _onChanged?.Invoke(Result);
    }

    private static StackPanel Row(params object[] items)
    {
        var row = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Margin = new Thickness(0, 3, 0, 3),
            VerticalAlignment = VerticalAlignment.Center,
        };
        foreach (var item in items)
        {
            switch (item)
            {
                case string label:
                    row.Children.Add(new TextBlock
                    {
                        Text = label, Foreground = Muted, FontSize = 10,
                        VerticalAlignment = VerticalAlignment.Center,
                        Margin = new Thickness(0, 0, 6, 0),
                    });
                    break;
                case FrameworkElement element:
                    if (element is TextBox tb) StyleBox(tb);
                    else if (element is ComboBox cb)
                    {
                        cb.Background = Card; cb.Foreground = TextBrush; cb.BorderBrush = Line;
                        cb.Height = 26; cb.FontSize = 11; cb.MinWidth = 180;
                        cb.Margin = new Thickness(0, 0, 8, 0);
                    }
                    else if (element is CheckBox chk)
                    {
                        chk.Foreground = TextBrush; chk.FontSize = 11; chk.VerticalAlignment = VerticalAlignment.Center;
                    }
                    row.Children.Add(element);
                    break;
            }
        }
        return row;
    }

    private static readonly Style BoxStyle = CreateBoxStyle();

    private static Style CreateBoxStyle()
    {
        var template = new ControlTemplate(typeof(TextBox));
        var border = new FrameworkElementFactory(typeof(Border));
        border.SetValue(Border.BackgroundProperty, new TemplateBindingExtension(TextBox.BackgroundProperty));
        border.SetValue(Border.BorderBrushProperty, new TemplateBindingExtension(TextBox.BorderBrushProperty));
        border.SetValue(Border.BorderThicknessProperty, new TemplateBindingExtension(TextBox.BorderThicknessProperty));
        border.SetValue(Border.CornerRadiusProperty, new CornerRadius(7));
        var scroll = new FrameworkElementFactory(typeof(ScrollViewer), "PART_ContentHost");
        scroll.SetValue(ScrollViewer.MarginProperty, new Thickness(6, 0, 6, 0));
        scroll.SetValue(FrameworkElement.VerticalAlignmentProperty, VerticalAlignment.Center);
        scroll.SetValue(ScrollViewer.FocusableProperty, false);
        border.AppendChild(scroll);
        template.VisualTree = border;

        var style = new Style(typeof(TextBox));
        style.Setters.Add(new Setter(Control.BackgroundProperty, Card));
        style.Setters.Add(new Setter(Control.ForegroundProperty, TextBrush));
        style.Setters.Add(new Setter(Control.BorderBrushProperty, Line));
        style.Setters.Add(new Setter(Control.BorderThicknessProperty, new Thickness(1)));
        style.Setters.Add(new Setter(TextBox.CaretBrushProperty, TextBrush));
        style.Setters.Add(new Setter(TextBox.SelectionBrushProperty, new SolidColorBrush(Color.FromRgb(0x2F, 0x6F, 0x4E))));
        style.Setters.Add(new Setter(Control.HeightProperty, 26.0));
        style.Setters.Add(new Setter(Control.FontSizeProperty, 11.0));
        style.Setters.Add(new Setter(Control.PaddingProperty, new Thickness(0)));
        style.Setters.Add(new Setter(Control.VerticalContentAlignmentProperty, VerticalAlignment.Center));
        style.Setters.Add(new Setter(Control.TemplateProperty, template));
        return style;
    }

    private static void StyleBox(TextBox box)
    {
        box.Style = BoxStyle;
        box.Margin = new Thickness(0, 0, 10, 0);
    }

    private static void AddCheck(Panel panel, CheckBox check)
    {
        check.Foreground = TextBrush;
        check.FontSize = 11;
        check.Margin = new Thickness(0, 4, 0, 0);
        panel.Children.Add(check);
    }

    private static Border Separator() => new()
    {
        Height = 1,
        Background = Line,
        Margin = new Thickness(0, 7, 0, 5),
    };

    private void SetControls(AudioFilterSettings s)
    {
        s = s.Sanitized();
        _syncing = true;
        try
        {
            var presetIndex = Array.IndexOf(AudioFilter.PresetKeys, s.Preset);
            _presetBox.SelectedIndex = presetIndex >= 0 ? presetIndex : 0;
            _hpBox.Text = FormatNumber(s.HighpassHz);
            _lpBox.Text = FormatNumber(s.LowpassHz);
            _notch50.IsChecked = s.Notch50;
            _notch60.IsChecked = s.Notch60;
            _declick.IsChecked = s.Declick;
            _toneNotch.IsChecked = s.ToneNotch;
            _toneHzBox.Text = FormatNumber(s.ToneNotchHz);
            _toneQBox.Text = FormatNumber(s.ToneNotchQ);
            _denoise.IsChecked = s.Denoise;
            _denoiseSlider.Value = s.DenoiseStrength;
            _agc.IsChecked = s.Agc;
            _agcTargetBox.Text = FormatNumber(s.AgcTargetDb);
            for (var i = 0; i < _eqSliders.Length; i++)
            {
                var v = i < s.Eq.Length ? s.Eq[i] : 0.0;
                _eqSliders[i].Value = v;
                UpdateEqValue(i);
            }
        }
        finally
        {
            _syncing = false;
        }
        UpdateDenoiseText();
    }

    private void Preset_Changed(object? sender, SelectionChangedEventArgs e)
    {
        if (_syncing || _presetBox.SelectedIndex < 0) return;
        var key = AudioFilter.PresetKeys[Math.Min(_presetBox.SelectedIndex, AudioFilter.PresetKeys.Length - 1)];
        if (AudioFilter.TryPresetBand(key, out var hp, out var lp))
        {
            _syncing = true;
            try
            {
                _hpBox.Text = FormatNumber(hp);
                _lpBox.Text = FormatNumber(lp);
            }
            finally
            {
                _syncing = false;
            }
        }
    }

    private void UpdateDenoiseText()
    {
        var v = Math.Clamp(_denoiseSlider.Value, 0.0, 1.0);
        var level = v < 0.34 ? "м’яко" : v < 0.67 ? "середньо" : "сильно";
        _denoiseText.Text = string.Format(CultureInfo.InvariantCulture, "сила: {0} ({1:0}%)", level, Math.Round(v * 100.0));
    }

    private void UpdateEqValue(int index)
    {
        if (index < 0 || index >= _eqValues.Length) return;
        _eqValues[index].Text = _eqSliders[index].Value.ToString("+0.#;-0.#;0", CultureInfo.InvariantCulture);
    }

    private static string FormatNumber(double value) => value.ToString("0.###", CultureInfo.InvariantCulture);

    private static double ParseNumber(string? text, double fallback)
    {
        if (string.IsNullOrWhiteSpace(text)) return fallback;
        return double.TryParse(text.Trim().Replace(',', '.'), NumberStyles.Float,
            CultureInfo.InvariantCulture, out var v) && double.IsFinite(v) ? v : fallback;
    }

    private void ReadControls()
    {
        var key = _presetBox.SelectedIndex >= 0 && _presetBox.SelectedIndex < AudioFilter.PresetKeys.Length
            ? AudioFilter.PresetKeys[_presetBox.SelectedIndex]
            : "custom";
        var hp = ParseNumber(_hpBox.Text, _base.HighpassHz);
        var lp = ParseNumber(_lpBox.Text, _base.LowpassHz);
        if (key != "custom" && AudioFilter.TryPresetBand(key, out var php, out var plp)
            && (Math.Abs(hp - php) > 0.01 || Math.Abs(lp - plp) > 0.01))
            key = "custom";
        var eq = new double[AudioFilterSettings.EqBands];
        for (var i = 0; i < _eqSliders.Length; i++) eq[i] = _eqSliders[i].Value;
        Result = new AudioFilterSettings
        {
            Bypass = false,
            Preset = key,
            HighpassHz = hp,
            LowpassHz = lp,
            Notch50 = _notch50.IsChecked == true,
            Notch60 = _notch60.IsChecked == true,
            Declick = _declick.IsChecked == true,
            ToneNotch = _toneNotch.IsChecked == true,
            ToneNotchHz = ParseNumber(_toneHzBox.Text, _base.ToneNotchHz),
            ToneNotchQ = ParseNumber(_toneQBox.Text, _base.ToneNotchQ),
            Denoise = _denoise.IsChecked == true,
            DenoiseStrength = _denoiseSlider.Value,
            Agc = _agc.IsChecked == true,
            AgcTargetDb = ParseNumber(_agcTargetBox.Text, _base.AgcTargetDb),
            Normalize = _base.Normalize,
            Eq = eq,
        }.Sanitized();
    }
}
